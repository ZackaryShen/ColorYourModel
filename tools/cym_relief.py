"""Find a local raised or recessed feature in an orthographic depth raster."""

import operator

import numpy as np
from scipy import ndimage


_NEIGHBORS = np.ones((3, 3), dtype=bool)
# Depth is measured in screen pixels. Require a quarter-pixel core, with
# a lower contour threshold to retain thin continuations of the same feature.
_CORE_DEPTH = 0.25
_CONTOUR_DEPTH = 0.12
_STEP_DEPTH = 0.4
_LOCAL_SCALES = (4, 8, 16, 24)
_LOCAL_CORE_DEPTH = 3.0
_LOCAL_CONTOUR_DEPTH = 0.8


def _quadratic(x, y):
    return np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], axis=-1)


def _predict(coefficients, x, y):
    c, dx, dy, dxx, dxy, dyy = coefficients
    return c + dx * x + dy * y + dxx * x * x + dxy * x * y + dyy * y * y


def _least_squares(matrix, depth):
    coefficients, _, rank, singular_values = np.linalg.lstsq(matrix, depth, rcond=None)
    if rank != 6 or singular_values[-1] < 1.e-3 * singular_values[0]:
        return None
    return coefficients


def _background_fit(x, y, depth):
    # Test a bounded set of outlier-resistant starts, then refit every inlier.
    matrix = _quadratic(x, y)
    rng = np.random.default_rng(0)
    sample = rng.choice(len(depth), size=min(len(depth), 1536), replace=False)
    sampled_matrix = matrix[sample]
    sampled_depth = depth[sample]
    best = None
    best_error = np.inf
    for indexes in [sample] + [rng.choice(sample, size=8, replace=False) for _ in range(48)]:
        coefficients = _least_squares(matrix[indexes], depth[indexes])
        if coefficients is None:
            continue
        error = np.median(np.abs(sampled_depth - sampled_matrix @ coefficients))
        if error < best_error:
            best, best_error = coefficients, error
    if best is None:
        return None

    for _ in range(4):
        residual = depth - matrix @ best
        median = np.median(residual)
        sigma = 1.4826 * np.median(np.abs(residual - median))
        inliers = np.abs(residual - median) <= max(0.10, 3.0 * sigma)
        refined = _least_squares(matrix[inliers], depth[inliers])
        if refined is None:
            return None
        best = refined

    residual = depth - matrix @ best
    median = np.median(residual)
    sigma = 1.4826 * np.median(np.abs(residual - median))
    inliers = np.abs(residual - median) <= max(0.10, 3.0 * sigma)
    best[0] += median
    return best, inliers, float(sigma), float(np.sqrt(np.mean((residual[inliers] - median) ** 2)))


def _exterior(mask):
    border = np.zeros_like(mask)
    border[[0, -1], :] = True
    border[:, [0, -1]] = True
    outside = ndimage.binary_propagation(border & ~mask, structure=_NEIGHBORS, mask=~mask)
    return border | ndimage.binary_dilation(outside, structure=_NEIGHBORS)


def _crossing_steps(relief, allowed, exterior):
    # Abrupt residual jumps that lead out of the box can produce a false
    # closed contour on either side when the fit averages both surfaces.
    finite_relief = np.where(allowed, relief, 0.)
    jumps = np.zeros_like(allowed)
    for first, second in [(np.s_[:, :-1], np.s_[:, 1:]), (np.s_[:-1, :], np.s_[1:, :])]:
        neighbors = allowed[first] & allowed[second]
        delta = np.abs(finite_relief[second] - finite_relief[first])
        if not neighbors.any():
            continue
        neighbor_sigma = 1.4826 * np.median(delta[neighbors])
        cutoff = max(_STEP_DEPTH, 6.0 * neighbor_sigma)
        steep = neighbors & (delta >= cutoff)
        jumps[first] |= steep
        jumps[second] |= steep
    return ndimage.binary_propagation(jumps & exterior, structure=_NEIGHBORS, mask=jumps)


