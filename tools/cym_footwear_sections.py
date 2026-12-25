"""Local shoe frames and radial sections for proposals on a native mesh."""

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks


# Relative lengths are fractions of the inferred shoe length. The values come
# from the stepped-shoe and rounded-sandal experiment, not a calibrated model.
_SECTION_COUNT = 72
_STEP = .002
_PROFILE_SIGMA = .003
_MINIMUM_TURN = .32
_MAX_RADIUS_DROP = .06
_MAX_NEIGHBOR_HEIGHT = .036
_MAX_SECTION_SEGMENTS = 8_192


@dataclass(frozen=True)
class FootFrame:
    center: np.ndarray
    axes: np.ndarray
    length: float

    def local(self, points):
        return ((points - self.center) @ self.axes) / self.length


def _outsole_up(relative, directions, normals, area):
    long_axis = directions[:, 2]
    polar = np.linspace(0., 2 * np.pi, _SECTION_COUNT, endpoint=False)
    transverse = np.cos(polar)[:, None] * directions[:, 0] + np.sin(polar)[:, None] * directions[:, 1]
    pitch = np.deg2rad(np.linspace(-25., 25., 11))
    axes = transverse[:, None] * np.cos(pitch)[None, :, None] + long_axis * np.sin(pitch)[None, :, None]
    axes = axes.reshape(-1, 3)
    cone = np.cos(np.deg2rad(20.))
    scores = np.empty(len(axes))
    for start in range(0, len(axes), 32):
        block = slice(start, start + 32)
        normal = axes[block].T
        scores[block] = area @ ((normals @ normal >= cone) & (relative @ normal > 0))
    best = int(np.argmax(scores))
    runner = scores[axes @ axes[best] < np.cos(np.deg2rad(45.))].max(initial=0.)
    if scores[best] < .14 * area.sum() or scores[best] < 1.25 * runner:
        raise ValueError('No unambiguous outward outsole direction on the footwear')
    mask = (normals @ axes[best] >= cone) & (relative @ axes[best] > 0)
    down = np.average(normals[mask], axis=0, weights=area[mask])
    return -down / np.linalg.norm(down)


def fit_frame(triangles, centers, normals, area, foot_center):
    center = np.average(centers, axis=0, weights=area)
    covariance = np.cov((centers - center).T, aweights=area)
    if not np.isfinite(covariance).all():
        raise ValueError('Footwear coordinates must yield finite local geometry')
    variances, axes = np.linalg.eigh(covariance)
    if variances[1] <= 0 or variances[0] <= 1e-10 * variances[2]:
        raise ValueError('Footwear geometry is planar or degenerate')
    longitudinal = axes[:, 2].copy()
    if foot_center is None:
        up = _outsole_up(centers - center, axes, normals, area)
    else:
        up = axes[:, 0]
        separation = (foot_center - center) @ up
        if variances[0] > variances[1] / 12 or abs(separation) < np.sqrt(variances[0]):
            raise ValueError('No unambiguous thin outsole direction toward the named foot')
        up = up * np.sign(separation)
    longitudinal -= (longitudinal @ up) * up
    if np.linalg.norm(longitudinal) < .5:
        raise ValueError('No stable footwear length direction')
    longitudinal /= np.linalg.norm(longitudinal)
    length = float(np.ptp((triangles - center) @ longitudinal))
    if not np.isfinite(length) or length <= 0:
        raise ValueError('Expected a finite positive footwear length')
    return FootFrame(center, np.column_stack((longitudinal, np.cross(up, longitudinal), up)), length)


def _section(triangles, angle):
    longitudinal = np.array([np.cos(angle), np.sin(angle), 0.])
    tangent = np.array([-np.sin(angle), np.cos(angle), 0.])
    signed = triangles @ tangent
    crosses = (signed.min(axis=1) < 0) & (signed.max(axis=1) >= 0)
    if np.count_nonzero(crosses) > _MAX_SECTION_SEGMENTS:
        raise ValueError('Too many triangles intersect one footwear section')
    triangles, signed = triangles[crosses], signed[crosses]
    previous = np.roll(signed, 1, axis=1)
    rows, cols = np.nonzero((signed < 0) != (previous < 0))
    t = signed[rows, cols] / (signed[rows, cols] - previous[rows, cols])
    a, b = triangles[rows, cols], triangles[rows, cols - 1]
    hits = a + t[:, None] * (b - a)
    return np.column_stack((hits @ longitudinal, hits[:, 2])).reshape(-1, 2, 2)


def _profile(segments, height):
    """Farthest positive-radius intersection at each local height."""
    a, b = segments.transpose(1, 0, 2)
    dz = b[:, 1] - a[:, 1]
    valid = np.abs(dz) > 1e-12
    a, b, dz = a[valid], b[valid], dz[valid]
    radius = np.full(len(height), -np.inf)
    for start in range(0, len(dz), 256):
        block = slice(start, start + 256)
        s = (height[:, None] - a[block, 1]) / dz[block]
        r = a[block, 0] + s * (b[block, 0] - a[block, 0])
        current = np.max(np.where((0 <= s) & (s <= 1) & (r > 0), r, -np.inf), axis=1)
        np.maximum(radius, current, out=radius)
    return np.where(np.isfinite(radius), radius, np.nan)


