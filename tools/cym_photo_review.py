"""Read-only reference registration and coverage for a CYM painting pass."""
from dataclasses import dataclass
from io import BytesIO

import numpy as np
from PIL import Image, ImageOps

from cym_contour_refine import refine_contours
from cym_photo_evidence import observe_camera, summarize_regions
from cym_reference_colors import extract_colors
from cym_reference_fit import fit_reference, project_fit, render_fit
from cym_reference_instances import suggest_instance
from cym_reference_landmarks import rank_cameras


@dataclass
class Review:
    data: dict
    image: bytes | None = None
    face_colors: np.ndarray | None = None
    samples: np.ndarray | None = None
    scale: float | None = None


def _camera_card(v, f, image, camera, colors, palette):
    """Compare the real silhouette and details to white geometry and the mapped pixels."""
    ids, _ = render_fit(v, f, image, camera)
    screen = project_fit(v, image, camera)
    visible = ids >= 0
    faces, inverse = np.unique(ids[visible], return_inverse=True)
    a, b, c = screen[f[faces]].transpose(1, 0, 2)
    normal = np.cross(b - a, c - a)
    normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1.e-12)
    normal *= np.where(normal[:, 2:] < 0, -1., 1.)
    light = .59 + .40 * np.clip(normal @ np.array([-.4, -.4, .82]), 0., 1.)
    neutral = np.full(ids.shape + (3,), 248, np.uint8)
    neutral[visible] = (light[inverse, None] * [231, 235, 241]).astype(np.uint8)
    lut = np.array([[143, 155, 175]] + [p['rgb'] for p in palette], np.uint8)
    overlay = np.full_like(neutral, 248)
    overlay[visible] = (lut[colors[ids[visible]]] * (.5 + .5 * light[inverse, None])).astype(np.uint8)
    original = Image.new('RGBA', image.size, (248, 248, 248, 255))
    original.alpha_composite(image.convert('RGBA'))
    card = Image.new('RGB', (image.width * 3, image.height))
    for i, im in enumerate([original, Image.fromarray(neutral), Image.fromarray(overlay)]):
        card.paste(im, (i * image.width, 0))
    card.thumbnail((1440, 600), Image.Resampling.LANCZOS)
    buf = BytesIO()
    card.save(buf, format='JPEG', quality=93)
    return buf.getvalue(), int(visible.sum())


def _report_rows(rows):
    # The long tail is available by isolating leaves in the geometry tools.
    def votes(row):
        return sum(item['pixels'] for item in row['evidence'])

    result = []
    for row in sorted(rows, key=votes, reverse=True)[:48]:
        result.append(dict(label=row['label'], name=row['name'],
                           observedPct=round(100 * row['observedAreaFraction'], 2),
                           colors=[dict(id=x['color'], pixels=x['pixels'],
                                        leafPct=round(100 * x['areaFraction'], 2))
                                   for x in row['evidence'][:6]],
                           omittedColors=max(0, len(row['evidence']) - 6)))
    return result


