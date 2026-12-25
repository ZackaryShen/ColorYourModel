"""Geometry queries and in-memory label edits for a triangular mesh."""

from collections import defaultdict
from itertools import combinations
from operator import index

import numpy as np


_EDGES = ((0, 1), (1, 2), (2, 0))
_MAX_LABEL = int(np.iinfo(np.uint32).max)
_FACE_BLOCK_SIZE = 250_000


def _integer(value, name):
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"Expected {name} to be an integer")
    try:
        return index(value)
    except TypeError as error:
        raise ValueError(f"Expected {name} to be an integer") from error


def _label(value):
    label = _integer(value, "label")
    if not 0 <= label <= _MAX_LABEL:
        raise ValueError("Label is outside the uint32 range")
    return label


def _selection(ids):
    try:
        selected = list(dict.fromkeys(_label(label) for label in ids))
    except TypeError as error:
        raise ValueError("Expected a sequence of labels") from error
    if not selected:
        raise ValueError("Select at least one label")
    return selected


def _plane(plane):
    try:
        values = np.asarray(plane, dtype=float)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("Expected a finite world plane [nx, ny, nz, d]") from error
    if values.shape != (4,) or not np.isfinite(values).all():
        raise ValueError("Expected a finite world plane [nx, ny, nz, d]")
    if not np.any(values[:3]):
        raise ValueError("Plane normal must be nonzero")
    return values


def _unit_plane(values):
    scale = np.max(np.abs(values[:3]))
    normal = values[:3] / scale
    length = np.linalg.norm(normal)
    with np.errstate(over="ignore"):
        distance = (values[3] / length) / scale
    if not np.isfinite(distance):
        raise ValueError("Plane distance is outside the supported range")
    return normal / length, float(distance)


def _bounds(points):
    minimum = points.min(axis=0)
    maximum = points.max(axis=0)
    return {
        "min": minimum.tolist(),
        "max": maximum.tolist(),
        "size": (maximum - minimum).tolist(),
    }


def _edge_keys(a, b, vertex_count):
    return np.minimum(a, b).astype(np.uint64) * vertex_count + np.maximum(a, b)


def _edge_vertices(keys, vertex_count):
    return keys // vertex_count, keys % vertex_count


