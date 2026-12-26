"""Conservative perspective color bridges supported by native subpixel depth rays."""

import numpy as np
from cym_reference_fit import _raster
from scipy.spatial import cKDTree

_MAX_FINE_PIXELS = 5_000_000
_MAX_FINE_FACES = 150_000
_MAX_OVERLAP_TESTS = 16_000_000
_PIXEL_STRENGTH = 0.38
_TANGENT_DEPTH_PX = 0.30
_NORMAL_ALIGNMENT = np.cos(np.deg2rad(25.0))


def _donor_pixels(ids, image, labels, strength, parents, direct_colors):
    h, w = ids.shape
    donors = np.zeros(ids.shape, bool)
    if min(h, w) < 3:
        return donors
    alpha = np.asarray(image.convert("RGBA").getchannel("A"))
    visible = ids >= 0
    supported = visible & (alpha >= 224) & (labels > 0) & (strength >= _PIXEL_STRENGTH)
    supported[visible] &= direct_colors[ids[visible]] == labels[visible]
    # No inferred evidence next to the mask edge, a color edge, another
    # parent, or an original pixel without a directly supported face.
    inside = (slice(1, -1), slice(1, -1))
    center_id = ids[inside]
    center_parent = parents[np.maximum(0, center_id)]
    matching = supported[inside].copy()
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        side = (slice(1 + dy, h - 1 + dy), slice(1 + dx, w - 1 + dx))
        matching &= (
            supported[side]
            & (labels[side] == labels[inside])
            & (parents[np.maximum(0, ids[side])] == center_parent)
        )
    donors[inside] = matching
    return donors


def _winding(triangles):
    a, b, c = triangles[:, :, :2].transpose(1, 0, 2)
    u, v = b - a, c - a
    return u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]


def _depth_on_plane(triangles, points):
    a, b, c = triangles.transpose(1, 0, 2)
    u, v = b - a, c - a
    q = points - a[:, :2]
    det = u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]
    safe = np.where(np.abs(det) > 1.0e-10, det, 1.0)
    p = (q[:, 0] * v[:, 1] - q[:, 1] * v[:, 0]) / safe
    r = (u[:, 0] * q[:, 1] - u[:, 1] * q[:, 0]) / safe
    return a[:, 2] + p * u[:, 2] + r * v[:, 2], det


def _normal_agreement(vertices, faces, left, right):
    unique, inverse = np.unique(np.r_[left, right], return_inverse=True)
    a, b, c = vertices[faces[unique]].astype(float).transpose(1, 0, 2)
    normal = np.cross(b - a, c - a)
    magnitude = np.linalg.norm(normal, axis=1)
    normal /= np.maximum(magnitude[:, None], np.finfo(float).tiny)
    lhs, rhs = inverse[: len(left)], inverse[len(left) :]
    return np.einsum("ij,ij->i", normal[lhs], normal[rhs]) >= _NORMAL_ALIGNMENT


def _footprint_counts(triangles, width, height):
    """Count the same ray centers as the depth raster, before occlusion."""
    counts = np.zeros(len(triangles), dtype=np.int32)
    for start in range(0, len(triangles), 2048):
        stop = start + 2048
        xy = triangles[start:stop, :, :2]
        lower = np.clip(np.ceil(xy.min(axis=1) - 0.5), 0, [width, height]).astype(np.int32)
        upper = np.clip(np.floor(xy.max(axis=1) - 0.5) + 1, 0, [width, height]).astype(np.int32)
        w, h = np.maximum(0, upper - lower).T
        tests = w * h
        ends = np.cumsum(tests, dtype=np.int64)
        if not len(ends) or ends[-1] == 0:
            continue
        flat = np.arange(ends[-1])
        face = np.searchsorted(ends, flat, side="right")
        local = flat - ends[face] + tests[face]
        x = lower[face, 0] + local % w[face]
        y = lower[face, 1] + local // w[face]
        a, b, c = xy[face].transpose(1, 2, 0)
        det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        dx = x.astype(np.float32) + 0.5 - c[0]
        dy = y.astype(np.float32) + 0.5 - c[1]
        with np.errstate(divide="ignore", invalid="ignore"):
            p = ((b[1] - c[1]) * dx + (c[0] - b[0]) * dy) / det
            q = ((c[1] - a[1]) * dx + (a[0] - c[0]) * dy) / det
            inside = (np.abs(det) > 1.0e-10) & (p >= -1.0e-6) & (q >= -1.0e-6) & (1 - p - q >= -1.0e-6)
        counts[start:stop] = np.bincount(face[inside], minlength=len(xy))
    return counts


