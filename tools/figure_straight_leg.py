"""Find a compact knee review on a visually straight, retained leg."""
import numpy as np

from figure_ankle import _section, connected
from figure_flexion import _core_ids


def _fits(branch):
    for row in branch.get('fits', []):
        views = frozenset(row['views'])
        if len(views) < 3:
            continue
        try:
            points = np.asarray(row['points'], float)
        except (ValueError, TypeError):
            continue
        if points.shape == (4, 3) and np.isfinite(points).all():
            yield views, points


def _near_chain(midpoints, knee, ankle, length):
    return all(np.linalg.norm(midpoints-p, axis=1).min() <= .16*length
               for p in (knee, (knee+ankle)/2, ankle))


def _prior(branch, midpoints):
    fits = list(_fits(branch))
    if len({views for views, _ in fits}) < 2:
        return None
    points = np.asarray([row for _, row in fits])
    hip, knee, ankle, toe = np.median(points, axis=0)
    axis = ankle - hip
    length = np.linalg.norm(axis)
    if not length > 0:
        return None
    axis /= length
    upper = points[:, 1] - points[:, 0]
    lower = points[:, 2] - points[:, 1]
    # Hold out a view before trusting the knee depth and straightness.
    if (np.max(np.linalg.norm(points[:, :3] - [hip, knee, ankle], axis=2)) > .12*length
            or np.any(upper @ axis <= 0) or np.any(lower @ axis <= 0)
            or np.any(np.sum(upper*lower, axis=1) < .97*np.linalg.norm(upper, axis=1)*np.linalg.norm(lower, axis=1))
            or not _near_chain(midpoints, knee, ankle, length)):
        return None
    front = toe - ankle
    front -= (front @ axis)*axis
    if np.linalg.norm(front) < .05*length:
        return None
    return knee, axis, length, (ankle-knee) @ axis, front/np.linalg.norm(front)


def _competes(branch, midpoints):
    for _, (start, joint, end, _) in _fits(branch):
        length = np.linalg.norm(joint-start) + np.linalg.norm(end-joint)
        if length > 0 and _near_chain(midpoints, joint, end, length):
            return True
    return False


def _shaft(stations, samples, radius, axis):
    slope, origin = np.polyfit(stations, samples, 1)
    linear = stations[:, None]*slope + origin
    if np.max(np.linalg.norm(linear - samples, axis=1)) > .025*radius:
        return None
    direction = slope[:3]/np.linalg.norm(slope[:3])
    if direction @ axis < .96 or not -.25 < slope[3] < .05:
        return None
    return slope, origin


def _joint(stations, samples, radius, axis, front, start, stop):
    spans = [(stations*side > start*radius) & (stations*side < stop*radius) for side in (-1, 1)]
    if any(span.sum() < 5 or np.ptp(stations[span]) < .8*radius for span in spans):
        return None
    shafts = [_shaft(stations[span], samples[span], radius, axis) for span in spans]
    if any(shaft is None for shaft in shafts):
        return None
    upper, lower = shafts
    tilt, offset = lower[0] - upper[0], lower[1] - upper[1]
    # A concentric cuff changes radius but leaves the two shaft axes parallel.
    # A real shallow knee turns in the plane indicated by the foot.
    if not -.35 < tilt[:3] @ front < -.08:
        return None
    if -(tilt[:3] @ front) < .75*np.linalg.norm(tilt[:3]):
        return None
    height = -(offset[:3] @ tilt[:3])/(tilt[:3] @ tilt[:3])
    if (abs(height) > .65*radius or np.linalg.norm(offset[:3] + height*tilt[:3]) > .12*radius
            or not -.22*radius < offset[3] + height*tilt[3] < -.03*radius):
        return None
    local = (stations >= height - .6*radius) & (stations <= height + .6*radius)
    if local.sum() < 5:
        return None
    widths = samples[local, 3]
    # A fold can reverse the taper over a short interval.
    if np.any(np.diff(widths) > .015*radius) or widths[0] - widths[-1] < .05*radius:
        return None
    return height, ((upper[0] + lower[0])*height + upper[1] + lower[1])[:3]/2


