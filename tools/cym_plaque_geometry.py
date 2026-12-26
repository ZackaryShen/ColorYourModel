"""Review broad raised caps that show a closed step on an unfiltered surface."""

from dataclasses import dataclass
from itertools import combinations

import numpy as np
from cym_relief import relief_mask
from cym_relief_geometry import (
    MIN_RELIEF_VIEW_ANGLE,
    RELIEF_SAMPLE_SCALE,
    ReliefCandidate,
    ReliefView,
    _detector_raster,
    _direction,
    _indexed_boundary,
    _view_arrays,
)
from scipy import ndimage

_NEIGHBORS = np.ones((3, 3), dtype=bool)
_MIN_CORE_RADIUS = 6.0
_MAX_CAP_NORMAL_ANGLE = 12.0
_MIN_CAP_VIEW_DOT = 0.60
_MIN_PERIMETER_COVERAGE = 0.85
_MIN_CLOSED_STEP_COVERAGE = 0.85
_MAX_CAP_WARP_TO_DROP = 0.20
# Compare with the drop expected across the same section of a linear slope.
_PROFILE_OFFSETS = (-0.40, -0.12, 0.16, 0.45)
_NEAR_PROFILE_FRACTION = (_PROFILE_OFFSETS[2] - _PROFILE_OFFSETS[1]) / (
    _PROFILE_OFFSETS[3] - _PROFILE_OFFSETS[0]
)
_MIN_EDGE_CONCENTRATION = 1.30
_MIN_PROFILE_DROP_TO_RADIUS = 0.03


@dataclass(frozen=True)
class PlaqueView:
    """A relief view with the original orthographic camera calibration.

    camera_basis rows are right, down and toward the camera, in world space.
    pixels_per_unit is the base-view projection scale before ROI normalization.
    """

    relief: ReliefView
    camera_basis: np.ndarray
    pixels_per_unit: float


def _view_calibration(view):
    basis = np.asarray(view.camera_basis, dtype=float)
    direction = _direction(view.relief.toward_camera)
    scale = float(view.pixels_per_unit)
    if (
        basis.shape != (3, 3)
        or not np.isfinite(basis).all()
        or not np.allclose(basis @ basis.T, np.eye(3), rtol=0.0, atol=1.0e-5)
        or not np.allclose(basis[2], direction, rtol=0.0, atol=1.0e-5)
    ):
        raise ValueError("Expected the original orthographic right, down and toward-camera basis")
    if not np.isfinite(scale) or scale <= 0.0:
        raise ValueError("Expected positive pixels per world unit")
    return basis, scale


def _plane(points):
    center = points.mean(axis=0)
    delta = points - center
    axis = np.linalg.eigh(delta.T @ delta)[1][:, 0]
    if axis[2] < 0.0:
        axis = -axis
    return center, axis


def _perimeter_profiles(height, valid, active, interior, radius):
    signed = interior - ndimage.distance_transform_edt(~active)
    dy, dx = np.gradient(ndimage.gaussian_filter(signed, 1.7))
    edge = active & ~ndimage.binary_erosion(active, structure=_NEIGHBORS)
    y, x = np.nonzero(edge)
    norm = np.maximum(np.hypot(dx[y, x], dy[y, x]), 1.0e-8)
    outward = np.stack((-dy[y, x] / norm, -dx[y, x] / norm))
    anchors = np.stack((y, x))
    visible = np.ones(len(x), dtype=bool)
    evidence = []
    valid = valid.astype(np.float32)
    for offset in _PROFILE_OFFSETS:
        coordinates = anchors + outward * (radius * offset)
        evidence.append(ndimage.map_coordinates(height, coordinates, order=1, mode="constant", cval=np.nan))
        visible &= (
            ndimage.map_coordinates(valid, coordinates, order=1, mode="constant", cval=0.0) >= 1.0 - 1.0e-6
        )
    far_in, near_in, near_out, far_out = (p[visible] for p in evidence)
    return far_in - far_out, near_in - near_out, float(visible.mean())


