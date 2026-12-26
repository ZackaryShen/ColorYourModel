"""Calibrate and verify reference cameras from native 3-D-to-2-D landmark pairs."""

from itertools import combinations

import numpy as np
from PIL import Image
from scipy.linalg import rq
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from cym_reference_fit import (
    _MAX_PIXELS,
    _MAX_VERTICES,
    _camera as _orthographic_camera,
    _mesh,
    _raster,
    render_fit,
)


_FOCAL_LOW = 0.45
_FOCAL_HIGH = 4.0
_FOCAL_SEEDS = (0.55, 0.85, 1.3, 2.1, 3.5)


def _rotation(delta):
    return Rotation.from_rotvec(delta).as_matrix()


def _spread(points):
    singular = np.linalg.svd(points - points.mean(axis=0), compute_uv=False)
    return singular / np.maximum(singular[0], np.finfo(float).tiny)


def _vector(matrix):
    return Rotation.from_matrix(matrix).as_rotvec()


def _ortho_seed(xy, xyz):
    design = np.column_stack((xyz, np.ones(len(xyz))))
    solved = np.linalg.lstsq(design, xy, rcond=None)[0]
    axes = solved[:3].T
    u, singular, v = np.linalg.svd(axes, full_matrices=False)
    basis = u @ v
    basis = np.vstack([basis, np.cross(*basis)])
    scale = float(singular.mean())
    if scale <= 1.0e-4:
        return None
    offset = xy.mean(axis=0) - (xyz @ basis[:2].T).mean(axis=0) * scale
    return np.r_[_vector(basis), np.log(scale), offset]


def _project(params, xyz, mode, preliminary=False):
    rotated = xyz @ _rotation(params[:3]).T
    if mode == 'orthographic':
        return rotated[:, :2] * np.exp(params[3]) + params[4:6], -rotated[:, 2]
    local = rotated + np.array([params[3], params[4], np.exp(params[5])])
    depths = local[:, 2]
    divisor = np.maximum(depths, 0.04) if preliminary else depths
    with np.errstate(divide='ignore', invalid='ignore'):
        coordinates = local[:, :2] * (np.exp(params[6]) / divisor)[:, None]
    return coordinates, depths


def _residual(params, xyz, xy, mode):
    estimated, depth = _project(params, xyz, mode, True)
    residual = (estimated - xy).ravel()
    if mode == 'perspective':
        return np.r_[residual, np.minimum(depth - 0.10, 0.0) * 1.5]
    return residual


def _bounds(mode):
    if mode == 'orthographic':
        return ([-np.inf] * 3 + [np.log(0.002), -3.0, -3.0], [np.inf] * 3 + [np.log(8.0), 3.0, 3.0])
    return (
        [-np.inf] * 3 + [-7.0, -7.0, np.log(0.18), np.log(_FOCAL_LOW)],
        [np.inf] * 3 + [7.0, 7.0, np.log(35.0), np.log(_FOCAL_HIGH)],
    )


def _fit(seed, xyz, xy, mode, tolerance, robust, nfev):
    if seed is None or not np.isfinite(seed).all():
        return None
    lower, upper = map(np.asarray, _bounds(mode))
    seed = np.clip(seed, lower + 1.0e-6, upper - 1.0e-6)
    try:
        result = least_squares(
            _residual,
            seed,
            bounds=(lower, upper),
            args=(xyz, xy, mode),
            loss='soft_l1' if robust else 'linear',
            f_scale=tolerance * 0.6,
            max_nfev=nfev,
            ftol=1.0e-7,
            xtol=1.0e-7,
            gtol=1.0e-8,
        )
    except (np.linalg.LinAlgError, ValueError, FloatingPointError):
        return None
    return result.x if np.isfinite(result.x).all() else None


def _assess(params, xyz, xy, mode, tolerance):
    if params is None:
        return None
    pixels, depth = _project(params, xyz, mode)
    if not np.isfinite(pixels).all() or (mode == 'perspective' and np.min(depth) < 0.12):
        return None
    error = np.linalg.norm(pixels - xy, axis=1)
    keep = error <= tolerance
    energy = float(np.square(np.minimum(error / tolerance, 1.0)).sum())
    return dict(params=params, mode=mode, error=error, keep=keep, energy=energy)