class Regions:
    """Read mesh geometry and edit only the owned, mutable uint32 label array."""

    def __init__(self, v, f, labels):
        vertices = np.asarray(v)
        faces = np.asarray(f)
        labels = np.asarray(labels)
        if (vertices.ndim != 2 or vertices.shape[1] != 3 or
                vertices.dtype.kind not in "iuf" or not np.isfinite(vertices).all()):
            raise ValueError("Expected finite three-dimensional vertices")
        if (faces.ndim != 2 or faces.shape[1] != 3 or not len(faces) or
                faces.dtype.kind not in "iu" or faces.min() < 0 or faces.max() >= len(vertices)):
            raise ValueError("Expected nonempty triangular faces with valid vertex indices")
        if len(vertices) > _MAX_LABEL or len(faces) > _MAX_LABEL:
            raise ValueError("Mesh has too many vertices or faces for uint32 indices")
        if (labels.shape != (len(faces),) or labels.dtype.kind not in "iu" or
                labels.min() < 0 or labels.max() > _MAX_LABEL):
            raise ValueError("Expected one nonnegative uint32 label per face")

        self._vertices = vertices.astype(np.float64, copy=True)
        self._faces = faces.astype(np.uint32, copy=True)
        self.labels = labels.astype(np.uint32, copy=True)
        self._face_geometry = None
        self._welded_mesh = None
        self._edge_incidence = None

    def _geometry(self):
        if self._face_geometry is None:
            count = len(self._faces)
            centers = np.empty((count, 3))
            areas = np.empty(count)
            # Limit temporary triangle arrays for large imported meshes.
            for start in range(0, count, _FACE_BLOCK_SIZE):
                block = slice(start, start + _FACE_BLOCK_SIZE)
                a, b, c = self._vertices[self._faces[block]].transpose(1, 0, 2)
                centers[block] = (a + b + c) / 3
                areas[block] = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2
            self._face_geometry = centers, areas
        return self._face_geometry

    def _welded(self):
        if self._welded_mesh is None:
            # Importers can repeat vertex indices at UV or normal seams.
            vertices, inverse = np.unique(self._vertices, axis=0, return_inverse=True)
            if len(vertices) == len(self._vertices):
                self._welded_mesh = self._vertices, self._faces
            else:
                self._welded_mesh = vertices, inverse.astype(np.uint32)[self._faces]
        return self._welded_mesh

    def _incidence(self):
        if self._edge_incidence is None:
            vertices, faces = self._welded()
            vertex_count = len(vertices)
            keys = np.empty((3, len(faces)), dtype=np.uint64)
            for slot, (a, b) in enumerate(_EDGES):
                keys[slot] = _edge_keys(faces[:, a], faces[:, b], vertex_count)
            keys = keys.ravel()
            order = keys.argsort()
            sorted_keys = keys[order]
            del keys
            starts = np.r_[0, np.flatnonzero(sorted_keys[1:] != sorted_keys[:-1]) + 1,
                           len(sorted_keys)]
            counts = np.diff(starts)
            # Each geometric edge counts once per pair of incident labels.
            multiple = []
            for start, end in zip(starts[:-1][counts > 2], starts[1:][counts > 2]):
                a, b = divmod(int(sorted_keys[start]), vertex_count)
                if a != b:
                    owners = np.unique(order[start:end] % len(faces))
                    if len(owners) > 1:
                        length = float(np.linalg.norm(vertices[b] - vertices[a]))
                        multiple.append((owners, length))
            manifold = starts[:-1][counts == 2]
            del starts, counts
            paired = np.empty((len(manifold), 2), dtype=np.uint32)
            lengths = np.empty(len(manifold))
            for start in range(0, len(manifold), _FACE_BLOCK_SIZE):
                block = slice(start, start + _FACE_BLOCK_SIZE)
                locations = manifold[block]
                a, b = _edge_vertices(sorted_keys[locations], vertex_count)
                paired[block, 0] = order[locations] % len(faces)
                paired[block, 1] = order[locations + 1] % len(faces)
                lengths[block] = np.linalg.norm(vertices[b] - vertices[a], axis=1)
            # Zero-length edges arise where a degenerate face repeats a vertex.
            valid = (lengths > 0) & (paired[:, 0] != paired[:, 1])
            if not valid.all():
                paired, lengths = paired[valid], lengths[valid]
            self._edge_incidence = paired, lengths, multiple
        return self._edge_incidence

    def _adjacency(self):
        paired, lengths, multiple = self._incidence()
        first = self.labels[paired[:, 0]]
        second = self.labels[paired[:, 1]]
        boundary = first != second
        low = np.minimum(first[boundary], second[boundary]).astype(np.uint64)
        high = np.maximum(first[boundary], second[boundary])
        pairs, inverse, counts = np.unique((low << 32) | high, return_inverse=True,
                                           return_counts=True)
        totals = np.bincount(inverse, weights=lengths[boundary], minlength=len(pairs))
        shared = {
            divmod(int(pair), 1 << 32): [int(count), float(total)]
            for pair, count, total in zip(pairs, counts, totals)
        }
        for owners, length in multiple:
            for a, b in combinations(np.unique(self.labels[owners]).tolist(), 2):
                stats = shared.setdefault((a, b), [0, 0.0])
                stats[0] += 1
                stats[1] += length
        adjacency = defaultdict(list)
        for (a, b), (count, length) in shared.items():
            adjacency[a].append({"label": b, "shared_edges": count, "shared_length": length})
            adjacency[b].append({"label": a, "shared_edges": count, "shared_length": length})
        for neighbors in adjacency.values():
            neighbors.sort(key=lambda item: (-item["shared_length"], item["label"]))
        return adjacency

    def _label_faces(self, label):
        label = _label(label)
        faces = np.flatnonzero(self.labels == label)
        if not len(faces):
            raise ValueError(f"Label {label} has no faces")
        return faces

    def describe(self, ids=None, limit=25):
        """Summarize the largest requested labels by surface area."""
        limit = _integer(limit, "limit")
        if limit < 1:
            raise ValueError("Limit must be positive")
        centers, areas = self._geometry()
        present, inverse, counts = np.unique(self.labels, return_inverse=True, return_counts=True)
        totals = np.bincount(inverse, weights=areas)
        del inverse
        requested = dict(zip(present.tolist(), range(len(present))))
        if ids is not None:
            selected = _selection(ids)
            missing = sorted(set(selected) - requested.keys())
            if missing:
                raise ValueError(f"Labels have no faces: {missing}")
            requested = {label: requested[label] for label in selected}
        ranking = sorted(requested, key=lambda label: (-totals[requested[label]], label))
        adjacency = self._adjacency()
        rows = []
        for label in ranking[:limit]:
            label_index = requested[label]
            face_ids = np.flatnonzero(self.labels == label)
            xyz = self._vertices[self._faces[face_ids]].reshape(-1, 3)
            area = float(totals[label_index])
            center = (np.average(centers[face_ids], axis=0, weights=areas[face_ids])
                      if area else centers[face_ids].mean(axis=0))
            rows.append({
                "label": label,
                "face_count": int(counts[label_index]),
                "area": area,
                "center": center.tolist(),
                "bounds": _bounds(xyz),
                "neighbors": adjacency.get(label, []),
            })
        return {"regions": rows, "total": len(ranking), "limit": limit}

    def neighbors(self, label):
        """Find labels sharing edges in world geometry, including unwelded seams."""
        label = _label(label)
        self._label_faces(label)
        return {"label": label, "neighbors": self._adjacency().get(label, [])}

    def split(self, label, plane):
        """Move faces with centroid dot(normal) > d into a fresh positive label."""
        label = _label(label)
        plane = _plane(plane)
        face_ids = self._label_faces(label)
        centers, _ = self._geometry()
        selected_centers = centers[face_ids]
        with np.errstate(over="ignore", invalid="ignore"):
            projected = np.einsum("ij,j->i", selected_centers, plane[:3])
        distance = plane[3]
        if not np.isfinite(projected).all():
            normal, distance = _unit_plane(plane)
            projected = np.einsum("ij,j->i", selected_centers, normal)
        positive = projected > distance
        moved = face_ids[positive]
        if not len(moved) or len(moved) == len(face_ids):
            raise ValueError("Split plane must leave faces on both sides")
        new_label = int(self.labels.max()) + 1
        if new_label > _MAX_LABEL:
            used = set(np.unique(self.labels).tolist())
            new_label = next(candidate for candidate in range(1, len(used) + 2)
                             if candidate not in used)
        self.labels[moved] = new_label
        return {"label": label, "new_label": new_label,
                "face_counts": [len(face_ids) - len(moved), len(moved)]}

    def merge(self, ids):
        """Merge an edge-connected set of labels into the first requested label."""
        selected = _selection(ids)
        if len(selected) < 2:
            raise ValueError("Select at least two distinct labels to merge")
        for label in selected:
            self._label_faces(label)
        adjacency = self._adjacency()
        remaining = set(selected[1:])
        pending = [selected[0]]
        while pending:
            for neighbor in adjacency.get(pending.pop(), []):
                label = neighbor["label"]
                if label in remaining:
                    remaining.remove(label)
                    pending.append(label)
        if remaining:
            raise ValueError("Merge labels must be connected by shared edges")
        faces = np.isin(self.labels, selected)
        self.labels[faces] = selected[0]
        return {"label": selected[0], "merged_labels": selected[1:],
                "face_count": int(faces.sum())}

    def section(self, plane, label=None):
        """Intersect mesh triangles and summarize closed loops and open components."""
        normal, distance = _unit_plane(_plane(plane))
        vertices, faces = self._welded()
        if label is not None:
            label = _label(label)
            faces = faces[self._label_faces(label)]
        projected = np.einsum("ij,j->i", vertices, normal)
        distances = projected - distance
        # Treat round-off around the plane as exact incidence.
        tolerance = 16 * np.finfo(float).eps * (np.abs(vertices).max(axis=0) @ np.abs(normal)
                                                + abs(distance))
        distances[np.abs(distances) <= tolerance] = 0
        signs = np.sign(distances).astype(np.int8)[faces]
        hit = (signs.min(axis=1) <= 0) & (signs.max(axis=1) >= 0)
        segments = _section_segments(faces[hit], signs[hit], len(vertices))
        if not len(segments):
            raise ValueError("Plane has no section segments in the selected mesh")

        keys, inverse = np.unique(segments, return_inverse=True)
        edges = inverse.reshape(-1, 2)
        a, b = _edge_vertices(keys, len(vertices))
        points = vertices[a].copy()
        inside_edges = a != b
        start, end = a[inside_edges], b[inside_edges]
        t = distances[start] / (distances[start] - distances[end])
        points[inside_edges] += t[:, None] * (vertices[end] - vertices[start])
        return _section_summary(points, edges, normal, distance, label)