def _cap_evidence(depth, valid, mask, pixels_per_unit):
    interior = ndimage.distance_transform_edt(mask)
    radius = float(interior.max())
    if radius < _MIN_CORE_RADIUS:
        return None, {"reason": "cap_too_narrow"}
    core = interior >= 0.35 * radius
    y, x = np.indices(depth.shape, dtype=np.float32)
    points = np.column_stack((x[core], y[core], depth[core])).astype(float)
    center, axis = _plane(points)
    residual = (points - center) @ axis
    deviations = np.abs(residual - np.median(residual))
    inliers = deviations <= max(0.10, 4.0 * 1.4826 * np.median(deviations))
    if np.count_nonzero(inliers) > 10:
        center, axis = _plane(points[inliers])
    if axis[2] < _MIN_CAP_VIEW_DOT:
        return None, {"reason": "oblique_or_nonplanar_cap"}

    filled_depth = np.where(valid, depth, 0.0)
    height = (x - center[0]) * axis[0] + (y - center[1]) * axis[1] + (filled_depth - center[2]) * axis[2]
    thickness = float(np.ptp(np.quantile(height[core], [0.05, 0.95])))
    drop, near_drop, perimeter = _perimeter_profiles(height, valid, mask, interior, radius)
    closed = drop > _MIN_PROFILE_DROP_TO_RADIUS * radius
    if not np.any(closed):
        return None, {"reason": "no_closed_step", "seenPerimeter": perimeter}
    median_drop = float(np.median(drop[drop > 0]))
    near_drop_fraction = float(np.median(near_drop[drop > 0] / drop[drop > 0]))
    concentrated = near_drop_fraction / _NEAR_PROFILE_FRACTION

    dz_y, dz_x = np.gradient(ndimage.gaussian_filter(filled_depth, 1.2))
    cosine = (axis[2] - dz_x * axis[0] - dz_y * axis[1]) / np.sqrt(1.0 + dz_x**2 + dz_y**2)
    angles = np.degrees(np.arccos(np.clip(cosine[core], -1.0, 1.0)))
    angle = float(np.quantile(angles, 0.85))
    variation = thickness / median_drop
    closure = float(np.mean(closed))
    accepted = (
        perimeter >= _MIN_PERIMETER_COVERAGE
        and closure >= _MIN_CLOSED_STEP_COVERAGE
        and variation <= _MAX_CAP_WARP_TO_DROP
        and angle <= _MAX_CAP_NORMAL_ANGLE
        and concentrated >= _MIN_EDGE_CONCENTRATION
    )
    stats = {
        "accepted": accepted,
        "seenPerimeter": perimeter,
        "closedStepFraction": closure,
        "capNormalAngleQ85": angle,
        "nearEdgeDropFraction": near_drop_fraction,
        "edgeConcentrationRatio": concentrated,
        "planeVariationToDrop": variation,
        "capVariationWorld": thickness / pixels_per_unit,
        "medianDropWorld": median_drop / pixels_per_unit,
        "capAxisCamera": axis.tolist(),
        "candidatePixels": int(mask.sum()),
    }
    return (axis if accepted else None), stats


def _camera_votes(view, face_count, allowed_faces, basis, pixels_per_unit):
    ids, depth, samples, box = _view_arrays(view, face_count)
    valid = (ids >= 0) & np.isfinite(depth)
    visible = samples >= 0
    if allowed_faces is not None:
        valid[valid] = allowed_faces[ids[valid]]
        visible[visible] = allowed_faces[samples[visible]]
    fit_depth, fit_valid, fit_box, scale = _detector_raster(depth, valid, box)
    mask, stats = relief_mask(fit_depth, fit_valid, fit_box, method="surface")
    part, count = ndimage.label(mask, structure=_NEIGHBORS)
    parts = []
    if count:
        x0, y0, _, _ = box
        fy = np.floor((y0 + (np.arange(samples.shape[0]) + 0.5) / RELIEF_SAMPLE_SCALE) * scale)
        fx = np.floor((x0 + (np.arange(samples.shape[1]) + 0.5) / RELIEF_SAMPLE_SCALE) * scale)
        native_parts = part[np.ix_(fy.astype(np.intp), fx.astype(np.intp))]
    seen = np.bincount(samples[visible].astype(np.intp, copy=False), minlength=face_count)
    enough = seen >= 2
    evidence = []
    for component in range(1, count + 1):
        axis, report = _cap_evidence(fit_depth, fit_valid, part == component, pixels_per_unit * scale)
        parts.append(report)
        if axis is None:
            continue
        hits = np.bincount(
            samples[visible & (native_parts == component)].astype(np.intp, copy=False), minlength=face_count
        )
        vote = enough & (hits >= 0.60 * seen)
        evidence.append((vote, axis @ basis))
    stats.update(bbox=list(box), detectorBox=list(fit_box), detectorScale=scale, caps=parts)
    return enough, evidence, stats