def _dlt_seed(xyz, xy):
    if len(xyz) < 6 or _spread(xyz)[-1] < 0.075:
        return None
    q = np.column_stack((xyz, np.ones(len(xyz))))
    zeros = np.zeros_like(q)
    first = np.column_stack((q, zeros, -q * xy[:, 0, None]))
    second = np.column_stack((zeros, q, -q * xy[:, 1, None]))
    _, _, vectors = np.linalg.svd(np.vstack((first, second)), full_matrices=False)
    projection = vectors[-1].reshape(3, 4)
    if np.linalg.det(projection[:, :3]) < 0:
        projection = -projection
    try:
        intrinsics, rotation = rq(projection[:, :3])
        correction = np.diag(np.where(np.diag(intrinsics) < 0.0, -1.0, 1.0))
        intrinsics = intrinsics @ correction
        rotation = correction @ rotation
        if np.linalg.det(rotation) < 0.99 or abs(intrinsics[2, 2]) < 1.0e-8:
            return None
        calibration = intrinsics / intrinsics[2, 2]
        translation = np.linalg.solve(intrinsics, projection[:, 3])
    except (np.linalg.LinAlgError, ValueError):
        return None
    focal = (calibration[0, 0] + calibration[1, 1]) / 2
    if not 0.15 < focal < 8.0 or translation[2] < 0.15 or max(np.abs(calibration[:2, 2])) > 0.45:
        return None
    principal = calibration[:2, 2]
    translation[:2] += principal * translation[2] / focal
    return np.r_[_vector(rotation), translation[:2], np.log(translation[2]), np.log(focal)]


def _subsets(count):
    all_ids = np.arange(count)
    yield all_ids
    for removed in (1, 2):
        if count - removed < 5:
            continue
        for indices in combinations(range(count), removed):
            yield np.delete(all_ids, indices)


def _rank(rows):
    return sorted(rows, key=lambda r: (-r['keep'].sum(), r['energy']))


def _angular(a, b):
    rot_a = _rotation(a[:3])
    rot_b = _rotation(b[:3])
    cosine = (np.sum(rot_a * rot_b) - 1.0) / 2.0
    return float(np.rad2deg(np.arccos(np.clip(cosine, -1.0, 1.0))))


def _distinct_parameter_seeds(rows, limit):
    distinct = []
    for row in _rank(rows):
        params = row['params']
        if any(
            _angular(params, other['params']) < 4.0
            and np.linalg.norm(params[3:] - other['params'][3:]) < 0.17
            for other in distinct
        ):
            continue
        distinct.append(row)
        if len(distinct) == limit:
            break
    return distinct


def _best_refined(guesses, xyz, xy, mode, tolerance, minimum):
    solutions = []
    for guess in guesses:
        params = _fit(guess['params'], xyz, xy, mode, tolerance, True, 55)
        result = _assess(params, xyz, xy, mode, tolerance)
        if result is None:
            continue
        old_count = guess['keep'].sum()
        if result['keep'].sum() < old_count:
            result = guess
        for _ in range(2):
            select = result['keep']
            if select.sum() < minimum or _spread(xyz[select])[-1] < 0.055:
                break
            tuned = _fit(result['params'], xyz[select], xy[select], mode, tolerance, False, 36)
            revised = _assess(tuned, xyz, xy, mode, tolerance)
            if revised is None or revised['keep'].sum() < select.sum():
                break
            if revised['energy'] > result['energy'] + 1.0e-8:
                break
            result = revised
        if result['keep'].sum() >= minimum:
            solutions.append(result)
    return _distinct_parameter_seeds(solutions, 5)


