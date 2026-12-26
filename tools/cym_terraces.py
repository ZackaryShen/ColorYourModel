"""Suggest planar relief layers on closed, thin native mesh components."""

from operator import index

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_patch import native_edge_keys, native_manifold_edges


_MAX_FACES = 250_000
_MAX_VERTICES = 750_000
_MAX_COMPONENTS = 256
_MAX_RESULT_FACES = 64_000
_MAX_LAYERS = 6
_MIN_PLANE_FRACTION = .005
_MIN_BACK_FRACTION = .28
_MIN_BASE_FRONT_FRACTION = .18
_MAX_THICKNESS_RADIUS_RATIO = .22
_MAX_THICKNESS_WIDTH_RATIO = .27
_MIN_BOUNDARY_WALL_FRACTION = .75
_FLAT_DOT = np.cos(np.deg2rad(3.))
_WALL_DOT = np.sin(np.deg2rad(15.))
# The plate scan is cheap. Exact T-chain reconstruction is bounded per
# indexed component before searching boundary endpoint pairs.
_MAX_SUBDIVIDED_PLATE_FACES = 750_000
_MAX_SUBDIVIDED_COMPONENTS = 64
_MAX_SUBDIVIDED_OUTPUT_FACES = 256_000
_MAX_OPEN_SLOTS = 120_000
_MAX_ENDPOINT_DEGREE = 24
_MAX_FIRST_ENDPOINT_PAIRS = 600_000


def _graph(a, b, count):
    return coo_matrix((np.ones(len(a), dtype=np.uint8), (a, b)), shape=(count, count))


def _axis(normals, areas):
    moment = np.einsum('ni,nj,n->ij', normals, normals, areas)
    values, vectors = np.linalg.eigh(moment)
    if values[-1] < .62 * areas.sum():
        return None
    axis = vectors[:, -1]
    eligible = np.flatnonzero(abs(normals @ axis) >= np.cos(np.deg2rad(8.)))
    if not len(eligible):
        return None
    # Use an observed planar face to avoid smearing genuine depth bands when
    # small bevels or curved decorations tilt a least-squares normal.
    return normals[eligible[np.argmax(areas[eligible])]]


def _planes(heights, axial_normals, area, tolerance):
    middle = heights.mean(axis=1)
    eligible = np.flatnonzero((np.ptp(heights, axis=1) <= tolerance)
                              & (abs(axial_normals) >= _FLAT_DOT))
    ordered = eligible[np.argsort(middle[eligible], kind='stable')]
    breaks = np.flatnonzero(np.diff(middle[ordered]) > tolerance) + 1
    groups = [group for group in np.split(ordered, breaks)
              if len(group) and np.ptp(middle[group]) <= 2 * tolerance]
    depths = np.array([np.average(middle[group], weights=area[group]) for group in groups])
    return groups, depths


def _back_width(triangles, area, axis):
    center = np.average(triangles.mean(axis=1), axis=0, weights=area)
    offsets = triangles - center
    offsets -= (offsets @ axis)[:, :, None] * axis
    sums = offsets.sum(axis=1)
    moment = (np.einsum('n,ni,nj->ij', area, sums, sums)
              + np.einsum('n,nki,nkj->ij', area, offsets, offsets))
    values = np.linalg.eigvalsh(moment / (12 * area.sum()))
    return float(np.sqrt(12 * max(values[-2], 0))), center


def _plane_support(group, edges, lengths, wall):
    a, b = edges.T
    hit = np.zeros(len(wall), dtype=bool)
    hit[group] = True
    outline = hit[a] != hit[b]
    if not outline.any():
        return 0.
    other = np.where(hit[a], b, a)
    boundary_length = lengths[outline].sum()
    return float(lengths[outline & wall[other]].sum() / boundary_length)