def _verified_pairs(evidence, bases, face_count):
    matches = np.zeros(face_count, dtype=bool)
    pairs = []
    camera_cos = np.cos(np.deg2rad(MIN_RELIEF_VIEW_ANGLE))
    normal_cos = np.cos(np.deg2rad(_MAX_CAP_NORMAL_ANGLE))
    for a, b in combinations(range(len(evidence)), 2):
        dot = float(np.clip(bases[a][2] @ bases[b][2], -1.0, 1.0))
        if dot > camera_cos + 8 * np.finfo(float).eps:
            continue
        for first, axis_a in evidence[a]:
            for second, axis_b in evidence[b]:
                normal_dot = float(np.clip(axis_a @ axis_b, -1.0, 1.0))
                if normal_dot < normal_cos:
                    continue
                overlap = first & second
                if overlap.any():
                    matches |= overlap
                    pairs.append(
                        {
                            "views": (a, b),
                            "angleDegrees": float(np.degrees(np.arccos(dot))),
                            "capNormalDifference": float(np.degrees(np.arccos(normal_dot))),
                            "commonFaces": int(overlap.sum()),
                        }
                    )
    return matches, tuple(pairs)


def propose_plaque_candidate(faces, views, *, allowed_faces=None):
    """Return broad-cap face evidence without creating, naming or editing a leaf.

    Close-ups should show the cap and its surrounding support. A shallow or
    narrow frame can have sidewalls but insufficient planar cap evidence.
    """
    faces = np.asarray(faces)
    if (
        faces.ndim != 2
        or faces.shape[1] != 3
        or not len(faces)
        or faces.dtype.kind not in "iu"
        or faces.min() < 0
        or faces.max() > np.iinfo(np.uint32).max
    ):
        raise ValueError("Expected indexed native triangles")
    views = tuple(views)
    if not 2 <= len(views) <= 4:
        raise ValueError("Provide two to four local plaque views")
    if allowed_faces is not None:
        allowed_faces = np.asarray(allowed_faces)
        if allowed_faces.dtype != np.bool_ or allowed_faces.shape != (len(faces),):
            raise ValueError("Expected a boolean mask in native face order")
    calibrations = [_view_calibration(view) for view in views]
    bases = [basis for basis, _ in calibrations]
    observed = np.zeros(len(faces), dtype=np.uint8)
    positive = np.zeros_like(observed)
    evidence = []
    stats = []
    for view, (basis, pixels_per_unit) in zip(views, calibrations, strict=True):
        seen, caps, report = _camera_votes(view.relief, len(faces), allowed_faces, basis, pixels_per_unit)
        evidence.append(caps)
        stats.append(report)
        if caps:
            observed += seen
            positive += np.logical_or.reduce([vote for vote, _ in caps])
    matched, pairs = _verified_pairs(evidence, bases, len(faces))
    confirmed = matched & (positive >= 2) & (3 * positive >= 2 * observed)
    selected = np.flatnonzero(confirmed).astype(np.uint32)
    uncertain = np.flatnonzero((positive > 0) & ~confirmed).astype(np.uint32)
    boundary, components = _indexed_boundary(faces[selected])
    return ReliefCandidate(selected, uncertain, boundary, components, tuple(stats), pairs)