def _search(xyz, xy, tolerance, perspective=True):
    n = len(xyz)
    ortho = []
    direct = []
    for ids in _subsets(n):
        if _spread(xyz[ids])[-1] < 0.045:
            continue
        seed = _ortho_seed(xy[ids], xyz[ids])
        row = _assess(seed, xyz, xy, 'orthographic', tolerance)
        if row is not None:
            ortho.append(row)
        if perspective and len(ids) >= 6:
            seed = _dlt_seed(xyz[ids], xy[ids])
            row = _assess(seed, xyz, xy, 'perspective', tolerance)
            if row is not None:
                direct.append(row)
    min_ortho = max(5, n - 2)
    min_persp = max(7, n - 2)
    seeds = _distinct_parameter_seeds(ortho, 7)
    simple = _best_refined(seeds, xyz, xy, 'orthographic', tolerance, min_ortho)
    if not perspective or n < 7:
        return simple, []
    coarse = list(direct)
    for row in seeds[:5]:
        p = row['params']
        scale = np.exp(p[3])
        for focal in _FOCAL_SEEDS:
            guess = np.r_[p[:3], p[4:6] / scale, np.log(focal / scale), np.log(focal)]
            r = _assess(guess, xyz, xy, 'perspective', tolerance)
            if r is not None:
                coarse.append(r)
    for row in simple[:2]:
        p = row['params']
        for focal in _FOCAL_SEEDS:
            scale = np.exp(p[3])
            guess = np.r_[p[:3], p[4:6] / scale, np.log(focal / scale), np.log(focal)]
            r = _assess(guess, xyz, xy, 'perspective', tolerance)
            if r is not None:
                coarse.append(r)
    complex_ = _best_refined(
        _distinct_parameter_seeds(coarse, 14), xyz, xy, 'perspective', tolerance, min_persp
    )
    return simple, complex_


def _cross_validate(row, xyz, xy, tolerance, pixels):
    mode = row['mode']
    p = row['params']
    keep = np.flatnonzero(row['keep'])
    min_training = 4 if mode == 'orthographic' else 6
    held = []
    angles = []
    focal_ratios = []
    for excluded in keep:
        training = keep[keep != excluded]
        if len(training) < min_training or _spread(xyz[training])[-1] < 0.042:
            return None
        estimate = _fit(p, xyz[training], xy[training], mode, tolerance, False, 30)
        if estimate is None:
            return None
        projected, depth = _project(estimate, xyz[[excluded]], mode)
        if not np.isfinite(projected).all() or (mode == 'perspective' and depth[0] < 0.12):
            return None
        held.append(float(np.linalg.norm(projected[0] - xy[excluded]) * pixels))
        angles.append(_angular(estimate, p))
        if mode == 'perspective':
            focal_ratios.append(float(np.exp(abs(estimate[6] - p[6]))))
    evidence = dict(
        medianPx=float(np.median(held)),
        p90Px=float(np.quantile(held, 0.9)),
        maximumPx=float(max(held)),
        maximumCameraDriftDeg=float(max(angles)),
        cameraFocalRatio=float(max(focal_ratios, default=1.0)),
    )
    limit = tolerance * pixels
    evidence['stable'] = bool(
        evidence['medianPx'] <= limit * 0.90
        and evidence['p90Px'] <= limit * 1.65
        and evidence['maximumPx'] <= limit * 2.2
        and evidence['maximumCameraDriftDeg'] <= 11.0
        and evidence['cameraFocalRatio'] <= 1.65
    )
    return evidence


def _stable(rows, xyz, xy, tolerance, pixels):
    outcome = []
    for row in rows:
        select = row['keep']
        ratio = _spread(xyz[select])
        image_ratio = _spread(xy[select])
        if ratio[-1] < 0.075 or image_ratio[-1] < 0.09:
            continue
        validation = _cross_validate(row, xyz, xy, tolerance, pixels)
        if validation is None or not validation['stable']:
            continue
        row['loo'] = validation
        row['worldRankRatio'] = ratio.tolist()
        row['imageRankRatio'] = image_ratio.tolist()
        outcome.append(row)
    return outcome


def _export(row, center, span, xycenter, pixels):
    p = row['params']
    rotation = _rotation(p[:3])
    mode = row['mode']
    keep = np.flatnonzero(row['keep'])
    camera = {'projection': mode, 'origin': center.tolist()}
    if mode == 'orthographic':
        rotation[2] *= -1
        camera.update(
            basis=rotation.tolist(),
            scale=float(pixels * np.exp(p[3]) / span),
            offset=(xycenter + pixels * p[4:6]).tolist(),
            depthUnits='pixels',
        )
    else:
        camera.update(
            rotation=rotation.tolist(),
            worldScale=float(span),
            translation=[float(p[3]), float(p[4]), float(np.exp(p[5]))],
            focalPx=float(np.exp(p[6]) * pixels),
            principalPoint=xycenter.tolist(),
            depthUnits='reciprocal_world_distance',
        )
    errors = row['error'] * pixels
    return dict(
        camera=camera,
        inliers=keep.tolist(),
        outliers=np.flatnonzero(~row['keep']).tolist(),
        errorsPx=errors.tolist(),
        rmsePx=float(np.sqrt(np.square(errors[keep]).mean())),
        worldRankRatio=row['worldRankRatio'],
        imageRankRatio=row['imageRankRatio'],
        leaveOneOut=row['loo'],
        visibilityVerified=False,
    )


