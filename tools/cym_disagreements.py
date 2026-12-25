"""Rank named geometric disagreements between previews on one native mesh."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import min_weight_full_bipartite_matching

from cym_peer import Peer
from cym_regions import _integer, _label


def _parent_indices(labels, names):
    ids = np.array(sorted(_label(label) for label, name in names.items()
                          if label and isinstance(name, str) and name.strip()), dtype=np.uint32)
    if not len(ids):
        return ids, np.zeros(len(labels), dtype=np.intp)

    indices = np.searchsorted(ids, labels)
    np.minimum(indices, len(ids) - 1, out=indices)
    return ids, np.where(ids[indices] == labels, indices + 1, 0)


def _native_order(labels, first_faces):
    _, inverse = np.unique(labels, return_inverse=True)
    first = np.full(int(inverse.max()) + 1, np.iinfo(np.intp).max)
    np.minimum.at(first, inverse, first_faces)
    ranks = np.empty_like(first)
    ranks[first.argsort()] = np.arange(len(first))
    return ranks[inverse], len(first)


def _maximum_overlap(parents, alternatives, areas, first_faces):
    # Native face order gives the solver stable geometry-based inputs on ties.
    rows, row_count = _native_order(parents, first_faces)
    cols, col_count = _native_order(alternatives, first_faces)
    if row_count == col_count == len(areas):
        return np.ones(len(areas), dtype=bool)

    # A private dummy column lets each parent go unmatched. Keep the dummy
    # weight effectively zero yet explicit, since sparse matching omits zeros.
    dummy = np.arange(row_count)
    weights = np.r_[areas, np.full(row_count, -np.finfo(float).smallest_subnormal)]
    graph = coo_matrix((weights, (np.r_[rows, dummy], np.r_[cols, col_count + dummy])),
                       shape=(row_count, col_count + row_count)).tocsr()
    _, matched_cols = min_weight_full_bipartite_matching(graph, maximize=True)
    return matched_cols[rows] == cols


def _focus(centers, areas, faces):
    faces = faces[areas[faces] > 0]
    points = centers[faces]
    if not np.isfinite(points).all():
        raise ValueError('The mesh must have finite face centroids')
    weights = areas[faces]
    target = (points * (weights / weights.sum())[:, None]).sum(axis=0)
    nearest = np.argmin(np.hypot.reduce(points - target, axis=1))
    return points[nearest].tolist(), int(faces[nearest])


def rank_disagreements(regions, names, peer, limit=6, *, order='area'):
    """Return named intersections outside the maximum-area one-to-one assignment.

    Areas use native triangles. A positive-area intersection counts all its
    native faces, but its focus is the positive-area face nearest the area centroid.
    Crossing order favors intersections that occupy a smaller share of both regions.
    """
    if not isinstance(limit, (int, np.integer)):
        raise ValueError('Expected limit to be an integer')
    limit = _integer(limit, 'limit')
    if not 1 <= limit <= 12:
        raise ValueError('Expected limit between 1 and 12')
    if not isinstance(order, str) or order not in ('area', 'crossing'):
        raise ValueError("Expected order 'area' or 'crossing'")
    if not isinstance(peer, Peer) or regions is not peer._regions:
        raise ValueError('The current regions must belong to the peer preview mesh')

    centers, areas = regions._geometry()
    total = float(areas.sum())
    if not np.isfinite(total):
        raise ValueError('The mesh must have finite surface area')

    parent_ids, current = _parent_indices(regions.labels, names)
    peer_indices = peer._indices
    parent_named = current != 0
    peer_named = peer_indices != 0
    result = {
        'totalArea': total,
        'disputedArea': 0.0,
        'oneUnnamedArea': float(areas[parent_named ^ peer_named].sum()),
        'bothUnnamedArea': float(areas[~(parent_named | peer_named)].sum()),
        'count': 0,
        'items': [],
    }
    faces = np.flatnonzero(parent_named & peer_named)
    if not total or not len(faces):
        return result

    # Group only observed, named pairs. Neither raw IDs nor the Cartesian
    # product of named IDs determines the size of an allocation.
    keys = (current[faces].astype(np.uint64) << 32) | peer_indices[faces].astype(np.uint64)
    pairs, first, groups, counts = np.unique(
        keys, return_index=True, return_inverse=True, return_counts=True)
    pair_areas = np.bincount(groups, weights=areas[faces])
    positive = np.flatnonzero(pair_areas > 0)
    if not len(positive):
        return result

    parents = (pairs >> 32).astype(np.intp)
    alternatives = (pairs & 0xffffffff).astype(np.intp)
    matched = _maximum_overlap(parents[positive], alternatives[positive],
                               pair_areas[positive], first[positive])
    disputed = positive[~matched]
    result['count'] = len(disputed)
    result['disputedArea'] = float(pair_areas[disputed].sum())
    if not len(disputed):
        return result

    parent_areas = np.bincount(current, weights=areas)
    peer_areas = np.bincount(peer_indices, weights=areas)
    parent_counts = np.bincount(current)
    peer_names = peer.names
    disputed_areas = pair_areas[disputed]
    parent_fractions = np.clip(disputed_areas / parent_areas[parents[disputed]], 0., 1.)
    peer_fractions = np.clip(disputed_areas / peer_areas[alternatives[disputed]], 0., 1.)
    priorities = disputed_areas * (1 - np.maximum(parent_fractions, peer_fractions))
    sort_keys = (first[disputed], -disputed_areas)
    if order == 'crossing':
        sort_keys += (-priorities,)
    for i in np.lexsort(sort_keys)[:limit]:
        pair = disputed[i]
        parent, alternative = parents[pair], alternatives[pair]
        parent_id = int(parent_ids[parent - 1])
        peer_id = peer._ordered_ids[alternative - 1]
        area = float(pair_areas[pair])
        focus, focus_face = _focus(centers, areas, faces[groups == pair])
        result['items'].append({
            'parent': parent_id,
            'peer': peer_id,
            'parentName': names[parent_id],
            'peerName': peer_names[peer_id],
            'area': area,
            'faceCount': int(counts[pair]),
            'parentFraction': float(parent_fractions[i]),
            'peerFraction': float(peer_fractions[i]),
            'crossingPriority': float(priorities[i]),
            'hasRemainder': bool(parent_counts[parent] > counts[pair]),
            'focus': focus,
            'focusFace': focus_face,
        })
    return result
