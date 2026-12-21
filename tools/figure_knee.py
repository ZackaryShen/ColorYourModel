"""Trace the shin from a measured ankle and review a possible knee."""

from dataclasses import dataclass

import numpy as np

from figure_ankle import _components, _intersections, _section


@dataclass
class ArcProfile:
    center: np.ndarray
    radius: float
    scatter: float


def _arc_profile(tri, keys, heights, height, axis, radius):
    hit = (heights.min(1) <= height) & (heights.max(1) > height)
    if not hit.any():
        return None
    arcs, crossings = _intersections(tri[hit], heights[hit] - height, keys[hit])
    _, indices = np.unique(crossings, return_inverse=True)
    edges = indices.reshape(-1, 2)
    groups = _components(edges, int(indices.max()) + 1)[edges[:, 0]]
    lengths = np.linalg.norm(arcs[:, 1] - arcs[:, 0], axis=1)
    support = np.bincount(groups, weights=lengths)
    group = support.argmax()
    keep = groups == group
    if support[group] < .8 * support.sum():
        return None
    weights = lengths[keep]
    if weights.sum() < np.pi * radius:
        return None

    # An open arc's centroid moves toward the surviving surface as it narrows.
    # Fit a circle, and reject ambiguous centers before extending the trace.
    midpoints = arcs[keep].mean(1)
    origin = np.average(midpoints, axis=0, weights=weights)
    basis = np.linalg.svd(axis.reshape(1, 3))[2][1:].T
    coords = ((midpoints - origin) @ basis) / radius
    root_weights = np.sqrt(weights / weights.sum())
    design = np.column_stack((2 * coords, np.ones(len(coords))))
    fit = np.linalg.lstsq(design * root_weights[:, None],
                          np.sum(coords**2, axis=1) * root_weights, rcond=None)[0]
    offsets = coords - fit[:2]
    distances = np.linalg.norm(offsets, axis=1)
    mean_radius = np.average(distances, weights=weights)
    angles = np.sort(np.arctan2(offsets[:, 1], offsets[:, 0]))
    gap = np.diff(np.r_[angles, angles[0] + 2*np.pi]).max()
    scatter = np.sqrt(np.average((distances - mean_radius)**2, weights=weights))
    # Require a majority of the estimated contour and reject a one-sided or
    # noncircular fit. All tolerances are relative to the ankle or fitted radius.
    if (mean_radius <= 0 or gap > 5*np.pi/6
            or weights.sum() < 1.1*np.pi*mean_radius*radius):
        return None
    return ArcProfile(origin + radius * (basis @ fit[:2]), mean_radius * radius,
                      scatter / mean_radius)


def _trace(tri, keys, heights, axis, radius, pitch):
    centers, stations = [], []
    belongs = np.ones(len(tri), bool)
    previous_radius = radius
    for height in np.arange(radius, min(heights.max(), 140*pitch), pitch):
        ring = _section(tri, keys, heights, belongs, height, axis)
        if ring is not None:
            center, width = ring.center, ring.radius
        else:
            # Establish a distal tube before allowing an incomplete contour.
            if not stations or stations[-1] - stations[0] < 2*radius:
                break
            arc = _arc_profile(tri, keys, heights, height, axis, radius)
            if arc is None or arc.scatter > .12:
                break
            center, width = arc.center, arc.radius
        if not .7 < width/previous_radius < 1.4:
            break
        if centers and np.linalg.norm(center - centers[-1]) > 2*pitch:
            break
        stations.append(height)
        centers.append(center)
        previous_radius = width
    return np.asarray(stations), np.asarray(centers)


def fit_bend(stations, centers, radius, *, minimum_degrees=25):
    """Fit a continuous hinge only if it improves on a smooth centerline."""
    if len(stations) < 3:
        return None
    x = (stations - stations[0]) / radius
    y = (centers - centers[0]) / radius
    design = np.column_stack((np.ones(len(x)), x))
    straight = np.linalg.lstsq(design, y, rcond=None)[0]
    straight_error = np.sum((design @ straight - y)**2)
    smooth = np.column_stack((design, x**2))
    parabola = np.linalg.lstsq(smooth, y, rcond=None)[0]
    smooth_error = np.sum((smooth @ parabola - y)**2)

    best = None
    for i in np.flatnonzero((x >= 2) & (x[-1] - x >= 2)):
        hinge = np.column_stack((design, np.maximum(0, x - x[i])))
        fit = np.linalg.lstsq(hinge, y, rcond=None)[0]
        error = np.sum((hinge @ fit - y)**2)
        if best is None or error < best[0]:
            best = error, fit, stations[i]
    if best is None:
        return None
    error, fit, station = best
    incoming, outgoing = fit[1], fit[1] + fit[2]
    alignment = (incoming @ outgoing) / (np.linalg.norm(incoming)*np.linalg.norm(outgoing))
    if (alignment < np.cos(np.deg2rad(minimum_degrees)) and error < .3*straight_error
            and error < .7*smooth_error and np.sqrt(error/len(x)) < .2):
        return station, incoming, outgoing
    return None


