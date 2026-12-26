"""Bound a color cut by native surface distance, never by a screen rectangle."""

import numpy as np


def accent_colors(selection, obs, accepted):
    """Use a minority paint accent; never merge two different neutral colors."""
    hits = np.bincount(obs.colors[selection], weights=obs.samples[selection], minlength=max(accepted) + 1)
    if hits[accepted].sum() <= hits.sum() / 2:
        return accepted
    hits[accepted] = 0
    return [int(hits.argmax())]


def scaled_area(v, f, scale):
    area = np.empty(len(f))
    for start in range(0, len(f), 65536):
        ids = slice(start, start + 65536)
        a, b, c = v[f[ids]].transpose(1, 0, 2)
        area[ids] = np.linalg.norm(np.cross(b - a, c - a), axis=1) * (0.5 * scale**2)
    return area


def neighborhood(v, f, pairs, selection, seeds, scale, area, limit):
    """Walk the manifold dual. A partial search is never submitted to the solver."""
    frontier = np.flatnonzero(seeds & selection & (area > 0))
    if not 0 < len(frontier) <= limit:
        return None
    a, b = pairs
    adjacent = np.full(3 * len(f), -1, np.int32)
    adjacent[a] = b // 3
    adjacent[b] = a // 3
    adjacent = adjacent.reshape(-1, 3)
    distance = np.full(len(f), np.inf)
    distance[frontier] = 0
    size = len(frontier)
    # Stop beyond the widest supported strip (0.7/0.1 px) plus two
    # samples for checking that no cut relied on the search boundary.
    radius = 9.0
    work = 12 * limit
    for _ in range(128):
        work -= len(frontier)
        if work < 0:
            return None
        other = adjacent[frontier]
        possible = (
            (other >= 0) & selection[other] & (area[other] > 0) & (distance[other] > distance[frontier, None])
        )
        i, edges = np.nonzero(possible)
        x, y = frontier[i], other[i, edges]
        arc = v[f[x, edges]] - v[f[x, (edges + 1) % 3]]
        length = np.linalg.norm(arc, axis=1) * scale
        # The sum of the two triangle heights divided by three is the
        # perpendicular distance between unfolded face centroids.
        cost = 2 * (area[x] + area[y]) / (3 * np.maximum(length, 1.0e-15))
        trial = distance[x] + cost
        take = (trial < distance[y]) & (trial <= radius) & (length > 0)
        if not take.any():
            break
        frontier = np.unique(y[take])
        size += int(np.count_nonzero(~np.isfinite(distance[frontier])))
        if size > limit:
            return None
        np.minimum.at(distance, y[take], trial[take])
    else:
        return None
    inside = np.isfinite(distance)
    neighbors = adjacent[inside]
    crossing = (neighbors >= 0) & selection[neighbors] & ~inside[neighbors]
    return inside, crossing.any(axis=1)