def _ridge_cores(depth, valid, roi, seeds, radius):
    """Confirm a local extremum against separate support on opposite sides."""
    local_y, local_x = np.nonzero(seeds)
    y, x = local_y + roi[0].start, local_x + roi[1].start
    core = np.zeros_like(seeds)
    for dy, dx in ((0, radius), (radius, 0), (radius, radius), (radius, -radius)):
        inside = ((y >= 3 * abs(dy)) & (y < depth.shape[0] - 3 * abs(dy))
                  & (x >= 3 * abs(dx)) & (x < depth.shape[1] - 3 * abs(dx)))
        yy, xx = y[inside], x[inside]
        confirmed = np.ones(len(yy), dtype=bool)
        for sign in (-1, 1):
            offsets = [(yy + sign * step * dy, xx + sign * step * dx) for step in (1, 2, 3)]
            first, second, third = (depth[offset] for offset in offsets)
            # Quadratic extrapolation of each side independently avoids a
            # false core when only one side falls into an opposite-sign ridge.
            expected = 3 * (first - second) + third
            confirmed &= (depth[yy, xx] - expected) >= _LOCAL_CONTOUR_DEPTH
            for offset in offsets:
                confirmed &= valid[offset]
        core[local_y[inside], local_x[inside]] |= confirmed
    return core


def _local_detail(depth, valid, roi, crossing, polarity):
    # Nearest-depth continuation keeps invalid raster values out of the blur.
    # Only use a scale where the sample is far enough from that continuation.
    eligible = valid & np.isfinite(depth)
    depth = np.asarray(depth, dtype=np.float32)
    if eligible.all():
        filled = depth
        distance = np.full(depth.shape, np.inf)
    else:
        nearest = ndimage.distance_transform_edt(~eligible, return_distances=False, return_indices=True)
        filled = depth[tuple(nearest)]
        distance = ndimage.distance_transform_edt(eligible)
    if polarity == "recessed":
        filled = -filled
    distance = distance[roi]
    if crossing.any():
        distance = np.minimum(distance, ndimage.distance_transform_edt(~crossing))
    narrow = 0.8
    lowpass = ndimage.gaussian_filter(filled, narrow)
    detail = np.full(distance.shape, -np.inf)
    core = np.full(distance.shape, -np.inf)
    smallest_scale = None
    for sigma in (scale for scale in _LOCAL_SCALES if min(distance.shape) >= 6 * scale):
        middle = ndimage.gaussian_filter(filled, sigma)[roi]
        coarse = ndimage.gaussian_filter(filled, 2 * sigma)[roi]
        # Gaussian smoothing introduces a bias proportional to the variance
        # on a quadratic surface. Cancel that term across the three scales.
        weight = (sigma**2 - narrow**2) / (3 * sigma**2)
        score = lowpass[roi] - (middle + weight * (middle - coarse))
        supported = distance >= 2 * sigma
        ridges = _ridge_cores(lowpass, eligible, roi,
                             supported & (score >= _LOCAL_CORE_DEPTH), sigma)
        np.maximum(core, np.where(ridges, score, -np.inf), out=core)
        score = np.where(supported, score, -np.inf)
        if smallest_scale is None:
            smallest_scale = score
        np.maximum(detail, score, out=detail)
    return detail, core, smallest_scale