def _sidewalls(height, axial_normals, codes, levels, edges, tolerance):
    wall = (codes < 0) & (abs(axial_normals) <= _WALL_DOT)
    wall &= height.min(axis=1) >= levels[0] - tolerance
    wall &= np.ptp(height, axis=1) > tolerance
    a, b = edges.T
    internal = wall[a] & wall[b]
    _, component = connected_components(_graph(a[internal], b[internal], len(height)), directed=False)
    crossing = wall[a] != wall[b]
    inside = np.where(wall[a[crossing]], a[crossing], b[crossing])
    outside = np.where(wall[a[crossing]], b[crossing], a[crossing])
    component_border = component[inside]

    result = np.full(len(height), -1, dtype=np.int32)
    wall_faces = np.flatnonzero(wall)
    grouped_faces = wall_faces[np.argsort(component[wall_faces], kind='stable')]
    grouped_id = component[grouped_faces]
    borders_order = np.argsort(component_border, kind='stable')
    surrounding = component_border[borders_order]
    for group in np.split(grouped_faces, np.flatnonzero(np.diff(grouped_id)) + 1):
        if not len(group):
            continue
        key = component[group[0]]
        bounds = np.searchsorted(surrounding, [key, key + 1])
        neighbors = np.unique(codes[outside[borders_order[bounds[0]:bounds[1]]]])
        if len(neighbors) != 2 or neighbors[0] < 0:
            continue
        low, high = levels[neighbors]
        if (abs(height[group].min() - low) <= 2 * tolerance
                and abs(height[group].max() - high) <= 2 * tolerance):
            result[group] = neighbors[1]
    return result


def _orient(triangles, areas, normals, raw_axis, edges, lengths, tolerance):
    local_origin = np.average(triangles.mean(axis=1), axis=0, weights=areas)
    relative = triangles - local_origin
    for direction in (1., -1.):
        axis = raw_axis * direction
        height = relative @ axis
        outward = normals @ axis
        groups, levels = _planes(height, outward, areas, tolerance)
        if len(groups) < 4:
            continue
        lo, hi = float(height.min()), float(height.max())
        if levels[0] - lo > tolerance:
            continue
        back = groups[0]
        back_area = float(areas[back].sum())
        if back_area < _MIN_BACK_FRACTION * areas.sum():
            continue
        width, center = _back_width(relative[back], areas[back], axis)
        thickness = hi - lo
        radius = np.sqrt(back_area / np.pi)
        if thickness > min(_MAX_THICKNESS_RADIUS_RATIO * radius,
                           _MAX_THICKNESS_WIDTH_RATIO * width):
            continue
        # A globally inverted but consistent winding carries the same shape.
        back_winding = np.sign(np.dot(areas[back], outward[back]))
        if abs(np.dot(areas[back], outward[back])) < .97 * back_area:
            continue
        picked = []
        front_area = 0.
        up = outward * -back_winding >= _FLAT_DOT
        for group, level in zip(groups[1:], levels[1:]):
            top = group[up[group]]
            top_area = float(areas[top].sum())
            front_area += top_area
            if top_area >= _MIN_PLANE_FRACTION * back_area:
                picked.append((float(level), top, top_area))
        if not .85 <= front_area / back_area <= 1.15 or not 3 <= len(picked) <= _MAX_LAYERS + 1:
            continue
        if picked[0][2] < _MIN_BASE_FRONT_FRACTION * back_area:
            continue
        wall_like = abs(outward) <= _WALL_DOT
        supported = [_plane_support(group, edges, lengths, wall_like) for _, group, _ in picked]
        if min(supported) < _MIN_BOUNDARY_WALL_FRACTION:
            continue
        return (axis, local_origin + center, back_area, thickness, height, outward, levels[0],
                picked, supported)
    return None


