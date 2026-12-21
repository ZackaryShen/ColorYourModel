"""Trace a lower shaft through the asymmetric flare of a folded shoe."""

import numpy as np

from figure_ankle import _intersections, _section


def _sections(tri, origin, axis, radius):
    local = (tri - origin) / radius
    depth = local @ axis
    radial = local.mean(1) - depth.mean(1)[:, None] * axis
    return local, depth, np.linalg.norm(radial, axis=1) < 1.7


def _local_axis(nearby, keys, hinge):
    center, lower, upper, radius, _ = hinge
    local, depth, near = _sections(nearby, center, lower, radius)
    # Refit on the proximal shaft, where the folded shoe cannot pull the
    # estimated axis towards its own center.
    rings = [_section(local, keys, depth, near, h, lower)
             for h in np.linspace(.95, 1.65, 8)]
    # A tightly bent upper leg can occlude the first section only.
    if rings[0] is None:
        rings = rings[1:]
    if any(ring is None or ring.parent_length < .9 * ring.perimeter for ring in rings):
        return None

    centers = np.array([ring.center for ring in rings])
    origin = centers.mean(0)
    _, _, basis = np.linalg.svd(centers - origin, full_matrices=False)
    lower_axis = basis[0] * np.sign(basis[0] @ lower)
    residual = np.linalg.norm(np.cross(centers - origin, lower_axis), axis=1)
    if lower_axis @ lower < .9 or residual.max() > .05:
        return None

    a, b = np.linalg.lstsq(np.column_stack((lower_axis, -upper)), -origin, rcond=None)[0]
    pivot = (origin + a * lower_axis + b * upper) / 2
    if np.linalg.norm(pivot) > 1:
        return None
    return center + radius * pivot, lower_axis, radius * np.median([ring.radius for ring in rings])


def _refine_axis(nearby, keys, hinge):
    # A full step can swing the sampling band from the cuff onto the knee.
    # Halve each correction and require convergence within five iterations.
    center, lower, upper, radius, width = hinge
    for _ in range(5):
        update = _local_axis(nearby, keys, (center, lower, upper, radius, width))
        if update is None:
            return None
        pivot, axis, measured = update
        shift = np.linalg.norm(pivot-center) / radius
        turn = np.linalg.norm(axis-lower)
        center = (center+pivot)/2
        lower = (lower+axis) / np.linalg.norm(lower+axis)
        if shift < .01 and turn < .01:
            break
    if (shift > .1 or turn > .05 or np.linalg.norm(center-hinge[0]) > radius
            or lower @ hinge[1] < .9 or not -.9 < lower @ upper < .5):
        return None
    return (center, lower, upper, radius, width), measured


def _ray_profile(segments, rays):
    # Each ray must hit the observed loop exactly once in its forward direction.
    # A concave, folded-back outline can cease to satisfy this assumption.
    start, end = segments.transpose(1, 0, 2)
    side_a = start[:, None, 0] * rays[:, 1] - start[:, None, 1] * rays[:, 0]
    side_b = end[:, None, 0] * rays[:, 1] - end[:, None, 1] * rays[:, 0]
    segment, ray = np.where((side_a <= 0) != (side_b <= 0))
    a, b = side_a[segment, ray], side_b[segment, ray]
    hit = start[segment] + (a / (a - b))[:, None] * (end[segment] - start[segment])
    radius = (hit * rays[ray]).sum(1)
    forward = radius > 0
    if np.any(np.bincount(ray[forward], minlength=len(rays)) != 1):
        return None
    result = np.empty(len(rays))
    result[ray[forward]] = radius[forward]
    return result


