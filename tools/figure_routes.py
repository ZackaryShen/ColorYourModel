"""Compare geodesic paths to the shoulders and pelvis of a posed mesh."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

from figure_joints import _boundary_pairs


ROOT_RADIUS_RATIO = .45


def root_paths(v, f, trunk, tips, upstream):
    """Compare both torso attachments, without walking through a highlighted hand or foot."""
    if trunk is None or not upstream:
        return {}
    spine = np.asarray(trunk)
    length = float(np.linalg.norm(spine[0]-spine[1]))
    if not length:
        return {}
    starts = {}
    for key, mask in upstream.items():
        seam, pairs = _boundary_pairs(f, tips[key], len(v))
        ids = np.unique(seam[mask[pairs[:, 1]]])
        if len(ids):
            starts[key] = ids
    if not starts:
        return {}
    blocked = np.logical_or.reduce([tips[k] for k in upstream])
    edges = f[~blocked][:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2)
    # A shared triangle edge is one step, even if tessellation repeats it.
    lo, hi = np.sort(edges, axis=1).T
    a, b = np.divmod(np.unique(lo.astype(np.int64)*len(v) + hi), len(v))
    weights = np.linalg.norm(v[a]-v[b], axis=1)
    graph = coo_matrix((weights, (a, b)), shape=(len(v), len(v))).tocsr()
    trails = {k: {} for k in upstream}
    for kind, center in zip(('arm', 'leg'), spine):
        # Nonoverlapping shoulder and pelvic neighborhoods, leaving a gap
        # of one tenth of the spine between the two sets of source vertices.
        sources = np.flatnonzero(np.linalg.norm(v-center, axis=1) <= ROOT_RADIUS_RATIO*length)
        if not len(sources):
            return {}
        distance, previous, _ = dijkstra(graph, directed=False, indices=sources,
                                         min_only=True, return_predecessors=True)
        for key, ids in starts.items():
            end = int(ids[distance[ids].argmin()])
            if not np.isfinite(distance[end]) or distance[end] <= 0:
                continue
            path = [end]
            while previous[path[-1]] >= 0:
                path.append(int(previous[path[-1]]))
            # A supported palm can touch a knee right at the wrist. Reject
            # shortcuts that immediately leave the proximal side of the cut.
            if len(path) < 3:
                continue
            local = f[upstream[key]]
            if not all(((local == i).any(1) & (local == j).any(1)).any()
                       for i, j in zip(path[:2], path[1:3])):
                continue
            trails[key][kind] = dict(length=float(distance[end]), path=path)
    result = {}
    for key, routes in trails.items():
        if len(routes) != 2:
            continue
        winner, other = sorted(routes, key=lambda k: routes[k]['length'])
        margin = (routes[other]['length'] - routes[winner]['length']) / length
        # Small differences are unstable under coarse trunk localization.
        # This is a challenge to local naming, never a cut or a vote by itself.
        surface = v[np.unique(f[tips[key]])].astype(float)
        mid = (surface.min(0) + surface.max(0)) / 2
        radius = np.linalg.norm(surface-mid, axis=1).max()
        result[key] = dict(center=mid.tolist(), radius=float(radius),
                           kind=winner if margin >= 1/3 else None, margin=margin,
                           distances={k: row['length'] for k, row in routes.items()},
                           path=routes[winner]['path'])
    return result


def separate(a, b):
    """Two anchors need disjoint terminal bounds as well as distinct paths."""
    return (np.linalg.norm(np.asarray(a['center']) - b['center']) > a['radius'] + b['radius']
            and set(a['path']).isdisjoint(b['path']))


def same_branch(left, right):
    """Branch indices and camera assignments are local to one pose fit."""
    fit = left['inputs'].get('poseFit')
    a, b = left.get('branch'), right.get('branch')
    return bool(a and b and fit and fit == right['inputs'].get('poseFit') and (
        a['index'] == b['index'] or not set(a['sources'].items()).isdisjoint(b['sources'].items())))