def _component(vertices, faces, normals, areas, edges, endpoints, selected, source_precision):
    triangles = vertices[faces[selected]]
    size = np.linalg.norm(np.ptp(triangles.reshape(-1, 3), axis=0))
    if size <= 0 or np.any(areas[selected] <= 0):
        return None
    tolerance = max(3e-5 * size, 4 * source_precision * float(abs(triangles).max()))
    area = areas[selected]
    normal = normals[selected]
    axis = _axis(normal, area)
    if axis is None:
        return None
    lengths = np.linalg.norm(vertices[endpoints[:, 1]] - vertices[endpoints[:, 0]], axis=1)
    geometry = _orient(triangles, area, normal, axis, edges, lengths, tolerance)
    if geometry is None:
        return None
    axis, center, back_area, thickness, height, outward, back_depth, picked, supported = geometry
    levels = np.array([level for level, _, _ in picked])
    codes = np.full(len(area), -1, dtype=np.int32)
    for plane, (_, group, _) in enumerate(picked):
        codes[group] = plane
    sides = _sidewalls(height, outward, codes, levels, edges, tolerance)
    used = np.zeros(len(area), dtype=bool)
    layers = []
    for layer, ((level, cap, top_area), border) in enumerate(zip(picked[1:], supported[1:]), 1):
        mask = sides == layer
        ids = np.concatenate((cap, np.flatnonzero(mask)))
        used[ids] = True
        side_area = float(area[mask].sum())
        layers.append(dict(height=float(level - back_depth), area=top_area + side_area,
                           topArea=top_area, wallArea=side_area, wallBoundaryFraction=border,
                           faces=np.sort(selected[ids]).tolist()))
    return dict(center=center.tolist(), thickness=thickness, normal=axis.tolist(),
                baseThickness=float(picked[0][0] - back_depth), area=float(area.sum()),
                backArea=back_area, baseFaceCount=int(np.count_nonzero(~used)), layers=layers)


def _candidate_limit(max_candidates):
    if isinstance(max_candidates, (bool, np.bool_)) or not 1 <= index(max_candidates) <= 16:
        raise ValueError('Expected 1–16 candidates')
    return index(max_candidates)


def _mesh_arguments(vertices, faces, labels):
    vertices, faces, labels = np.asarray(vertices), np.asarray(faces), np.asarray(labels)
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.dtype.kind not in 'fiu'
            or not np.isfinite(vertices).all()
            or faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in 'iu'
            or labels.shape != (len(faces),) or labels.dtype.kind not in 'iu'
            or (len(faces) and (faces.min() < 0 or faces.max() >= len(vertices)
                                or labels.min() < 0 or labels.max() >= 2**32))):
        raise ValueError('Expected an indexed mesh and one uint32 parent label per face')
    return vertices, faces, labels


