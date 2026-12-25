"""Snap an existing two-label seam to native mesh folds inside a face mask."""

from collections.abc import Mapping, Sequence

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components, depth_first_order, dijkstra, maximum_flow

from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import Regions, _integer, _label
from cym_surface import _block_outside_edges, _face_geometry


_MAX_FACES = 120_000
_FOLD_ANGLE = np.deg2rad(25.)
_MIN_FOLD_COVERAGE = 0.25


def _face_ids(values, count, description):
    if isinstance(values, np.ndarray):
        if values.ndim != 1 or values.dtype.kind not in 'iu':
            raise ValueError(f'Expected integer {description}')
    elif not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        raise ValueError(f'Expected a sequence of {description}')
    if len(values) > _MAX_FACES:
        raise ValueError(f'Seam snapping supports at most {_MAX_FACES} {description}')
    if isinstance(values, np.ndarray):
        limits = (values.min(), values.max()) if len(values) else (0, 0)
    else:
        values = [_integer(face, 'native face ID') for face in values]
        limits = (min(values), max(values)) if len(values) else (0, 0)
    if limits[0] < 0 or limits[1] >= count:
        raise ValueError(f'{description.capitalize()} must be within the native face range')
    return np.unique(np.asarray(values, dtype=np.intp))


def _graph(a, b, size, weights=None):
    if weights is None:
        weights = np.ones(len(a), dtype=np.uint8)
    return coo_matrix((weights, (a, b)), shape=(size, size)).tocsr()


