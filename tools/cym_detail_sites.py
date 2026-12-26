"""Find camera targets on the current depth buffer. These are never edit masks."""

import numpy as np
from cym_review_views import _check_current, _current_views, _replay_raster
from cym_surface import _face_geometry
from scipy import ndimage

# A candidate needs several independent normal samples over its short span.
# The final close-up fit checks the full perimeter and the native mesh again.
_WINDOW = 5
_MIN_SPAN = 7
_MIN_PIXELS = 3 * _MIN_SPAN**2
_MAX_CHECKS = 100
_MAX_TARGETS = 6


def _stable_regions(scene, ids, depth, basis, labels, allowed):
    visible = (ids >= 0) & np.isfinite(depth)
    parents = np.zeros(ids.shape, dtype=np.int64)
    parents[visible] = labels[ids[visible]]
    visible &= np.isin(parents, allowed)
    normals = np.zeros((*ids.shape, 3), dtype=np.float32)
    faces, inverse = np.unique(ids[visible], return_inverse=True)
    if len(faces):
        directions, _ = _face_geometry(scene.v, scene.f[faces])
        projected = directions @ basis.T
        projected[projected[:, 2] < 0] *= -1
        normals[visible] = projected[inverse]
    avg = ndimage.uniform_filter(normals, size=(_WINDOW, _WINDOW, 1), mode="constant")
    # For unit normals, 1 - |mean|² measures angular dispersion in a neighbourhood.
    consistent = np.sum(avg**2, axis=2) > 1 - 0.12**2
    low = ndimage.minimum_filter(parents, size=_WINDOW, mode="constant")
    high = ndimage.maximum_filter(parents, size=_WINDOW, mode="constant")
    return ndimage.label(consistent & (normals[..., 2] > 0.34) & (low == high))[0], parents, normals


def _shoulder(depth, parents, parent, regions, index, bounds, origin, axis, span, warp):
    # Sample a band beyond the rim, in projected pixels. Include hidden, clipped
    # and foreign-parent samples in the denominator, never in the height fit.
    y, x = bounds
    radius = max(_WINDOW, min(24, int(np.ceil(0.36 * span))))
    height, width = depth.shape
    x0, y0 = max(0, x.start - radius), max(0, y.start - radius)
    x1, y1 = min(width - 1, x.stop + radius), min(height - 1, y.stop + radius)
    if 0 in (x0, y0) or x1 == width - 1 or y1 == height - 1:
        return None
    roi = np.s_[y0 : y1 + 1, x0 : x1 + 1]
    distance = ndimage.distance_transform_edt(regions[roi] != index)
    ring = (distance > radius * 0.64) & (distance <= radius)
    seen = ring & (parents[roi] == parent)
    if not seen.any():
        return None
    rows, cols = np.nonzero(seen)
    samples = np.column_stack((cols + x0, rows + y0, depth[roi][seen]))
    drops = (origin - samples) @ axis
    step = float(np.median(drops))
    # Require a closed rise above pixel noise, relative scale and cap warp.
    closed = np.count_nonzero(drops > max(0.35, 0.024 * span, 1.8 * warp)) / int(ring.sum())
    if closed < 0.85 or not 0.035 < step / span < 0.9:
        return None
    return {"box": [x0, y0, x1, y1], "visibleStepFraction": round(closed, 3)}


def _sites(ids, depth, regions, parents, normals):
    counts = np.bincount(regions.ravel())
    windows = ndimage.find_objects(regions)
    for index in np.argsort(-counts[1:], kind="stable")[:_MAX_CHECKS] + 1:
        if counts[index] < _MIN_PIXELS:
            break
        y, x = windows[index - 1]
        if min(x.stop - x.start, y.stop - y.start) < _MIN_SPAN:
            continue
        rows, cols = np.nonzero(regions[y, x] == index)
        rows += y.start
        cols += x.start
        # Reject single facets and simple bevels which have no reliable
        # subdivision for mapping a new boundary onto existing native faces.
        if len(np.unique(ids[rows, cols])) < 3 * _WINDOW:
            continue
        parent = int(parents[rows[0], cols[0]])
        points = np.column_stack((cols, rows, depth[rows, cols]))
        origin = points.mean(axis=0)
        delta = points - origin
        axes = np.linalg.eigh(delta.T @ delta)[1]
        axis = axes[:, 0] * np.sign(axes[2, 0])
        local = delta @ axes
        _, span, length = np.ptp(local, axis=0)
        if axis[2] < 0.36 or span < _MIN_SPAN or span < length * 0.07:
            continue
        if len(points) < 0.43 * span * length * axis[2]:
            continue
        warp = np.quantile(abs(local[:, 0]), 0.95)
        aligned = np.quantile(normals[rows, cols] @ axis, 0.10)
        if warp > 0.04 * span or aligned < np.cos(np.deg2rad(12)):
            continue
        shoulder = _shoulder(depth, parents, parent, regions, index, (y, x), origin, axis, span, warp)
        if shoulder:
            yield {"label": parent, "corePixels": len(points), **shoulder}