def _section_segments(faces, signs, vertex_count):
    zeros = (signs == 0).sum(axis=1)
    edge_pairs = []
    crosses = (signs.min(axis=1) < 0) & (signs.max(axis=1) > 0)
    triangles = faces[crosses]
    sides = signs[crosses]
    # A vertex on the plane uses a repeated ID. An interior crossing uses its
    # sorted edge endpoints, so adjacent triangles agree on the intersection.
    if len(triangles):
        keys = np.empty((len(triangles), 2), dtype=np.uint64)
        offsets = np.zeros(len(triangles), dtype=np.int8)
        for a, b in _EDGES:
            on = sides[:, a] == 0
            keys[on, offsets[on]] = _edge_keys(triangles[on, a], triangles[on, a], vertex_count)
            offsets[on] += 1
            cross = sides[:, a] * sides[:, b] < 0
            keys[cross, offsets[cross]] = _edge_keys(triangles[cross, a], triangles[cross, b],
                                                     vertex_count)
            offsets[cross] += 1
        edge_pairs.append(keys)

    for a, b in _EDGES:
        line = (zeros == 2) & (signs[:, a] == 0) & (signs[:, b] == 0)
        ends = faces[line][:, [a, b]].astype(np.uint64)
        edge_pairs.append(ends * (vertex_count + 1))

    coplanar = faces[zeros == 3]
    if len(coplanar):
        edges = np.concatenate([_edge_keys(coplanar[:, a], coplanar[:, b], vertex_count)
                                for a, b in _EDGES])
        keys, counts = np.unique(edges, return_counts=True)
        # Interior triangulation edges of coincident planar patches are omitted.
        ends = np.column_stack(_edge_vertices(keys[counts == 1], vertex_count))
        edge_pairs.append(ends * (vertex_count + 1))

    pairs = np.sort(np.concatenate(edge_pairs), axis=1)
    return np.unique(pairs[pairs[:, 0] != pairs[:, 1]], axis=0)