def _abstain(reason, **extra):
    return dict(status='abstain', reason=reason, candidate=None, candidates=[], **extra)


def solve_landmarks(world_xyz, image_xy, size):
    """Estimate a bounded physical camera for 6–12 noisy point correspondences."""
    try:
        world = np.asarray(world_xyz, dtype=np.float64)
        image = np.asarray(image_xy, dtype=np.float64)
        shape = np.asarray(size, dtype=np.float64)
    except (TypeError, ValueError, OverflowError):
        return _abstain('invalid_landmarks')
    if (
        world.ndim != 2
        or world.shape[1] != 3
        or not 6 <= len(world) <= 12
        or image.shape != (len(world), 2)
        or shape.shape != (2,)
        or not all(np.isfinite(q).all() for q in (world, image, shape))
        or np.any((shape < 40) | (shape > 20_000))
        or not np.equal(shape, np.round(shape)).all()
    ):
        return _abstain('invalid_landmarks')
    if np.any((image < 0) | (image >= shape)):
        return _abstain('landmark_outside_image')
    center = np.median(world, axis=0)
    shift = world - center
    pairwise = np.linalg.norm(shift[:, None] - shift[None, :], axis=2)
    span = float(np.median(pairwise[np.triu_indices(len(world), 1)]))
    short = float(shape.min())
    if not np.isfinite(span) or span <= np.finfo(float).tiny:
        return _abstain('world_points_coincident')
    upper = np.triu_indices(len(world), 1)
    image_distances = np.linalg.norm(image[:, None] - image[None, :], axis=2)
    if pairwise[upper].min() < span * 0.008 or image_distances[upper].min() < 2.0:
        return _abstain('landmarks_too_close_or_repeated')
    xyz = shift / span
    xycenter = shape / 2.0
    xy = (image - xycenter) / short
    if np.min(np.ptp(image, axis=0)) < max(12.0, 0.075 * short):
        return _abstain('landmarks_cover_too_little_image')
    if _spread(xyz)[-1] < 0.055:
        return _abstain('world_landmarks_planar_or_collinear')
    if _spread(xy)[-1] < 0.085:
        return _abstain('image_landmarks_nearly_collinear')
    threshold = max(3.0, 0.009 * short)
    tolerance = threshold / short
    ortho, persp = _search(xyz, xy, tolerance)
    simple = _stable(ortho, xyz, xy, tolerance, short)
    complex_ = _stable(persp, xyz, xy, tolerance, short)
    selected = None
    runner = []
    if simple:
        selected = simple[0]
        runner = simple[1:]
    if complex_:
        alternative = complex_[0]
        # Perspective must buy stable evidence on a physically bounded focal length.
        focal = np.exp(alternative['params'][6])
        separation = 0.48 < focal < 3.85
        improves = (
            selected is None
            or alternative['keep'].sum() > selected['keep'].sum()
            or (
                alternative['keep'].sum() == selected['keep'].sum()
                and alternative['loo']['medianPx'] <= 0.75 * selected['loo']['medianPx']
                and selected['loo']['medianPx'] - alternative['loo']['medianPx'] >= 0.8
            )
        )
        if separation and improves:
            if selected is not None:
                runner = [selected] + complex_[1:]
            else:
                runner = complex_[1:]
            selected = alternative
    if len(world) >= 7:
        mirror = xy * np.array([-1.0, 1.0])
        _, mirrored = _search(xyz, mirror, tolerance)
        reflected = _stable(mirrored, xyz, mirror, tolerance, short)
        for row in reflected:
            focal = np.exp(row['params'][6])
            if not 0.48 < focal < 3.85:
                continue
            if selected is None or row['keep'].sum() > selected['keep'].sum():
                return _abstain('reflected_perspective_correspondences', inlierThresholdPx=threshold)
            if (
                row['keep'].sum() == selected['keep'].sum()
                and row['loo']['medianPx'] <= 0.75 * selected['loo']['medianPx']
                and selected['loo']['medianPx'] - row['loo']['medianPx'] >= 0.8
            ):
                return _abstain('reflected_perspective_correspondences', inlierThresholdPx=threshold)
    if selected is None:
        return _abstain('no_stable_physical_camera', inlierThresholdPx=threshold)
    if selected['mode'] == 'orthographic':
        runner.extend(row for row in complex_ if 0.48 < np.exp(row['params'][6]) < 3.85)

    near = []
    for rival in runner:
        if (
            rival['keep'].sum() == selected['keep'].sum()
            and rival['loo']['medianPx'] - selected['loo']['medianPx'] < 0.6
            and _angular(rival['params'], selected['params']) > 13.0
        ):
            near.append(rival)
    options = [_export(row, center, span, xycenter, short) for row in [selected, *near]]
    if near:
        return dict(
            status='ambiguous',
            reason='distinct_stable_cameras',
            candidate=None,
            candidates=options,
            inlierThresholdPx=threshold,
        )
    return dict(
        status='ok',
        reason='reprojection_and_leave_one_out_supported',
        candidate=options[0],
        candidates=options,
        inlierThresholdPx=threshold,
    )


