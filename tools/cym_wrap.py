"""Fit an existing raised paint detail to its foot on the native 3D surface."""

import numpy as np
from scipy.sparse.csgraph import connected_components, dijkstra

from cym_regions import _label
from cym_snap import _binary_cut, _graph, _rim_faces, _surface_edges
from cym_surface import _face_geometry


# Scale the collar by an equal-area disk. Favor a concave root over the
# convex crown. Keep the cut finite even for right-angle steps.
_RADIUS_FRACTION = .30
_FIDELITY = 1.35
_VALLEY_SCALE = np.deg2rad(18.)
_FOLD = np.deg2rad(25.)
_MIN_FOLD_SHARE = .15
_MIN_RETAINED = .80
_MAX_ADDITION = .80


def _protect_holes(i, j, original, area, hard):
    """Keep the core of real openings. Ignore isolated subpixel pinholes."""
    background = ~original
    inside = background[i] & background[j]
    _, part = connected_components(_graph(i[inside], j[inside], len(original)), directed=False)
    mass = np.bincount(part, weights=area)
    has_anchor = np.zeros(len(mass), bool)
    has_anchor[part[hard == 2]] = True
    # A closed patch large enough to be an inlay needs its own decision.
    preserve = ~has_anchor & (mass >= .005 * area[original].sum())
    hard[background & preserve[part]] = 2


def _collars(i, j, depth):
    """Independent surface neighborhoods, even for copies with the same label."""
    inside = np.isfinite(depth)
    links = inside[i] & inside[j]
    rank = np.cumsum(inside) - 1
    count, ids = connected_components(
        _graph(rank[i[links]], rank[j[links]], int(inside.sum())), directed=False)
    part = np.full(len(inside), count, np.intp)
    part[inside] = ids
    return part


def _keep_bridges(i, j, original, updated):
    """A protected tip cannot be left behind when trimming a narrow strip."""
    if not (original & ~updated).any():
        return

    def pieces(mask):
        joined = mask[i] & mask[j]
        return connected_components(_graph(i[joined], j[joined], len(mask)), directed=False)[1]

    old, new = pieces(original), pieces(updated)
    remain = original & updated
    low = np.full(len(old), len(old), np.intp)
    high = np.zeros(len(old), np.intp)
    np.minimum.at(low, old[remain], new[remain])
    np.maximum.at(high, old[remain], new[remain])
    updated[original & (low < high)[old]] = True


def _supported(part, i, j, original, updated, length, fold, cost, area, stats):
    """One strong fold cannot authorize erasing a distant inlay."""
    def perimeter(mask):
        cross = mask[i] ^ mask[j]
        ids = part[np.where(mask[i[cross]], i[cross], j[cross])]
        def total(weights):
            return np.bincount(ids, weights=weights[cross], minlength=count)
        return total(length), total(length * fold), total(cost)

    count = int(part.max()) + 1
    old, prev_root, prev_cost = perimeter(original)
    new, root, energy = perimeter(updated)
    supported = (new > 0) & (root >= _MIN_FOLD_SHARE * new) & (energy < prev_cost)
    if not supported.any():
        return None
    def mass(mask):
        return np.bincount(part[mask], weights=area[mask], minlength=count)
    size = mass(original)
    accepted = (supported & (mass(updated & ~original) <= _MAX_ADDITION * size)
                & (mass(original & ~updated) <= (1 - _MIN_RETAINED) * size))
    if not accepted.any():
        stats['reason'] = 'area_limit'
        return None
    stats.update(previousBoundary=float(old[accepted].sum()), proposedBoundary=float(new[accepted].sum()),
                 previousRoot=float(prev_root[accepted].sum()), proposedRoot=float(root[accepted].sum()))
    return accepted[part]


