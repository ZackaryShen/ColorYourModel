"""Propose a paintable exterior band inside one native mesh leaf."""

import numpy as np
from cym_patch import native_manifold_edges
from cym_structure import _triangle_distance2
from cym_surface import _face_geometry
from cym_views import _rasterize
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import breadth_first_order, connected_components, maximum_flow
from scipy.spatial import ConvexHull, QhullError

_FOLD_DEGREES = 24.0
_THICKNESS_TRIALS = (0.105, 0.14, 0.175)


def _abstain(reason, **facts):
    return np.empty(0, dtype=np.uint32), dict(status="abstained", reason=reason, **facts)


def _weighted_quantile(values, weights, probabilities):
    order = np.argsort(values, kind="stable")
    mass = np.cumsum(weights[order])
    return np.interp(np.asarray(probabilities) * mass[-1], mass, values[order])


def _leaf_edges(vertices, faces, ids):
    """Check full-mesh incidence before restricting to the selected leaf."""
    a, b = native_manifold_edges(faces)
    left, edge = np.divmod(a, 3)
    right = b // 3
    lookup = np.zeros(len(faces), dtype=bool)
    lookup[ids] = True
    keep = lookup[left] & lookup[right]
    l, e, r = left[keep], edge[keep], right[keep]
    lengths = np.linalg.norm(vertices[faces[l, (e + 1) % 3]] - vertices[faces[l, e]], axis=1)
    return np.searchsorted(ids, l), np.searchsorted(ids, r), lengths


def _components(size, left, right):
    graph = coo_matrix((np.ones(len(left), dtype=np.uint8), (left, right)), shape=(size, size)).tocsr()
    return connected_components(graph, directed=False)[1]


def _component_edges(edges, component):
    left, right, length = edges
    member = np.zeros(int(max(left.max(initial=0), right.max(initial=0), component.max())) + 1, dtype=bool)
    member[component] = True
    valid = member[left] & member[right]
    return np.searchsorted(component, left[valid]), np.searchsorted(component, right[valid]), length[valid]


def _plane_hypotheses(points, normals, weights, axes):
    """Compare exterior plane support from area-stratified local normals."""
    count = min(192, len(weights))
    order = np.lexsort((points @ axes[:, 0], points @ axes[:, 1], points @ axes[:, 2]))
    cumulative = np.cumsum(weights[order])
    sample = order[np.unique(np.searchsorted(cumulative, (np.arange(count) + 0.5) / count * cumulative[-1]))]
    directions = np.concatenate((normals[sample], axes.T, -axes.T))
    modes = []
    for normal in directions:
        if abs(normal @ axes[:, -1]) > 0.68:
            continue
        depth = points @ normal
        lo, hi = _weighted_quantile(depth, weights, [0.02, 0.98])
        span = hi - lo
        if span <= 0.0:
            continue
        tol = 0.045 * span
        facing = normals @ normal >= 0.91
        for offset in np.linspace(lo + 0.85 * span, hi + 0.05 * span, 10):
            surface = weights[facing & (np.abs(depth - offset) <= tol)].sum() / weights.sum()
            outside = weights[depth > offset + tol].sum() / weights.sum()
            modes.append((surface * np.exp(-6.0 * outside), surface, outside, normal, offset, span))
    distinct = []
    for mode in sorted(modes, key=lambda item: -item[0]):
        if all(mode[3] @ other[3] < 0.90 for other in distinct):
            distinct.append(mode)
    return distinct


def _surface_depth(vertices, faces, points, outward, basis):
    projected = np.column_stack((vertices @ basis, vertices @ outward))
    start = projected[:, :2].min(axis=0)
    width = np.ptp(projected[:, :2], axis=0)
    scale = 116.0 / width.max()
    projected[:, :2] = (projected[:, :2] - start) * scale + 3.0
    width = tuple(int(value) for value in np.ceil(width * scale + 6.0))
    ids, depth = _rasterize(
        projected.astype(np.float32), faces, np.arange(len(faces), dtype=np.int32), None, viewport=width
    )
    front = ids >= 0
    if not front.any():
        return None
    nearest = ndimage.distance_transform_edt(~front, return_distances=False, return_indices=True)
    envelope = ndimage.gaussian_filter(depth[tuple(nearest)], 1.0, mode="nearest")
    coords = (points @ basis - start) * scale + 2.5
    near = ndimage.map_coordinates(envelope, coords.T[::-1], order=1, mode="nearest")
    return near - points @ outward, ids[front]