def _replay_camera(candidate):
    try:
        record = candidate.get('camera', candidate)
        mode = record['projection']
        if mode == 'orthographic':
            basis, origin, scale, offset = _orthographic_camera({'camera': record})
            return mode, basis, origin, scale, offset, None
        if mode != 'perspective':
            raise ValueError('unsupported camera projection')
        basis = np.asarray(record['rotation'], dtype=float)
        origin = np.asarray(record['origin'], dtype=float)
        translation = np.asarray(record['translation'], dtype=float)
        offset = np.asarray(record['principalPoint'], dtype=float)
        world_scale = float(record['worldScale'])
        focal = float(record['focalPx'])
    except (AttributeError, KeyError, TypeError, OverflowError):
        raise ValueError('invalid landmark camera') from None
    if (
        basis.shape != (3, 3)
        or origin.shape != (3,)
        or translation.shape != (3,)
        or offset.shape != (2,)
        or not all(
            np.isfinite(values).all()
            for values in (basis, origin, offset, translation, np.array([world_scale, focal]))
        )
        or world_scale <= 0
        or focal <= 0
        or translation[2] <= 0
        or not np.allclose(basis @ basis.T, np.eye(3), atol=1.0e-6)
        or not np.isclose(np.linalg.det(basis), 1.0, atol=1.0e-6)
    ):
        raise ValueError('invalid perspective landmark camera')
    return mode, basis, origin, focal, offset, (world_scale, translation)


def _project_points(vertices, camera):
    mode, basis, origin, scale, offset, perspective = camera
    output = np.empty((len(vertices), 3), dtype=np.float64)
    for start in range(0, len(vertices), 65536):
        block = slice(start, start + 65536)
        world = vertices[block].astype(float) - origin
        if mode == 'orthographic':
            view = world @ (basis.T * scale)
        else:
            world_scale, translation = perspective
            view = (world / world_scale) @ basis.T + translation
            if np.any(view[:, 2] <= 0):
                raise ValueError('geometry projects at or behind the candidate camera')
            view[:, :2] *= (scale / view[:, 2])[:, None]
            view[:, 2] = 1.0 / (view[:, 2] * world_scale)
        view[:, :2] += offset
        output[block] = view
    if not np.isfinite(output).all():
        raise ValueError('non-finite landmark projection')
    return output


def project_landmarks(v, candidate):
    """Project XY in image pixels and toward-camera Z for native depth testing."""
    vertices = np.asarray(v)
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or len(vertices) > _MAX_VERTICES
        or vertices.dtype.kind not in 'fiu'
        or not np.isfinite(vertices).all()
    ):
        raise ValueError('expected finite N×3 world points within the projection budget')
    return _project_points(vertices, _replay_camera(candidate))


def _image_view(image):
    if not isinstance(image, Image.Image) or image.width * image.height > _MAX_PIXELS:
        raise ValueError('invalid landmark image or viewport budget')
    return image.width, image.height


def _perspective_frame(v, f, image, candidate):
    width, height = _image_view(image)
    v, f = _mesh(v, f)
    screen = project_landmarks(v, candidate).astype(np.float32)
    if not np.isfinite(screen).all() or np.any(screen[:, 2] <= 0):
        raise ValueError('perspective depth exceeds the native raster range')
    ids, depth = _raster(screen, f, width, height)
    return screen, f, ids, depth


