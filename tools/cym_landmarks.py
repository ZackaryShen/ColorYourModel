"""Fit partial 3D joint chains from orthographic CYM view observations."""

from dataclasses import dataclass
from itertools import combinations

import numpy as np
from scipy.spatial import cKDTree


# Astra reports coarse joint centers. Images in the existing pose benchmark
# have 100-pixel grid cells on a 1000-pixel canvas and allow 75-pixel residuals.
_REPROJECTION_LIMIT = .075
# Opposite viewpoints give the same orthographic depth constraint.
_MIN_BASELINE = np.cos(np.deg2rad(20))
_PARALLEL_VIEW = np.cos(np.deg2rad(5))
# Joint centers can be inside clothing. Distances are relative to the
# longest model axis, and use nearby mesh samples as a continuity proxy.
_MAX_SURFACE_DISTANCE = .065
_MIN_SEGMENT_LENGTH = .012
_MAX_SEGMENT_LENGTH = .48
_SEPARATE_HYPOTHESES = .06
_AMBIGUOUS_SCORE_MARGIN = .012


@dataclass(frozen=True)
class _Observation:
    view: str
    axes: np.ndarray
    toward: np.ndarray
    target: np.ndarray
    pixels_per_span: float
    image_size: float


def _observations(meta, view, row, center, span):
    camera = meta["camera"]
    if camera["projection"] != "orthographic":
        raise ValueError("fit_chain requires orthographic frames")
    axes = np.asarray([camera["right"], camera["down"]], dtype=float)
    toward = np.asarray(camera["toward_camera"], dtype=float)
    origin = np.asarray(camera["origin"], dtype=float)
    image_center = np.asarray(camera["center_pixel"], dtype=float)
    width, height = meta["width"], meta["height"]
    scale = float(camera["pixels_per_unit"]) * span
    basis = np.vstack([axes, toward])
    if (basis.shape != (3, 3) or not np.allclose(basis @ basis.T, np.eye(3), atol=1e-5)
            or origin.shape != (3,) or image_center.shape != (2,)
            or not np.isfinite([*origin, *image_center, width, height, scale]).all()
            or min(width, height, scale) <= 0):
        raise ValueError("invalid camera calibration")
    offset = axes @ ((origin - center) / span)
    for pixel in row:
        if pixel is None:
            yield None
            continue
        pixel = np.asarray(pixel, dtype=float)
        if (pixel.shape != (2,) or not np.isfinite(pixel).all()
                or (pixel < 0).any() or (pixel >= [width, height]).any()):
            raise ValueError("observations must be in-image [x,y] pixels or null")
        target = (pixel + .5 - image_center) / scale + offset
        yield _Observation(view, axes, toward, target, scale, max(width, height))


def _distinct(a, b, cosine):
    return abs(a.toward @ b.toward) <= cosine


def _errors(point, observations):
    return np.array([np.linalg.norm(obs.axes @ point - obs.target) * obs.pixels_per_span
                     for obs in observations])


def _estimate(observations):
    # Solve the two image-plane constraints per view in centered world units.
    # Weight by pixels per image so a zoomed observation constrains more.
    weights = [obs.pixels_per_span / obs.image_size for obs in observations]
    matrix = np.vstack([obs.axes * weight for obs, weight in zip(observations, weights)])
    rhs = np.concatenate([obs.target * weight for obs, weight in zip(observations, weights)])
    return np.linalg.lstsq(matrix, rhs, rcond=None)[0]


def _direction_count(observations):
    representatives = []
    for obs in observations:
        if all(_distinct(obs, prior, _PARALLEL_VIEW) for prior in representatives):
            representatives.append(obs)
    return len(representatives)


def _consensus(seed, observations, limits, minimum):
    point = _estimate(seed)
    previous = None
    for _ in range(4):
        errors = _errors(point, observations)
        used = tuple(np.flatnonzero(errors <= limits))
        if used == previous:
            return directions, used, point, errors
        support = [observations[i] for i in used]
        directions = _direction_count(support)
        if directions < minimum or not any(_distinct(a, b, _MIN_BASELINE)
                                           for a, b in combinations(support, 2)):
            return None
        point = _estimate(support)
        previous = used
    return None


