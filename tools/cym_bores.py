"""Diagnose a straight-through aperture and preview its indexed inner-wall faces."""

import math
from collections import defaultdict, deque
from dataclasses import dataclass

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _edge_keys, _edge_vertices
from cym_views import MARGIN, _camera, _rasterize
from scipy.ndimage import distance_transform_edt, label
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

# Bound CPU and memory independently of the geometry being inspected.
_MAX_SCOPE_FACES = 125_000
_MAX_MESH_FACES = 5_000_000
_RASTER_SIZE = 250
_MAX_RASTER_CELL_TESTS = 3_000_000
_MAX_HINTS = 12
_STATIONS = 96
_MAX_SECTION_FACES = 8_000
_MAX_SECTION_QUERIES = 640
_MAX_AXIS_SECTION_VISITS = 540_000
_MAX_REFINE_PROBES = 1500
_EDGE_SCAN_CHUNK = 65_536
_MAX_REPORTED_BLOCKING_FACES = 24


@dataclass(frozen=True)
class BoreResult:
    """A JSON-readable report plus sorted, native uint32 face ordinals on success.

    A verified wall remains a candidate even when the assembled mesh blocks its ray.
    """

    report: dict
    face_ids: np.ndarray


class _SectionBudgetExceeded(Exception):
    pass


@dataclass
class _Hint:
    point: np.ndarray
    direction: np.ndarray
    clearance: float = 0.0
    angles: tuple | None = None


def _cross2(a, b):
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def _basis_for(direction):
    direction = np.asarray(direction, dtype=float)
    if direction.shape != (3,):
        raise ValueError("Expected one XYZ direction")
    norm = np.linalg.norm(direction)
    if not np.isfinite(norm) or norm == 0:
        raise ValueError("Expected a finite nonzero direction")
    direction = direction / norm
    tangent = np.eye(3)[np.abs(direction).argmin()]
    first = np.cross(direction, tangent)
    first /= np.linalg.norm(first)
    return np.stack((first, np.cross(direction, first), direction))


def _raster_hints(vertices, faces):
    """Use one hemisphere. Opposing views project the same silhouette holes."""
    angles = [(a, e) for e in (0, 30, 60, 75) for a in range(0, 180 if e == 0 else 360, 45)] + [(0, 90)]
    center = (vertices.min(axis=0) + vertices.max(axis=0)) / 2
    relative = (vertices - center).astype(np.float32)
    result = []
    skipped = 0
    for az, el in angles:
        basis = _camera(az, el)
        projected = relative @ basis.astype(np.float32).T
        lower, upper = projected.min(axis=0), projected.max(axis=0)
        extent = float((upper - lower)[:2].max())
        if extent <= 0:
            continue
        center_proj = (lower.astype(float) + upper) / 2
        scale = (_RASTER_SIZE - 2 * MARGIN) / extent
        origin = center + center_proj @ basis
        screen = (projected - center_proj.astype(np.float32)) * scale
        screen[:, :2] += _RASTER_SIZE / 2
        bounds = screen[faces, :2]
        bbox_pixels = np.maximum(
            np.floor(bounds.max(axis=1) - 0.5) - np.ceil(bounds.min(axis=1) - 0.5) + 1, 0
        )
        if np.prod(bbox_pixels, axis=1).sum() > _MAX_RASTER_CELL_TESTS:
            skipped += 1
            continue
        ids, _ = _rasterize(screen, faces, np.arange(len(faces)), None, viewport=(_RASTER_SIZE, _RASTER_SIZE))
        empty = ids < 0
        components, count = label(empty)
        outside = np.unique(
            np.concatenate((components[0], components[-1], components[:, 0], components[:, -1]))
        )
        sizes = np.bincount(components.ravel(), minlength=count + 1)
        sizes[outside] = 0
        clear = distance_transform_edt(empty)
        # Keep up to three distinct voids per view without allocating an image
        # per sliver left by a finely tessellated silhouette.
        candidates = np.flatnonzero(sizes >= 9)
        best = sorted(candidates, key=lambda region: (-sizes[region], region))[:3]
        for region in best:
            score = np.where(components == region, clear, 0)
            y, x = np.unravel_index(score.argmax(), ids.shape)
            if score[y, x] < 2:
                continue
            xy = (np.array((x, y), dtype=float) + 0.5 - _RASTER_SIZE / 2) / scale
            point = origin + xy @ basis[:2]
            result.append(_Hint(point, basis[2], float(score[y, x] / scale), (az, el)))
    return sorted(result, key=lambda hint: hint.clearance, reverse=True), skipped


