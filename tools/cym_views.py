"""Orthographic model inspection with stable production face IDs.

Requires NumPy and Pillow. Rendering runs locally on the CPU.
"""

from collections import OrderedDict
from dataclasses import dataclass
from io import BytesIO
from threading import Lock
from uuid import uuid4

import numpy as np
from PIL import Image, ImageColor


SIZE = 768
MARGIN = 28
CACHE_SIZE = 6
_PALETTE = np.array([
    [230, 139, 81], [101, 181, 233], [126, 203, 121], [222, 134, 184],
    [231, 199, 100], [157, 148, 235], [94, 204, 186], [234, 124, 117],
    [186, 199, 108], [165, 174, 209], [211, 161, 122], [113, 193, 159],
], dtype=np.float32)


@dataclass(frozen=True)
class _Frame:
    ids: np.ndarray
    depth: np.ndarray
    basis: np.ndarray
    origin: np.ndarray
    scale: float


@dataclass(frozen=True)
class _View:
    azimuth: float
    elevation: float
    zoom: float
    focus: np.ndarray | None
    clip: np.ndarray | None
    only: np.ndarray | None
    hide: np.ndarray | None


def _snapshot(values, dtype=None):
    if values is None:
        return None
    copy = np.array(values, dtype=dtype, copy=True)
    copy.setflags(write=False)
    return copy


def _orbit_angle(value):
    # A tiny negative pitch can round up to 360 after the modulo.
    angle = value % 360
    return 0.0 if angle == 360 else angle


def _camera(azimuth, elevation):
    az, el = np.deg2rad([azimuth, elevation])
    right = np.array([np.cos(az), np.sin(az), 0])
    up = np.array([-np.sin(az)*np.sin(el), np.cos(az)*np.sin(el), np.cos(el)])
    return np.stack([right, -up, np.cross(right, up)])


def _rasterize(screen, faces, face_ids, clip, *, viewport=None):
    """Keep the frontmost surface in a (width, height) pixel viewport."""
    width, height = (SIZE, SIZE) if viewport is None else viewport
    if type(width) is not int or type(height) is not int or min(width, height) < 1:
        raise ValueError("Raster viewport must have positive integer dimensions")
    limits = (width, height)
    depth = np.full(width * height, -np.inf, dtype=np.float32)
    ids = np.full(width * height, len(faces), dtype=np.int32)
    for start in range(0, len(face_ids), 65536):
        index = face_ids[start:start+65536]
        triangles = screen[faces[index]]
        a, b, c = triangles[:, :, :2].transpose(1, 0, 2)
        low = np.minimum(np.minimum(a, b), c)
        high = np.maximum(np.maximum(a, b), c)
        lower = np.clip(np.ceil(low - .5), 0, limits).astype(np.int32)
        upper = np.clip(np.floor(high - .5) + 1, 0, limits).astype(np.int32)
        widths, heights = np.maximum(0, upper - lower).T
        counts = widths * heights
        candidates = counts > 0
        index, triangles, lower, widths, counts = (
            values[candidates] for values in (index, triangles, lower, widths, counts)
        )
        offsets = np.cumsum(counts, dtype=np.int64)
        if not len(offsets):
            continue
        for offset in range(0, int(offsets[-1]), 262144):
            flat = np.arange(offset, min(offset + 262144, offsets[-1]))
            tri = np.searchsorted(offsets, flat, side="right")
            local = flat - offsets[tri] + counts[tri]
            x = lower[tri, 0] + local % widths[tri]
            y = lower[tri, 1] + local // widths[tri]
            a, b, c = triangles[tri].transpose(1, 2, 0)
            det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
            dx = x.astype(np.float32) + .5 - c[0]
            dy = y.astype(np.float32) + .5 - c[1]
            with np.errstate(divide="ignore", invalid="ignore"):
                p = ((b[1] - c[1]) * dx + (c[0] - b[0]) * dy) / det
                q = ((c[1] - a[1]) * dx + (a[0] - c[0]) * dy) / det
                r = 1 - p - q
            hit = (abs(det) > 1e-10) & (p >= -1e-6) & (q >= -1e-6) & (r >= -1e-6)
            x, y, tri = x[hit], y[hit], tri[hit]
            z = p[hit] * a[2, hit] + q[hit] * b[2, hit] + r[hit] * c[2, hit]
            if clip is not None:
                nx, ny, nz, cutoff = clip
                kept = nx * (x + .5) + ny * (y + .5) + nz * z <= cutoff
                x, y, tri, z = x[kept], y[kept], tri[kept], z[kept]
            pixels = y * width + x
            better = z > depth[pixels]
            ids[pixels[better]] = len(faces)
            np.maximum.at(depth, pixels, z)
            front = z == depth[pixels]
            np.minimum.at(ids, pixels[front], index[tri[front]])
    ids[ids == len(faces)] = -1
    return ids.reshape(height, width), depth.reshape(height, width)