def _fit_joint(observations, nearest):
    if len(observations) < 2:
        return None, "insufficient_observations"
    seeds = [(a, b) for a, b in combinations(observations, 2) if _distinct(a, b, _MIN_BASELINE)]
    if not seeds:
        return None, "parallel_views"
    minimum = _direction_count(observations) // 2 + 1
    limits = np.array([obs.image_size for obs in observations]) * _REPROJECTION_LIMIT
    candidates = []
    consistent = False
    for seed in seeds:
        result = _consensus(seed, observations, limits, minimum)
        if result is None:
            continue
        directions, used, point, errors = result
        consistent = True
        distance = float(nearest(point))
        if distance > _MAX_SURFACE_DISTANCE:
            continue
        score = float(np.sqrt(np.mean((errors[list(used)] / limits[list(used)])**2)))
        candidates.append((directions, score, used, point, errors, distance))

    if not candidates:
        return None, "too_far_from_mesh" if consistent else "inconsistent_views"
    candidates.sort(key=lambda candidate: (-candidate[0], candidate[1]))
    best = candidates[0]
    # Axis-separated, similarly supported solutions are usually a branch swap.
    for other in candidates[1:]:
        if (other[0] == best[0] and (other[1] - best[1]) * _REPROJECTION_LIMIT
                <= _AMBIGUOUS_SCORE_MARGIN
                and np.linalg.norm(other[3] - best[3]) > _SEPARATE_HYPOTHESES):
            return None, "ambiguous_views"
    _, _, used, point, errors, distance = best
    return (point, distance, used, errors), None


def fit_chain(vertices, frames, observations):
    """Return evidence for two to four ordered landmarks and their adjacent segments.

    Frames are Views.render metadata keyed by view ID. Observations use the
    same IDs and are ordered [x, y] pixel locations or null. Integer pixel
    indices refer to their centers, as in Views.pick. Missing points stay null.
    """
    if not isinstance(observations, dict) or not observations:
        raise ValueError("provide observations keyed by view ID")
    rows = list(observations.values())
    count = len(rows[0]) if isinstance(rows[0], (list, tuple)) else 0
    if not 2 <= count <= 4 or any(not isinstance(row, (list, tuple)) or len(row) != count
                                  for row in rows):
        raise ValueError("each observation row needs the same two to four landmark slots")
    if not set(observations).issubset(frames):
        raise ValueError("observations must refer to current frames")
    vertices = np.asarray(vertices)
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or not len(vertices)
            or not np.isfinite(vertices).all()):
        raise ValueError("vertices must be a nonempty finite N×3 array")
    lo, hi = vertices.min(axis=0).astype(float), vertices.max(axis=0).astype(float)
    span = float((hi - lo).max())
    if not np.isfinite(span) or span <= 0:
        raise ValueError("mesh has no finite extent")
    center = lo + (hi - lo) / 2
    measured = [list(_observations(frames[view], view, row, center, span))
                for view, row in sorted(observations.items())]
    tree = None

    def nearest(normalized):
        nonlocal tree
        if tree is None:
            tree = cKDTree(vertices)
        return tree.query(normalized * span + center)[0] / span

    normalized_points = []
    diagnostics = []
    warnings = []
    for index, slot in enumerate(zip(*measured)):
        available = [obs for obs in slot if obs is not None]
        fit, warning = _fit_joint(available, nearest)
        if fit is None:
            normalized_points.append(None)
            diagnostics.append(None)
            warnings.append({"code": warning, "point": index, "views": [r.view for r in available]})
            continue
        point, distance, used, errors = fit
        normalized_points.append(point)
        diagnostics.append({
            "views": [available[i].view for i in used],
            "residual_px": {obs.view: float(error) for obs, error in zip(available, errors)},
            "rms_error_px": float(np.sqrt(np.mean(errors[list(used)]**2))),
            "nearest_vertex_distance": distance * span,
        })
        rejected = [obs.view for i, obs in enumerate(available) if i not in used]
        if rejected:
            warnings.append({"code": "outlier_observations", "point": index, "views": rejected})

    segments = []
    for start, (a, b) in enumerate(zip(normalized_points, normalized_points[1:])):
        if a is None or b is None:
            continue
        stop = start + 1
        length = float(np.linalg.norm(a-b))
        if not _MIN_SEGMENT_LENGTH <= length <= _MAX_SEGMENT_LENGTH:
            warnings.append({"code": "implausible_segment_length", "start": start, "end": stop})
            continue
        # Sample throughout the interior to catch two credible endpoints
        # that mistakenly cross an empty gap between disconnected parts.
        gap = float(nearest(np.linspace(a, b, 17)).max())
        if gap > _MAX_SURFACE_DISTANCE:
            warnings.append({"code": "unsupported_segment", "start": start, "end": stop,
                             "max_nearest_vertex_distance": gap * span})
            continue
        segments.append({"start": start, "end": stop, "length": length * span,
                         "max_nearest_vertex_distance": gap * span})
    return {
        "points": [None if p is None else (p * span + center).tolist() for p in normalized_points],
        "segments": segments,
        "fits": diagnostics,
        "warnings": warnings,
    }