def _section_summary(points, edges, normal, distance, label):
    incident = defaultdict(list)
    for a, b in edges.tolist():
        incident[a].append(b)
        incident[b].append(a)
    unvisited = set(incident)
    seed_axis = np.eye(3)[np.argmin(np.abs(normal))]
    u = np.cross(normal, seed_axis)
    u /= np.linalg.norm(u)
    v = np.cross(normal, u)
    basis = np.stack((u, v), axis=1)
    lengths = np.linalg.norm(points[edges[:, 1]] - points[edges[:, 0]], axis=1)
    total_length = float(lengths.sum())
    if total_length == 0:
        raise ValueError("Plane section has zero length")

    components = []
    while unvisited:
        seed = unvisited.pop()
        nodes = [seed]
        for point in nodes:
            for other in incident[point]:
                if other in unvisited:
                    unvisited.remove(other)
                    nodes.append(other)
        closed = all(len(incident[point]) == 2 for point in nodes)
        component_edges = [(a, b) for a in nodes for b in incident[a] if a < b]
        segments = points[np.asarray(component_edges)]
        weights = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
        length = float(weights.sum())
        if length == 0:
            continue
        center = np.average(segments.mean(axis=1), axis=0, weights=weights)
        area = None
        if closed:
            ordered = [seed]
            previous, current = seed, incident[seed][0]
            while current != seed:
                ordered.append(current)
                a, b = incident[current]
                previous, current = current, b if a == previous else a
            relative = (points[ordered] - center) @ basis
            following = np.roll(relative, -1, axis=0)
            twice_area = relative[:, 0] * following[:, 1] - relative[:, 1] * following[:, 0]
            area = float(abs(twice_area.sum()) / 2)
        coords = points[nodes]
        size = np.ptp((coords - center) @ basis, axis=0)
        components.append({
            "closed": closed,
            "length": length,
            "area": area,
            "center": center.tolist(),
            "bounds": _bounds(coords),
            "plane_size": size.tolist(),
            "segment_count": len(segments),
            "branch_points": sum(len(incident[point]) > 2 for point in nodes),
        })

    components.sort(key=lambda row: (-row["length"], row["center"]))
    closed_loops = sum(row["closed"] for row in components)
    center = np.average(points[edges].mean(axis=1), axis=0, weights=lengths)
    return {
        "plane": [*normal.tolist(), distance],
        "label": label,
        "length": total_length,
        "closed_loops": closed_loops,
        "open_components": len(components) - closed_loops,
        "components": components,
        "center": center.tolist(),
        "bounds": _bounds(points),
        "plane_size": np.ptp((points - center) @ basis, axis=0).tolist(),
    }
