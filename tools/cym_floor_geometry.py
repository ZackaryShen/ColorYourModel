"""Native double floor candidates supported by closed, coaxial crease rings."""

from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from cym_regions import _label
from cym_views import _rasterize
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

_MAX_NATIVE_FACES = 2_000_000
_MAX_PARENT_FACES = 75_000
_CREASE_COSINE = np.cos(np.deg2rad(17.0))


@dataclass(frozen=True)
class _Ring:
    center: np.ndarray
    level: float
    radius: float
    incident: np.ndarray


def _axes(centers, normals, areas):
    origin = np.average(centers, axis=0, weights=areas)
    centered = centers - origin
    _, basis = np.linalg.eigh((centered * areas[:, None]).T @ centered)
    directions = list(basis.T)
    for i in np.argsort(areas, kind="stable")[-12:][::-1]:
        normal = normals[i]
        if (
            all(abs(normal @ n) < 0.98 for n in directions)
            and areas[abs(normals @ normal) > 0.984].sum() > 0.08 * areas.sum()
        ):
            directions.append(normal)
        if len(directions) == 5:
            break
    return origin, directions


def _frame(axis):
    reference = np.eye(3)[np.argmin(abs(axis))]
    tangent = reference - (reference @ axis) * axis
    tangent /= np.linalg.norm(tangent)
    return np.column_stack((tangent, np.cross(axis, tangent), axis))


def _rings(points, edges, pairs, sharp, height):
    adjacency = defaultdict(list)
    for index, (a, b) in enumerate(edges):
        adjacency[a].append((b, index))
        adjacency[b].append((a, index))
    result = []
    seen = set()
    for start in adjacency:
        if start in seen:
            continue
        pending, members, ring_edges = [start], [], set()
        while pending:
            vertex = pending.pop()
            if vertex in seen:
                continue
            seen.add(vertex)
            members.append(vertex)
            for neighbor, edge in adjacency[vertex]:
                pending.append(neighbor)
                ring_edges.add(edge)
        if len(members) < 6 or any(len(adjacency[vertex]) != 2 for vertex in members):
            continue
        section = points[members]
        if np.ptp(section[:, 2]) > 0.025 * height:
            continue
        flat = section[:, :2]
        delta = flat - flat.mean(axis=0)
        center_offset = np.linalg.lstsq(
            np.c_[2 * delta, np.ones(len(delta))], np.einsum("ij,ij->i", delta, delta), rcond=None
        )[0][:2]
        center = flat.mean(axis=0) + center_offset
        polar = flat - center
        radii = np.linalg.norm(polar, axis=1)
        radius = float(np.median(radii))
        angles = np.sort(np.arctan2(polar[:, 1], polar[:, 0]))
        if (
            radius <= 0
            or np.ptp(radii) > 0.12 * radius
            or max(np.diff(np.r_[angles, angles[0] + 2 * np.pi])) > 0.40 * np.pi
        ):
            continue
        edge_ids = np.asarray(sorted(ring_edges), dtype=np.intp)
        edge_vertices = points[edges[edge_ids]]
        lengths = np.linalg.norm(edge_vertices[:, 0] - edge_vertices[:, 1], axis=1)
        # A welded attachment can flatten one short arc without opening the rim.
        if lengths[sharp[edge_ids]].sum() < 0.72 * lengths.sum():
            continue
        result.append(_Ring(center, float(np.median(section[:, 2])), radius, np.unique(pairs[edge_ids])))
    return result


def _coverage(points, faces, ids, ring):
    if not len(ids):
        return 0.0
    screen = points.astype(np.float32).copy()
    screen[:, :2] = (screen[:, :2] - ring.center) * (47 / ring.radius) + 56
    raster, _ = _rasterize(screen, faces, ids.astype(np.int32), None, viewport=(112, 112))
    y, x = np.ogrid[:112, :112]
    central = (x + 0.5 - 56) ** 2 + (y + 0.5 - 56) ** 2 < (47 * 0.59) ** 2
    return float(np.mean(raster[central] >= 0))


def _inner_wall_reaches(ring, pairs, axial, entry, reach, height):
    eligible = (axial < 0.66) & (entry >= -0.023 * height)
    a, b = pairs.T
    keep = eligible[a] & eligible[b]
    graph = coo_matrix(
        (np.ones(np.count_nonzero(keep), np.uint8), (a[keep], b[keep])), shape=(len(axial), len(axial))
    ).tocsr()
    count, components = connected_components(graph, directed=False)
    farthest = np.full(count, -np.inf)
    np.maximum.at(farthest, components[eligible], reach[eligible])
    seeds = ring.incident
    return (
        np.count_nonzero(eligible[seeds] & (farthest[components[seeds]] >= 0.16 * height)) >= len(seeds) / 3
    )


def _has_floor_levels(depth, height):
    levels = np.sort(depth[(-0.042 * height <= depth) & (depth <= 0.287 * height)])
    offsets = np.searchsorted(levels, levels + 0.0023 * height)
    valid = offsets < len(levels)
    # A supported disk stays within .35 of the ring separation and .016 of height.
    return np.any(levels[offsets[valid]] - levels[valid] <= 0.178 * height)


