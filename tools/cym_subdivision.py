"""Propose names for thin unassigned strips at nonconforming 3MF subdivisions."""
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components, dijkstra

from cym_patch import native_manifold_edges
from cym_surface import _face_geometry


# The graph walks from edge midpoints into unassigned faces. Limit growth to
# two typical named triangle widths and require a 15% lead over the runner-up.
_MAX_WIDTHS = 2.
_MARGIN = 1.15
_MAX_GROWTH = .05
# Reject hard folds and make a 30° turn roughly three times as costly as flat.
_FOLD_COSINE = np.cos(np.deg2rad(65.))
_CREASE = 16.


def _compete(rows, cols, cost, count, groups, limit):
    """Named sources have outgoing edges only. Collapse duplicate arcs by minimum."""
    order = np.lexsort((cost, cols, rows))
    rows, cols = rows[order], cols[order]
    keep = np.r_[True, (rows[1:] != rows[:-1]) | (cols[1:] != cols[:-1])]
    graph = coo_matrix((cost[order[keep]], (rows[keep], cols[keep])),
                       shape=(count + groups,) * 2).tocsr()
    best, second = np.full((2, count), np.inf)
    winner = np.full(count, -1, dtype=np.intp)
    for group in range(groups):
        current = dijkstra(graph, indices=count + group, limit=limit * _MARGIN)[:count]
        closer = current < best
        second = np.where(closer, best, np.minimum(second, current))
        winner[closer] = group
        best = np.minimum(best, current)
    winner[(best > limit) | (second <= best * _MARGIN)] = -1
    return winner


def subdivision_fill(regions, names, links, targets=None):
    """Resolve only closed, positive, unnamed components on verified subdivision chains."""
    if targets is not None:
        from cym_regions import _label
        targets = [_label(key) for key in targets]
        if (not targets or len(set(targets)) != len(targets)
                or not all(t and t in names for t in targets)):
            raise ValueError('Specify distinct named positive targets')
    labels = regions.labels
    native = regions._faces
    long, short = links
    named = np.isin(labels, list(names)) & (labels > 0)
    unknown = (labels > 0) & ~named
    ids = np.flatnonzero(unknown)
    stats = dict(longEdges=len(np.unique(long)), shortEdges=len(short),
                 unnamedFaces=len(ids), selectedFaces=0, selectedArea=0., byTarget={})
    if not len(ids) or not len(long) or not named.any():
        return {}, stats

    a, b = native_manifold_edges(native)
    covered = np.zeros(native.size, bool)
    for slots in (a, b, long, short):
        covered[slots] = True
    i, j, slot = np.r_[a, long] // 3, np.r_[b, short] // 3, np.r_[b, short]
    touch = unknown[i] | unknown[j]
    i, j, slot = i[touch], j[touch], slot[touch]
    uid = np.full(len(labels), -1, dtype=np.intp)
    uid[ids] = np.arange(len(ids))
    centers, area = regions._geometry()
    vertices = regions._vertices
    used, ix = np.unique(np.r_[i, j], return_inverse=True)
    normals, _ = _face_geometry(vertices, native[used])
    ni, nj = np.split(ix, 2)
    cosine = np.einsum('ij,ij->i', normals[ni], normals[nj])
    open_edge = (cosine >= _FOLD_COSINE) & (area[i] > 0) & (area[j] > 0)
    # Split at folds before checking which gaps actually touch a T-junction.
    inner = open_edge & unknown[i] & unknown[j]
    graph = coo_matrix((np.ones(inner.sum(), np.uint8), (uid[i[inner]], uid[j[inner]])),
                       shape=(len(ids),) * 2)
    count, part = connected_components(graph, directed=False)
    eligible = np.zeros(count, bool)
    on_chain = open_edge & np.isin(slot, short)
    stitched = np.r_[i[on_chain], j[on_chain]]
    eligible[part[uid[stitched[unknown[stitched]]]]] = True
    eligible[part[~covered.reshape(-1, 3)[ids].all(axis=1)]] = False
    adjacent = np.where(unknown[i], i, j)
    eligible[part[uid[adjacent[(labels[i] == 0) | (labels[j] == 0)]]]] = False
    if not eligible.any():
        return {}, stats
    live = open_edge & eligible[part[uid[adjacent]]]
    i, j, slot = i[live], j[live], slot[live]
    penalty = 1 + _CREASE * (1 - np.minimum(1., cosine[live]))
    # A coarse triangle can touch several children. Walk via each short edge.
    mid = (vertices[native[slot // 3, slot % 3]] +
           vertices[native[slot // 3, (slot % 3 + 1) % 3]]) / 2.
    inside = unknown[i] & unknown[j]
    src = np.where(unknown[i], j, i)[~inside]
    dst = np.where(unknown[i], i, j)[~inside]
    if not len(src):
        return {}, stats
    groups, codes = np.unique(labels[src], return_inverse=True)
    if len(groups) > 128:
        raise ValueError('Group labels first. At most 128 named neighbors are supported.')
    u, v = uid[i[inside]], uid[j[inside]]
    length = (np.linalg.norm(centers[i[inside]] - mid[inside], axis=1) +
              np.linalg.norm(centers[j[inside]] - mid[inside], axis=1)) * penalty[inside]
    start = np.linalg.norm(centers[dst] - mid[~inside], axis=1) * penalty[~inside]
    limit = _MAX_WIDTHS * np.sqrt(np.median(area[named & (area > 0)]))
    winner = _compete(np.r_[u, v, codes + len(ids)], np.r_[v, u, uid[dst]],
                      np.r_[length, length, start], len(ids), len(groups), limit)
    assignment = {}
    for code, target in enumerate(groups.tolist()):
        # Filter only after competition so omitted neighbors still veto bad fills.
        if targets is not None and target not in targets:
            continue
        moved = ids[winner == code]
        size = float(area[moved].sum())
        if not len(moved) or size > _MAX_GROWTH * area[labels == target].sum():
            continue
        assignment[target] = moved.tolist()
        stats['selectedFaces'] += len(moved)
        stats['selectedArea'] += size
        stats['byTarget'][target] = dict(faces=len(moved), area=size)
    return assignment, stats