def relief_mask(depth, valid, box, polarity="raised", method="surface"):
    """Return an image-sized bool mask and JSON-serializable fit statistics.

    Box endpoints are inclusive and clipped to the raster. Leave roughly 15%
    of the box width and height as visible parent surface on each side. A
    feature that reaches the box border, the exterior of the allowed parent,
    or a sharp depth step connected to either boundary is treated as truncated.
    Increasing depth points toward the camera. The default fits a single
    supporting surface. Use the local method on close-ups of narrow branches
    on curved backgrounds, with depth contrast of at least 3 image pixels and
    a box at least 24 pixels on each axis.
    """
    depth = np.asarray(depth)
    valid = np.asarray(valid, dtype=bool)
    if depth.ndim != 2 or depth.shape != valid.shape:
        raise ValueError("depth and valid must have the same two-dimensional shape")
    if polarity not in ("raised", "recessed"):
        raise ValueError("polarity must be raised or recessed")
    if method not in ("surface", "local"):
        raise ValueError("method must be surface or local")
    x0, y0, x1, y1 = map(operator.index, box)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(depth.shape[1] - 1, x1), min(depth.shape[0] - 1, y1)
    output = np.zeros(depth.shape, dtype=bool)
    stats = {
        "status": "empty", "polarity": polarity, "method": method,
        "bbox": [x0, y0, x1, y1],
        "validPixels": 0, "selectedPixels": 0, "coverage": 0.0, "components": 0,
        "backgroundSamples": 0, "backgroundInliers": 0, "fitRMSE": None,
        "noiseSigma": None, "threshold": None, "seedThreshold": None,
    }

    def empty(reason):
        stats["reason"] = reason
        return output, stats

    width, height = x1 - x0 + 1, y1 - y0 + 1
    min_side = 24 if method == "local" else 8
    if width < min_side or height < min_side:
        return empty("box_too_small")
    roi = np.s_[y0:y1 + 1, x0:x1 + 1]
    local_depth = depth[roi].astype(float, copy=False)
    allowed = valid[roi] & np.isfinite(local_depth)
    valid_count = int(allowed.sum())
    stats["validPixels"] = valid_count

    x, y = np.meshgrid(np.linspace(-1., 1., width), np.linspace(-1., 1., height))
    # Use full sides for the fit and the middle of each side to check that the
    # support curve can be interpolated in both image dimensions.
    band_x = 1. - 2. * (max(2, round(0.15 * width)) - 1) / (width - 1)
    band_y = 1. - 2. * (max(2, round(0.15 * height)) - 1) / (height - 1)
    ring = (np.abs(x) >= band_x - 1.e-9) | (np.abs(y) >= band_y - 1.e-9)
    samples = allowed & ring
    sample_count = int(samples.sum())
    stats["backgroundSamples"] = sample_count
    if sample_count < 24:
        return empty("insufficient_support")

    reference = np.median(local_depth[samples])
    fit = _background_fit(x[samples], y[samples], local_depth[samples] - reference)
    if fit is None:
        return empty("unstable_fit")
    coefficients, inliers, sigma, error = fit
    inlier_count = int(inliers.sum())
    floor = max(_CONTOUR_DEPTH, 2.5 * sigma)
    seed = max(_CORE_DEPTH, 4.0 * sigma)
    stats.update(backgroundInliers=inlier_count, fitRMSE=error, noiseSigma=sigma,
                 threshold=floor, seedThreshold=seed)
    supported = np.zeros_like(allowed)
    supported[samples] = inliers if method == "surface" else True
    sides = [
        (x <= -band_x + 1.e-9) & (np.abs(y) <= 0.65),
        (x >= band_x - 1.e-9) & (np.abs(y) <= 0.65),
        (y <= -band_y + 1.e-9) & (np.abs(x) <= 0.65),
        (y >= band_y - 1.e-9) & (np.abs(x) <= 0.65),
    ]
    if (method == "surface" and inlier_count < 0.55 * sample_count) or any(
        (supported & side).sum() < max(3, 0.25 * side.sum()) for side in sides
    ):
        return empty("insufficient_surrounding_support")

    relief = (local_depth - reference) - _predict(coefficients, x, y)
    if polarity == "recessed":
        relief = -relief
    exterior = _exterior(allowed)
    if method == "local":
        crossing = _crossing_steps(relief, allowed, exterior)
        local, core, narrow = _local_detail(depth, valid, roi, crossing, polarity)
        noise_samples = narrow[samples & np.isfinite(narrow)]
        local_sigma = 0.
        if noise_samples.size:
            deviations = np.abs(noise_samples - np.median(noise_samples))
            local_sigma = float(1.4826 * np.median(deviations))
        # When the background fit has subpixel error, it can confirm the
        # sign and suppress halos left by the local filters.
        if sigma < 0.5:
            local = np.where(relief >= floor, local, -np.inf)
        relief = local
        floor = max(_LOCAL_CONTOUR_DEPTH, 3.0 * local_sigma)
        seed = max(_LOCAL_CORE_DEPTH, 6.0 * local_sigma)
        stats.update(threshold=floor, seedThreshold=seed, localNoiseSigma=local_sigma)
    else:
        crossing = _crossing_steps(relief, allowed, exterior)
        core = relief
    candidates = allowed & (relief >= floor)
    labels, count = ndimage.label(candidates, structure=_NEIGHBORS)
    if not count:
        return empty("no_relief")

    components = np.bincount(labels.ravel())
    seeds = np.bincount(labels[candidates & ~ring & (core >= seed)], minlength=len(components))
    blocked = exterior | crossing
    clipped = np.bincount(labels[blocked], minlength=len(components))
    # Keep one-pixel strands while ignoring isolated depth spikes.
    keep = (components >= 5) & (seeds > 0) & (clipped == 0)
    if method == "local":
        # A filter halo can contain sparse opposite-sign peaks. Require a
        # substantial confirmed core before retaining its weaker contour.
        keep &= 3 * seeds >= components
    keep[0] = False
    selected = keep[labels]
    selected_count = int(selected.sum())
    if selected_count == 0:
        return empty("no_enclosed_relief")
    if selected_count > 0.70 * valid_count:
        return empty("excessive_coverage")
    output[roi] = selected
    stats.update(status="ok", selectedPixels=selected_count,
                 coverage=selected_count / valid_count, components=int(keep.sum()))
    return output, stats