def _component_floors(vertices, faces, normals, areas, edges, pairs):
    centers = vertices[faces].mean(axis=1)
    origin, axes = _axes(centers, normals, areas)
    sharp = np.einsum("ij,ij->i", normals[pairs[:, 0]], normals[pairs[:, 1]]) < _CREASE_COSINE
    lengths = np.linalg.norm(vertices[edges[:, 0]] - vertices[edges[:, 1]], axis=1)
    for axis in axes:
        frame = _frame(axis)
        points = (vertices - origin) @ frame
        lo, hi = points[:, 2].min(), points[:, 2].max()
        height = hi - lo
        if height <= 0:
            continue
        axial = abs(normals @ axis)
        transverse_depth = (centers[axial > 0.91] - origin) @ axis
        ends = [
            (direction, end)
            for direction, end in ((1, lo), (-1, hi))
            if _has_floor_levels(direction * (transverse_depth - end), height)
        ]
        if not ends:
            continue
        # A shallow lip can be narrower than the height tolerance.
        horizontal = abs(np.diff(points[edges, 2], axis=1)[:, 0]) <= np.minimum(
            0.009 * height, 0.17 * lengths
        )
        radii = np.linalg.norm(points[edges, :2], axis=2)
        circumferential = abs(radii[:, 0] - radii[:, 1]) <= np.minimum(
            0.16 * radii.min(axis=1), 0.32 * lengths
        )
        ring_edges = horizontal & circumferential
        supported = ring_edges & sharp
        at_vertex = np.zeros(len(vertices))
        np.maximum.at(at_vertex, edges[supported].ravel(), np.repeat(lengths[supported], 2))
        # Fill a missing arc, never connect two already closed loops by a diagonal.
        degree = np.bincount(edges[supported].ravel(), minlength=len(vertices))
        ring_edges &= sharp | (
            (degree[edges] == 1).all(axis=1) & (lengths <= 1.2 * at_vertex[edges].min(axis=1))
        )
        rings = _rings(points, edges[ring_edges], pairs[ring_edges], sharp[ring_edges], height)
        if len(rings) < 2 or len(rings) > 28:
            continue
        tri = points[faces]
        min_z, max_z = tri[:, :, 2].min(axis=1), tri[:, :, 2].max(axis=1)
        for direction, end in ends:
            eligible = sorted(
                (r for r in rings if -0.025 < direction * (r.level - end) / height < 0.27),
                key=lambda row: direction * row.level,
            )
            for i, outer in enumerate(eligible):
                for inner in eligible[i + 1 :]:
                    gap = direction * (inner.level - outer.level)
                    radius = max(outer.radius, inner.radius)
                    if (
                        not 0.008 * height <= gap <= 0.145 * height
                        or height < 0.48 * radius
                        or abs(outer.radius - inner.radius) > 0.24 * radius
                        or np.linalg.norm(outer.center - inner.center) > 0.060 * radius
                    ):
                        continue
                    entry, reach = (
                        (min_z - inner.level, max_z - inner.level)
                        if direction == 1
                        else (inner.level - max_z, inner.level - min_z)
                    )
                    if not _inner_wall_reaches(inner, pairs, axial, entry, reach, height):
                        continue
                    supports = []
                    for ring in (outer, inner):
                        # Never let a neighboring disk fill the annular lip in projection.
                        nearby = [
                            abs(r.level - ring.level)
                            for r in eligible
                            if abs(r.level - ring.level) > 0.002 * height
                        ]
                        tolerance = min(0.016 * height, 0.35 * gap, 0.45 * min(nearby))
                        within = np.linalg.norm(points[:, :2] - ring.center, axis=1) <= ring.radius * 1.05
                        ids = np.flatnonzero(
                            (axial > 0.91)
                            & (min_z >= ring.level - tolerance)
                            & (max_z <= ring.level + tolerance)
                            & within[faces].all(axis=1)
                        )
                        supports.append(_coverage(points, faces, ids, ring))
                    if min(supports) < 0.72:
                        continue
                    center = (outer.center + inner.center) / 2
                    z_min, z_max = sorted((outer.level, inner.level))
                    within = np.linalg.norm(points[:, :2] - center, axis=1) <= radius * 1.035
                    recess = direction * (outer.level - end)
                    slack = min(0.011 * height, 0.35 * gap)
                    if recess > 0.02 * radius:
                        slack = min(slack, recess / 2)
                    selection = np.flatnonzero(
                        (min_z >= z_min - slack) & (max_z <= z_max + slack) & within[faces].all(axis=1)
                    )
                    if len(selection) < 4:
                        continue
                    target = origin + frame @ np.r_[outer.center, outer.level]
                    yield (
                        selection,
                        {
                            "method": "matched_floor_pair",
                            "family": "floor_pair",
                            "normalWorld": (-direction * axis).tolist(),
                            "centerWorld": target.tolist(),
                            "recessRatio": float(recess / radius),
                            "radius": float(radius),
                            "height": float(height),
                            "stability": min(supports),
                            "area": float(areas[selection].sum()),
                        },
                    )