def _wrap_one(regions, donor, target, subdivision):
    labels = regions.labels
    ids = np.flatnonzero((labels == donor) | (labels == target))
    original = labels[ids] == target
    faces = regions._faces[ids]
    v = regions._vertices
    normals, area2 = _face_geometry(v, faces)
    area = area2 / 2
    mass = area[original].sum()
    stats = dict(selectedFaces=0, addedArea=0., returnedArea=0., reason='no_supported_fold')
    if not mass:
        return None, stats
    a, b, length, angle, required, _ = _surface_edges(
        regions, ids, faces, normals, area2, subdivision)
    i, j = a // 3, b // 3
    before = original[i] ^ original[j]
    if not before.any():
        return None, stats
    # Use the short segment's oriented edge on one-to-many joins.
    direction = v[faces[j, (b % 3 + 1) % 3]] - v[faces[j, b % 3]]
    turn = np.einsum('ij,ij->i', np.cross(normals[j], normals[i]), direction)
    valley = np.where(turn < 0, angle, 0.)
    fold = valley >= _FOLD
    if not fold.any():
        return None, stats
    width = _RADIUS_FRACTION * np.sqrt(mass / np.pi)
    centers = v[faces].mean(axis=1)
    distance = np.linalg.norm(centers[i] - centers[j], axis=1)
    # At a boundary the seed covers the whole triangle. A large cap fan
    # must not consume the search radius before reaching its first wall.
    slot = np.where(original[i[before]], b[before], a[before])
    into, edge = divmod(slot, 3)
    # Use the donor's whole base for altitude, even at a T-junction.
    base = v[faces[into, (edge + 1) % 3]] - v[faces[into, edge]]
    distance[before] = area2[into] / (3 * np.linalg.norm(base, axis=1))
    depth = dijkstra(_graph(i, j, len(ids), distance), indices=np.flatnonzero(original),
                     limit=width, min_only=True, directed=False)
    prior = _FIDELITY * area / width
    # At one scale (18 degrees) the variable part falls to 1/e. A small
    # length penalty still separates competing creases on jagged surfaces.
    cost = length * (.035 + .965 * np.exp(-np.square(valley / _VALLEY_SCALE)))
    owners = np.where(original, 1, 2).astype(np.uint8)
    hard = np.zeros(len(ids), np.uint8)
    interior = np.ones(len(ids), bool)
    interior[i[before]] = False
    interior[j[before]] = False
    part = _collars(i, j, depth)
    anchored = np.zeros(int(part.max()) + 1, bool)
    anchored[part[original & interior]] = True
    hard[original & (interior | ~anchored[part])] = 1
    hard[~original & ~np.isfinite(depth)] = 2
    rim = _rim_faces(a, b, required)
    hard[rim] = owners[rim]
    _protect_holes(i, j, original, area, hard)
    if not np.any(hard == 1) or not np.any(hard == 2):
        return None, stats

    active = (hard[i] == 0) | (hard[j] == 0)
    if not active.any():
        return None, stats
    nodes, reverse = np.unique(np.r_[i[active], j[active]], return_inverse=True)
    u, w = np.split(reverse, 2)
    side = _binary_cut(u, w, cost[active], prior[nodes], owners[nodes], hard[nodes])
    updated = original.copy()
    updated[nodes[side == 1]] = True
    updated[nodes[side == 2]] = False
    _keep_bridges(i, j, original, updated)
    keep = _supported(part, i, j, original, updated, length, fold, cost, area, stats)
    if keep is None:
        return None, stats
    gained, lost = keep & updated & ~original, keep & original & ~updated
    added, removed = area[gained].sum(), area[lost].sum()
    if added >= area[~original].sum():
        stats['reason'] = 'area_limit'
        return None, stats
    changed = np.flatnonzero(gained | lost)
    stats['_parts'] = (ids[changed], part[changed])
    stats.update(selectedFaces=int(gained.sum() + lost.sum()), addedArea=float(added),
                 returnedArea=float(removed), reason='supported')
    return (ids[gained], ids[lost]), stats


def wrap_relief(regions, names, donor, targets, subdivision=None, *, components=None):
    """Propose changes without touching input. Competing details cannot claim the same face."""
    donor = _label(donor)
    targets = [_label(t) for t in targets]
    selected = [donor, *targets]
    if (not 1 <= len(targets) <= 12 or len(set(selected)) != len(selected)
            or any(not t or not names.get(t) or not np.any(regions.labels == t) for t in selected)):
        raise ValueError('Use a positive named donor and 1-12 distinct named details')
    proposals, by_target = {}, {}
    coverage = np.zeros(len(regions.labels), np.uint8)
    for key in sorted(targets):
        patch, by_target[key] = _wrap_one(regions, donor, key, subdivision)
        parts = by_target[key].pop('_parts', None)
        if patch is not None:
            if components is not None:
                components[key] = parts
            proposals[key] = patch
            coverage[patch[0]] += 1

    transfers, returned = {}, []
    for key, (gained, lost) in proposals.items():
        if np.any(coverage[gained] > 1):
            if components is not None:
                components.pop(key, None)
            by_target[key].update(reason='competing_details', selectedFaces=0,
                                  addedArea=0., returnedArea=0.)
            continue
        if len(gained):
            transfers[key] = gained.tolist()
        returned.extend(lost.tolist())
    if returned:
        transfers[donor] = sorted(returned)
    elif sum(map(len, transfers.values())) == np.count_nonzero(regions.labels == donor):
        raise ValueError('A set of details cannot consume the whole donor')
    total = sum(map(len, transfers.values()))
    return transfers, dict(selectedFaces=total, byTarget=by_target)