def _fine_raster(screen, faces, donors):
    y, x = np.nonzero(donors)
    bounds = (
        max(0, int(x.min()) - 2),
        max(0, int(y.min()) - 2),
        min(donors.shape[1], int(x.max()) + 3),
        min(donors.shape[0], int(y.max()) + 3),
    )
    left, top, right, bottom = bounds
    for factor in (5, 3):
        w, h = (right - left) * factor, (bottom - top) * factor
        if w * h > _MAX_FINE_PIXELS:
            continue
        expanded = screen.copy()
        expanded[:, 0] = (expanded[:, 0] - left) * factor
        expanded[:, 1] = (expanded[:, 1] - top) * factor
        try:
            ids, depth = _raster(expanded, faces, w, h)
        except ValueError as error:
            if "raster budget" not in str(error):
                raise
            continue
        return expanded, ids, depth, factor, bounds
    return None


def _triangle_overlap(a, b):
    """Detect positive projected overlap, excluding a shared edge or point."""
    result = np.ones(len(a), bool)
    for own, other in ((a, b), (b, a)):
        edge = np.roll(own, -1, axis=1) - own
        axes = np.stack((-edge[:, :, 1], edge[:, :, 0]), axis=2)
        left = np.einsum("nai,nvi->nav", axes, own)
        right = np.einsum("nai,nvi->nav", axes, other)
        span = np.minimum(left.max(axis=2), right.max(axis=2)) - np.maximum(
            left.min(axis=2), right.min(axis=2)
        )
        # One millionth of a source pixel excludes numerical edge contact.
        result &= np.all(span > 1.0e-6 * np.linalg.norm(axes, axis=2), axis=1)
    return result


def _maybe_in_front(target, other, margin):
    """Upper-bound the reciprocal-depth difference on the overlapping polygon."""
    upper_at_target = np.maximum.reduce(
        [_depth_on_plane(other, target[:, j, :2])[0] - target[:, j, 2] for j in range(3)]
    )
    upper_at_other = np.maximum.reduce(
        [other[:, j, 2] - _depth_on_plane(target, other[:, j, :2])[0] for j in range(3)]
    )
    # The difference is affine, so its maximum over the common polygon is
    # bounded by the maximum over either of the full triangles.
    return np.minimum(upper_at_target, upper_at_other) >= -margin


def _continuous_occlusion(screen, faces, candidates):
    """Reject front overlaps even when they fit between all of the fine rays."""
    triangles = screen[faces]
    low, high = triangles.min(axis=1), triangles.max(axis=1)
    lower = low[candidates].min(axis=0)
    higher = high[candidates].max(axis=0)
    coordinate = (low[:, :2] + high[:, :2]) / 2
    radius = (high[:, :2] - low[:, :2]).max(axis=1) / 2
    present = np.flatnonzero(
        (high[:, 0] >= lower[0])
        & (low[:, 0] <= higher[0])
        & (high[:, 1] >= lower[1])
        & (low[:, 1] <= higher[1])
        & (high[:, 2] >= lower[2] * 0.999999)
        & (np.abs(_winding(triangles)) > 1.0e-10)
    )
    # A radius bucket bounds query sizes when one coarse triangle shares
    # a small screen area with many finely subdivided native faces.
    tiers = [1 / 8, 1 / 4, 1 / 2, 1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0, 512.0]
    source_bands = np.searchsorted(tiers, radius[present])
    target_bands = np.searchsorted(tiers, radius[candidates])
    blocked = np.zeros(len(candidates), bool)
    spent = 0
    for band in np.unique(source_bands):
        native = present[source_bands == band]
        target_tree = cKDTree(coordinate[native])
        reach = float(radius[native].max())
        for stratum in np.unique(target_bands):
            selection = np.flatnonzero((target_bands == stratum) & ~blocked)
            if not len(selection):
                continue
            max_radius = reach + float(radius[candidates[selection]].max()) + 1.0e-6
            for start in range(0, len(selection), 2048):
                group = selection[start : start + 2048]
                cloud = coordinate[candidates[group]]
                amount = target_tree.query_ball_point(cloud, max_radius, p=np.inf, return_length=True).sum()
                spent += int(amount)
                if amount > 400_000 or spent > _MAX_OVERLAP_TESTS:
                    return np.ones(len(candidates), bool)
                pairs = cKDTree(cloud).sparse_distance_matrix(
                    target_tree, max_radius, p=np.inf, output_type="coo_matrix"
                )
                base = group[pairs.row]
                foreground, possible = candidates[base], native[pairs.col]
                margin = 8 * np.finfo(np.float32).eps * np.maximum(high[foreground, 2], high[possible, 2])
                compare = (
                    (foreground != possible)
                    & (high[possible, 2] >= low[foreground, 2] - margin)
                    & (low[possible, 0] < high[foreground, 0])
                    & (low[foreground, 0] < high[possible, 0])
                    & (low[possible, 1] < high[foreground, 1])
                    & (low[foreground, 1] < high[possible, 1])
                )
                positions = np.flatnonzero(compare)
                a = triangles[foreground[positions]].astype(float)
                b = triangles[possible[positions]].astype(float)
                overlap = _triangle_overlap(a[:, :, :2], b[:, :, :2])
                nearby = positions[overlap]
                ahead = _maybe_in_front(a[overlap], b[overlap], margin[nearby])
                blocked[base[nearby[ahead]]] = True
    return blocked