def _cap(tri, heights, center, axis, radius, pitch, end):
    # A broken ring locates a gap, not a knee. Follow the exposed surface
    # until it rolls from flaring out to facing along the shaft.
    span = heights.max() - end
    if not 2 * radius <= span <= 6 * radius:
        return None
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    areas = np.linalg.norm(normals, axis=1)
    # Orient the normals from the known distal tube. A waist has the
    # opposite slope sequence and must not masquerade as a convex cap.
    shaft = (heights.min(1) > 0) & (heights.max(1) < end/2)
    radial = tri[shaft].mean(1) - center
    radial -= (radial @ axis)[:, None] * axis
    winding = np.sign(np.sum(normals[shaft] * radial))
    axial = (normals @ axis) * winding
    stations = np.arange(end, heights.max(), pitch)
    centroids = heights.mean(1)
    slopes = []
    for h in stations:
        rows = (centroids >= h) & (centroids < h + pitch)
        support = areas[rows].sum()
        if support < radius * pitch:
            if heights.max() - h > pitch:
                return None
            break
        slopes.append(axial[rows].sum() / support)
    # At least a radius of slopes on either side of the crest. A weak
    # roll (< 10% axial component) or a flat tip does not mark a joint.
    n = round(radius / pitch)
    for i in range(n, len(slopes)-n+1):
        before = np.mean(slopes[i-n:i])
        after = np.mean(slopes[i:i+n])
        if before > -.1 or after < .1:
            continue
        if np.mean(slopes[:i]) > -.1 or np.mean(slopes[i:]) < .25:
            continue
        return float(stations[i])
    return None


def _profile(tri, keys, heights, axis, radius, pitch):
    stations, centers = _trace(tri, keys, heights, axis, radius, pitch)
    if len(stations) < 2 or stations[-1] - stations[0] < 3*radius:
        return None
    bend = fit_bend(stations, centers, radius)
    if bend is not None:
        return bend[0], stations[-1]

    # With no independent outgoing direction, keep only the extent of the
    # distal shaft. An unfinished bend or a disappearing section stays unknown.
    x = (stations - stations[0]) / radius
    y = (centers - centers[0]) / radius
    design = np.column_stack((np.ones(len(x)), x))
    distal = x <= 2
    lower = np.linalg.lstsq(design[distal], y[distal], rcond=None)[0]
    departure = np.flatnonzero((x > 2) & (np.linalg.norm(design @ lower - y, axis=1) > .75))
    end = stations[departure[0] - 1] if len(departure) else stations[-1]
    return None, end


def knee_review(v, f, selected, ankle):
    """Return disjoint diagnostic face sets anchored to the ankle measurement."""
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
    profiles = [_profile(tri, keys, heights, axis, radius, radius/n) for n in (2, 4)]
    if None in profiles:
        return None
    cuts, ends = zip(*profiles)
    if None not in cuts and abs(cuts[0] - cuts[1]) <= radius/2:
        return _partition(ids, heights, cuts, radius, min(ends), 'review')

    # An unstable cut still bounds the certain shin from above.
    ends = [min(cut, end) if cut is not None else end for cut, end in profiles]
    if all(cut is None for cut in cuts) and abs(ends[0] - ends[1]) <= radius/2:
        turns = [_cap(tri, heights, ankle['center'], axis, radius, radius/n, end)
                 for n, end in zip((2, 4), ends)]
        if None not in turns and abs(turns[0] - turns[1]) <= radius/2:
            return _partition(ids, heights, turns, radius, heights.max(), 'tentative')

    return _partition(ids, heights, ends, radius, min(ends), 'truncated')


def _partition(ids, heights, offsets, radius, observed_end, status):
    low, high = heights.min(1), heights.max(1)
    empty = np.zeros(len(ids), bool)
    if status == 'truncated':
        distal = high < observed_end - radius/2
        knee, proximal = empty, empty
    else:
        distal = high < min(offsets) - radius
        knee = (low > max(offsets) - .65*radius) & (high < min(offsets) + .65*radius)
        proximal = (low > max(offsets) + radius) & (high <= observed_end)
        if status == 'tentative':
            knee = low > max(offsets) - radius/2
            proximal = empty
    distal &= low >= 0  # Never carry a variable instep spill past the measured ankle.
    if not distal.any():
        return None
    transition = ~(distal | knee | proximal) & (low <= observed_end)
    return dict(status=status, offsets=list(map(float, offsets)), radius=radius,
                shin=ids[distal].tolist(), kneeSide=ids[knee].tolist(),
                transition=ids[transition].tolist(), proximal=ids[proximal].tolist(),
                unclassified=ids[~(distal | knee | proximal | transition)].tolist())