def _visible_face_ids(ids):
    return np.unique(ids[ids >= 0])


def _majority(ids, mask):
    visible = ids >= 0
    keys, inverse, counts = np.unique(ids[visible], return_inverse=True, return_counts=True)
    votes = np.bincount(inverse, weights=mask[visible], minlength=len(keys))
    return keys[2 * votes > counts]


def _label_colors(labels, colors):
    # Map the visible label set, so sparse or very large IDs cost no extra space.
    unique, inverse = np.unique(labels, return_inverse=True) if colors else (labels, None)
    rgb = _PALETTE[(unique.astype(np.uint64) * 2654435761 >> 24) % len(_PALETTE)]
    if inverse is None:
        return rgb
    for index, label in enumerate(unique):
        override = colors.get(int(label))
        if override is not None:
            rgb[index] = ImageColor.getcolor(override, "RGB")
    return rgb[inverse]


def _image(ids, depth, normals, basis, labels, mode, colors):
    yy, xx = np.mgrid[:SIZE, :SIZE]
    vignette = np.clip(((xx - SIZE / 2)**2 + (yy - SIZE * .42)**2) / SIZE**2, 0, 1)
    paper = np.array([247, 249, 252], dtype=np.float32) - (24 * vignette)[..., None]
    visible = ids >= 0
    if visible.any():
        shown = ids[visible]
        view_normals = normals[shown] @ basis.astype(np.float32).T
        view_normals *= np.where(view_normals[:, 2:3] < 0, -1., 1.)
        key = np.maximum(0, view_normals @ np.array([-.38, -.46, .80], np.float32))
        fill = np.maximum(0, view_normals @ np.array([.68, .27, .68], np.float32))
        light = .49 + .40 * key + .12 * fill

        # Local depth contrast reveals recessed features without changing hit geometry.
        relief = np.zeros_like(depth)
        for step_y, step_x in ((0, 3), (3, 0), (0, -3), (-3, 0)):
            neighbor = np.roll(depth, (step_y, step_x), axis=(0, 1))
            with np.errstate(invalid="ignore"):
                change = np.maximum(0, neighbor - depth - 1.5)
            relief += np.where(visible, np.clip(change / 10, 0, 1), 0)
        light *= 1 - .11 * relief[visible]

        if mode == "labels":
            color = _label_colors(labels[shown], colors)
        else:
            color = np.array([231, 225, 214], dtype=np.float32)
        paper[visible] = np.clip(color * light[:, None], 0, 255)

    out = BytesIO()
    Image.fromarray(paper.astype(np.uint8)).save(out, format="JPEG", quality=92, subsampling=0)
    return out.getvalue()


