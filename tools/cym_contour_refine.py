"""Local orthographic refinement from alpha alone; requires independent pose ranking."""

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from cym_reference_fit import _alpha, _camera, _mesh, render_fit


_MAX_PIXELS = 1_048_576
_MAX_CANDIDATES = 4
_MAX_STEPS = 3
_MAX_RENDERS_PER_CANDIDATE = 5
_MAX_RIM = 4096
_MAX_MODE_CHANGE = 17.0
_MIN_SEED_IOU = 0.86


def _signed_alpha(alpha, mask):
    # Pixel centers straddle the binary boundary by half a pixel. The alpha
    # ramp, when present, provides a finer location inside that transition.
    inside = ndimage.distance_transform_edt(mask)
    outside = ndimage.distance_transform_edt(~mask)
    binary = np.where(mask, 0.5 - inside, outside - 0.5)
    soft = (alpha > 0) & (alpha < 255) & (abs(binary) == 0.5)
    binary[soft] = 0.5 - alpha[soft].astype(float) / 255
    return binary


def _rim(ids, depth, pose):
    mask = ids >= 0
    points = []
    # A half-pixel crossing on each grid edge, with the visible adjacent
    # depth. This is an approximation that is resampled after every update.
    for front, neighbor, dx, dy, ox, oy in (
        (mask[:, :-1], mask[:, 1:], 0.5, 0, 0, 0),
        (mask[:, 1:], mask[:, :-1], -0.5, 0, 1, 0),
        (mask[:-1], mask[1:], 0, 0.5, 0, 0),
        (mask[1:], mask[:-1], 0, -0.5, 0, 1),
    ):
        y, x = np.nonzero(front & ~neighbor)
        x, y = x + ox, y + oy
        points.append(np.column_stack((x + 0.5 + dx, y + 0.5 + dy, depth[y, x])))
    points = np.concatenate(points)
    if len(points) > _MAX_RIM:
        # Spread the budget over each edge direction and spatial rows.
        points = points[np.linspace(0, len(points) - 1, _MAX_RIM, dtype=int)]
    basis, origin, scale, offset = _camera(pose)
    points[:, :2] -= offset
    return (points / scale) @ basis + origin


def _overlap(mask, reference):
    count = int(mask.sum())
    target = int(reference.sum())
    meet = int(np.count_nonzero(mask & reference))
    return dict(
        iou=meet / max(1, count + target - meet), precision=meet / max(1, count), recall=meet / target
    )


def _edit(pose, parameters):
    basis, origin, scale, offset = _camera(pose)
    basis = Rotation.from_rotvec(np.deg2rad(parameters[:3])).as_matrix() @ basis
    return dict(
        camera=dict(
            projection="orthographic",
            basis=basis.tolist(),
            origin=origin.tolist(),
            scale=float(scale * np.exp(parameters[5])),
            offset=(offset + parameters[3:5]).tolist(),
        )
    )


def _propose(pose, world, field, extent):
    basis, origin, scale, offset = _camera(pose)
    world = (world - origin) * scale

    def residual(parameters):
        rotate = Rotation.from_rotvec(np.deg2rad(parameters[:3])).as_matrix()
        xy = (world @ (rotate @ basis).T)[:, :2] * np.exp(parameters[5])
        xy += offset + parameters[3:5] - 0.5
        distance = ndimage.map_coordinates(field, xy.T[::-1], order=1, mode="nearest")
        return np.r_[distance, 0.45 * parameters[:3], 0.22 * parameters[3:5], 90 * parameters[5]]

    shift = float(np.clip(extent * 0.05, 4.0, 20.0))
    bound = np.array([9.0, 9.0, 9.0, shift, shift, 0.08])
    return least_squares(
        residual, np.zeros(6), bounds=(-bound, bound), max_nfev=26, loss="soft_l1", f_scale=2.0
    ).x


def _same_basin(seed, proposal, extent):
    b0, _, s0, o0 = _camera(seed)
    b1, _, s1, o1 = _camera(proposal)
    angle = Rotation.from_matrix(b1 @ b0.T).magnitude()
    return (
        angle <= np.deg2rad(_MAX_MODE_CHANGE)
        and np.linalg.norm(o1 - o0) <= max(5.0, extent * 0.09)
        and abs(np.log(s1 / s0)) <= 0.12
    )