def _curved_sites(ids, depth, parents, normals, label):
    """Suggest where to look. A single depth image can never confirm a raised detail."""
    from cym_relief import _background_fit, _predict

    # Group rapid changes of normal at the same scale as the cap detector.
    # A connected edge of the model is not a pattern on the surface.
    inside = (ids >= 0) & (parents == label) & (normals[..., 2] > .15)
    valid = ndimage.minimum_filter(inside, size=_WINDOW, mode="constant")
    avg = ndimage.uniform_filter(normals, size=(_WINDOW, _WINDOW, 1), mode="constant")
    peaks = valid & (1 - np.sum(avg**2, axis=2) > np.sin(np.radians(9)) ** 2)
    radius = _MIN_SPAN // 2
    expanded = ndimage.maximum_filter(peaks, size=_MIN_SPAN)
    components, _ = ndimage.label(expanded, structure=np.ones((3, 3)))
    sizes = np.bincount(components[peaks])
    windows = ndimage.find_objects(components)
    suggestions = []
    # Bound robust fits even on a scan with many noisy facets.
    for index in np.argsort(-sizes[1:], kind="stable")[:4 * _MAX_TARGETS] + 1:
        core = int(sizes[index])
        if core < 2 * _WINDOW**2:
            break
        y, x = windows[index - 1]
        width, height = x.stop - x.start - 2 * radius, y.stop - y.start - 2 * radius
        if min(width, height) < _MIN_SPAN or max(width, height) > min(ids.shape) / 3:
            continue
        # Leave the outer ~14% on each side for fitting a local quadratic support.
        pad = max(2 * radius, round(max(width, height) * .18))
        x0, x1 = x.start + radius - pad, x.stop - radius + pad
        y0, y1 = y.start + radius - pad, y.stop - radius + pad
        if (min(x0, y0) <= 0 or x1 >= ids.shape[1] or y1 >= ids.shape[0]
                or min(x1 - x0, y1 - y0) < 24):
            continue
        roi = np.s_[y0:y1, x0:x1]
        local = depth[roi].astype(np.float64)
        if not np.isfinite(local).all() or (parents[roi] != label).any():
            continue
        v, u = np.mgrid[-1:1:complex(y1 - y0), -1:1:complex(x1 - x0)]
        rim = np.maximum(abs(u), abs(v)) > .72
        fit = _background_fit(u[rim], v[rim], local[rim])
        if fit is None:
            continue
        surface, _, sigma, _ = fit
        residual = (local - _predict(surface, u, v))[peaks[roi]]
        low, high = np.quantile(residual, [.10, .90])
        # Favor positive relief over sockets, deep creases and rough backing.
        # Three pixels matches the local relief detector, three sigma rejects noise.
        if high < max(3., 3 * sigma, -low):
            continue
        data = {"label": label, "corePixels": core, "box": [x0, y0, x1 - 1, y1 - 1], "feature": "relief"}
        suggestions.append((high / max(1., sigma), data))
    return [s for _, s in sorted(suggestions, key=lambda item: -item[0])]


def inspect_detail_sites(scene, view_id, *, label=None, curved=False):
    if not isinstance(view_id, str) or not 1 <= len(view_id) <= 96:
        raise ValueError("Choose a current unfiltered view")
    if label is not None and (type(label) is not int or label not in scene.names):
        raise ValueError("Choose an existing named parent")
    if curved and label is None:
        raise ValueError("Choose a named parent for a curved surface")
    revision, labels, history, meta, frames, cameras, _ = _current_views(scene, [view_id])
    ids, depth, basis = _replay_raster(scene, cameras[0], frames[0])
    allowed = list(scene.names) if label is None else [label]
    regions, parents, normals = _stable_regions(scene, ids, depth, basis, labels, allowed)
    sites = list(_sites(ids, depth, regions, parents, normals))
    if curved:
        sites = _curved_sites(ids, depth, parents, normals, label) + sites
    _check_current(scene, [view_id], revision, labels, history, meta)
    return {"revision": revision, "view": view_id, "sites": sites[:_MAX_TARGETS]}