def _subdivision_edges(subdivision, selected, native_count, required):
    """Map validated global short chains to this selection's face slots."""
    empty = np.empty(0, dtype=np.intp)
    if subdivision is None:
        return empty, empty
    if not isinstance(subdivision, (list, tuple)) or len(subdivision) != 2:
        raise ValueError('Expected parallel long and short subdivision slots')
    longest, shortest = map(np.asarray, subdivision)
    if (longest.ndim != 1 or longest.shape != shortest.shape
            or any(slots.dtype.kind not in 'iu' for slots in (longest, shortest))
            or any(len(slots) and (slots.min() < 0 or slots.max() >= 3 * native_count)
                   for slots in (longest, shortest))):
        raise ValueError('Subdivision slots must be within the native edge range')
    if not len(longest):
        return empty, empty

    location = np.full(native_count, -1, dtype=np.int32)
    location[selected] = np.arange(len(selected), dtype=np.int32)
    long_faces = location[longest // 3]
    long_inside = long_faces >= 0
    # Count the entire physical chain even if some of its short faces are
    # outside the mask or belong to an ineligible label.
    long_slots = long_faces[long_inside].astype(np.intp) * 3 + longest[long_inside] % 3
    short_global = shortest[long_inside]
    short_faces = location[short_global // 3]
    needed = np.bincount(long_slots.astype(np.intp), minlength=len(required))
    np.maximum(required, needed, out=required)
    inside = short_faces >= 0
    short_slots = short_faces[inside].astype(np.intp) * 3 + short_global[inside] % 3
    return long_slots[inside].astype(np.intp), short_slots.astype(np.intp)


def _surface_edges(regions, selected, selected_faces, normals, area2, subdivision):
    a, b = native_manifold_edges(selected_faces)
    starts = selected_faces[a // 3, a % 3]
    ends = selected_faces[a // 3, (a % 3 + 1) % 3]
    mask = np.zeros(len(regions.labels), dtype=bool)
    mask[selected] = True
    allowed = ~_block_outside_edges(regions._faces, mask, native_edge_keys(starts, ends))

    required = np.ones(3 * len(selected), dtype=np.intp)
    coarse, fine = _subdivision_edges(subdivision, selected, len(mask), required)
    a, b = np.r_[a[allowed], coarse], np.r_[b[allowed], fine]
    virtual = np.arange(len(a)) >= np.count_nonzero(allowed)
    i, j = a // 3, b // 3
    cosine = np.einsum('ij,ij->i', normals[i], normals[j])
    # Near-opposite normals include coincident, oppositely oriented triangles.
    valid = (area2[i] > 0) & (area2[j] > 0) & (cosine > np.cos(np.deg2rad(175.)))
    a, b, cosine = a[valid], b[valid], cosine[valid]
    # For a virtual link the short slot is exactly the covered segment.
    starts = selected_faces[b // 3, b % 3]
    ends = selected_faces[b // 3, (b % 3 + 1) % 3]
    length = np.hypot.reduce(regions._vertices[ends] - regions._vertices[starts], axis=1)
    if np.any(length <= 0) or not np.isfinite(length.sum()):
        raise ValueError('Edge length is outside the supported numerical range')
    return a, b, length, np.arccos(np.clip(cosine, -1, 1)), required, virtual[valid]


def _rim_faces(a, b, required):
    covered = np.bincount(np.r_[a, b], minlength=len(required))
    return (covered != required).reshape(-1, 3).any(axis=1)


def _gap_selection(owners, a, b, area, rim):
    """Admit complete interior unnamed components bounded by both sides."""
    i, j = a // 3, b // 3
    gap = owners == 0
    both_gap = gap[i] & gap[j]
    _, piece = connected_components(_graph(i[both_gap], j[both_gap], len(owners)), directed=False)
    joins = gap[i] != gap[j]
    inside = np.where(gap[i[joins]], i[joins], j[joins])
    outside = np.where(gap[i[joins]], j[joins], i[joins])
    sides = np.zeros(len(owners), dtype=np.uint8)
    np.bitwise_or.at(sides, piece[inside], owners[outside])
    blocked = np.zeros(len(owners), dtype=bool)
    blocked[piece[gap & rim]] = True

    # The gap must be no larger than either local named side by area.
    _, domain = connected_components(_graph(i, j, len(owners)), directed=False)
    left_area = np.bincount(domain, area * (owners == 1), minlength=len(owners))
    right_area = np.bincount(domain, area * (owners == 2), minlength=len(owners))
    piece_area = np.bincount(piece, area, minlength=len(owners))
    return gap & (sides[piece] == 3) & ~blocked[piece] & (
        piece_area[piece] <= np.minimum(left_area[domain], right_area[domain])
    )


def _binary_cut(i, j, pair_cost, prior, owners, hard):
    """Return persistently source/sink-side faces across all minimum cuts."""
    count = len(owners)
    source, sink = count, count + 1
    # Leave headroom for SciPy's per-edge and total signed 32-bit flow.
    unit = max(float(np.median(pair_cost)) / 4096,
               (pair_cost.sum() + prior.sum()) / 500_000_000)
    pair = np.maximum(1, np.rint(pair_cost / unit)).astype(np.int64)
    unary = np.rint(prior / unit).astype(np.int64)
    force = int(pair.sum() + unary.sum()) + 1
    to_left = np.where(hard == 1, force, np.where((hard == 0) & (owners == 1), unary, 0))
    to_right = np.where(hard == 2, force, np.where((hard == 0) & (owners == 2), unary, 0))
    left = np.flatnonzero(to_left)
    right = np.flatnonzero(to_right)
    network = _graph(np.r_[i, j, np.full(len(left), source), right],
                     np.r_[j, i, left, np.full(len(right), sink)], count + 2,
                     np.r_[pair, pair, to_left[left], to_right[right]])
    residual = network - maximum_flow(network, source, sink).flow
    residual.eliminate_zeros()
    from_left = depth_first_order(residual, source, directed=True, return_predecessors=False)
    to_right = depth_first_order(residual.T.tocsr(), sink, directed=True, return_predecessors=False)
    result = np.zeros(count + 2, np.uint8)
    result[from_left] = 1
    result[to_right] = 2
    return result[:count]


def _boundary(owners, i, j, length, folded):
    edge = (owners[i] > 0) & (owners[j] > 0) & (owners[i] != owners[j])
    return dict(edges=int(np.count_nonzero(edge)), length=float(length[edge].sum()),
                foldEdges=int(np.count_nonzero(edge & folded)),
                foldLength=float(length[edge & folded].sum()))


def _supported_changes(owners, proposed, i, j, length, folded, domain):
    """Require each connected edit to gain length on a real fold."""
    changed = (owners != proposed) & (proposed > 0)
    inner = changed[i] & changed[j]
    _, edits = connected_components(_graph(i[inner], j[inner], len(owners)), directed=False)
    incident = changed[i] | changed[j]
    a, b = i[incident], j[incident]
    group = edits[np.where(changed[a], a, b)]
    original = (owners[a] > 0) & (owners[b] > 0) & (owners[a] != owners[b])
    updated = proposed[a] != proposed[b]
    gained = updated & ~original
    lost = original & ~updated
    edge_length = length[incident]
    fold = folded[incident]
    new_length = np.bincount(group, edge_length * gained, minlength=len(owners))
    net_fold = np.bincount(group, edge_length * fold * (gained.astype(int) - lost),
                           minlength=len(owners))
    supported = (net_fold > 1e-8 * new_length) & (net_fold >= _MIN_FOLD_COVERAGE * new_length)
    # The cut is one solution per domain. Reverting one edit could otherwise
    # split the cut's connection to an anchor or accept only part of a gap.
    rejected = np.zeros(len(owners), dtype=bool)
    rejected[domain[changed & ~supported[edits]]] = True
    return changed & ~rejected[domain]


def snap_seam(regions, names, left, right, faces, seeds_left=(), seeds_right=(),
              allow_unassigned=False, subdivision=None) -> tuple[dict[int, list[int]], dict]:
    """Propose sorted native face IDs without editing the mesh.

    Label zero and third named labels are barriers. Unnamed positive patches
    can enter the cut only when wholly local and bounded by both sides.
    Seeds can constrain the cut anywhere outside the protected rim and core.
    Subdivision accepts the global short chains from subdivision_links().
    """
    left, right = _label(left), _label(right)
    if (not isinstance(regions, Regions) or not isinstance(names, Mapping)
            or left == right or any(
                not label or not isinstance(names.get(label), str) or not names[label].strip()
                for label in (left, right)
            )):
        raise ValueError('Expected two distinct positive named labels on a Regions mesh')
    if not isinstance(allow_unassigned, (bool, np.bool_)):
        raise ValueError('Allow unassigned must be a boolean')
    if not all(np.any(regions.labels == label) for label in (left, right)):
        raise ValueError('Both labels must have native faces')

    count = len(regions.labels)
    selected = _face_ids(faces, count, 'selected faces')
    left_seeds = _face_ids(seeds_left, count, 'left seed faces')
    right_seeds = _face_ids(seeds_right, count, 'right seed faces')
    seeds = np.r_[left_seeds, right_seeds]
    sides = np.repeat(np.array([1, 2], np.uint8), [len(left_seeds), len(right_seeds)])
    if len(np.unique(seeds)) != len(seeds) or not np.isin(seeds, selected).all():
        raise ValueError('Seed faces must be inside the selection and on one side only')

    stats = dict(selectedFaces=len(selected), changedFaces=0, changedArea=0.0,
                 snappedComponents=0, eligibleGapFaces=0, assignedGapFaces=0,
                 ambiguousComponents=0, subdivisionSegments=0, byTarget={})
    empty_boundary = dict(edges=0, length=0.0, foldEdges=0, foldLength=0.0)
    stats.update(boundaryBefore=empty_boundary, boundaryAfter=empty_boundary.copy())
    labels = regions.labels[selected]
    owners = ((labels == left) + 2 * (labels == right)).astype(np.uint8)
    allowed = owners > 0
    if allow_unassigned:
        named = [label for label, name in names.items() if isinstance(name, str) and name.strip()]
        allowed |= (labels > 0) & ~np.isin(labels, named)
    selected, owners = selected[allowed], owners[allowed]
    if not np.isin(seeds, selected).all():
        raise ValueError('Seed faces must belong to the two sides or an allowed unnamed gap')
    if not len(selected):
        return {}, stats

    faces_local = regions._faces[selected]
    normals, area2 = _face_geometry(regions._vertices, faces_local)
    areas = area2 / 2
    if not np.isfinite(areas.sum()):
        raise ValueError('Seam area is outside the supported numerical range')
    a, b, length, angle, required, virtual = _surface_edges(
        regions, selected, faces_local, normals, area2, subdivision)
    eligible_gap = (_gap_selection(owners, a, b, areas, _rim_faces(a, b, required))
                    if np.any(owners == 0) else owners == 0)
    stats['eligibleGapFaces'] = int(eligible_gap.sum())
    active = (owners > 0) | eligible_gap
    seed_slots = np.searchsorted(selected, seeds)
    if not (active[seed_slots] & (area2[seed_slots] > 0)).all():
        raise ValueError('Seed faces must have valid geometry and two-sided gap support')

    edges = active[a // 3] & active[b // 3]
    a, b, length, angle = a[edges], b[edges], length[edges], angle[edges]
    stats['subdivisionSegments'] = int(np.count_nonzero(virtual & edges))
    i, j = a // 3, b // 3
    folded = angle >= _FOLD_ANGLE
    before = _boundary(owners, i, j, length, folded)
    stats.update(boundaryBefore=before, boundaryAfter=before.copy())
    size = len(owners)
    rim = (owners > 0) & _rim_faces(a, b, required)
    if np.any(rim[seed_slots] & (owners[seed_slots] != sides)):
        raise ValueError('A seed cannot change a face touching the mask or a protected edge')
    if not folded.any():
        return {}, stats

    _, domain = connected_components(_graph(i, j, size), directed=False)
    interface = owners[i] != owners[j]
    contact = np.unique(np.r_[i[interface], j[interface]])
    contact = contact[owners[contact] > 0]
    if not len(contact):
        return {}, stats
    same = ~interface & (owners[i] > 0)
    side_a, side_b = i[same], j[same]
    if stats['subdivisionSegments']:
        same_pairs = np.unique(np.minimum(side_a, side_b) * size + np.maximum(side_a, side_b))
        side_a, side_b = np.divmod(same_pairs, size)
    centers = (regions._vertices[faces_local] / 3).sum(axis=1)
    step = np.hypot.reduce(centers[side_a] - centers[side_b], axis=1)
    if not np.isfinite(step).all():
        raise ValueError('Seam distance is outside the supported numerical range')
    side_graph = _graph(side_a, side_b, size, step)
    _, body = connected_components(side_graph, directed=False)
    depth = dijkstra(side_graph, directed=False, indices=contact, min_only=True)
    max_depth = np.zeros(size)
    np.maximum.at(max_depth, body, depth)
    deep = (owners > 0) & (depth >= 0.6 * max_depth[body])
    if np.any(deep[seed_slots] & (owners[seed_slots] != sides)):
        raise ValueError('A seed cannot change the protected core of either named side')
    hard = np.where(rim | deep, owners, 0)
    hard[seed_slots] = sides

    left_support = np.bincount(domain[hard == 1], minlength=size) > 0
    right_support = np.bincount(domain[hard == 2], minlength=size) > 0
    fold_support = np.bincount(domain[i[folded]], minlength=size) > 0
    bilateral = left_support & right_support & fold_support
    solve = active & bilateral[domain]
    if not solve.any():
        return {}, stats

    # Line integral on native shared edges plus a weak area-based label prior.
    eligible_edges = solve[i]
    i_cut, j_cut = i[eligible_edges], j[eligible_edges]
    lengths = length[eligible_edges]
    angles = angle[eligible_edges]
    discount = np.clip((angles - np.deg2rad(15.)) / np.deg2rad(30.), 0, 1)
    cost = lengths * (1 - 0.86 * discount)
    span = np.zeros(size)
    np.maximum.at(span, domain[contact], max_depth[body[contact]])
    scale = np.maximum(0.25 * span[domain[solve]], np.median(lengths))
    prior = np.where(owners[solve] > 0, 0.18 * areas[solve] / scale, 0.)
    if not np.isfinite(cost.sum() + prior.sum()):
        raise ValueError('Seam cost is outside the supported numerical range')
    slots = np.cumsum(solve, dtype=np.intp) - 1
    proposed = owners.copy()
    proposed[solve] = _binary_cut(slots[i_cut], slots[j_cut], cost, prior,
                                  owners[solve], hard[solve])
    ambiguous = np.unique(domain[solve & (proposed == 0)])
    stats['ambiguousComponents'] = len(ambiguous)
    uncertain = np.isin(domain, ambiguous)
    proposed[uncertain] = owners[uncertain]
    changed = _supported_changes(owners, proposed, i, j, length, folded, domain)
    proposed[~changed] = owners[~changed]

    # Keep at least half of every original side by area, connected in the
    # proposed labels. New faces must reach a retained part of their namesake.
    total = np.bincount(body, areas, minlength=size)
    lost = np.bincount(body[changed], areas[changed], minlength=size)
    rejected = np.zeros(size, dtype=bool)
    rejected[domain[(owners > 0) & (lost[body] > 0.5 * total[body])]] = True
    same = (proposed[i] > 0) & (proposed[i] == proposed[j])
    _, new_body = connected_components(_graph(i[same], j[same], size), directed=False)
    retained = (owners > 0) & ~changed
    anchored = np.bincount(new_body[retained], minlength=size) > 0
    rejected[domain[changed & ~anchored[new_body]]] = True
    first = np.full(size, size, dtype=np.intp)
    last = np.full(size, -1, dtype=np.intp)
    np.minimum.at(first, body[retained], new_body[retained])
    np.maximum.at(last, body[retained], new_body[retained])
    rejected[domain[retained & (first[body] != last[body])]] = True
    rejected[domain[seed_slots[proposed[seed_slots] != sides]]] = True
    changed &= ~rejected[domain]
    proposed[~changed] = owners[~changed]

    result = {}
    for code, target in ((1, left), (2, right)):
        move = changed & (proposed == code)
        if move.any():
            result[target] = selected[move].tolist()
            stats['byTarget'][target] = dict(faces=int(move.sum()), area=float(areas[move].sum()))
    stats.update(changedFaces=int(changed.sum()), changedArea=float(areas[changed].sum()),
                 snappedComponents=len(np.unique(domain[changed])),
                 assignedGapFaces=int(np.count_nonzero(changed & (owners == 0))),
                 boundaryAfter=_boundary(proposed, i, j, length, folded))
    return result, stats