def _complete(mask, reference, field, extent):
    """An improved fit can still be missing a visible part or a hole."""
    # Compare both sides of the mask after allowing a narrow pixelization band.
    # Reject a solid discrepancy inside either silhouette rather than bury it
    # in global IoU. Applying the rule to connected islands tolerates speckles.
    band = float(np.clip(extent * 0.008, 2.0, 4.0))
    model_depth = ndimage.distance_transform_edt(mask) - 0.5
    image_depth = -field
    model_out = ndimage.distance_transform_edt(~mask) - 0.5
    missing = (image_depth > band) & (model_out > band)
    extra = (model_depth > band) & (field > band)
    limit = max(18, int(reference.sum() * 0.0015))
    for discrepancy in (missing, extra):
        if np.count_nonzero(discrepancy) > limit:
            regions, _ = ndimage.label(discrepancy)
            if np.bincount(regions.ravel())[1:].max(initial=0) > limit:
                return False
    return True


def _refine(v, f, image, candidate, reference, field, extent):
    ids, depth = render_fit(v, f, image, candidate)
    original = _overlap(ids >= 0, reference)
    pose, current = candidate, original
    if original["iou"] < _MIN_SEED_IOU or min(original["precision"], original["recall"]) < 0.88:
        return candidate, dict(reason="coarse_silhouette_mismatch", before=original)
    if original["iou"] >= 0.9995:
        return candidate, dict(reason="already_aligned", before=original)
    rendered = 1
    for _ in range(_MAX_STEPS):
        if rendered >= _MAX_RENDERS_PER_CANDIDATE:
            break
        world = _rim(ids, depth, pose)
        if len(world) < 48:
            break
        delta = _propose(pose, world, field, extent)
        advanced = False
        prior_iou = current["iou"]
        for factor in (1.0, 0.55):
            if rendered >= _MAX_RENDERS_PER_CANDIDATE:
                break
            proposal = _edit(pose, delta * factor)
            if not _same_basin(candidate, proposal, extent):
                continue
            rendered += 1
            try:
                probe, z = render_fit(v, f, image, proposal)
            except ValueError:
                continue
            measure = _overlap(probe >= 0, reference)
            if measure["iou"] <= prior_iou:
                continue
            pose, current, ids, depth = proposal, measure, probe, z
            advanced = True
            break
        if not advanced or current["iou"] < prior_iou + 0.00035:
            break
    diagnostic = dict(before=original, proposed=current, renders=rendered)
    if current["iou"] < original["iou"] + 0.001:
        return candidate, dict(diagnostic, reason="no_measurable_improvement")
    if current["iou"] < 0.96 or min(current["precision"], current["recall"]) < 0.975:
        return candidate, dict(diagnostic, reason="incomplete_silhouette")
    if not _complete(ids >= 0, reference, field, extent):
        return candidate, dict(diagnostic, reason="unexplained_silhouette_gap")
    updated = dict(candidate, camera=pose["camera"], **current)
    return updated, dict(diagnostic, reason="refined_alpha_boundary")


def refine_contours(v, f, image, fit):
    """Return a fit-shaped copy, preserving candidate indices and prior status.

    Replay with render_fit and independently check interior geometry using
    rank_cameras. This function cannot choose a front, mirror or back mode.
    """
    if not isinstance(fit, dict) or not isinstance(fit.get("candidates"), (list, tuple)):
        raise ValueError("expected a reference fit with ordered candidates")
    candidates = list(fit["candidates"])
    result = dict(fit, candidates=candidates)
    if fit.get("status") == "abstain" or not candidates:
        return dict(result, contourRefinement=dict(reason="no_supported_initial_fit", candidates=[]))
    if not isinstance(image, Image.Image):
        raise ValueError("reference must be a PIL image")
    if len(candidates) > _MAX_CANDIDATES or image.width * image.height > _MAX_PIXELS:
        return dict(result, contourRefinement=dict(reason="refinement_budget", candidates=[]))
    alpha, reason = _alpha(image)
    if reason:
        return dict(result, contourRefinement=dict(reason=reason, candidates=[]))
    v, f = _mesh(v, f)
    source, reference, bounds = alpha
    extent = float(np.max(bounds[2:] - bounds[:2]))
    field = _signed_alpha(np.asarray(source), reference)
    details = []
    for index, candidate in enumerate(candidates):
        try:
            if not isinstance(candidate, dict) or not isinstance(candidate.get("camera"), dict):
                raise ValueError("invalid replay camera")
            candidates[index], diagnostic = _refine(v, f, image, candidate, reference, field, extent)
        except ValueError:
            diagnostic = dict(reason="candidate_not_renderable")
        details.append(dict(index=index, **diagnostic))
    changed = sum(row["reason"] == "refined_alpha_boundary" for row in details)
    return dict(
        result,
        contourRefinement=dict(
            reason="refined" if changed else "unchanged", refinedCandidates=changed, candidates=details
        ),
    )
