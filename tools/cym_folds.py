"""Inspect signed native mesh folds in an existing depth-tested view."""

from io import BytesIO
from threading import Lock
from weakref import WeakKeyDictionary

import numpy as np
from PIL import Image, ImageColor

from cym_patch import native_manifold_edges
from cym_subdivision_links import subdivision_links


_MIN_ANGLE = 15.
_MAX_ANGLE = 175.
_LINE_RADIUS = 1.55
_PAPER = '#e9edf2'
_RIDGE = '#c84526'
_VALLEY = '#185eca'
_RIDGE_RGB = ImageColor.getrgb(_RIDGE)
_VALLEY_RGB = ImageColor.getrgb(_VALLEY)
_LEGEND = (
    ('Convex ridge', _RIDGE),
    ('Concave valley', _VALLEY),
    ('Gentle surface or no verified fold', _PAPER),
)
_TOPOLOGY = WeakKeyDictionary()
_LOCK = Lock()


def _topology(scene):
    """Cache immutable indexed incidence independently of scene and camera state."""
    with _LOCK:
        found = _TOPOLOGY.get(scene.views)
    if found is not None:
        return found
    a, b = native_manifold_edges(scene.f)
    existing = vars(scene).get('subdivision_links')
    coarse, fine = subdivision_links(scene.v, scene.f) if existing is None else existing
    slot_type = np.int32 if 3 * len(scene.f) <= np.iinfo(np.int32).max else np.intp
    result = (np.r_[a, coarse].astype(slot_type, copy=False),
              np.r_[b, fine].astype(slot_type, copy=False), len(a))
    with _LOCK:
        return _TOPOLOGY.setdefault(scene.views, result)