def detect_terraces(vertices, faces, labels, *, max_candidates=8):
    """Infer separate relief levels without changing the mesh or its labels.

    Each result describes one closed component of one existing parent label.
    Unlisted faces, including uncertain outer walls, remain in the base.
    World lengths and areas use the input mesh units and their square.
    """
    max_candidates = _candidate_limit(max_candidates)
    if len(faces) > _MAX_FACES or len(vertices) > _MAX_VERTICES:
        return dict(status='mesh_budget_exceeded', candidates=[])
    vertices, faces, labels = _mesh_arguments(vertices, faces, labels)
    if not len(faces):
        return dict(status='ok', candidates=[], checkedComponents=0)
    source_precision = np.finfo(vertices.dtype if vertices.dtype.kind == 'f' else np.float64).eps
    vertices = vertices.astype(float, copy=False)
    triangles = vertices[faces]
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    areas = np.linalg.norm(normals, axis=1) / 2
    np.divide(normals, (2 * areas)[:, None], out=normals, where=areas[:, None] > 0)
    del triangles
    es, ep = native_manifold_edges(faces)
    a, s = np.divmod(es, 3)
    b, s_other = np.divmod(ep, 3)
    same = (labels[a] == labels[b]) & (faces[a, s] == faces[b, (s_other + 1) % 3])
    a, b, s = a[same], b[same], s[same]
    _, groups = connected_components(_graph(a, b, len(faces)), directed=False)
    degrees = np.bincount(np.r_[a, b], minlength=len(faces))
    closed = np.bincount(groups, weights=degrees != 3) == 0
    sizes = np.bincount(groups, weights=areas)
    face_count = np.bincount(groups)
    eligible = np.flatnonzero(closed & (face_count >= 12) & (sizes > 0))
    estimated = eligible[np.argsort(-sizes[eligible], kind='stable')]
    face_order = np.argsort(groups, kind='stable')
    edge_groups = groups[a]
    edge_order = np.argsort(edge_groups, kind='stable')
    ordered_edges = edge_groups[edge_order]
    face_offsets = np.r_[0, np.cumsum(face_count)]
    candidates = []
    total_output_faces = 0
    if len(estimated) > _MAX_COMPONENTS:
        return dict(status='component_budget_exceeded', candidates=[], checkedComponents=0,
                    limits={'components': len(estimated) - _MAX_COMPONENTS})
    for inspected, component in enumerate(estimated, 1):
        face_ids = face_order[face_offsets[component]:face_offsets[component + 1]]
        edge_range = np.searchsorted(ordered_edges, [component, component + 1])
        ids = edge_order[edge_range[0]:edge_range[1]]
        endpoints = np.column_stack((faces[a[ids], s[ids]], faces[a[ids], (s[ids] + 1) % 3]))
        edges = np.searchsorted(face_ids, np.column_stack((a[ids], b[ids])))
        result = _component(vertices, faces, normals, areas, edges, endpoints, face_ids,
                            source_precision)
        if result is None:
            continue
        if len(candidates) >= max_candidates:
            return dict(status='candidate_budget_exceeded', candidates=[], checkedComponents=inspected,
                        limits={'candidates': max_candidates})
        output_faces = sum(len(row['faces']) for row in result['layers'])
        if total_output_faces + output_faces > _MAX_RESULT_FACES:
            return dict(status='output_budget_exceeded', candidates=[], checkedComponents=inspected,
                        limits={'faces': _MAX_RESULT_FACES})
        total_output_faces += output_faces
        candidates.append(dict(parent=int(labels[face_ids[0]]), **result))
    return dict(status='ok', candidates=candidates,
                checkedComponents=len(estimated), limits={})


def _boundary_budget(faces, vertex_count, regular_count):
    starts, ends = faces.ravel(), faces[:, (1, 2, 0)].ravel()
    _, first, incidence = np.unique(native_edge_keys(starts, ends),
                                    return_index=True, return_counts=True)
    if np.any(incidence > 2) or np.count_nonzero(incidence == 2) != regular_count:
        return 'inconsistentIncidence'
    open_slots = first[incidence == 1]
    if len(open_slots) > _MAX_OPEN_SLOTS:
        return 'openSlotBudget'
    incoming = np.bincount(ends[open_slots], minlength=vertex_count)
    outgoing = np.bincount(starts[open_slots], minlength=vertex_count)
    degree = incoming + outgoing
    if degree.max() > _MAX_ENDPOINT_DEGREE or incoming @ outgoing > _MAX_FIRST_ENDPOINT_PAIRS:
        return 'endpointPairBudget'
    return None