def analyze_reference(scene, index):
    if not 0 <= index < len(scene.references):
        raise ValueError('No such reference')
    with Image.open(scene.references[index]) as raw:
        image = ImageOps.exif_transpose(raw)
        image.thumbnail((640, 640), Image.Resampling.LANCZOS)
    v, f = scene.v, scene.f
    data = dict(reference=index, status='abstain')
    try:
        fit = fit_reference(v, f, image)
    except ValueError as error:
        if 'budget' not in str(error):
            raise
        return Review(dict(data, reason='projection_budget'))
    data.update(silhouette=fit['status'], outlineIoU=[round(c['iou'], 4) for c in fit['candidates']])
    if fit['status'] == 'abstain':
        if fit['reason'] not in {'silhouette_mismatch', 'alpha_missing', 'no_transparent_background'}:
            return Review(dict(data, reason=fit['reason']))
        details, mask = suggest_instance(v, f, image, whole_fit=fit)
        if mask is None:
            return Review(dict(data, reason=fit['reason'], instanceCheck=details['reason']))
        data['instance'] = {k: details[k] for k in ('source', 'independentCopies',
                            'explainedTouchingCopies', 'selectedBounds', 'wholeFitIou')}
        image, fit, rank = mask, details['instanceFit'], details['instanceRank']
        data.update(silhouette=fit['status'], outlineIoU=[round(c['iou'], 4) for c in fit['candidates']])
    else:
        rank = rank_cameras(v, f, image, fit)
    if rank['status'] == 'ambiguous' and rank['reason'] in {
            'inner_landmarks_do_not_support_a_pose', 'inner_landmarks_tied'}:
        # Alpha alone cannot tell the front from the back. Fit only the rim,
        # then remeasure the independent depth and normal boundaries inside it.
        trial = refine_contours(v, f, image, fit)
        report = trial['contourRefinement']
        data['refinement'] = dict(reason=report['reason'], originalDecision=rank['reason'],
                                  refinedCandidates=report.get('refinedCandidates', 0))
        if report['reason'] == 'refined' and data['refinement']['refinedCandidates'] > 0:
            rank = rank_cameras(v, f, image, trial)
            fit = trial
            data['refinement']['originalOutlineIoU'] = data['outlineIoU']
            data['outlineIoU'] = [round(c['iou'], 4) for c in fit['candidates']]
    if rank['status'] != 'ok' or rank['winner'] is None:
        return Review(dict(data, reason=rank['reason']))
    candidate = fit['candidates'][rank['winner']]
    palette_labels, strength, palette = extract_colors(image)
    if len(palette) < 2:
        return Review(dict(data, reason='no_color_contrast'))
    labels = scene.regions.labels
    support = observe_camera(v, f, image, candidate, palette_labels, strength, labels)
    if np.count_nonzero(np.bincount(support.colors)[1:]) < 2:
        return Review(dict(data, reason='insufficient_visible_contrast'))
    rows = summarize_regions(v, f, labels, scene.names, support)
    jpeg, pixels = _camera_card(v, f, image, candidate, support.colors, palette)
    x, y, z = candidate['camera']['basis'][2]
    # rotate_model uses a fixed roll, so its screen axes can differ from the reference.
    data.update(status='observations', reason=rank['reason'], chosen=rank['winner'] + 1,
                direction=dict(azimuth=round(float(np.degrees(np.arctan2(x, -y))) % 360, 2),
                               elevation=round(float(np.degrees(np.arcsin(np.clip(z, -1., 1.)))), 2)),
                visiblePixels=pixels, supportedPixels=int(support.samples.sum()), palette=palette,
                leaves=_report_rows(rows), omittedLeaves=max(0, len(rows) - 48))
    return Review(data, jpeg, support.colors, support.samples, candidate['camera']['scale'])


def inspect_reference_colors(scene, index, view_ids, analyze):
    """Only unfiltered current views can corroborate the image-to-mesh mapping."""
    if len(view_ids) > 2 or len(view_ids) != len(set(view_ids)):
        raise ValueError('Choose at most two distinct current views')
    for key in view_ids:
        frame = scene.frames.get(key)
        if not frame or frame['filtered'] or frame['revision'] != scene.revision:
            raise ValueError('Re-render current views without filters')
    result = analyze(index, scene.revision)
    if result.image is None:
        return dict(result.data, revision=scene.revision), []
    images = [result.image]
    colors = {0: '#8f9baf'}
    colors.update({r['id']: '#%02x%02x%02x' % tuple(r['rgb']) for r in result.data['palette']})
    counts = []
    for key in view_ids:
        try:
            jpeg, visible = scene.views.render_variant(key, result.face_colors, colors)
        except KeyError as error:
            raise ValueError('Render the check views again') from error
        counts.append(dict(viewId=key, visibleFaces=len(visible),
                           supportedFaces=int(np.count_nonzero(result.face_colors[visible]))))
        images.append(jpeg)
    return dict(result.data, revision=scene.revision, views=counts), images