def floor_candidates_for_mesh(mesh, *, parent):
    """Return floor selections indexed in an existing panel mesh's face order."""
    parent = _label(parent)
    if parent == 0:
        raise ValueError("Choose a positive named parent label")
    if not 24 <= len(mesh.faces) <= _MAX_PARENT_FACES:
        return []
    parent_area = float(mesh.area.sum())
    if parent_area <= 0:
        return []

    mass = np.bincount(mesh.component, weights=mesh.area)
    options = []
    for group in np.argsort(-mass, kind="stable")[:4]:
        if mass[group] < 0.13 * parent_area:
            break
        own = np.flatnonzero(mesh.component == group)
        if len(own) < 24:
            continue
        used, inverse = np.unique(mesh.faces[own], return_inverse=True)
        candidates = mesh.component[mesh.a] == group
        local_edges = np.searchsorted(used, mesh.edge[candidates])
        pair = np.searchsorted(own, np.column_stack((mesh.a[candidates], mesh.b[candidates])))
        for subset, facts in _component_floors(
            mesh.vertices[used],
            inverse.reshape(-1, 3),
            normals=mesh.normals[own],
            areas=mesh.area[own],
            edges=local_edges,
            pairs=pair,
        ):
            local = own[subset]
            options.append((local, dict(facts, parent=parent, areaFraction=facts["area"] / parent_area)))
    options.sort(key=lambda row: (-row[1]["stability"], -row[1]["area"], int(row[0][0])))
    result, consumed = [], np.zeros(len(mesh.faces), dtype=bool)
    for local, facts in options:
        if not consumed[local].any():
            consumed[local] = True
            result.append((local.astype(np.uint32), facts))
    return result


def propose_floor_candidates(vertices, faces, labels, *, parent):
    """Return disjoint native floor alternatives within a single existing label."""
    from cym_panel_geometry import _inputs, _mesh

    v, f, labels, parent = _inputs(vertices, faces, labels, parent)
    if not parent:
        raise ValueError("Choose a positive named parent label")
    if len(f) > _MAX_NATIVE_FACES:
        return [], {"status": "native_face_budget", "candidates": 0}
    ids = np.flatnonzero(labels == parent)
    if not 24 <= len(ids) <= _MAX_PARENT_FACES:
        return [], {"status": "parent_budget_or_empty", "candidates": 0}
    mesh = _mesh(v, f, ids)
    local = floor_candidates_for_mesh(mesh, parent=parent)
    result = [(ids[indices].astype(np.uint32), facts) for indices, facts in local]
    return result, {"status": "ok", "candidates": len(result)}


def _band_count(v, f, labels, facts):
    """Count spaced, separately labeled collars that wrap around the vessel."""
    axis = np.asarray(facts["normalWorld"])
    radius, height = facts["radius"], facts["height"]
    frame = _frame(-axis)
    other = np.flatnonzero((labels != facts["parent"]) & (labels != 0))
    if not len(other):
        return 0
    order = other[np.argsort(labels[other], kind="stable")]
    levels = []
    for group in np.split(order, np.flatnonzero(np.diff(labels[order])) + 1):
        if len(group) < 8:
            continue
        points = (v[np.unique(f[group])] - facts["centerWorld"]) @ frame
        depth = points[:, 2]
        if depth.min() < 0 or depth.max() > height or np.ptp(depth) > height / 3:
            continue
        radii = np.linalg.norm(points[:, :2], axis=1)
        if radii.min() < 0.8 * radius or radii.max() > 2 * radius or radii.max() > 1.3 * radii.min():
            continue
        angles = np.sort(np.arctan2(points[:, 1], points[:, 0]))
        if np.diff(np.r_[angles, angles[0] + 2 * np.pi]).max() > np.pi / 3:
            continue
        levels.append(float((depth.min() + depth.max()) / 2))
    # Nested trim on one lip only constitutes a single support.
    spaced = []
    for level in sorted(levels):
        if not spaced or level - spaced[-1] > height / 5:
            spaced.append(level)
    return len(spaced)


def assembled_floors(v, f, labels, leaf, ids, key):
    """Offer only recessed paired floors with independent assembly evidence."""
    if not key or len(f) > 150_000:
        return
    for local, facts in floor_candidates_for_mesh(leaf, parent=key):
        # Distinguish an inset floor from near-flush mesh or axis noise.
        if facts["recessRatio"] < 0.03:
            continue
        bands = _band_count(v, f, labels, facts)
        if bands < 2:
            continue
        delta = leaf.center[local] - facts["centerWorld"]
        rep = int(local[np.argmin(np.linalg.norm(delta, axis=1))])
        target = leaf.center[rep].tolist()
        facts.update(
            centerWorld=target,
            faces=len(local),
            representativeFace=int(ids[rep]),
            cameraHint={"targetWorld": target, "viewDirectionWorld": facts["normalWorld"]},
            plateRank=0.0,
            surroundingBands=bands,
        )
        yield ids[local], facts