def _shoulder(segments, prior):
    if not len(segments):
        return np.nan, np.nan
    open_shoe = prior is not None
    offset = round((.01 if open_shoe else .006) / _STEP)
    extents = segments[:, :, 1]
    height = np.arange(max(-.6, extents.min()), min(.7, extents.max()), _STEP)
    if len(height) < 2 * offset + 3:
        return np.nan, np.nan
    raw = _profile(segments, height)
    mask = np.isfinite(raw)
    signal = gaussian_filter1d(np.nan_to_num(raw), _PROFILE_SIGMA / _STEP)
    mass = gaussian_filter1d(mask.astype(float), _PROFILE_SIGMA / _STEP)
    radius = np.divide(signal, mass, out=np.full_like(raw, np.nan), where=mass > .92)
    valid = np.isfinite(radius)
    if valid.sum() < 2 * offset + 3:
        return np.nan, np.nan
    bottom = height[valid].min()
    lo, hi = (prior - .035, prior + .105) if open_shoe else (bottom + .024, min(bottom + .200, .085))
    peak_radius = radius[(height <= hi) & valid].max(initial=0.)
    alpha = np.arctan(np.gradient(radius, _STEP))
    turn = np.zeros_like(radius)
    turn[offset:-offset] = alpha[2*offset:] - alpha[:-2*offset]
    indices = find_peaks(np.nan_to_num(turn), height=_MINIMUM_TURN)[0]
    below, above = radius[indices - offset], radius[indices + offset]
    min_radius = .63 if open_shoe else .78
    usable = ((lo <= height[indices]) & (height[indices] <= hi) & (below >= min_radius * peak_radius)
              & (above < below) & (below - above < _MAX_RADIUS_DROP)
              & (alpha[indices - offset] <= -np.arctan(.35)))
    take = indices[usable]
    if not len(take):
        return np.nan, np.nan
    score = turn[take] * np.sqrt(below[usable] / np.maximum(peak_radius, below[usable]))
    selected = take[np.argmax(score)]
    return height[selected], radius[selected]


def _support(heights, min_coverage):
    n = len(heights)
    observed = np.flatnonzero(np.isfinite(heights))
    usable = np.ones(len(observed), dtype=bool)
    for i, idx in enumerate(observed):
        neighbors = heights[(idx + np.array([-3, -2, -1, 1, 2, 3])) % n]
        nearby = neighbors[np.isfinite(neighbors)]
        if len(nearby) >= 2:
            usable[i] = abs(heights[idx] - np.median(nearby)) <= _MAX_NEIGHBOR_HEIGHT
    supported = observed[usable]
    if len(supported) < min_coverage * n:
        raise ValueError('Insufficient geometric support around the footwear perimeter')
    return supported


def _close_shoe(heights, supported):
    n = len(heights)
    for left, right in zip(supported, np.roll(supported, -1)):
        gap = (right - left) % n
        if gap > 9 or abs(heights[right] - heights[left]) > _MAX_NEIGHBOR_HEIGHT:
            raise ValueError('A closed shoe has an unsupported gap in its outsole perimeter')
    return np.interp(np.arange(n), supported, heights[supported], period=n)


def _smooth_sandal(heights, radii, sections, supported, prior):
    n = len(heights)
    estimate = np.full(n, prior)
    rim = np.empty(n)
    for left, right in zip(supported, np.roll(supported, -1)):
        gap = (right - left) % n
        for step in range(gap):
            idx = (left + step) % n
            fraction = step / gap
            h = (1 - fraction) * heights[left] + fraction * heights[right]
            r = (1 - fraction) * radii[left] + fraction * radii[right]
            wall = _profile(sections[idx], h + np.arange(-3, 4) * .01 / 3)
            matches = (np.isfinite(wall).sum() >= 5 and np.isfinite(wall[3])
                       and abs(wall[3] - r) <= .045
                       and np.nanmax(wall) - np.nanmin(wall) <= _MAX_RADIUS_DROP)
            if idx == left or (matches and gap <= 10 and abs(heights[left] - heights[right]) <= _MAX_NEIGHBOR_HEIGHT):
                blend = 1.
            elif matches:
                blend = max(0., 1 - min(step, gap - step) / 4)
            else:
                blend = 0.
            estimate[idx] += (h - prior) * blend
            rim[idx] = wall[3] if np.isfinite(wall[3]) else r
    height = gaussian_filter1d(estimate, 1.2, mode='wrap', truncate=2.)
    return height, rim, abs(height - prior) > _STEP


def rim_profile(triangles, prior):
    angles = np.arange(_SECTION_COUNT) * (2 * np.pi / _SECTION_COUNT)
    sections = [_section(triangles, angle) for angle in angles]
    heights, radii = np.asarray([_shoulder(section, prior) for section in sections]).T
    support = _support(heights, .85 if prior is None else .50)
    if prior is None:
        heights = _close_shoe(heights, support)
        usable = np.ones(_SECTION_COUNT, dtype=bool)
    else:
        heights, radii, usable = _smooth_sandal(heights, radii, sections, support, prior)
    return heights, radii, usable, len(support)