class Views:
    """Render a fixed mesh in production face order and pick recent image pixels.

    Camera angles are degrees. Azimuth zero looks from -Y and elevation 90 from +Z.
    Projection of a world vector p is (p - origin) @ basis.T * pixels_per_unit
    plus [width/2, height/2, 0]. The depth axis points toward the camera.
    An optional history retains camera parameters for the latest nonempty views.
    """

    def __init__(self, v, f, labels, *, history_size: int = 0):
        if history_size < 0:
            raise ValueError("history_size must be nonnegative")
        vertices, f = np.asarray(v), np.asarray(f)
        if (vertices.ndim != 2 or vertices.shape[1] != 3 or not len(vertices)
                or not np.isfinite(vertices).all()):
            raise ValueError("vertices must be a nonempty finite N×3 array")
        if (f.ndim != 2 or f.shape[1] != 3 or f.dtype.kind not in "iu" or not len(f)
                or f.min() < 0 or f.max() >= len(vertices)
                or len(f) > np.iinfo(np.int32).max):
            raise ValueError("faces must contain valid vertex indices in an N×3 integer array")
        lo, hi = vertices.min(axis=0).astype(float), vertices.max(axis=0).astype(float)
        self._center = (lo + hi) / 2
        self._v = (vertices - self._center).astype(np.float32)
        self._f = np.array(f, dtype=np.uint32, order="C")
        self._face_ids = np.arange(len(f), dtype=np.int32)
        self._normals = np.empty((len(f), 3), np.float32)
        for start in range(0, len(f), 65536):
            stop = start + 65536
            a, b, c = self._v[self._f[start:stop]].transpose(1, 0, 2)
            normals = np.cross(b - a, c - a)
            length = np.linalg.norm(normals, axis=1, keepdims=True)
            self._normals[start:stop] = normals / np.maximum(length, 1e-25)
        self._frames = OrderedDict()
        self._history = OrderedDict()
        self._history_size = history_size
        self._lock = Lock()
        self.set_labels(labels)

    def set_labels(self, labels):
        """Replace region labels and invalidate pick coordinates from older views."""
        labels = np.asarray(labels)
        if labels.shape != (len(self._f),) or labels.dtype.kind not in "iu":
            raise ValueError("labels must contain one integer per face")
        labels = labels.copy()
        with self._lock:
            self._labels = labels
            self._frames.clear()
            self._history.clear()

    def _project(self, azimuth, elevation, zoom, focus):
        if not np.isfinite([azimuth, elevation, zoom]).all() or zoom <= 0:
            raise ValueError("camera angles must be finite and zoom must be finite and positive")
        basis = _camera(_orbit_angle(azimuth), _orbit_angle(elevation))
        screen = self._v @ basis.astype(np.float32).T
        lo, hi = screen.min(axis=0), screen.max(axis=0)
        extent = float((hi - lo)[:2].max())
        scale = (SIZE - 2 * MARGIN) / (extent if extent > 0 else 1.) * zoom
        if not np.isfinite(scale) or scale > np.finfo(np.float32).max / max(1., extent):
            raise ValueError("zoom exceeds the supported projection range")
        if focus is None:
            center_in_camera = (lo.astype(float) + hi) / 2
            origin = self._center + center_in_camera @ basis
        else:
            origin = np.asarray(focus, dtype=float)
            if origin.shape != (3,) or not np.isfinite(origin).all():
                raise ValueError("focus must be a finite world XYZ point")
            center_in_camera = (origin - self._center) @ basis.T
        screen -= center_in_camera.astype(np.float32)
        screen *= scale
        screen[:, :2] += SIZE / 2
        if not np.isfinite(screen).all():
            raise ValueError("camera focus exceeds the supported projection range")
        return screen, basis, origin, scale

    def _raster_frame(self, view, labels):
        screen, basis, origin, scale = self._project(
            view.azimuth, view.elevation, view.zoom, view.focus,
        )

        face_ids = self._face_ids
        if view.only is not None or view.hide is not None:
            selected = np.ones(len(face_ids), dtype=bool)
            if view.only is not None:
                selected &= np.isin(labels, view.only)
            if view.hide is not None:
                selected &= ~np.isin(labels, view.hide)
            face_ids = face_ids[selected]
        plane = None
        clip = view.clip
        if clip is not None:
            if clip.shape != (4,) or not np.isfinite(clip).all() or not np.any(clip[:3]):
                raise ValueError("clip must be a finite [nx, ny, nz, d] with a nonzero normal")
            clip = clip / np.abs(clip[:3]).max()
            direction = basis @ clip[:3]
            cutoff = scale * (clip[3] - clip[:3] @ origin) + direction[:2].sum() * SIZE / 2
            plane = (*direction, cutoff)

        ids, depth = _rasterize(screen, self._f, face_ids, plane)
        return _Frame(ids, depth, basis, origin, scale)

    def _remember_frame(self, view_id, frame):
        self._frames[view_id] = frame
        self._frames.move_to_end(view_id)
        if len(self._frames) > CACHE_SIZE:
            self._frames.popitem(last=False)

    def _get_frame(self, view_id, *, touch=False):
        with self._lock:
            labels = self._labels
            frame = self._frames.get(view_id)
            if frame is not None:
                if touch:
                    self._frames.move_to_end(view_id)
                return frame, labels
            view = self._history[view_id]

        frame = self._raster_frame(view, labels)
        with self._lock:
            # A label update or a newer render can expire the view during reconstruction.
            if self._history.get(view_id) is not view:
                raise KeyError(view_id)
            self._remember_frame(view_id, frame)
        return frame, labels

    def render(self, azimuth, elevation, *, only=None, hide=None, focus=None,
               zoom=1., clip=None, mode="solid", colors: dict[int, str] | None = None):
        """Return a JPEG and JSON-ready camera metadata. The clip keeps n·p <= d.

        In labels mode, colors may override pseudocolors with material RGB base colors.
        """
        azimuth, elevation, zoom = float(azimuth), float(elevation), float(zoom)
        if mode not in ("solid", "labels"):
            raise ValueError("mode must be solid or labels")
        view = _View(azimuth, elevation, zoom, _snapshot(focus, float), _snapshot(clip, float),
                     _snapshot(only), _snapshot(hide))
        with self._lock:
            labels = self._labels
        frame = self._raster_frame(view, labels)
        basis = frame.basis
        jpeg = _image(frame.ids, frame.depth, self._normals, basis, labels, mode, colors)
        visible = frame.ids >= 0
        xs = np.flatnonzero(visible.any(axis=0))
        ys = np.flatnonzero(visible.any(axis=1))
        bounds = [int(xs[0]), int(ys[0]), int(xs[-1]), int(ys[-1])] if len(xs) else None
        view_id = uuid4().hex
        with self._lock:
            if labels is not self._labels:
                raise RuntimeError("region labels changed during rendering, request a fresh view")
            self._remember_frame(view_id, frame)
            if self._history_size and bounds is not None:
                self._history[view_id] = view
                if len(self._history) > self._history_size:
                    expired, _ = self._history.popitem(last=False)
                    self._frames.pop(expired, None)
        return jpeg, {
            "view_id": view_id,
            "width": SIZE,
            "height": SIZE,
            "pixel_bounds": [0, 0, SIZE - 1, SIZE - 1],
            "content_bounds": bounds,
            "camera": {
                "projection": "orthographic",
                "origin": frame.origin.tolist(),
                "right": basis[0].tolist(),
                "down": basis[1].tolist(),
                "toward_camera": basis[2].tolist(),
                "pixels_per_unit": frame.scale,
                "center_pixel": [SIZE / 2, SIZE / 2],
                "azimuth": azimuth,
                "elevation": elevation,
            },
        }

    def visible_faces(self, view_id):
        """Return sorted production face IDs from the view's visible pixels."""
        frame, _ = self._get_frame(view_id)
        return _visible_face_ids(frame.ids)

    def render_variant(self, view_id, labels, colors):
        """Recolor the identical depth-tested surface without disturbing picks or history."""
        frame, original = self._get_frame(view_id, touch=True)
        if labels.shape != original.shape:
            raise ValueError("Variant must have one label per face")
        return (_image(frame.ids, frame.depth, self._normals, frame.basis, labels, "labels", colors),
                _visible_face_ids(frame.ids))

    def variant_pixels(self, view_id, labels):
        """Count visible pixels of a dense review overlay without re-rendering the model."""
        frame, original = self._get_frame(view_id, touch=True)
        if labels.shape != original.shape or labels.dtype != np.uint8:
            raise ValueError("Expected a byte key per face")
        return np.bincount(labels[frame.ids[frame.ids >= 0]], minlength=256)

    def detail_card(self, direction, focus, radius, keys, colors, *, compare_key=None):
        """Render a full-depth inset without adding a camera to the live pick history."""
        if keys.dtype != np.uint8 or keys.shape != (len(self._f),) or not np.isfinite(radius) or radius <= 0:
            raise ValueError("Invalid detail extent or overlay")
        x, y, z = direction
        az = np.degrees(np.arctan2(x, -y))
        el = np.degrees(np.arctan2(z, np.hypot(x, y)))
        screen, basis, _, scale = self._project(az, el, 1., focus)
        zoom = min(80., .36 * SIZE / (scale * radius))
        screen[:, :2] -= SIZE / 2
        screen *= zoom
        screen[:, :2] += SIZE / 2
        # Bound work for tightly cropped overlapping surfaces.
        samples = 0
        for start in range(0, len(self._f), 65536):
            tri = screen[self._f[start:start + 65536], :2]
            lo = np.clip(np.ceil(tri.min(axis=1) - .5), 0, SIZE)
            hi = np.clip(np.floor(tri.max(axis=1) - .5) + 1, 0, SIZE)
            samples += np.prod(hi - lo, axis=1).sum(dtype=np.float64)
            if samples > 32_000_000:
                raise ValueError("Detail viewport exceeds the raster budget")
        ids, depth = _rasterize(screen, self._f, self._face_ids, None)
        counts = np.bincount(keys[ids[ids >= 0]], minlength=256)
        footprint = None
        if compare_key is not None:
            inside = self._face_ids[np.isin(keys, compare_key)]
            projected, _ = _rasterize(screen, self._f, inside, None)
            footprint = int(np.count_nonzero(projected >= 0))
        return (_image(ids, depth, self._normals, basis, keys, "labels", colors), counts, footprint)

    def label_raster(self, view_id):
        """Return a face raster copy, its row-major visible labels, and a pseudocolor JPEG."""
        frame, labels = self._get_frame(view_id, touch=True)
        ids = frame.ids.copy()
        jpeg = _image(ids, frame.depth, self._normals, frame.basis, labels, "labels", None)
        return ids, labels[ids[ids >= 0]], jpeg

    def outline_faces(self, view_id, polygon, parents=None):
        """Select frontmost faces by pixel majority, optionally restricted to parent labels."""
        from PIL import ImageDraw

        points = np.asarray(polygon)
        if (points.ndim != 2 or points.shape[1] != 2 or not 3 <= len(points) <= 64
                or points.dtype.kind not in 'iu' or points.min() < 0 or points.max() >= SIZE):
            raise ValueError('Use 3-64 in-frame integer pixel pairs')
        delta = points.astype(float) - points[0]
        if np.linalg.matrix_rank(delta) < 2:
            raise ValueError('Outline must enclose an area')
        try:
            frame, labels = self._get_frame(view_id)
        except KeyError:
            raise ValueError('Render a current close-up before outlining') from None
        ids = frame.ids
        mask = Image.new('1', (SIZE, SIZE))
        ImageDraw.Draw(mask).polygon([tuple(p) for p in points.tolist()], fill=1)
        keys = _majority(ids, np.asarray(mask))
        if parents is not None:
            keys = keys[np.isin(labels[keys], parents)]
        return keys.tolist()

    def relief_faces(self, view_id, parent, boxes, polarity, method="surface"):
        """Fit each box to its visible parent surface and return only whole native faces."""
        from cym_relief import relief_mask
        frame, labels = self._get_frame(view_id, touch=True)
        valid = (frame.ids >= 0) & (labels[frame.ids] == parent)
        selected = np.zeros_like(valid)
        reports = []
        for box in boxes:
            mask, stats = relief_mask(frame.depth, valid, box, polarity, method)
            reports.append(stats)
            selected |= mask
        return _majority(frame.ids, selected), reports

    def visible_from(self, azimuth, elevation):
        """Return sorted visible production face IDs in an unfiltered overview."""
        screen, _, _, _ = self._project(float(azimuth), float(elevation), 1., None)
        ids, _ = _rasterize(screen, self._f, self._face_ids, None)
        return _visible_face_ids(ids)

    def pick(self, view_id, x, y):
        """Return a world point from the center of a JPEG pixel, or None on background."""
        frame, labels = self._get_frame(view_id, touch=True)
        if (isinstance(x, (bool, np.bool_)) or isinstance(y, (bool, np.bool_))
                or not isinstance(x, (int, np.integer)) or not isinstance(y, (int, np.integer))
                or not (0 <= x < SIZE and 0 <= y < SIZE)):
            raise ValueError("pixel coordinates must be integers within pixel_bounds")
        face = int(frame.ids[y, x])
        if face < 0:
            return None
        camera_point = np.array([x + .5 - SIZE / 2, y + .5 - SIZE / 2, frame.depth[y, x]])
        point = frame.origin + (camera_point / frame.scale) @ frame.basis
        return {"point": point.tolist(), "face": face, "label": int(labels[face])}