def _trace_shin(tri, nearby, keys, ankle, hinge, phase):
    center, axis, upper, radius, _ = hinge
    across = upper - (upper @ axis) * axis
    across /= np.linalg.norm(across)
    frame = np.column_stack((across, np.cross(axis, across)))
    angles = 2 * np.pi * (np.arange(24) + phase) / 24
    rays = np.column_stack((np.cos(angles), np.sin(angles)))

    local, depth, near = _sections(nearby, center, axis, radius)
    step = .075
    limit = min(4., (ankle - center) @ axis / radius + .55)
    heights = np.arange(1.05, limit, step)
    profiles = []
    for height in heights:
        ring = _section(local, keys, depth, near, height, axis, keep_faces=True)
        if ring is None or ring.parent_length < .9 * ring.perimeter:
            break
        faces = ring.faces
        segments, _ = _intersections(local[faces], depth[faces] - height)
        profile = _ray_profile(segments @ frame, rays)
        if profile is None:
            break
        profiles.append(profile)

    # Fit the proximal taper separately along each ray, spanning just under
    # half a radius. Require a radius of observed surface beyond the fit.
    train = 7
    if len(profiles) < train + int(1 / step):
        return None
    design = np.column_stack((heights[:len(profiles)], np.ones(len(profiles))))
    taper = np.linalg.lstsq(design[:train], profiles[:train], rcond=None)[0]
    error = np.array(profiles) - design @ taper
    if np.max(np.abs(error[:train])) > .07:
        return None

    # Stop after consecutive departures from the shaft profile. Outward
    # expansion is stronger evidence of a fold than narrowing.
    valid = (error < .07) & (error > -.14)
    departure = ~valid[:-1] & ~valid[1:]
    departure[:train] = False
    stop = np.where(departure.any(0), departure.argmax(0), len(profiles) - 1)
    expanded = departure.any(0) & (error[stop, np.arange(len(rays))] > .07)
    cuts = heights[stop] - 3 * step
    if expanded.sum() < len(rays) / 4 or np.ptp(np.quantile(cuts, [.25, .75])) < .3:
        return None
    first = expanded & (cuts <= np.median(cuts[expanded]))
    direction = frame @ rays[first].mean(0)
    if np.linalg.norm(direction) < .6:
        return None

    # Limit the exposed side to the neighborhood of the first flare even
    # when it still fits the taper. Erode triangles crossing the cut.
    cuts = np.minimum(cuts, np.quantile(cuts[expanded], .25) + 1.4)
    offset = (tri - center) / radius
    radial = offset @ frame
    azimuth = np.arctan2(radial[:, :, 1], radial[:, :, 0])
    samples = azimuth * len(cuts) / (2 * np.pi) - phase
    boundary = np.interp(samples, np.arange(len(cuts)), cuts, period=len(cuts))
    z = offset @ axis
    mask = ((z.min(1) > 1.1) & (z < boundary).all(1)
            & (np.linalg.norm(radial, axis=2).max(1) < 1.45))
    return mask, direction / np.linalg.norm(direction)


def fold_regions(xyz, f, ids, tri, nearby, keys, points, hinges):
    """Return conservative knee and shin cores from the selected parent."""
    from figure_flexion import _core_ids, _cores, _spans_bend

    fits = [_refine_axis(nearby, keys, hinge) for hinge in hinges]
    if any(fit is None for fit in fits):
        return None
    hinges, radii = zip(*fits)
    center, lower, upper, radius, _ = hinges[0]
    # Use the measured proximal radius for surface area. A shoe flare
    # inflates the initial distal estimate used for the search window.
    if min(radii) < .8 * radius or max(radii) > 1.2 * radius:
        return None
    radius = max(radii)
    if np.linalg.norm(center-hinges[1][0]) > .1*radius or lower @ hinges[1][1] < .995:
        return None
    traces = [_trace_shin(tri, nearby, keys, points[2], hinge, phase)
              for hinge, phase in zip(hinges, (0, .5))]
    if any(trace is None for trace in traces) or traces[0][1] @ traces[1][1] < .8:
        return None
    knee = np.logical_and.reduce([_cores(tri, *hinge, 0)[0] for hinge in hinges])
    shin = traces[0][0] & traces[1][0] & ~knee
    if not knee.any() or not shin.any():
        return None

    knee_ids = _core_ids(f, ids, tri, knee, len(xyz), np.pi * radius**2 / 2)
    shin_ids = _core_ids(f, ids, tri, shin, len(xyz), 2 * np.pi * radius**2)
    if not knee_ids or not shin_ids:
        return None
    if not _spans_bend(xyz[f[knee_ids]], center, lower, upper):
        return None
    return dict(center=center.tolist(), kneeSide=knee_ids, shin=shin_ids, status='review')