def render_anchor_camera(v, f, image, candidate):
    """Return native IDs and depth; perspective Z is reciprocal world distance."""
    camera = _replay_camera(candidate)
    if camera[0] == 'orthographic':
        return render_fit(v, f, image, {'camera': candidate.get('camera', candidate)})
    _, _, ids, depth = _perspective_frame(v, f, image, candidate)
    return ids, depth


def observe_anchor_camera(v, f, image, candidate, labels, strength, parents):
    """Use calibrated native pixel votes and visible same-parent perspective bridges."""
    from cym_photo_evidence import _ballots, _projected_area, _supported_components, observe_camera

    camera = _replay_camera(candidate)
    if camera[0] == 'orthographic':
        return observe_camera(
            v, f, image, {'camera': candidate.get('camera', candidate)}, labels, strength, parents
        )
    width, height = _image_view(image)
    shape = (height, width)
    if (
        labels.shape != shape
        or labels.dtype.kind not in 'iu'
        or labels.min() < 0
        or labels.max() > 65535
        or strength.shape != shape
        or strength.dtype.kind != 'f'
        or not np.isfinite(strength).all()
        or strength.min() < 0
        or strength.max() > 1
        or parents.shape != (len(f),)
        or parents.dtype.kind not in 'iu'
    ):
        raise ValueError('Invalid reference masks or native partition labels')
    screen, faces, ids, _ = _perspective_frame(v, f, image, candidate)
    result, totals = _ballots(ids, labels, strength, len(faces))
    if result.colors.any():
        projected = _projected_area(screen, faces)
        hidden = totals + 1 < 0.60 * projected
        result.colors[hidden] = 0
        result.samples[hidden] = 0
        from cym_anchor_subpixel import interpolate_visible_perspective

        interpolate_visible_perspective(
            v, faces, image, camera[3], screen, ids, labels, strength, parents, result, totals, projected
        )
        _supported_components(faces, parents, result)
    return result


def _triangle_depth(triangles, xy, tolerance):
    """Intersect an XY ray at its exact subpixel position."""
    edge_b, edge_c = (triangles[:, 1:] - triangles[:, :1]).transpose(1, 0, 2)
    point = xy - triangles[:, 0, :2]
    determinant = edge_b[:, 0] * edge_c[:, 1] - edge_b[:, 1] * edge_c[:, 0]
    extent = np.maximum(np.max(np.abs(edge_b[:, :2]), axis=1), np.max(np.abs(edge_c[:, :2]), axis=1))
    valid = np.abs(determinant) > 16 * np.finfo(float).eps * extent**2
    safe = np.where(valid, determinant, 1.0)
    b = (point[:, 0] * edge_c[:, 1] - point[:, 1] * edge_c[:, 0]) / safe
    c = (edge_b[:, 0] * point[:, 1] - edge_b[:, 1] * point[:, 0]) / safe
    weights = np.column_stack((1.0 - b - c, b, c))
    inside = valid & (weights.min(axis=1) >= -tolerance)
    depth = np.einsum('ij,ij->i', triangles[:, :, 2], weights)
    return inside, depth, determinant, weights


def _same_boundary(faces, owner, competing, weight):
    # Only a real shared edge, observed at the edge, can explain a depth tie.
    owner_vertices = faces[owner]
    common = (faces[competing, :, None] == owner_vertices[None, None, :]).any(axis=1)
    missed = np.argmax(~common, axis=1)
    return (common.sum(axis=1) == 2) & (np.abs(weight[missed]) <= 2.0e-5)


def _front_hits(screen, faces, tests):
    """Check all triangles along a few rays without allocating a full image."""
    bound_epsilon = 2.0e-4
    for start in range(0, len(faces), 65536):
        triangles = screen[faces[start : start + 65536]]
        low = triangles[:, :, :2].min(axis=1) - bound_epsilon
        high = triangles[:, :, :2].max(axis=1) + bound_epsilon
        for row in tests:
            xy = row['point'][:2]
            nearby = np.flatnonzero(
                (low[:, 0] <= xy[0]) & (high[:, 0] >= xy[0]) & (low[:, 1] <= xy[1]) & (high[:, 1] >= xy[1])
            )
            if not len(nearby):
                continue
            inside, depth, _, _ = _triangle_depth(triangles[nearby], xy, 1.0e-9)
            if not inside.any():
                continue
            native = start + nearby[inside]
            depth = depth[inside]
            greatest = int(np.argmax(depth))
            if depth[greatest] > row['frontDepth']:
                row['frontDepth'] = float(depth[greatest])
                row['frontFace'] = int(native[greatest])
            equal = (np.abs(depth - row['ownDepth']) <= row['zTolerance']) & (native != row['face'])
            ties = native[equal]
            if len(ties) and not _same_boundary(faces, row['face'], ties, row['weights']).all():
                row['coincident'] = True