def _minimum_cut(edges, normals, source_weight, sink_weight, source_anchor, sink_anchor):
    left, right, length = edges
    count = len(source_weight)
    source, sink = count, count + 1
    bend = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", normals[left], normals[right]), -1.0, 1.0)))
    cost = length * (0.22 + 0.78 * np.exp(-np.square(bend / 26.0)))
    # Relative scaling preserves units and keeps the total inside integer flow limits.
    scale = (
        max(
            float(cost.max(initial=0.0)),
            float(source_weight.max()),
            float(sink_weight.max()),
            float((2 * cost.sum() + source_weight.sum() + sink_weight.sum()) / 16_000),
            1e-30,
        )
        / 10_000
    )
    cost = np.maximum(np.rint(cost / scale).astype(np.int64), 1)
    source_weight = np.rint(source_weight / scale).astype(np.int64)
    sink_weight = np.rint(sink_weight / scale).astype(np.int64)
    hard = 2 * cost.sum() + source_weight.sum() + sink_weight.sum() + 1
    source_weight[source_anchor] = hard
    sink_weight[sink_anchor] = hard
    indices = np.arange(count)
    starts = np.r_[left, right, np.full(count, source), indices]
    ends = np.r_[right, left, indices, np.full(count, sink)]
    values = np.r_[cost, cost, source_weight, sink_weight]
    graph = coo_matrix((values, (starts, ends)), shape=(count + 2, count + 2)).tocsr()
    graph.eliminate_zeros()
    residual = graph - maximum_flow(graph, source, sink, method="dinic").flow
    residual.eliminate_zeros()
    reachable = breadth_first_order(residual, source, directed=True, return_predecessors=False)
    include = np.zeros(count + 2, dtype=bool)
    include[reachable] = True
    if include[sink] or not include[:count][source_anchor].all() or include[:count][sink_anchor].any():
        return None
    return include[:count]


def _interface(edges, normals, mask):
    left, right, lengths = edges
    crosses = mask[left] != mask[right]
    length = lengths[crosses].sum()
    if length <= 0:
        return 0.0, 0.0
    cosine = np.einsum("ij,ij->i", normals[left[crosses]], normals[right[crosses]])
    crease = lengths[crosses][cosine <= np.cos(np.deg2rad(_FOLD_DEGREES))].sum()
    return float(length), float(crease / length)


def _area_iou(left, right, area):
    return float(area[left & right].sum() / area[left | right].sum())


def _continuation(mask, secondary, areas, normals, outward, span, edges):
    """Only cross an old label cut on the same smooth native cap."""
    a, b, length = edges
    seam = mask[a] & mask[b] & (secondary[a] != secondary[b])
    flat = (normals @ outward) >= 0.89
    smooth = np.sum(normals[a] * normals[b], axis=1) >= np.cos(np.deg2rad(_FOLD_DEGREES))
    bridged = seam & smooth & flat[a] & flat[b]
    extra = mask & secondary
    if not extra.any() or not (secondary & ~mask).any():
        return None
    # A point contact or one stray triangle cannot join parts. Require a
    # smooth contact at least as long as the thinnest band tested.
    if bridged.sum() < 2 or length[bridged].sum() < span * min(_THICKNESS_TRIALS):
        return None
    if areas[extra].sum() >= areas[mask & ~secondary].sum():
        return None
    return dict(
        crossedFaces=int(extra.sum()),
        exteriorEdges=int(bridged.sum()),
        exteriorLength=float(length[bridged].sum()),
        areaAddedFromNeighbor=float(areas[extra].sum()),
    )


