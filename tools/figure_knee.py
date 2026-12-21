"""Locate a possible bend beyond a measured shin. Inspection only."""

import numpy as np

from figure_ankle import _intersections, _section


def _bend(tri, keys, heights, axis, radius, pitch):
    # Follow a continuous tube from the ankle. The first missing ring can
    # also mean an occluder or a label boundary, so check the outgoing arc.
    samples = []
    belongs = np.ones(len(tri), bool)
    # Bound the scan even if a tiny decorative ring passed the ankle test.
    for h in np.arange(radius, min(heights.max(), 140*pitch), pitch):
        ring = _section(tri, keys, heights, belongs, h, axis)
        if ring is None:
            break
        samples.append(ring.center)
    else:
        return None
    if len(samples) < 2 or (len(samples)-1)*pitch < 3*radius:
        return None
    incoming = samples[-1] - samples[0]
    incoming /= np.linalg.norm(incoming)
    # A bend should displace the surface center by at least one ankle
    # radius over three radii of travel, with consistent deflection.
    offsets = []
    for step in (2, 3):
        d = heights - (h + step * radius)
        hit = (d.min(1) <= 0) & (d.max(1) > 0)
        if not hit.any():
            return None
        arc, _ = _intersections(tri[hit], d[hit])
        length = np.linalg.norm(arc[:, 1] - arc[:, 0], axis=1)
        if length.sum() < np.pi * radius:
            return None
        delta = np.average(arc.mean(1), axis=0, weights=length) - samples[-1]
        offsets.append(delta - (delta @ incoming) * incoming)
    if np.linalg.norm(offsets[1]) < radius or offsets[0] @ offsets[1] <= 0:
        return None
    return float(h - pitch/2)


def knee_review(v, f, selected, ankle):
    """Return disjoint diagnostic face sets. No anatomical claim at an open seam."""
    ids = np.flatnonzero(selected)
    if not len(ids) or not ankle.get('terminals'):
        return None
    axis, radius = np.asarray(ankle['axis']), ankle['radius']
    if not np.isfinite(radius) or radius <= 0:
        return None
    local = f[ids].astype(np.int64)
    tri = v[local].astype(float)
    heights = (tri - ankle['center']) @ axis
    edges = np.sort(local[:, [[0, 1], [1, 2], [2, 0]]], axis=2)
    keys = edges[:, :, 0] * len(v) + edges[:, :, 1]
    # Reject a transition that moves by more than the coarser sampling
    # interval. Keep a one-radius uncertainty band on either side.
    cuts = [_bend(tri, keys, heights, axis, radius, radius/n) for n in (2, 4)]
    if None in cuts or abs(cuts[0] - cuts[1]) > radius/2:
        return None
    below = heights.max(1) < min(cuts) - radius
    above = heights.min(1) > max(cuts) + radius
    if not below.any() or not above.any():
        return None
    return dict(status='review', offsets=cuts, radius=radius, shin=ids[below].tolist(),
                kneeSide=ids[above].tolist(), transition=ids[~(below | above)].tolist())
