"""Compare geodesic paths to the shoulders and pelvis of a posed mesh."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

from figure_joints import _boundary_pairs


ROOT_RADIUS_RATIO = .45


def _proximal_start(local, previous, start):
    """Both initial edges must stay on the proximal side of the seam."""
    for _ in range(2):
        following = previous[start]
        if following < 0 or not ((local == start).any(1) & (local == following).any(1)).any():
            return False
        start = following
    return True


def root_paths(v, f, trunk, tips, upstream, *, check_leg=False):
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
    fields = {}
    extended_shoulder = False
    for kind, center in zip(('arm', 'leg'), spine):
        # Nonoverlapping shoulder and pelvic neighborhoods, leaving a gap
        # of one tenth of the spine between the two sets of source vertices.
        radial = np.linalg.norm(v-center, axis=1)
        sources = np.flatnonzero(radial <= ROOT_RADIUS_RATIO*length)
        if check_leg and kind == 'arm' and not len(sources):
            # A thick torso can enclose the shoulder search sphere. Test
            # against every closer-than-midpoint shoulder candidate, making
            # the leg win against a shorter competing path. Never infer an arm.
            sources = np.flatnonzero(radial < length/2)
            extended_shoulder = True
        if not len(sources):
            return {}
        distance, previous, _ = dijkstra(graph, directed=False, indices=sources,
                                         min_only=True, return_predecessors=True)
        fields[kind] = distance, previous
    result = {}
    for key, ids in starts.items():
        ends = {kind: int(ids[dist[ids].argmin()]) for kind, (dist, _) in fields.items()}
        distances = {kind: float(dist[ends[kind]]) for kind, (dist, _) in fields.items()}
        winner, other = sorted(distances, key=distances.get)
        if extended_shoulder and winner != 'leg':
            continue
        if not np.isfinite(distances[other]) or distances[winner] <= 0:
            continue
        margin = (distances[other] - distances[winner]) / length
        start = ends[winner]
        local = f[upstream[key]]
        previous = fields[winner][1]
        if not _proximal_start(local, previous, start):
            continue
        opposed = fields[other][1]
        if not _proximal_start(local, opposed, ends[other]):
            # A losing shortcut at a contact can hide a valid comparison
            # from the winning vertex. Keep the shorter distance as a
            # conservative bound. Never rescue the winner or increase its margin.
            if margin < 1/3 or not _proximal_start(local, opposed, start):
                continue
        path = [start]
        while previous[path[-1]] >= 0:
            path.append(int(previous[path[-1]]))
        # Small differences are unstable under coarse trunk localization.
        # This is a challenge to local naming, never a cut or a vote by itself.
        surface = v[np.unique(f[tips[key]])].astype(float)
        mid = (surface.min(0) + surface.max(0)) / 2
        radius = np.linalg.norm(surface-mid, axis=1).max()
        result[key] = dict(center=mid.tolist(), radius=float(radius),
                           kind=winner if margin >= 1/3 else None, margin=margin,
                           distances=distances, path=path)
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
