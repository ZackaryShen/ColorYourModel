"""Read-only cross-view check of native silhouette sample faces."""

from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw

from cym_views import _image


_VISIBLE_COLOR = '#00b8da'
_PROJECTION_COLOR = '#ffac38'
_SOURCE_COLOR = '#ee6298'


def _current_frames(scene, observations):
    if not 2 <= len(observations) <= 4:
        raise ValueError('Use 2-4 current views to inspect silhouette samples')
    renderer = scene.views
    revision = scene.revision
    metadata = {}
    for view_id, pixels in observations.items():
        if view_id not in scene.frames:
            raise ValueError(f'View {view_id!r} is no longer current. Render it again.')
        if not 1 <= len(pixels) <= 16:
            raise ValueError(f'Need 1-16 pixels per current view. View {view_id!r} received {len(pixels)}.')
        metadata[view_id] = scene.frames[view_id]
    with renderer._lock:
        labels = renderer._labels
        history = {key: renderer._history.get(key) for key in observations}
        frames = {key: renderer._frames.get(key) for key in observations}
    for key in observations:
        if history[key] is None:
            raise ValueError(f'View {key!r} is no longer current. Render it again.')
        if frames[key] is None:
            # Rebuild evicted raster data without touching either history or the LRU.
            frames[key] = renderer._raster_frame(history[key], labels)
    return revision, metadata, history, frames, labels


def _resolve_samples(observations, frames):
    owners = {}
    for ordinal, (view_id, pixels) in enumerate(observations.items(), 1):
        ids = frames[view_id].ids
        height, width = ids.shape
        for pair in pixels:
            if (not isinstance(pair, (list, tuple)) or len(pair) != 2 or
                    any(isinstance(p, (bool, np.bool_)) or not isinstance(p, (int, np.integer)) for p in pair)):
                raise ValueError(f'Expected integer [x, y] pixels in view {view_id!r}')
            x, y = map(int, pair)
            if not (0 <= x < width and 0 <= y < height):
                raise ValueError(f'Pixel [{x}, {y}] is outside view {view_id!r}')
            face = int(ids[y, x])
            if face < 0:
                raise ValueError(f'Target sample hit the background in view {view_id!r} at pixel [{x}, {y}].')
            owners.setdefault(face, []).append(dict(view=ordinal, pixel=[x, y]))
    return owners


def _clip_projection(triangle, width, height):
    """Intersect a projected triangle with the continuous image viewport."""
    polygon = list(triangle)
    for axis, boundary, positive in ((0, 0., True), (0, float(width), False),
                                     (1, 0., True), (1, float(height), False)):
        clipped = []
        if not polygon:
            break
        for first, last in zip(polygon[-1:] + polygon[:-1], polygon):
            first_inside = first[axis] >= boundary if positive else first[axis] <= boundary
            last_inside = last[axis] >= boundary if positive else last[axis] <= boundary
            if first_inside != last_inside:
                fraction = (boundary - first[axis]) / (last[axis] - first[axis])
                clipped.append(first + fraction * (last - first))
            if last_inside:
                clipped.append(last)
        polygon = clipped
    return polygon


def _raster_samples(ids, faces):
    raster = ids.ravel()
    slots = np.minimum(np.searchsorted(faces, raster), len(faces) - 1)
    pixels = np.flatnonzero(faces[slots] == raster)
    which = slots[pixels]
    counts = np.bincount(which, minlength=len(faces))
    first = np.full(len(faces), len(raster), dtype=np.intp)
    # This is an actual pickable pixel, including on subpixel-small faces.
    np.minimum.at(first, which, pixels)
    return counts, first, pixels


