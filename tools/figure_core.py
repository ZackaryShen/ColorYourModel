"""Find paired surface-clearance peaks near a visually estimated torso."""

from itertools import product

import numpy as np
from scipy.ndimage import distance_transform_edt, maximum_filter

from figure_routes import ROOT_RADIUS_RATIO

# The grid proposes centers only. Distances below are measured on the
# original point cloud. One-cell extrema are unreliable on thin surfaces.
_GRID = 128
_DIRECTIONS = np.array([p for p in product((-1., 0., 1.), repeat=3) if any(p)])
_DIRECTIONS /= np.linalg.norm(_DIRECTIONS, axis=1)[:, None]


def _peaks(vertices, tree, spine, step, reach, axes):
    # Center each axis so reversing an eigenvector reflects the same grid.
    half = np.ceil(np.ptp(vertices, axis=0)/(2*step)).astype(int) + 2
    origin = (vertices.min(0)+vertices.max(0))/2 - half*step
    cells = np.rint((vertices-origin)/step).astype(np.int32)
    empty = np.ones(2*half+1, dtype=bool)
    empty[tuple(cells.T)] = False
    depth = distance_transform_edt(empty)
    peaks = (depth > 4) & (maximum_filter(depth, size=5) == depth)
    centers = (np.argwhere(peaks)*step + origin) @ axes.T
    near = np.linalg.norm(centers[:, None]-spine, axis=2).min(axis=1) <= reach
    centers = centers[near]
    if not len(centers):
        return centers, np.empty(0)
    # Reject voids outside the figure. Most probes just beyond a
    # clearance ball should approach a surface in every direction.
    radii = tree.query(centers)[0]
    probes = centers[:, None] + 1.5*radii[:, None, None]*(_DIRECTIONS @ axes.T)
    hits = tree.query(probes)[0] < radii[:, None]
    valid = hits.sum(1) >= len(_DIRECTIONS)-2
    return centers[valid], radii[valid]


def torso_core(vertices, tree, spine):
    """Support a pose with a thick continuous core, never infer one from scratch."""
    if len(vertices) < 4:
        return spine
    # World-axis voxels move with the print orientation. A repeated
    # eigenvalue leaves the intrinsic frame ambiguous, so abstain.
    values, axes = np.linalg.eigh(np.cov(vertices.T))
    if values[0] <= 0 or np.min(np.diff(values)) <= 1e-5*values[-1]:
        return spine
    aligned = vertices @ axes
    size = np.ptp(aligned, axis=0).max()
    # Allow about two visual localization errors per endpoint.
    step, reach = size/_GRID, .15*size
    # A single grid can miss a peak between cells. Keep the largest
    # measured clearance per cell across neighboring resolutions.
    samples = [_peaks(aligned, tree, spine, step*scale, reach, axes)
               for scale in (1., 1.25, .8)]
    centers, radii = map(np.concatenate, zip(*samples))
    keep = []
    for index in np.argsort(-radii):
        if not keep or np.linalg.norm(centers[keep]-centers[index], axis=1).min() > step*(1 + 1e-8):
            keep.append(index)
            # Bound pair enumeration on long, ambiguous plateaus.
            if len(keep) > _GRID:
                return spine
    centers, radii = centers[keep], radii[keep]
    delta = spine[0]-spine[1]
    length = np.linalg.norm(delta)
    offsets = np.linalg.norm(centers[:, None]-spine, axis=2)
    left, right = [np.flatnonzero(dist <= reach) for dist in offsets.T]
    if not len(left) or not len(right) or not length:
        return spine
    i, j = np.meshgrid(left, right, indexing='ij')
    i, j = i.ravel(), j.ravel()
    axis = centers[i]-centers[j]
    distance = np.linalg.norm(axis, axis=1)
    small, large = np.minimum(radii[i], radii[j]), np.maximum(radii[i], radii[j])
    # Two distinct, comparably thick volumes, within a factor of two of
    # the visual span and pointing within 60 degrees of the observed axis.
    valid = ((distance*ROOT_RADIUS_RATIO >= large) & (small >= 2*large/3)
             & (distance >= .5*length) & (distance <= 2*length)
             & (axis @ delta >= .5*distance*length))
    if not valid.any():
        return spine
    i, j = i[valid], j[valid]
    samples = np.linspace(centers[i], centers[j], 16, axis=1)
    clearance = tree.query(samples)[0]
    # A constriction like the neck between head and chest, or a gap
    # between pieces, must not support a spine.
    supported = clearance.min(1) >= .6*large[valid]
    if not supported.any():
        return spine
    pairs = np.stack([centers[i], centers[j]], axis=1)[supported]
    # A ten-cell displacement must buy at least one cell of extra clearance.
    scores = clearance[supported].mean(1) - .1*np.linalg.norm(pairs-spine, axis=(1, 2))
    best = scores.argmax()
    # The three grid spacings differ by up to a quarter of a cell.
    # Average near ties only, without pooling a second chest/neck peak.
    rivals = pairs[scores >= scores[best]-.25*step]
    mean = rivals.mean(0)
    if np.linalg.norm(rivals-mean, axis=2).max() > small[valid][supported][best]:
        return spine
    # Averaging can shorten the spine until a source neighborhood no
    # longer reaches the surface. The best original pair is reachable.
    profile = tree.query(np.linspace(*mean, 16))[0]
    radius = max(profile[0], profile[-1])
    if radius > ROOT_RADIUS_RATIO*np.linalg.norm(mean[0]-mean[1]) or profile.min() < .6*radius:
        return pairs[best]
    return mean


def anatomical_trunk(tree, core):
    """Locate the shoulder at the start of a sustained taper above the chest."""
    shoulder, hip = core
    axis = shoulder - hip
    length = np.linalg.norm(axis)
    radius, nearest = tree.query(shoulder)
    if not 0 < radius <= ROOT_RADIUS_RATIO*length:
        return core
    direction = axis / length
    offsets = np.linspace(0, 2, 21)
    clearance = tree.query(shoulder + (offsets*radius)[:, None]*direction)[0] / radius
    # The chest must lead into a sustained narrowing, with room to move
    # before the taper. The 15% drop locates the upper edge of thick support.
    cutoff = .85
    if clearance[-1] > .5 or clearance[4] < cutoff:
        return core
    first = np.flatnonzero(clearance < cutoff)[0]
    if np.any(clearance[first:] >= cutoff):
        return core
    boundary = np.interp(cutoff, clearance[first-1:first+1][::-1],
                         offsets[first-1:first+1][::-1])
    # Keep the point near the original thick core. In particular, reject
    # a distant second feature if the axis remains broad for a long distance.
    if boundary > 1.2:
        return core
    target = shoulder + (boundary*radius)*direction
    # A plane or a single surface can also get closer along a straight
    # line. Require surrounding support in a transverse ring at the target.
    lateral = tree.data[nearest] - shoulder
    lateral -= (lateral @ direction)*direction
    width = np.linalg.norm(lateral)
    if width <= .1*radius:
        return core
    lateral /= width
    perpendicular = np.cross(direction, lateral)
    angles = np.arange(8)*np.pi/4
    ring = np.cos(angles)[:, None]*lateral + np.sin(angles)[:, None]*perpendicular
    probes = target + (1.5*cutoff*radius)*ring
    if np.count_nonzero(tree.query(probes)[0] < cutoff*radius) < 7:
        return core
    result = core.copy()
    result[0] = target
    return result