def _restore_subdivided_component(vertices, faces, labels):
    from cym_subdivision_links import subdivision_links
    from cym_surface import _face_geometry

    a, b = native_manifold_edges(faces)
    if len(a) * 2 == faces.size:
        return [], None
    reason = _boundary_budget(faces, len(vertices), len(a))
    if reason is not None:
        return [], reason
    # Distinct indexes at one point obscure which physical surface owns a
    # seam. Require unambiguous native vertices without welding them.
    if len(np.unique(vertices, axis=0)) != len(vertices):
        return [], 'coincidentVertexIndexes'
    long, short = subdivision_links(vertices, faces)
    if not len(long):
        return [], None
    # A coarse slot is covered only if every segment remains in its parent.
    _, inverse = np.unique(long, return_inverse=True)
    different = labels[long // 3] != labels[short // 3]
    allowed = (np.bincount(inverse, weights=different) == 0)[inverse]
    long, short = long[allowed], short[allowed]
    if not len(long):
        return [], None
    same = labels[a // 3] == labels[b // 3]
    a, b = np.r_[a[same], long], np.r_[b[same], short]
    first, second = a // 3, b // 3
    count, components = connected_components(_graph(first, second, len(faces)), directed=False)
    covered = np.zeros(faces.size, dtype=bool)
    covered[np.r_[a, b]] = True
    closed = np.bincount(components, weights=~covered.reshape(-1, 3).all(axis=1),
                         minlength=count) == 0
    repaired = np.unique(components[long // 3])
    repaired = repaired[closed[repaired]]
    if not len(repaired):
        return [], None
    vertices = vertices.astype(float)
    normals, area2 = _face_geometry(vertices, faces)
    areas = area2 / 2
    proposals = []
    for key in repaired:
        selected = np.flatnonzero(components == key)
        if len(selected) < 12:
            continue
        use = components[second] == key
        side = b[use] % 3
        row = second[use]
        # On a T junction the short slot measures the actual shared segment.
        endpoints = np.column_stack((faces[row, side], faces[row, (side + 1) % 3]))
        edges = np.searchsorted(selected, np.column_stack((first[use], row)))
        result = _component(vertices, faces, normals, areas, edges, endpoints, selected,
                            np.finfo(np.float32).eps)
        if result is not None:
            proposals.append(dict(parent=int(labels[selected[0]]), **result))
    return proposals, None


def detect_subdivided_terraces(vertices, faces, labels, *, max_candidates=8):
    """Inspect a subdivided plate using exact binary T chains as virtual edges.

    Keep native coordinates, face order, and labels. Report only repaired
    closed surfaces that pass the same geometric evidence as detect_terraces.
    Each candidate still belongs to only one original parent.
    """
    from cym_scene import shell_ids

    max_candidates = _candidate_limit(max_candidates)
    if len(faces) > _MAX_SUBDIVIDED_PLATE_FACES or len(vertices) > _MAX_VERTICES:
        return dict(status='mesh_budget_exceeded', candidates=[])
    vertices, faces, labels = _mesh_arguments(vertices, faces, labels)
    if not len(faces):
        return dict(status='ok', candidates=[], checkedComponents=0, limits={})
    if vertices.dtype != np.float32:
        with np.errstate(over='ignore'):
            native = vertices.astype(np.float32)
        if not np.array_equal(vertices, native):
            return dict(status='unsupported_vertex_precision', candidates=[])
        vertices = native
    shells = shell_ids(vertices, faces)
    counts = np.bincount(shells)
    eligible = np.flatnonzero(counts >= 12)
    if len(eligible) > _MAX_SUBDIVIDED_COMPONENTS:
        return dict(status='component_budget_exceeded', candidates=[], checkedComponents=0,
                    limits={'components': len(eligible) - _MAX_SUBDIVIDED_COMPONENTS})
    order = np.argsort(shells, kind='stable')
    start = np.r_[0, np.cumsum(counts)]
    candidates, limits = [], {}
    total_output_faces = 0
    for checked, key in enumerate(eligible, 1):
        if counts[key] > _MAX_FACES:
            limits['localFaceBudget'] = limits.get('localFaceBudget', 0) + 1
            continue
        native_ids = order[start[key]:start[key + 1]]
        used, inverse = np.unique(faces[native_ids], return_inverse=True)
        local_faces = inverse.reshape(-1, 3).astype(np.uint32)
        result, reason = _restore_subdivided_component(vertices[used], local_faces, labels[native_ids])
        if reason is not None:
            limits[reason] = limits.get(reason, 0) + 1
        for proposal in result:
            if len(candidates) >= max_candidates:
                return dict(status='candidate_budget_exceeded', candidates=[], checkedComponents=checked,
                            limits={'candidates': max_candidates})
            count = sum(len(layer['faces']) for layer in proposal['layers'])
            if total_output_faces + count > _MAX_SUBDIVIDED_OUTPUT_FACES:
                return dict(status='output_budget_exceeded', candidates=[], checkedComponents=checked,
                            limits={'faces': _MAX_SUBDIVIDED_OUTPUT_FACES})
            total_output_faces += count
            for layer in proposal['layers']:
                layer['faces'] = native_ids[layer['faces']].tolist()
            candidates.append(proposal)
    return dict(status='ok', candidates=candidates, checkedComponents=len(eligible), limits=limits)