def _local_band(vertices, faces, areas, normals, centroids, edges, seed, hint, secondary=None):
    center = np.average(centroids, axis=0, weights=areas)
    points = centroids - center
    covariance = (points.T * areas) @ points / areas.sum()
    _, axes = np.linalg.eigh(covariance)
    modes = _plane_hypotheses(points, normals, areas, axes)
    if not modes:
        return _abstain("no_exterior_plane")
    score, support, beyond, outward, offset, span = modes[0]
    runner = float(modes[1][0]) if len(modes) > 1 else 0.0
    facts = dict(
        plane_score=float(score),
        plane_support_fraction=float(support),
        runner_up_score=runner,
        outward=outward.tolist(),
        plane_point=(center + offset * outward).tolist(),
        axial_span=float(span),
    )
    if score < 0.12 or support < 0.13 or score < 1.42 * runner or beyond > 0.045:
        return _abstain("no_unique_substantial_exterior_plane", **facts)
    if outward @ hint < np.cos(np.deg2rad(37.0)):
        return _abstain("outward_hint_disagrees_with_exterior_support", **facts)
    forward = axes[:, -1] - (axes[:, -1] @ outward) * outward
    forward /= np.linalg.norm(forward)
    basis = np.column_stack((forward, np.cross(outward, forward)))
    xy = points @ basis
    profile = normals @ outward
    plane = (np.abs(points @ outward - offset) <= 0.065 * span) & (profile >= 0.89)
    try:
        hull = ConvexHull(xy[plane])
    except (ValueError, QhullError):
        return _abstain("no_exterior_footprint", **facts)
    width = np.ptp(xy[plane], axis=0)
    if width.min() <= 0.0 or width.max() / width.min() < 1.30 or width.min() < 0.42 * span:
        return _abstain("no_distinct_elongated_footprint", **facts)
    envelope = _surface_depth(vertices - center, faces, points, outward, basis)
    if envelope is None:
        return _abstain("no_depth_support", **facts)
    distance, front = envelope
    depth = np.maximum(0.0, distance / span)
    if areas[plane & (depth > 0.08)].sum() > 0.18 * areas[plane].sum():
        return _abstain("exterior_plane_is_covered", **facts)
    clearance = np.max(xy @ hull.equations[:, :2].T + hull.equations[:, 2], axis=1)
    source_anchor = plane & (depth <= 0.085)
    sink_anchor = ((depth > 0.37) | (clearance > 0.13 * width.min()) | (profile < -0.64)) & ~source_anchor
    if source_anchor.sum() < 3 or areas[sink_anchor].sum() < 0.10 * areas.sum():
        return _abstain("no_separate_band_and_upper_support", **facts)
    masks, trials = [], []
    for tau in _THICKNESS_TRIALS:
        influence = np.clip((tau - depth) / 0.075, -1.0, 1.0)
        weight = areas * (0.65 / span)
        mask = _minimum_cut(
            edges,
            normals,
            weight * np.maximum(influence, 0.0),
            weight * np.maximum(-influence, 0.0),
            source_anchor,
            sink_anchor,
        )
        if mask is None or not mask.any():
            return _abstain("no_anchor_preserving_cut", **facts)
        selected = np.flatnonzero(mask)
        a, b, _ = edges
        joins = mask[a] & mask[b]
        groups = _components(
            len(selected), np.searchsorted(selected, a[joins]), np.searchsorted(selected, b[joins])
        )
        anchored = groups[source_anchor[selected]]
        if len(np.unique(anchored)) != 1:
            return _abstain("exterior_support_splits_into_multiple_bands", **facts)
        mask[selected] = groups == anchored[0]
        length, crease = _interface(edges, normals, mask)
        support_area = np.sum(areas[mask & plane] * np.abs(profile[mask & plane]))
        trials.append(
            dict(
                relative_thickness=tau,
                area_fraction=float(areas[mask].sum() / areas.sum()),
                projected_exterior_coverage=float(mask[front].mean()),
                cap_support_ratio=float(support_area / hull.volume),
                crease_fraction=crease,
                interface_length=length,
            )
        )
        masks.append(mask)
    stability = [_area_iou(masks[0], masks[1], areas), _area_iou(masks[1], masks[2], areas)]
    middle = trials[1]
    facts.update(trials=trials, adjacent_area_iou=stability, selected=middle)
    if not masks[1][seed]:
        return _abstain("seed_is_outside_the_proposed_band", **facts)
    if (
        min(stability) < 0.75
        or not 0.13 <= middle["area_fraction"] <= 0.52
        or middle["interface_length"] <= 0
        or middle["cap_support_ratio"] < 0.40
        or middle["projected_exterior_coverage"] < 0.65
    ):
        return _abstain("unstable_or_incomplete_cap", **facts)
    if middle["crease_fraction"] < 0.22:
        return _abstain("insufficient_fold_evidence_for_the_separation", **facts)
    if secondary is not None:
        connection = _continuation(masks[1], secondary, areas, normals, outward, span, edges)
        if connection is None:
            return _abstain("no_continuous_native_cap", **facts)
        facts["continuation"] = connection
    return np.flatnonzero(masks[1]), dict(status="candidate", **facts)