def interpolate_visible_perspective(
    v, faces, image, focal, screen, ids, labels, strength, parents, result, totals, projected
):
    """Connect verified subpixel witnesses without adding new photo pixel votes."""
    donors = _donor_pixels(ids, image, labels, strength, parents, result.colors)
    if not donors.any():
        return
    fine = _fine_raster(screen, faces, donors)
    if fine is None:
        return
    expanded, hits, near, factor, bounds = fine
    left, top = bounds[:2]
    yy, xx = np.nonzero(hits >= 0)
    native = hits[yy, xx]
    each = np.bincount(native, minlength=len(faces))
    cx, cy = left + xx // factor, top + yy // factor
    origin = ids[cy, cx]
    candidate = (
        (totals[native] == 0) & (projected[native] > 1.0e-8) & (projected[native] <= 1.0) & donors[cy, cx]
    )
    native, origin, xx, yy, cx, cy = (value[candidate] for value in (native, origin, xx, yy, cx, cy))
    same = parents[native] == parents[origin]
    native, origin, xx, yy, cx, cy = (value[same] for value in (native, origin, xx, yy, cx, cy))
    if not len(native):
        return
    # Only tightly local footprints can share one original photo pixel.
    targets = screen[faces[native]]
    donor_tri = screen[faces[origin]]
    xy = np.column_stack((left + (xx + 0.5) / factor, top + (yy + 0.5) / factor))
    extrapolated, donor_det = _depth_on_plane(donor_tri, xy)
    actual = near[yy, xx]
    distance = focal * np.abs(actual - extrapolated) / actual
    geometric = (
        (_winding(targets) < -1.0e-10)
        & (donor_det < -1.0e-10)
        & (distance <= _TANGENT_DEPTH_PX)
        & (np.ptp(targets[:, :, :2], axis=1).max(axis=1) <= 2.0)
    )
    eligible = np.flatnonzero(geometric)
    if not len(eligible):
        return
    if len(np.unique(native[eligible])) > _MAX_FINE_FACES:
        return
    fit = eligible[_normal_agreement(v, faces, native[eligible], origin[eligible])]
    # Every winning ray on a proposed face must agree. No minority samples
    # may quietly acquire the chip color of the strongest nearby donor.
    selected, inverse, passing = np.unique(native[fit], return_inverse=True, return_counts=True)
    if not len(selected):
        return
    photo = labels[cy[fit], cx[fit]]
    minimum = np.full(len(selected), 65535, np.uint16)
    maximum = np.zeros(len(selected), np.uint16)
    np.minimum.at(minimum, inverse, photo)
    np.maximum.at(maximum, inverse, photo)
    reliable = (passing == each[selected]) & (minimum == maximum)
    selected, color = selected[reliable], minimum[reliable]
    if not len(selected):
        return
    triangles = expanded[faces[selected]]
    w, h = hits.shape[1], hits.shape[0]
    inside = (triangles[:, :, :2].min(axis=1) >= 0).all(axis=1) & (
        triangles[:, :, :2].max(axis=1) <= [w, h]
    ).all(axis=1)
    selected, color, triangles = selected[inside], color[inside], triangles[inside]
    complete = _footprint_counts(triangles, w, h) == each[selected]
    selected, color = selected[complete], color[complete]
    if len(selected):
        exposed = ~_continuous_occlusion(screen, faces, selected)
        result.colors[selected[exposed]] = color[exposed]
