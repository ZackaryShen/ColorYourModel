"""Recover indexed one-sided binary subdivisions as read-only edge-slot links."""

import numpy as np

from cym_patch import native_edge_keys


_BATCH = 131_072
_MAX_DEPTH = 64  # Maximum recursion used by the 3MF subdivision writer.


def _directed_keys(starts, ends):
    return (starts.astype(np.uint64) << 32) | ends.astype(np.uint64)


def _lookup(sorted_keys, keys):
    indexes = np.searchsorted(sorted_keys, keys)
    if not len(sorted_keys):
        return np.full(keys.shape, -1, dtype=np.intp)
    found = (indexes < len(sorted_keys)) & (sorted_keys[np.minimum(indexes, len(sorted_keys) - 1)] == keys)
    return np.where(found, indexes, -1)


def _midpoint_pairs(vertices, starts, ends, left, right):
    """Join incoming and outgoing indexed edges through an exact f32 midpoint."""
    right = right[np.argsort(starts[right], kind='stable')]
    origins = starts[right]
    first = np.searchsorted(origins, ends[left], side='left')
    stop = np.searchsorted(origins, ends[left], side='right')
    counts = stop - first
    offsets = np.cumsum(counts, dtype=np.int64)
    if not len(offsets):
        return
    for begin in range(0, int(offsets[-1]), _BATCH):
        position = np.arange(begin, min(begin + _BATCH, offsets[-1]))
        row = np.searchsorted(offsets, position, side='right')
        a, b = left[row], right[first[row] + position - offsets[row] + counts[row]]
        begin_vertex, midpoint, end_vertex = vertices[starts[a]], vertices[ends[a]], vertices[ends[b]]
        # Rust performs the sum and the half in f32. Equality to that rounded
        # result avoids a distance epsilon that could bridge real gaps.
        with np.errstate(over='ignore', under='ignore'):
            expected = (begin_vertex + end_vertex) * np.float32(.5)
        keep = ((midpoint == expected).all(axis=1) & (begin_vertex != midpoint).any(axis=1)
                & (end_vertex != midpoint).any(axis=1) & (begin_vertex != end_vertex).any(axis=1))
        if keep.any():
            yield np.column_stack((a[keep], b[keep]))


def _normals(vertices, faces):
    triangles = vertices[faces].astype(np.float64)
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    lengths = np.hypot.reduce(normals, axis=1)
    np.divide(normals, lengths[:, None], out=normals, where=lengths[:, None] != 0)
    return normals, lengths > 0


def _overlapping_edges(vertices, raw_keys, edge_start, edge_end, longs, shorts):
    """Reject additional indexed incidences following the same geometric seam."""
    if not len(longs):
        return np.empty(0, dtype=np.intp)
    active = np.unique(np.r_[edge_start[shorts], edge_end[shorts]])
    low, high = (raw_keys >> 32).astype(np.uint32), raw_keys.astype(np.uint32)
    low_active, high_active = np.isin(low, active), np.isin(high, active)
    origins, ends = np.r_[low[low_active], high[high_active]], np.r_[high[low_active], low[high_active]]
    raw_indexes = np.r_[np.flatnonzero(low_active), np.flatnonzero(high_active)]
    order = np.argsort(origins, kind='stable')
    origins, ends, raw_indexes = origins[order], ends[order], raw_indexes[order]

    owner = np.full(len(raw_keys), -1, dtype=np.intp)
    owner[_lookup(raw_keys, native_edge_keys(edge_start[longs], edge_end[longs]))] = longs
    owner[_lookup(raw_keys, native_edge_keys(edge_start[shorts], edge_end[shorts]))] = longs
    anchors = np.r_[edge_start[shorts], edge_end[shorts]]
    span = np.tile(longs, 2)
    first = np.searchsorted(origins, anchors, side='left')
    stop = np.searchsorted(origins, anchors, side='right')
    counts = stop - first
    offsets = np.cumsum(counts, dtype=np.int64)
    rejected = []
    for begin in range(0, int(offsets[-1]), _BATCH):
        pos = np.arange(begin, min(begin + _BATCH, offsets[-1]))
        row = np.searchsorted(offsets, pos, side='right')
        edge = first[row] + pos - offsets[row] + counts[row]
        other = owner[raw_indexes[edge]] != span[row]
        row, edge = row[other], edge[other]
        long = span[row]
        start, end = edge_start[long], edge_end[long]
        pa = vertices[start].astype(np.float64)
        pb = vertices[end].astype(np.float64)
        direction = pb - pa
        length = np.hypot.reduce(direction, axis=1)
        direction /= length[:, None]
        anchor_index = anchors[row]
        anchor = vertices[anchor_index].astype(np.float64) - pa
        point = vertices[ends[edge]].astype(np.float64) - pa
        t_anchor = np.einsum('ij,ij->i', anchor, direction)
        t_point = np.einsum('ij,ij->i', point, direction)
        t_anchor[anchor_index == start] = 0.
        t_anchor[anchor_index == end] = length[anchor_index == end]
        # Bound the accumulated coordinate rounding along the recursive seam
        # by the precision of the stored coordinates, not a world-unit epsilon.
        epsilon = np.finfo(np.float32).eps * np.maximum(np.abs(pa), np.abs(pb))
        along_epsilon = np.einsum('ij,ij->i', epsilon, np.abs(direction))
        perpendicular_error = np.abs(point - t_point[:, None] * direction)
        on_line = (perpendicular_error <= epsilon + along_epsilon[:, None] * np.abs(direction)).all(axis=1)
        overlap = np.minimum(np.maximum(t_anchor, t_point), length) - np.maximum(np.minimum(t_anchor, t_point), 0.)
        rejected.append(long[on_line & (overlap > 0)])
    return np.unique(np.concatenate(rejected))