def _folds(scene, visible):
    a, b, native = _topology(scene)
    shown = np.zeros(len(scene.f), dtype=bool)
    shown[visible] = True
    adjacent = np.flatnonzero(shown[a // 3] | shown[b // 3])
    a, b = a[adjacent], b[adjacent]
    count = len(a)
    faces, order = np.unique(np.r_[a // 3, b // 3], return_inverse=True)
    xyz = scene.v[scene.f[faces]].astype(np.float64)
    normals = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0])
    norms = np.hypot.reduce(normals, axis=1)
    np.divide(normals, norms[:, None], out=normals, where=norms[:, None] > 0)
    i, j = order[:count], order[count:]
    rotation = np.cross(normals[j], normals[i])
    cosine = np.einsum('ij,ij->i', normals[j], normals[i])
    angle = np.degrees(np.arctan2(np.hypot.reduce(rotation, axis=1), cosine))
    start, end = _endpoints(scene.f, b)
    direction = scene.v[end].astype(np.float64) - scene.v[start]
    turn = np.einsum('ij,ij->i', rotation, direction)
    # Near-opposite faces include back-to-back duplicate triangles.
    folded = ((norms[i] > 0) & (norms[j] > 0) & (turn != 0)
              & (angle >= _MIN_ANGLE) & (angle < _MAX_ANGLE))
    return (a[folded], b[folded], np.copysign(angle[folded], turn[folded]),
            adjacent[folded] >= native)


def _endpoints(faces, slots):
    face, side = np.divmod(slots, 3)
    return faces[face, side], faces[face, (side + 1) % 3]


def _project(views, frame, indices):
    """Use the same pixel-center and precision conventions as the view raster."""
    basis = frame.basis.T
    points = views._v[indices] @ basis.astype(np.float32)
    points -= ((frame.origin - views._center) @ basis).astype(np.float32)
    points *= frame.scale
    points[..., :2] += np.array(frame.ids.shape[::-1], np.float32) / 2
    return points[..., :2]


def _short_spans(scene, coarse, fine, slots, codes):
    """Place each verified short segment along the physical long slot."""
    a, b = _endpoints(scene.f, coarse)
    c, d = _endpoints(scene.f, fine)
    origin = scene.v[a].astype(np.float64)
    axis = scene.v[b].astype(np.float64) - origin
    norm2 = np.einsum('ij,ij->i', axis, axis)
    u = np.einsum('ij,ij->i', scene.v[c] - origin, axis) / norm2
    v = np.einsum('ij,ij->i', scene.v[d] - origin, axis) / norm2
    low, high = np.minimum(u, v).clip(0, 1), np.maximum(u, v).clip(0, 1)
    # Separate each slot's [0, 1] interval from its neighbors in one sorted lookup.
    start = slots + .5 * low
    order = np.argsort(start, kind='stable')
    return start[order], slots[order], high[order], codes[order]


def _marks(scene, frame, a, b, virtual):
    """Rasterize only current incident pixels, keeping depth, clipping and face IDs."""
    codes = np.arange(1, len(a) + 1, dtype=np.int32)
    faces = np.unique(np.r_[a // 3, b // 3])
    location = np.full(len(scene.f) + 1, -1, dtype=np.int32)
    location[faces] = np.arange(len(faces), dtype=np.int32)
    # A background pixel uses an explicit -1 slot, never a mesh face.
    incident = location[frame.ids.ravel()]
    pixels = np.flatnonzero(incident >= 0)
    rows = incident[pixels]
    width = frame.ids.shape[1]
    y, x = np.divmod(pixels, width)
    centers = np.column_stack((x + .5, y + .5))
    corners = _project(scene.views, frame, scene.f[faces]).astype(np.float64)

    def local(slots):
        return 3 * location[slots // 3].astype(np.intp) + slots % 3

    slots_a, slots_b = local(a), local(b)
    fixed = np.zeros(3 * len(faces), np.int32)
    fixed[slots_a[~virtual]], fixed[slots_b] = codes[~virtual], codes
    shared = np.zeros(len(fixed), dtype=bool)
    shared[slots_a[virtual]] = True
    boundaries, owners, stops, choices = _short_spans(
        scene, a[virtual], b[virtual], slots_a[virtual], codes[virtual])

    best = np.full(len(pixels), _LINE_RADIUS**2)
    mark = np.zeros(len(pixels), np.int32)
    for side in range(3):
        slots = 3 * rows + side
        eligible = (fixed[slots] > 0) | shared[slots]
        idx = np.flatnonzero(eligible)
        chosen = fixed[slots[idx]].copy()
        start = corners[rows[idx], side]
        axis = corners[rows[idx], (side + 1) % 3] - start
        offset = centers[idx] - start
        norm2 = np.einsum('ij,ij->i', axis, axis)
        along = np.zeros(len(idx))
        np.divide(np.einsum('ij,ij->i', offset, axis), norm2, out=along, where=norm2 > 0)
        np.clip(along, 0, 1, out=along)
        if len(boundaries):
            splits = np.flatnonzero(shared[slots[idx]])
            here = slots[idx[splits]]
            lookup = np.searchsorted(boundaries, here + .5 * along[splits] + 1e-9, side='right') - 1
            inside = (lookup >= 0) & (owners[lookup] == here) & (along[splits] <= stops[lookup] + 2e-9)
            chosen[splits[inside]] = choices[lookup[inside]]
        delta = offset - along[:, None] * axis
        distance = np.einsum('ij,ij->i', delta, delta)
        better = (chosen > 0) & (norm2 > 0) & (distance < best[idx])
        idx = idx[better]
        mark[idx] = chosen[better]
        best[idx] = distance[better]
    hit = mark > 0
    return pixels[hit], mark[hit] - 1, np.sqrt(best[hit])


def render_folds(scene, view_id) -> tuple[bytes, dict]:
    """Return an aligned gray JPEG with convex and concave fold lines plus a legend."""
    try:
        frame, _ = scene.views._get_frame(view_id)
    except KeyError as error:
        raise ValueError('Render a current view before inspecting folds') from error
    rgb, visible = scene.views.render_variant(view_id, np.zeros(len(scene.f), np.uint8), {0: _PAPER})
    stats = dict(view_id=view_id, visibleFaces=len(visible), minimumAngleDegrees=_MIN_ANGLE,
                 convexEdges=0, concaveEdges=0, convexPixels=0, concavePixels=0,
                 subdivisionEdges=0, legend=[dict(label=label, color=color) for label, color in _LEGEND])
    if not len(visible):
        return rgb, stats
    a, b, angles, virtual = _folds(scene, visible)
    if not len(a):
        return rgb, stats
    pixels, edge, distance = _marks(scene, frame, a, b, virtual)
    if not len(pixels):
        return rgb, stats

    edges = np.unique(edge)
    ridges = angles[edge] > 0
    stats.update(convexEdges=int(np.count_nonzero(angles[edges] > 0)),
                 concaveEdges=int(np.count_nonzero(angles[edges] < 0)),
                 convexPixels=int(np.count_nonzero(ridges)), concavePixels=int(np.count_nonzero(~ridges)),
                 subdivisionEdges=int(np.count_nonzero(virtual[edges])))
    image = np.array(Image.open(BytesIO(rgb)).convert('RGB'))
    flat = image.reshape(-1, 3)
    colors = np.where(ridges[:, None], _RIDGE_RGB, _VALLEY_RGB)
    opacity = (np.clip(_LINE_RADIUS - distance, 0, 1)
               * (.60 + .40 * np.clip(np.abs(angles[edge]) / 55, 0, 1)))[:, None]
    flat[pixels] = np.rint(flat[pixels] * (1 - opacity) + colors * opacity).astype(np.uint8)
    output = BytesIO()
    Image.fromarray(image).save(output, format='JPEG', quality=95, subsampling=0)
    return output.getvalue(), stats