def verify_landmark_visibility(v, f, world_xyz, face_ids, candidate, *, size):
    """Require every fitted inlier to be on its front-facing, unobstructed native face."""
    try:
        v, f = _mesh(v, f)
        world = np.asarray(world_xyz, dtype=float)
        faces = np.asarray(face_ids)
        dimensions = np.asarray(size, dtype=float)
        indices = np.asarray(candidate.get('inliers', list(range(len(world)))))
        if (
            world.ndim != 2
            or world.shape[1] != 3
            or not 1 <= len(world) <= 12
            or not np.isfinite(world).all()
            or faces.shape != (len(world),)
            or faces.dtype.kind not in 'iu'
            or faces.min() < 0
            or faces.max() >= len(f)
            or dimensions.shape != (2,)
            or not np.isfinite(dimensions).all()
            or (dimensions < 1).any()
            or np.prod(dimensions) > _MAX_PIXELS
            or not np.equal(dimensions, np.round(dimensions)).all()
            or indices.ndim != 1
            or not 1 <= len(indices) <= len(world)
            or indices.dtype.kind not in 'iu'
            or indices.min() < 0
            or indices.max() >= len(world)
            or len(np.unique(indices)) != len(indices)
        ):
            raise ValueError('invalid native landmark visibility input')
        camera = _replay_camera(candidate)
        screen = _project_points(v, camera)
        points = _project_points(world[indices], camera)
    except (AttributeError, ValueError, TypeError, OverflowError) as error:
        return dict(
            status='abstain',
            reason='invalid_visibility_input',
            details=str(error),
            visible=[],
            rejected=[],
            checks=[],
        )

    checks = []
    ready = []
    # This is only numerical tie tolerance; the source-pick tolerance is separate.
    depth_roundoff = (
        128 * np.finfo(float).eps * max(float(np.abs(screen[:, 2]).max()), np.finfo(float).tiny)
    )
    for index, point in zip(indices, points):
        face = int(faces[index])
        item = dict(index=int(index), face=face, pixel=point[:2].tolist())
        checks.append(item)
        if np.any((point[:2] < 0.0) | (point[:2] >= dimensions)):
            item['reason'] = 'outside_image'
            continue
        triangle = screen[f[face : face + 1]]
        contained, depth, determinant, weights = _triangle_depth(triangle, point[:2], 2.0e-5)
        if not contained[0]:
            item['reason'] = 'anchor_misses_native_face'
            continue
        # In both proper camera conventions a front-facing winding has negative
        # signed area on the y-down image plane.
        if determinant[0] >= 0:
            item['reason'] = 'native_face_back_facing'
            continue
        delta = abs(depth[0] - point[2])
        if camera[0] == 'perspective':
            delta *= camera[3] / point[2]
        if delta > 0.02:
            item['reason'] = 'anchor_not_on_native_face'
            continue
        ready.append(
            dict(
                check=item,
                point=point,
                face=face,
                ownDepth=float(depth[0]),
                frontFace=face,
                frontDepth=float(depth[0]),
                weights=weights[0],
                zTolerance=depth_roundoff,
                coincident=False,
            )
        )

    if ready:
        _front_hits(screen, f, ready)
    for row in ready:
        item = row['check']
        item['frontFace'] = row['frontFace']
        if row['frontDepth'] > row['ownDepth'] + row['zTolerance']:
            item['reason'] = 'occluded_by_native_face'
        elif row['coincident']:
            item['reason'] = 'coincident_native_face'
        else:
            item['reason'] = 'visible'

    visible = [item['index'] for item in checks if item['reason'] == 'visible']
    rejected = [item['index'] for item in checks if item['reason'] != 'visible']
    return dict(
        status='ok' if not rejected else 'abstain',
        reason='all_inliers_visible' if not rejected else 'unverified_native_landmarks',
        visible=visible,
        rejected=rejected,
        checks=checks,
    )