def _trace(tri, keys, origin, axis, length, ankle, phase):
    z = (tri - origin) @ axis
    step = length/100
    # Only selected triangles participate, so every section must close inside
    # the retained region and no added faces can enter the candidate.
    stations = (np.arange(-32, 56) + phase)*step
    stations = stations[stations < ankle]
    if not len(stations):
        return None
    belongs = np.ones(len(tri), bool)
    rings = [_section(tri, keys, z, belongs, h, axis) for h in stations]
    pivot = np.abs(stations).argmin()
    if rings[pivot] is None:
        return None
    radius = rings[pivot].radius
    if not .045*length < radius < .20*length:
        return None
    center = rings[pivot].center
    if np.linalg.norm(center-origin) > 1.25*radius:
        return None
    valid = np.array([ring is not None and .6*radius < ring.radius < 1.5*radius
                      and ring.perimeter < 2.25*np.pi*ring.radius
                      and np.linalg.norm(ring.center-center-h*axis) < radius
                      for h, ring in zip(stations, rings)])
    if not valid[pivot]:
        return None
    gaps = np.flatnonzero(~valid)
    left = max(gaps[gaps < pivot], default=-1)
    right = min(gaps[gaps > pivot], default=len(rings))
    region = slice(left + 1, right)
    samples = np.array([np.r_[ring.center-origin, ring.radius] for ring in rings[region]])
    return stations[region], samples, radius


def straight_regions(v, f, selected, skeleton):
    """Return two review cores within the retained selection if the evidence agrees."""
    if not skeleton.get('trunk') or not connected(f, selected, len(v)):
        return None
    ids = np.flatnonzero(selected)
    local = f[ids].astype(np.int64)
    tri = v[local].astype(float)
    midpoints = tri.mean(1)
    priors = [(b['index'], _prior(b, midpoints)) for b in skeleton['branches'] if b['kind'] == 'leg']
    matches = [(index, prior) for index, prior in priors if prior is not None]
    if len(matches) != 1:
        return None
    branch, (origin, axis, length, ankle, front) = matches[0]
    if any(b['index'] != branch and _competes(b, midpoints) for b in skeleton['branches']):
        return None
    edges = np.sort(local[:, [[0, 1], [1, 2], [2, 0]]], axis=2)
    keys = edges[:, :, 0]*len(v) + edges[:, :, 1]
    results = []
    for phase, span in ((0.25, (1., 2.3)), (.75, (.9, 2.5))):
        trace = _trace(tri, keys, origin, axis, length, ankle, phase)
        if trace is None:
            return None
        stations, samples, radius = trace
        joint = _joint(stations, samples, radius, axis, front, *span)
        if joint is None:
            return None
        height, center = joint
        results.append((height, origin + center, radius, stations[-1]))
    h, center, radius, end = results[0]
    h2, center2, radius2, end2 = results[1]
    if np.linalg.norm(center-center2) > .2*min(radius, radius2):
        return None
    stations = (tri-origin) @ axis
    zmin, zmax = stations.min(1), stations.max(1)
    knee = (zmin > max(h-.9*radius, h2-.9*radius2)) & (zmax < min(h+.9*radius, h2+.9*radius2))
    shin = (zmin > max(h+1.1*radius, h2+1.1*radius2)) & (zmax < min(end, end2, ankle) - radius)
    if not knee.any() or not shin.any():
        return None
    kneecore = _core_ids(f, ids, tri, knee, len(v), np.pi*radius**2)
    shincore = _core_ids(f, ids, tri, shin, len(v), 2*np.pi*radius**2)
    if not kneecore or not shincore:
        return None
    return dict(kneeSide=kneecore, shin=shincore, center=((center+center2)/2).tolist(),
                status='review', branch=branch)
