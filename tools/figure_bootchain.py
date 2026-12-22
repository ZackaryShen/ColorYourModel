"""Find a compact knee across a cuff seam for review."""

import numpy as np

from figure_ankle import _section, connected


def _rings(tri, keys, center, axis, radius):
    offset = tri - center
    depth = offset @ axis
    lateral = np.linalg.norm(offset - depth[:, :, None]*axis, axis=2)
    near = lateral.mean(1) < 1.6*radius
    rings = []
    for height in (radius, 1.25*radius):
        ring = _section(tri, keys, depth, near, height, axis, keep_faces=True)
        if (ring is None or ring.parent_length < .95*ring.perimeter
                or not .7*radius < ring.radius < 1.3*radius
                or np.linalg.norm(ring.center - center - height*axis) > .25*radius):
            return None
        rings.append(ring.faces)
    return np.concatenate(rings)


def _cuff_masks(tri, keys, parent, owners, hinge, stop):
    center, lower, upper, r, s = hinge
    offset = tri - center
    lower_rings = _rings(tri, keys, center, lower, r)
    upper_rings = _rings(tri, keys, center, upper, s)
    if lower_rings is None or upper_rings is None:
        return None
    if not parent[lower_rings].all():
        return None
    neighbor = np.unique(owners[upper_rings])
    if len(neighbor) != 1 or (parent & (owners == neighbor[0])).any():
        return None

    down = offset @ lower
    up = offset @ upper
    divider = lower-upper
    side = offset @ (divider / np.linalg.norm(divider))
    # Keep the joint inside a compact volume and stop within one shaft radius
    # in either direction. A wider joint cap can take the start of the calf.
    knee = ((np.linalg.norm(offset, axis=2).max(1) < 1.35*(r+s)/2)
            & (down.max(1) < r) & (up.max(1) < s))
    lateral = np.linalg.norm(offset - down[:, :, None]*lower, axis=2)
    bridge = (parent & (down.min(1) > 0) & (down.max(1) < stop)
              & (side.min(1) > 0) & (lateral.max(1) < 1.45*r))
    shin = bridge & (down.min(1) > r) & (side.min(1) > .35*r)
    return neighbor[0], knee, shin, bridge


def boot_regions(xyz, f, ids, region_ids, hinges, stops, labels):
    """Require a single neighboring upper shaft and a continuous surface through the cuff."""
    from figure_flexion import _core_ids, _spans_bend

    if not len(ids) or len(np.unique(labels[ids])) != 1:
        return None
    region = f[region_ids].astype(np.int64)
    tri = xyz[region]
    edges = np.sort(region[:, [[0, 1], [1, 2], [2, 0]]], axis=2)
    keys = edges[:, :, 0]*len(xyz) + edges[:, :, 1]
    owners = labels[region_ids]
    parent = np.isin(region_ids, ids)

    fits = [_cuff_masks(tri, keys, parent, owners, h, stop)
            for h, stop in zip(hinges, stops)]
    if any(fit is None for fit in fits) or fits[0][0] != fits[1][0]:
        return None
    knee, shin, bridge = np.logical_and.reduce([fit[1:] for fit in fits])
    additional = knee & (owners == fits[0][0])
    knee_side = knee & parent
    if (knee & ~(knee_side | additional)).any() or (knee & shin).any():
        return None

    center, lower, upper, r, s = hinges[0]
    # Only the boot side can borrow connectivity through the single
    # neighboring label. The upper cap and shin must stand on their own.
    for mask, minimum in ((knee_side, .25*np.pi*r*r), (additional, .25*np.pi*s*s),
                          (shin, 2*np.pi*r*r)):
        if not mask.any():
            return None
        core = _core_ids(f, region_ids, tri, mask, len(xyz), minimum, joined_at_cuff=mask is knee_side)
        if not core:
            return None
        mask[:] = np.isin(region_ids, core)
    knee = knee_side | additional
    if not _spans_bend(tri[knee], center, lower, upper):
        return None

    scope = np.zeros(len(f), bool)
    # The intervening gap can contain cuff faces. Use only its connected
    # component touching the knee to certify the path to the shin.
    scope[region_ids[knee]] = True
    if not connected(f, scope, len(xyz)):
        return None
    passage = _core_ids(f, region_ids, tri, knee | bridge, len(xyz), 0)
    if not np.isin(region_ids[knee | shin], passage).all():
        return None
    return dict(center=center.tolist(), kneeSide=region_ids[knee_side].tolist(),
                shin=region_ids[shin].tolist(), additionalKnee=region_ids[additional].tolist(),
                status='review')