def _winding_test(xy):
    a = xy
    b = np.roll(xy, -1, axis=0)
    signed_twice_area = _cross2(a, b).sum()
    crosses_y = (a[:, 1] > 0) != (b[:, 1] > 0)
    a_cross = a[crosses_y]
    b_cross = b[crosses_y]
    crosses_right = _cross2(a_cross, b_cross) / (b_cross[:, 1] - a_cross[:, 1]) > 0
    return bool(crosses_right.sum() % 2), abs(float(signed_twice_area)) / 2


class _BoreScope:
    """All indices supplied to and returned from this class are original face ordinals."""

    def __init__(self, vertices, faces, face_ids, adjacency):
        self.ids = face_ids
        ref, remap = np.unique(faces[face_ids], return_inverse=True)
        self.v = vertices[ref].astype(float)
        self.f = remap.reshape(-1, 3).astype(np.uint32)
        self.size = float(np.linalg.norm(np.ptp(self.v, axis=0)))
        self.adjacent = adjacency
        a = self.f.ravel()
        b = self.f[:, (1, 2, 0)].ravel()
        packed = _edge_keys(a, b, len(self.v))
        unique, inv, degree = np.unique(packed, return_counts=True, return_inverse=True)
        imbalance = np.bincount(inv, weights=np.where(a < b, 1, -1))
        self.defects = np.array(
            _edge_vertices(unique[(degree != 2) | (imbalance != 0)], len(self.v))
        ).T.astype(np.int64)
        self.face_edges = packed.reshape(-1, 3)
        centered = (self.v - self.v.mean(axis=0))[self.f]
        linear_sign = np.einsum("ij,ij->i", centered[:, 0], np.cross(centered[:, 1], centered[:, 2])).sum()
        self.solid_sign = np.sign(linear_sign)

    def measure(self, hint):
        try:
            return self._measure(hint)
        except _SectionBudgetExceeded:
            return {"status": "section_budget"}, None

    def _measure(self, hint):
        p = np.asarray(hint.point, dtype=float)
        if p.shape != (3,) or not np.isfinite(p).all():
            raise ValueError("Expected a finite world XYZ point")
        basis = _basis_for(hint.direction)
        with np.errstate(over="ignore", invalid="ignore"):
            v = (self.v - p) @ basis.T
        if not np.isfinite(v).all():
            return {"status": "ray_out_of_range"}, None
        tri = v[self.f]
        normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        oriented_tangent = normals[:, (1, 0)] * np.array((1, -1))
        xy = tri[:, :, :2]
        candidate = (xy.min(axis=1) <= 0).all(axis=1) & (xy.max(axis=1) >= 0).all(axis=1)
        x = xy[candidate]
        signed_areas = _cross2(x, np.roll(x, -1, axis=1))
        volume = signed_areas.sum(axis=1)
        tolerance = self.size**2 * 1.0e-13
        hits = ((signed_areas >= -tolerance).all(axis=1) | (signed_areas <= tolerance).all(axis=1)) & (
            np.abs(volume) > tolerance
        )
        if hits.any():
            return {"status": "blocked_ray", "rayHits": int(hits.sum())}, None
        # Exact near-parallel projected edges that touch the ray are ambiguous.
        if (np.abs(volume) <= tolerance).any():
            edge_a = x[np.abs(volume) <= tolerance]
            edge_b = np.roll(edge_a, -1, axis=1)
            delta = edge_b - edge_a
            length2 = (delta * delta).sum(axis=-1)
            fraction = np.clip(-(edge_a * delta).sum(axis=-1) / np.maximum(length2, 1.0e-100), 0, 1)
            d2 = ((edge_a + fraction[..., None] * delta) ** 2).sum(axis=-1)
            if (d2 < tolerance).any():
                return {"status": "grazing_ray"}, None

        axial = tri[:, :, 2]
        lo = axial.min(axis=1)
        hi = axial.max(axis=1)
        depths = np.unique(v[:, 2])
        cache = {}
        section_visits = 0

        def section(at):
            nonlocal section_visits
            interval = int(np.searchsorted(depths, at))
            if interval in cache:
                return cache[interval]
            if interval == 0 or interval == len(depths):
                return None
            a, b = depths[interval - 1 : interval + 1]
            at = a + (b - a) * 0.5
            if not a < at < b:  # Floating-point equal event positions.
                return None
            if len(cache) >= _MAX_SECTION_QUERIES:
                raise _SectionBudgetExceeded
            active_ids = np.flatnonzero((lo < at) & (hi > at))
            section_visits += len(active_ids)
            if len(active_ids) > _MAX_SECTION_FACES or section_visits > _MAX_AXIS_SECTION_VISITS:
                raise _SectionBudgetExceeded
            above = axial[active_ids] > at
            crossing = above != np.roll(above, -1, axis=1)
            keys = self.face_edges[active_ids][crossing].reshape(-1, 2)
            incident = defaultdict(list)
            for source, (u, w) in zip(active_ids.tolist(), keys.tolist()):
                incident[u].append((w, source))
                incident[w].append((u, source))
            remaining = set(incident)
            inside = []
            while remaining:
                first = remaining.pop()
                path = [first]
                sources = []
                branch = len(incident[first]) != 2
                stack = [first]
                while stack:
                    node = stack.pop()
                    for nxt, _ in incident[node]:
                        if nxt not in remaining:
                            continue
                        remaining.remove(nxt)
                        path.append(nxt)
                        stack.append(nxt)
                        branch |= len(incident[nxt]) != 2
                if branch or len(path) < 3:
                    continue
                ordered = [first]
                previous = None
                node = first
                while True:
                    nxt, source = next((nxt, s) for nxt, s in incident[node] if nxt != previous)
                    sources.append(source)
                    if nxt == first:
                        break
                    ordered.append(nxt)
                    previous, node = node, nxt
                va, vb = _edge_vertices(np.asarray(ordered, dtype=np.uint64), len(v))
                a_xyz, b_xyz = v[va], v[vb]
                ratio = (at - a_xyz[:, 2]) / (b_xyz[:, 2] - a_xyz[:, 2])
                points = a_xyz[:, :2] + ratio[:, None] * (b_xyz[:, :2] - a_xyz[:, :2])
                encloses, area = _winding_test(points)
                if encloses and area > tolerance:
                    segment_dirs = np.roll(points, -1, axis=0) - points
                    align = np.einsum("ij,ij->i", segment_dirs, oriented_tangent[sources])
                    relevant = align != 0
                    if not relevant.any() or (align[relevant] > 0).any() == (align[relevant] < 0).any():
                        continue
                    ccw = _cross2(points, np.roll(points, -1, axis=0)).sum() > 0
                    # In this basis, an oriented outer wall runs clockwise,
                    # whereas an inner wall runs counterclockwise.
                    stable_winding = (1 if ccw else -1) * np.sign(align[relevant][0]) * self.solid_sign
                    inside.append((area, tuple(sorted(set(sources))), points, stable_winding))
            result = None
            if len(inside) > 12:
                raise _SectionBudgetExceeded
            lumen = [r for r in inside if r[3] == 1]
            exterior = [r for r in inside if r[3] == -1]
            if len(lumen) == 1:
                area, ids, contour, _ = lumen[0]
                # The oriented inner ring is exact. Sample its contour to
                # corroborate the relation to an enclosing exterior ring.
                stride = max(1, math.ceil(len(contour) / 24))
                corroborated = any(
                    outer_area > area and all(_winding_test(outer - point)[0] for point in contour[::stride])
                    for outer_area, _, outer, _ in exterior
                )
                radius = float(np.quantile(np.linalg.norm(contour, axis=1), 0.95))
                result = (area, ids, radius, at, corroborated)
            cache[interval] = result
            return result

        stations = np.linspace(depths[0], depths[-1], _STATIONS + 2)[1:-1]
        actual = [section(t) for t in stations]
        active = np.array([value is not None for value in actual])
        ranges = np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2)
        good = [(start, stop) for start, stop in ranges if stop - start >= 4]
        if not good:
            return {
                "status": "no_persistent_double_contour",
                "doubleContourSections": int(active.sum()),
            }, None
        if len(good) != 1:
            return {
                "status": "ambiguous_axial_passages",
                "passages": len(good),
                "candidatePassages": [
                    {
                        "depthRange": [float(stations[a]), float(stations[b - 1])],
                        "faces": len(set().union(*(set(r[1]) for r in actual[a:b]))),
                        "areaRange": [min(r[0] for r in actual[a:b]), max(r[0] for r in actual[a:b])],
                    }
                    for a, b in good
                ],
            }, None
        start, stop = good[0]
        if sum(record[4] for record in actual[start:stop]) < 2:
            return {"status": "no_exterior_corroboration", "innerContourSections": int(stop - start)}, None
        before = depths[0] if start == 0 else stations[start - 1]
        after = depths[-1] if stop == len(stations) else stations[stop]
        lower = stations[start]
        upper = stations[stop - 1]
        sections = actual[start:stop]
        for _ in range(12):
            middle = (before + lower) * 0.5
            record = section(middle)
            if record is None:
                before = middle
            else:
                lower = middle
                sections.append(record)
            middle = (upper + after) * 0.5
            record = section(middle)
            if record is None:
                after = middle
            else:
                upper = middle
                sections.append(record)
        sections.sort(key=lambda item: item[3])
        seeds = set().union(*(set(record[1]) for record in sections))
        if not seeds:
            return {"status": "empty_wall"}, None
        checked = np.zeros(len(self.f), bool)
        wall = np.zeros(len(self.f), bool)
        wall[list(seeds)] = True
        checked[list(seeds)] = True
        todo = deque(seeds)
        added = extra_probes = 0
        while todo:
            face = todo.popleft()
            for neighbor in self.adjacent[face]:
                if neighbor < 0 or checked[neighbor]:
                    continue
                checked[neighbor] = True
                low = max(lo[neighbor], lower)
                high = min(hi[neighbor], upper)
                if not low < high:
                    continue
                found = False
                for ratio in (0.5, 0.2, 0.8):
                    if extra_probes >= _MAX_REFINE_PROBES:
                        return {"status": "wall_refinement_budget", "partialWall": int(wall.sum())}, None
                    record = section(low + (high - low) * ratio)
                    extra_probes += 1
                    if record is not None and neighbor in record[1]:
                        found = True
                        break
                if found:
                    wall[neighbor] = True
                    todo.append(neighbor)
                    added += 1

        wall_ids = np.flatnonzero(wall)
        visited = {int(wall_ids[0])}
        pending = list(visited)
        while pending:
            face = pending.pop()
            for next_face in self.adjacent[face]:
                if next_face >= 0 and wall[next_face] and next_face not in visited:
                    visited.add(int(next_face))
                    pending.append(int(next_face))
        if len(visited) != len(wall_ids):
            return {
                "status": "disconnected_wall",
                "largestFromFirst": len(visited),
                "wallFaces": len(wall_ids),
                "sampledSections": int(stop - start),
                "mouthT": [float(lower), float(upper)],
            }, None

        if (self.adjacent[wall_ids] < 0).any():
            return {"status": "wall_indexed_defect", "wallFaces": len(wall_ids)}, None

        areas = [item[0] for item in sections]
        min_radius = math.sqrt(min(areas) / math.pi)
        if len(self.defects):
            defects = v[self.defects]
            along = (defects[:, :, 2].max(axis=1) >= lower - min_radius) & (
                defects[:, :, 2].min(axis=1) <= upper + min_radius
            )
            a, b = defects[along, :, :2].transpose(1, 0, 2)
            d = b - a
            t = np.clip(-(a * d).sum(axis=1) / np.maximum((d * d).sum(axis=1), 1.0e-100), 0, 1)
            ray_distance = np.linalg.norm(a + t[:, None] * d, axis=1)
            contour_radius = max(item[2] for item in sections)
            if (ray_distance < contour_radius * 1.1).any():
                return {"status": "nearby_indexed_defect", "wallFaces": len(wall_ids)}, None

        mouth = (p + np.array([lower, upper])[:, None] * basis[2]).tolist()
        return {
            "status": "verified",
            "wallFaces": len(wall_ids),
            "scopeFaces": len(self.ids),
            "sampledSections": int(stop - start),
            "exactEventSections": len(cache),
            "sectionFaceVisits": section_visits,
            "exteriorCorroborationSections": sum(record[4] for record in actual[start:stop]),
            "refinedWallFaces": added,
            "scopeIndexedDefects": len(self.defects),
            "rayHits": 0,
            "mouthWorld": mouth,
            "axisWorld": basis[2].tolist(),
            "axialDepth": float(upper - lower),
            "axialEndpointUncertainty": [float(lower - before), float(after - upper)],
            "sectionAreaMin": min(areas),
            "sectionAreaMax": max(areas),
            "sightlineClearanceHint": float(hint.clearance),
            "angles": hint.angles,
        }, self.ids[wall_ids]

    def refine_direction(self, initial, wall):
        """Refine oblique proposals when wall normals support a clearer axis."""
        f = self.f[np.isin(self.ids, wall)]
        a, b, c = self.v[f].transpose(1, 0, 2)
        area_normals = np.cross(b - a, c - a)
        area = np.linalg.norm(area_normals, axis=1)
        positive = area > 0
        scaled_normals = area_normals[positive] / np.sqrt(area[positive, None])
        covariance = scaled_normals.T @ scaled_normals
        eigenvalue, eigenvectors = np.linalg.eigh(covariance)
        source_axis = np.asarray(initial["axisWorld"])
        fitted = eigenvectors[:, 0]
        fitted *= 1 if fitted @ source_axis >= 0 else -1
        correction = float(np.rad2deg(np.arccos(np.clip(fitted @ source_axis, -1.0, 1.0))))
        if not 0.8 <= correction <= 25 or not eigenvalue[0] < 0.16 * eigenvalue[1]:
            return initial, wall, None
        at = np.asarray(initial["mouthWorld"]).mean(axis=0)
        first, second, _ = _basis_for(fitted)
        points = (self.v[np.unique(f)] - at) @ np.stack((first, second)).T
        median = np.median(points, axis=0)
        center = at + median[0] * first + median[1] * second
        refined_hints = [_Hint(center, fitted), _Hint(at, fitted)]
        for hint in refined_hints:
            candidate, expanded = self.measure(hint)
            if expanded is None:
                continue
            retained = np.intersect1d(expanded, wall, assume_unique=True)
            if len(retained) < 0.96 * len(wall) or len(expanded) < len(wall):
                continue
            if candidate["axialDepth"] <= initial["axialDepth"] * 1.01:
                continue
            azimuth = float(np.rad2deg(np.arctan2(fitted[0], -fitted[1])) % 360.0)
            elevation = float(np.rad2deg(np.arcsin(np.clip(fitted[2], -1.0, 1.0))))
            candidate["angles"] = (azimuth, elevation)
            candidate["initialAngles"] = initial["angles"]
            candidate["axisCorrectionDegrees"] = correction
            candidate["axisRetainedWallFaces"] = len(retained)
            candidate["initialWallFaces"] = len(wall)
            return candidate, expanded, candidate
        return initial, wall, None

    def cross_check(self, initial, selected):
        point = np.asarray(initial["mouthWorld"]).mean(axis=0)
        first, second, forward = _basis_for(initial["axisWorld"])
        degrees = 2.5
        tangent = math.tan(math.radians(degrees))
        outcomes = []
        for tilt in (first, second):
            proof, faces = self.measure(_Hint(point, forward + tangent * tilt))
            outcomes.append(proof["status"])
            if faces is not None:
                overlap = len(np.intersect1d(selected, faces, assume_unique=True))
                agreement = overlap / (len(selected) + len(faces) - overlap)
                if agreement >= 0.9:
                    return {
                        "status": "corroborated",
                        "angleDegrees": degrees,
                        "faceJaccard": agreement,
                        "axisWorld": proof["axisWorld"],
                        "attempts": outcomes,
                    }
        return {"status": "inconclusive", "angleDegrees": degrees, "attempts": outcomes}

    def inspect(self, hints, *, refine):
        replies = []
        for hint in hints[:_MAX_HINTS]:
            outcome, wall = self.measure(hint)
            replies.append(dict(outcome, angles=hint.angles, clearance=hint.clearance))
            if wall is not None:
                if refine:
                    outcome, wall, refinement = self.refine_direction(outcome, wall)
                    if refinement is not None:
                        replies.append(dict(refinement, phase="wall_axis_refinement"))
                    outcome["adjacentRay"] = self.cross_check(outcome, wall)
                return outcome, wall, replies
        if not replies:
            return {"status": "no_silhouette_aperture"}, None, replies
        if len(replies) == 1:
            return replies[0], None, replies
        return {"status": "no_verified_candidate"}, None, replies