def propose_shell_band(vertices, faces, face_ids, point, direction, *, neighbor_ids=None):
    """Return sorted native face IDs and JSON-ready evidence, without editing the mesh.

    `face_ids` are the allowed leaf. `point` is a world-space point on the proposed
    exterior; `direction` points out of that surface. An empty result is abstention.
    """
    v, f, ids = map(np.asarray, (vertices, faces, face_ids))
    point, hint = np.asarray(point, dtype=float), np.array(direction, dtype=float, copy=True)
    if (
        v.ndim != 2
        or v.shape[1] != 3
        or v.dtype.kind not in "iuf"
        or not len(v)
        or not np.isfinite(v).all()
        or f.ndim != 2
        or f.shape[1] != 3
        or not len(f)
        or f.dtype.kind not in "iu"
        or f.min() < 0
        or f.max() >= len(v)
        or len(v) > np.iinfo(np.uint32).max
        or len(f) > np.iinfo(np.uint32).max
        or ids.ndim != 1
        or (len(ids) and (ids.dtype.kind not in "iu" or ids.min() < 0 or ids.max() >= len(f)))
    ):
        raise ValueError("Use finite XYZ vertices, native triangles and one-dimensional allowed face IDs")
    if (
        point.shape != (3,)
        or hint.shape != (3,)
        or not np.isfinite(point).all()
        or not np.isfinite(hint).all()
        or not np.any(hint)
    ):
        raise ValueError("Use a finite world-space XYZ point and nonzero outward direction")
    hint /= np.max(np.abs(hint))
    hint /= np.linalg.norm(hint)
    if len(ids) < 10:
        return _abstain("too_few_nondegenerate_faces")
    ids = np.unique(ids).astype(np.intp)
    if neighbor_ids is not None:
        extra = np.asarray(neighbor_ids)
        if (
            extra.ndim != 1
            or extra.dtype.kind not in "iu"
            or not len(extra)
            or extra.max() >= len(f)
            or extra.min() < 0
            or np.intersect1d(ids, extra).size
        ):
            raise ValueError("The neighboring region must be distinct and non-empty")
        core, original = propose_shell_band(v, f, ids, point, hint)
        if not len(core):
            return _abstain("primary_band_not_stable")
        ids = np.union1d(ids, extra.astype(np.intp))
    world = v.astype(float, copy=False)
    faces_in_leaf = f[ids]
    triangles = world[faces_in_leaf]
    normals, double_area = _face_geometry(world, faces_in_leaf)
    valid = double_area > 0
    ids, triangles, normals, areas = (
        ids[valid],
        triangles[valid],
        normals[valid].astype(np.float32),
        double_area[valid] * 0.5,
    )
    if len(ids) < 10:
        return _abstain("too_few_nondegenerate_faces")
    distances = _triangle_distance2(point[None, :], triangles[None, :, :, :])[0]
    seed = int(np.argmin(distances))
    distance = float(np.sqrt(distances[seed]))
    edges = _leaf_edges(world, f, ids)
    components = _components(len(ids), edges[0], edges[1])
    member = np.flatnonzero(components == components[seed])
    secondary = None
    if neighbor_ids is not None:
        secondary = np.isin(ids[member], extra)
        if secondary[np.searchsorted(member, seed)] or not secondary.any():
            return _abstain("neighbor_not_on_picked_shell")
    if len(member) < 10:
        return _abstain("seed_native_component_is_too_small")
    own_triangles = triangles[member]
    diagonal = float(np.linalg.norm(np.ptp(own_triangles.reshape(-1, 3), axis=0)))
    if not np.isfinite(distance) or distance > 0.025 * diagonal:
        return _abstain(
            "point_is_off_the_selected_surface", seed_distance=distance if np.isfinite(distance) else None
        )
    used, local = np.unique(f[ids[member]], return_inverse=True)
    local = local.reshape(-1, 3)
    centroids = own_triangles.mean(axis=1).astype(np.float32)
    result, diagnostic = _local_band(
        world[used],
        local,
        areas[member],
        normals[member],
        centroids,
        _component_edges(edges, member),
        int(np.searchsorted(member, seed)),
        hint,
        secondary,
    )
    diagnostic.update(seed_face=int(ids[seed]), seed_distance=distance, component_faces=len(member))
    selected = ids[member[result]].astype(np.uint32)
    if neighbor_ids is not None and len(selected):
        alignment = float(np.dot(original["outward"], diagnostic["outward"]))
        if alignment < np.cos(np.deg2rad(_FOLD_DEGREES)) or not np.isin(core, selected).all():
            return _abstain("neighbor_changes_primary_cap")
        diagnostic["continuation"].update(coreFaces=len(core), axisAgreement=alignment)
    return selected, diagnostic