def subdivision_links(vertices, faces) -> tuple[np.ndarray, np.ndarray]:
    """Return parallel long and short slots, ordered along each reverse chain.

    Only singly incident edges are eligible. Indexed endpoints, exact f32
    midpoints, nondegenerate triangles and a unique complete binary chain are
    required. Slots refer to the unmodified input triangle order.
    """
    vertices, faces = np.asarray(vertices), np.asarray(faces)
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.dtype.kind not in 'fiu'
            or len(vertices) > np.iinfo(np.uint32).max):
        raise ValueError('Expected native XYZ vertices indexed by uint32')
    if (faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in 'iu'
            or (len(faces) and (faces.min() < 0 or faces.max() >= len(vertices)))):
        raise ValueError('Expected native triangles with valid vertex indices')
    with np.errstate(over='ignore', invalid='ignore'):
        vertices = vertices.astype(np.float32, copy=False)
    if not np.isfinite(vertices).all():
        raise ValueError('Expected finite binary32 XYZ vertices')
    empty = np.empty(0, dtype=np.intp)
    if not len(faces):
        return empty, empty.copy()

    edge_start = faces.ravel()
    edge_end = faces[:, [1, 2, 0]].ravel()
    raw_keys, raw_slots, incidence = np.unique(native_edge_keys(edge_start, edge_end),
                                               return_index=True, return_counts=True)
    slots = raw_slots[incidence == 1]
    normals, valid = _normals(vertices, faces[slots // 3])
    slots, normals = slots[valid], normals[valid]
    if not len(slots):
        return empty, empty.copy()

    starts, ends = edge_start[slots], edge_end[slots]
    keys = _directed_keys(starts, ends)
    raw_count = len(slots)
    children = np.full((raw_count, 2), -1, dtype=np.intp)
    ambiguous = np.empty(0, dtype=np.uint64)
    first_new = 0
    for depth in range(_MAX_DEPTH + 1):
        all_nodes = np.arange(len(starts))
        older, newer = all_nodes[:first_new], all_nodes[first_new:]
        pairs = list(_midpoint_pairs(vertices, starts, ends, newer, all_nodes))
        if len(older):
            pairs.extend(_midpoint_pairs(vertices, starts, ends, older, newer))
        if not pairs:
            break
        pairs = np.concatenate(pairs)
        begin, end = starts[pairs[:, 0]], ends[pairs[:, 1]]
        directed = _directed_keys(begin, end)
        unique, first, counts = np.unique(directed, return_index=True, return_counts=True)
        already = _lookup(np.sort(keys), unique) >= 0
        ambiguous = np.union1d(ambiguous, unique[already | (counts > 1)])
        first = first[~already]
        if not len(first):
            break
        if depth == _MAX_DEPTH:
            # Alternative chains may remain unresolved beyond the format limit.
            return empty, empty.copy()
        first_new = len(starts)
        starts, ends = np.r_[starts, begin[first]], np.r_[ends, end[first]]
        children = np.concatenate((children, pairs[first]))
        keys = np.r_[keys, directed[first]]
    composite = np.arange(raw_count, len(starts))
    reverse = _directed_keys(ends[composite], starts[composite])
    raw_order = np.argsort(keys[:raw_count])
    matching = _lookup(keys[raw_order], reverse)
    root, coarse = composite[matching >= 0], raw_order[matching[matching >= 0]]
    bad = _lookup(ambiguous, keys) >= 0
    occupied = _lookup(raw_keys, native_edge_keys(starts, ends)) >= 0

    chains = []
    all_rows, all_leaves = [], []
    for node, long in zip(root.tolist(), coarse.tolist()):
        stack = [node]
        leaves = []
        valid = not (bad[node] or bad[long])
        while stack:
            current = stack.pop()
            valid &= not bad[current]
            if current < raw_count:
                leaves.append(current)
            else:
                valid &= current == node or not occupied[current]
                left, right = children[current]
                stack.extend((right, left))
        leaves = np.asarray(leaves, dtype=np.intp)
        # Opposite normals on the same plane indicate faces on the same side
        # of the edge with reversed winding, rather than a surface join.
        valid &= not np.any(normals[leaves] @ normals[long] < -1 + 8 * np.finfo(np.float32).eps)
        chains.append((long, leaves, valid))
        all_rows.append(long)
        all_leaves.extend(leaves)

    occurrences = np.bincount(all_rows + all_leaves, minlength=raw_count)
    longs, shorts = [], []
    for long, leaves, valid in sorted(chains, key=lambda chain: slots[chain[0]]):
        if valid and occurrences[long] == 1 and np.all(occurrences[leaves] == 1):
            longs.extend([slots[long]] * len(leaves))
            shorts.extend(slots[leaves])
    longs, shorts = np.asarray(longs, dtype=np.intp), np.asarray(shorts, dtype=np.intp)
    rejected = _overlapping_edges(vertices, raw_keys, edge_start, edge_end, longs, shorts)
    keep = ~np.isin(longs, rejected)
    return longs[keep], shorts[keep]