def _component_adjacency(faces, ids, seed_face_id):
    """Find an exact native component without considering other leaf faces."""
    starts, ends = native_manifold_edges(faces[ids])
    before, after = starts // 3, ends // 3
    graph = coo_matrix((np.ones(len(before), np.uint8), (before, after)), shape=(len(ids), len(ids))).tocsr()
    count, component = connected_components(graph, directed=False)
    sizes = np.bincount(component, minlength=count)
    if seed_face_id is None:
        chosen = int(sizes.argmax())
        if sizes[chosen] < 0.9 * len(ids):
            return None, None, sizes
    else:
        at = np.searchsorted(ids, seed_face_id)
        if at == len(ids) or ids[at] != seed_face_id:
            raise ValueError("The rim seed must be a face in the selected leaf")
        chosen = component[at]
    kept = component == chosen
    remap = np.cumsum(kept) - 1
    adjacent = np.full((sizes[chosen], 3), -1, np.int64)
    retain = kept[before] & kept[after]
    left, right = starts[retain], ends[retain]
    adjacent[remap[left // 3], left % 3] = remap[right // 3]
    adjacent[remap[right // 3], right % 3] = remap[left // 3]
    return ids[kept], adjacent, sizes


def _wall_has_external_defect(faces, wall):
    """Reject an incidence on the selected walls hidden by the leaf filter."""
    chosen = faces[wall]
    keys = np.unique(native_edge_keys(chosen.ravel(), chosen[:, (1, 2, 0)].ravel()))
    degree = np.zeros(len(keys), dtype=np.int64)
    winding = np.zeros(len(keys), dtype=np.int64)
    for start in range(0, len(faces), _EDGE_SCAN_CHUNK):
        batch = faces[start : start + _EDGE_SCAN_CHUNK]
        left, right = batch.ravel(), batch[:, (1, 2, 0)].ravel()
        batch_keys = native_edge_keys(left, right)
        index = np.searchsorted(keys, batch_keys)
        may_match = index < len(keys)
        index = index[may_match]
        match = keys[index] == batch_keys[may_match]
        index = index[match]
        np.add.at(degree, index, 1)
        np.add.at(winding, index, np.where(left[may_match][match] < right[may_match][match], 1, -1))
        if (degree > 2).any():
            return True
    return bool((degree != 2).any() or winding.any())


def _axis_triangle_intervals(triangles, position_tolerance):
    """Intersect the local Z axis with triangles, retaining coplanar intervals."""
    xy = triangles[:, :, :2]
    z = triangles[:, :, 2]
    weights = _cross2(xy[:, (1, 2, 0)], xy[:, (2, 0, 1)])
    total = weights.sum(axis=1)
    regular = np.abs(total) > position_tolerance**2
    lower = np.full(len(triangles), np.inf)
    upper = np.full(len(triangles), -np.inf)
    if regular.any():
        barycentric = weights[regular] / total[regular, None]
        inside = (barycentric >= -1.0e-9).all(axis=1)
        hit = np.flatnonzero(regular)[inside]
        axial = np.einsum("ij,ij->i", barycentric[inside], z[hit])
        lower[hit] = upper[hit] = axial
    if not regular.all():
        a = xy[~regular]
        delta = np.roll(a, -1, axis=1) - a
        denominator = np.einsum("ijk,ijk->ij", delta, delta)
        fraction = np.clip(-np.einsum("ijk,ijk->ij", a, delta) / np.maximum(denominator, 1.0e-200), 0, 1)
        distance = np.linalg.norm(a + fraction[:, :, None] * delta, axis=2)
        axial = z[~regular]
        edge_z = axial + fraction * (np.roll(axial, -1, axis=1) - axial)
        touches = distance <= position_tolerance
        lower[~regular] = np.min(np.where(touches, edge_z, np.inf), axis=1)
        upper[~regular] = np.max(np.where(touches, edge_z, -np.inf), axis=1)
        # A projected zero-length edge can overlap the axis end to end.
        vertices_on_axis = np.linalg.norm(a, axis=2) <= position_tolerance
        lower[~regular] = np.minimum(
            lower[~regular], np.min(np.where(vertices_on_axis, axial, np.inf), axis=1)
        )
        upper[~regular] = np.maximum(
            upper[~regular], np.max(np.where(vertices_on_axis, axial, -np.inf), axis=1)
        )
    return lower, upper


def _assembly_ray(vertices, faces, scope, report):
    """Check the confirmed axial segment against faces outside the verified component."""
    origin = np.asarray(report["mouthWorld"][0])
    depth = report["axialDepth"]
    basis = _basis_for(report["axisWorld"])
    relative_tolerance = 32 * np.finfo(float).eps
    position_tolerance = relative_tolerance * max(float(np.abs(origin).max()), scope.size, depth, 1.0e-10)
    start_pad, end_pad = np.maximum(report["axialEndpointUncertainty"], position_tolerance)
    axial_range = (-float(start_pad), depth + float(end_pad))
    ends = origin + np.array(axial_range)[:, None] * basis[2]
    lo = ends.min(axis=0) - position_tolerance
    hi = ends.max(axis=0) + position_tolerance
    interior = near_mouth = 0
    first_distance = None
    witnesses = []
    for start in range(0, len(faces), _EDGE_SCAN_CHUNK):
        end = min(start + _EDGE_SCAN_CHUNK, len(faces))
        first_own, last_own = np.searchsorted(scope.ids, [start, end])
        external = np.ones(end - start, dtype=bool)
        external[scope.ids[first_own:last_own] - start] = False
        rows = np.flatnonzero(external) + start
        if not len(rows):
            continue
        triangles = vertices[faces[rows]].astype(float, copy=False)
        near_segment = ((triangles.max(axis=1) >= lo) & (triangles.min(axis=1) <= hi)).all(axis=1)
        triangles = (triangles[near_segment] - origin) @ basis.T
        rows = rows[near_segment]
        if not len(rows):
            continue
        a, b = _axis_triangle_intervals(triangles, position_tolerance)
        overlaps = (a <= axial_range[1]) & (b >= axial_range[0])
        inside = overlaps & (a <= depth) & (b >= 0)
        interior += int(inside.sum())
        near_mouth += int((overlaps & ~inside).sum())
        if overlaps.any():
            hits = np.maximum(a[overlaps], axial_range[0])
            first_hit = float(hits.min())
            if first_distance is None or first_hit < first_distance:
                first_distance = first_hit
            remaining = _MAX_REPORTED_BLOCKING_FACES - len(witnesses)
            witnesses.extend(rows[overlaps][:remaining].tolist())
    return dict(
        status="occluded_in_assembly" if interior or near_mouth else "clear",
        confirmedAxialRange=[0.0, depth],
        checkedAxialRange=list(axial_range),
        interiorHitFaces=interior,
        nearMouthHitFaces=near_mouth,
        firstHitDistance=first_distance,
        blockingFaceIds=witnesses,
    )


def _guided_hints(point, direction, search):
    first, second, forward = _basis_for(direction)
    hints = [_Hint(point, forward)]
    if search:
        for degrees, shifts in (
            (7.5, (first, -first, second, -second)),
            (15, (first, -first, second, -second)),
        ):
            tangent = math.tan(math.radians(degrees))
            hints.extend(_Hint(point, forward + tangent * shift) for shift in shifts)
    return hints


def inspect_bore(
    vertices, faces, face_ids, *, point_world=None, direction_world=None, search=False, seed_face_id=None
):
    """Preview one bore inside a current leaf, without modifying its labels.

    A point anywhere on the proposed ray and its direction are supplied together.
    Guided search stays near that ray. Without a ray, search must be enabled and
    uses silhouette holes in a bounded orbit of the selected leaf. A successful
    search checks a nearby ray and reports agreement under adjacentRay.
    The assemblyRay result checks the confirmed axis segment and its endpoint
    uncertainty against the rest of the mesh. It preserves the isolated wall
    candidate when neighboring components block that segment.
    A rim seed disambiguates disconnected leaves. Without one, the selected
    component must comprise at least 90% of the supplied faces.
    """
    vertices, faces = np.asarray(vertices), np.asarray(faces)
    ids = np.asarray(face_ids)
    limit = np.iinfo(np.uint32).max
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or not len(vertices)
        or len(vertices) > limit
        or vertices.dtype.kind not in "fiu"
    ):
        raise ValueError("Expected world-space XYZ vertices")
    if (
        faces.ndim != 2
        or faces.shape[1] != 3
        or not len(faces)
        or len(faces) > limit
        or faces.dtype.kind not in "iu"
    ):
        raise ValueError("Expected native indexed triangle faces")
    if ids.ndim != 1 or (len(ids) and ids.dtype.kind not in "iu"):
        raise ValueError("Expected one-dimensional native leaf face IDs")
    if len(ids) and (ids.min() < 0 or ids.max() >= len(faces)):
        raise ValueError("The leaf contains an invalid native face ID")
    if type(search) is not bool:
        raise ValueError("Expected a boolean search option")
    if seed_face_id is not None and (
        isinstance(seed_face_id, (bool, np.bool_)) or not isinstance(seed_face_id, (int, np.integer))
    ):
        raise ValueError("Expected an integer rim seed face ID")
    if (point_world is None) != (direction_world is None) or (point_world is None and not search):
        raise ValueError("Specify a ray, or enable automatic search")
    hints = None
    if point_world is not None:
        point = np.asarray(point_world, dtype=float)
        if point.shape != (3,) or not np.isfinite(point).all():
            raise ValueError("Expected a finite world XYZ point")
        hints = _guided_hints(point, direction_world, search)

    empty = np.empty(0, np.uint32)
    if not len(ids):
        return BoreResult({"status": "empty_leaf"}, empty)
    if len(ids) > _MAX_SCOPE_FACES:
        return BoreResult({"status": "scope_budget", "maxScopeFaces": _MAX_SCOPE_FACES}, empty)
    if len(faces) > _MAX_MESH_FACES:
        return BoreResult({"status": "mesh_budget", "maxMeshFaces": _MAX_MESH_FACES}, empty)
    ids = np.unique(ids).astype(np.uint32)
    selected = faces[ids]
    if selected.min() < 0 or selected.max() >= len(vertices):
        raise ValueError("Invalid vertex index in the selected leaf")
    if faces.min() < 0 or faces.max() >= len(vertices):
        raise ValueError("Invalid vertex index in the native mesh")
    if not np.isfinite(vertices).all():
        raise ValueError("Non-finite vertex in the native mesh")
    members, adjacency, sizes = _component_adjacency(faces, ids, seed_face_id)
    scope_report = dict(leafFaceCount=len(ids), components=len(sizes))
    if members is None:
        return BoreResult(dict(scope_report, status="ambiguous_leaf_shell"), empty)
    scope = _BoreScope(vertices, faces, members, adjacency)
    scope_report["scopeFaces"] = len(members)
    raster_limits = np.finfo(np.float32)
    if (
        not raster_limits.tiny * 1024 < scope.size < raster_limits.max / 2
        or not np.isfinite(scope.solid_sign)
        or scope.solid_sign == 0
    ):
        return BoreResult(dict(scope_report, status="degenerate_scope"), empty)
    skipped = 0
    if hints is None:
        hints, skipped = _raster_hints(scope.v, scope.f)
    report, wall, attempts = scope.inspect(hints, refine=search)
    report = scope_report | report
    report.update(hints=len(hints), skippedRasterViews=skipped, attempts=attempts)
    if wall is None:
        return BoreResult(report, empty)
    if len(wall) == len(ids):
        return BoreResult(dict(report, status="entire_leaf"), empty)
    if _wall_has_external_defect(faces, wall):
        return BoreResult(dict(report, status="wall_external_indexed_defect"), empty)
    report["assemblyRay"] = _assembly_ray(vertices, faces, scope, report)
    return BoreResult(report, wall)
