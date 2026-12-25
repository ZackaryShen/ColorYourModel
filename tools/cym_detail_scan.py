"""Generate unfiltered comparison views for model-directed, reversible detail repair."""
from io import BytesIO

import numpy as np
from PIL import Image

from cym_detail_repair import _view_evidence
from cym_disagreement_views import _raster_faces
from cym_peer import _named_ids
from cym_semantics import named_colors
from cym_surface import _face_geometry
from cym_views import SIZE


def _cameras(scene, faces, normals, weights):
    # The two principal tangents avoid assuming a vertical face or a print orientation.
    normal = weights @ normals
    if np.linalg.norm(normal) < .1 * weights.sum():
        raise ValueError('No dominant front on this detail. Use manual close-ups')
    normal /= np.linalg.norm(normal)
    points = scene.v[np.unique(scene.f[faces])].astype(float)
    flat = (points - points.mean(axis=0)) @ (np.eye(3) - np.outer(normal, normal))
    axis = np.linalg.eigh(flat.T @ flat)[1][:, -1]
    across = np.cross(normal, axis)
    # arctan(.45) is about 24 degrees, above the 20 degree evidence threshold.
    for offset in (np.zeros(3), axis, -axis, across, -across):
        x, y, z = normal + .45 * offset
        az, el = np.degrees([np.arctan2(x, -y), np.arctan2(z, np.hypot(x, y))])
        _, basis, _, scale = scene.views._project(az, el, 1., None)
        uvw = points @ basis.T
        focus = (uvw.max(0) + uvw.min(0)) * .5 @ basis
        # Leave room for the depth fitter's 24% background margin on either side.
        zoom = min(50., .57 * SIZE / (scale * np.ptp(uvw[:, :2], axis=0).max()))
        for level in dict.fromkeys((zoom, min(zoom, 8.))):
            camera = dict(azimuth=float(az), elevation=float(el), zoom=float(level), focus=focus.tolist())
            screen = scene.views._project(**camera)[0]
            if _raster_faces(screen, scene.f, scene.views._face_ids) is not None:
                yield camera
                break


def _strip(images):
    side = SIZE // 2
    out = Image.new('RGB', (3 * side, side))
    for i, raw in enumerate(images):
        with Image.open(BytesIO(raw)) as photo:
            out.paste(photo.resize((side, side), Image.Resampling.LANCZOS), (i * side, 0))
    buf = BytesIO()
    out.save(buf, format='JPEG', quality=94, subsampling=0)
    return buf.getvalue()


def scan(boundary, donor, target, method):
    """Inspect up to five directions, retaining the ordinary proposal and undo gates."""
    boundary.pending = None
    scene = boundary.scene
    revision = scene.revision
    _named_ids([donor, target], scene.names, 'detail', 2)
    if method not in ('refit', 'wrap'):
        raise ValueError('Choose refit or wrap')
    faces = np.flatnonzero(scene.regions.labels == target)
    normals, weights = _face_geometry(scene.v, scene.f[faces])
    if not weights.sum():
        raise ValueError('Target has no surface area')
    observations, candidates = [], []
    for camera in _cameras(scene, faces, normals, weights):
        photo, meta = scene.render(**camera)
        view = meta['view_id']
        row = dict(camera=camera, viewId=view)
        observations.append(row)
        if not meta['content_bounds']:
            row['skip'] = 'empty view'
            continue
        if method == 'refit':
            try:
                _, _, _, anchor, report = _view_evidence(
                    scene, view, None, donor, faces, normals, refit=True)
            except ValueError as ex:
                row['skip'] = str(ex)
                continue
            if not report['enclosedTargetPixels']:
                row['skip'] = 'no raised anchor'
                continue
            row['anchorFraction'] = report['enclosedTargetPixels'] / report['targetPixels']
        else:
            frame, _ = scene.views._get_frame(view)
            anchor = np.intersect1d(frame.ids, faces)
            if not len(anchor):
                row['skip'] = 'hidden target'
                continue
        row['areaFraction'] = float(weights[np.searchsorted(faces, anchor)].sum() / weights.sum())
        candidates.append((row, photo))
    if scene.revision != revision:
        raise ValueError('Scene changed during detail scan')
    # Prefer visible original area, never the size of a proposed edit.
    candidates.sort(key=lambda item: -item[0]['areaFraction'])
    chosen = candidates[:4]
    views = [row['viewId'] for row, _ in chosen]
    if len(views) < 2:
        return dict(preview=None, selectedFaces=0, visibleFaces=0, revision=revision,
                    observations=observations, reason='Need two supported views. Inspect manually.'), []
    if method == 'refit':
        info, after = boundary.relief_refit(views, donor, target)
    else:
        info, after = boundary.wrap(views, donor, [target])
        if not info['preview'] and info.get('suggestedViews'):
            # Retry once, still requiring the server to see every proposed component.
            hint = info['suggestedViews'][0]
            photo, meta = scene.render(**hint['camera'])
            if meta['content_bounds']:
                row = dict(camera=hint['camera'], viewId=meta['view_id'],
                           missingComponentFaces=hint['visibleFaces'])
                observations.append(row)
                chosen = chosen[:3] + [(row, photo)]
                views = [source['viewId'] for source, _ in chosen]
                info, after = boundary.wrap(views, donor, [target])
    try:
        colors = named_colors(scene.regions.labels, scene.names)
        before = [scene.views.render_variant(v, scene.regions.labels, colors)[0] for v in views]
        strips = [_strip([photo, old, new]) for (_, photo), old, new in zip(chosen, before, after, strict=True)]
        return dict(info, observations=observations, columns=['solid', 'current', 'proposed']), strips
    except Exception:
        boundary.pending = None
        raise