def _review_view(scene, frame, labels, meta, vertices, faces, owners, ordinal):
    ids = frame.ids
    height, width = ids.shape
    centers = np.asarray(meta['camera']['center_pixel'])
    projected = (vertices - frame.origin) @ frame.basis[:2].T * frame.scale + centers
    counts, first, hits = _raster_samples(ids, faces)
    base = _image(ids, frame.depth, scene.views._normals, frame.basis, labels, 'solid', None)
    with Image.open(BytesIO(base)) as source:
        colors = np.array(source.convert('RGB'))
    # Tint only the pixels verified by the depth-tested original framebuffer.
    flat = colors.reshape(-1, 3)
    flat[hits] = np.round(flat[hits] * .35 + np.array([0, 184, 218]) * .65).astype(np.uint8)
    canvas = Image.fromarray(colors)
    draw = ImageDraw.Draw(canvas)
    samples = []
    for index, (triangle, count) in enumerate(zip(projected, counts), 1):
        polygon = _clip_projection(triangle, width, height)
        box = np.r_[triangle.min(axis=0), triangle.max(axis=0)].round(3).tolist()
        state = 'visible' if count else 'no_depth_hit' if polygon else 'off_screen'
        entry = dict(sample=index, bounds_px=box, state=state, visible_pixels=int(count))
        if count:
            y, x = divmod(int(first[index - 1]), width)
            entry['pickable_px'] = [x, y]
            text_at = (x, y)
        elif polygon:
            point = np.mean(polygon, axis=0)
            text_at = tuple(np.clip(point, [0, 0], [width - 1, height - 1]))
        if polygon:
            ring = [tuple(point) for point in polygon]
            color = _VISIBLE_COLOR if count else _PROJECTION_COLOR
            if len(ring) >= 2:
                draw.line(ring + ring[:1], fill=_PROJECTION_COLOR, width=1)
            x, y = text_at
            draw.text((max(0, min(width - 18, x + 4)), max(0, min(height - 11, y - 14))), str(index),
                      fill=color, stroke_width=1, stroke_fill='#18191b')
        samples.append(entry)
    for picks in owners.values():
        for pick in picks:
            if pick['view'] == ordinal:
                x, y = pick['pixel']
                draw.line((x - 3, y, x + 3, y), fill=_SOURCE_COLOR, width=1)
                draw.line((x, y - 3, x, y + 3), fill=_SOURCE_COLOR, width=1)
    buf = BytesIO()
    canvas.save(buf, format='JPEG', quality=90)
    camera = meta['camera']
    info = dict(view=ordinal, view_id=meta['view_id'], width=width, height=height,
                azimuth=camera.get('azimuth'), elevation=camera.get('elevation'),
                filtered=bool(meta.get('filtered')), samples=samples)
    return info, buf.getvalue()


def inspect_samples(scene, observations):
    """Return a numbered sample table and same-camera JPEGs in request view order."""
    revision, metadata, history, frames, labels = _current_frames(scene, observations)
    owners = _resolve_samples(observations, frames)
    faces = np.asarray(sorted(owners), dtype=np.intp)
    vertices = scene.v[scene.f[faces]]
    views, pictures = [], []
    for ordinal, (key, frame) in enumerate(frames.items(), 1):
        view, jpeg = _review_view(scene, frame, labels, metadata[key], vertices, faces, owners, ordinal)
        views.append(view)
        pictures.append(jpeg)
    with scene.views._lock:
        if (scene.revision != revision or scene.views._labels is not labels or
                any(scene.views._history.get(key) is not value or scene.frames.get(key) is not metadata[key]
                    for key, value in history.items())):
            raise ValueError('Views changed during sample review. Render fresh views and try again.')
    bases = np.stack([frame.basis[2] for frame in frames.values()])
    smallest_alignment = float(np.min(np.abs(bases @ bases.T)))
    return dict(revision=revision, can_form_silhouette_pair=bool(smallest_alignment <= np.cos(np.pi / 6) + 1e-12),
                faces=[dict(sample=index, face=int(face), parentId=int(labels[face]), sources=owners[int(face)])
                       for index, face in enumerate(faces, 1)], views=views,
                legend=dict(cyan='visible pixels', amber='projected triangle outline', pink='original pick',
                            no_depth_hit='No original raster pixel displays this face; it may be hidden, filtered, or subpixel.')), pictures
