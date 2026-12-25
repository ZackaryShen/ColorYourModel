"""Propose native donor faces supported by multiview outlines or raised-depth fits."""

from collections.abc import Mapping, Sequence
from itertools import combinations

import numpy as np
from PIL import Image, ImageDraw
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _label
from cym_relief import relief_mask
from cym_surface import _block_outside_edges, _face_geometry
from cym_views import SIZE, _majority


_MIN_PARALLAX_COSINE = np.cos(np.deg2rad(20))
# A close-up must clearly show the old detail. Limit the redraw's pixel
# footprint relative to its anchor, regardless of the plate's zoom scale.
_MIN_ANCHOR_PIXELS = 64
_MIN_ANCHOR_FRACTION = .25
_MAX_OUTLINE_TO_ANCHOR = 4
# Reserve surrounding surface on each side for the local depth fit.
_REFIT_BOX_MARGIN = .24


def _polygon_mask(polygon):
    points = np.asarray(polygon)
    if (points.ndim != 2 or points.shape[1] != 2 or not 3 <= len(points) <= 64
            or points.dtype.kind not in 'iu' or points.min() < 0 or points.max() >= SIZE):
        raise ValueError('Use 3-64 in-frame integer pixel pairs per outline')
    if np.linalg.matrix_rank(points.astype(float) - points[0]) != 2:
        raise ValueError('Each outline must enclose an area')
    mask = Image.new('1', (SIZE, SIZE))
    ImageDraw.Draw(mask).polygon([tuple(point) for point in points.tolist()], fill=1)
    return np.asarray(mask)


def _refit_mask(frame, target_pixels, valid):
    y, x = np.nonzero(target_pixels)
    lo = np.array((x.min(), y.min()))
    hi = np.array((x.max(), y.max()))
    margin = np.ceil(_REFIT_BOX_MARGIN * (hi - lo + 1)).astype(int)
    if np.any(lo - margin < 0) or np.any(hi + margin >= frame.ids.shape[::-1]):
        raise ValueError('Leave visible surrounding surface around the target. The close-up truncates the refit box')
    box = np.r_[lo - margin, hi + margin].tolist()
    return relief_mask(frame.depth, valid, box, polarity='raised', method='local')


def _view_evidence(scene, view_id, polygon, donor, target_faces, target_normals, *, refit):
    meta = scene.frames.get(view_id)
    if not meta or meta['revision'] != scene.revision or meta['filtered']:
        raise ValueError('Use current unfiltered close-ups without only, hide or clip')
    try:
        frame, labels = scene.views._get_frame(view_id, touch=True)
    except KeyError:
        raise ValueError('Use current unfiltered close-ups') from None
    ids = frame.ids
    direction = frame.basis[2]
    visible = ids >= 0
    donor_pixels = visible & (labels[ids] == donor)
    front_targets = target_faces[target_normals @ direction > 0]
    target_pixels = visible & np.isin(ids, front_targets)
    all_target_pixels = visible & np.isin(ids, target_faces)
    depth_evidence = None
    if refit:
        if target_pixels.sum() < _MIN_ANCHOR_PIXELS:
            raise ValueError('Each close-up must visibly cover a front-facing part of the current target')
        mask, depth_evidence = _refit_mask(frame, all_target_pixels, donor_pixels | all_target_pixels)
    else:
        mask = _polygon_mask(polygon)
    anchor = int(np.count_nonzero(target_pixels & mask))
    target_pixel_count = int(np.count_nonzero(target_pixels))
    # An empty depth fit supplies no votes. If a fit selects pixels, it must
    # still cover the same minimum anchor as a manual outline.
    if (not refit or mask.any()) and anchor < max(_MIN_ANCHOR_PIXELS, _MIN_ANCHOR_FRACTION * target_pixel_count):
        if refit:
            raise ValueError('The detected ridge overlaps too little of the target. Try a clearer angle or retrace it')
        raise ValueError('Each outline must visibly cover part of the current target in a close-up')
    outline_pixel_count = int(np.count_nonzero(mask))
    if outline_pixel_count > _MAX_OUTLINE_TO_ANCHOR * anchor:
        raise ValueError('Keep each outline local to the current target')
    donor_ids = np.where(donor_pixels, ids, -1)
    shown = np.unique(ids[donor_pixels])
    approved = _majority(donor_ids, mask)
    third_party = visible & ~donor_pixels & ~all_target_pixels
    stats = dict(viewId=view_id, targetPixels=target_pixel_count, enclosedTargetPixels=anchor,
                 outlinePixels=outline_pixel_count, thirdPartyPixels=int(np.count_nonzero(third_party & mask)),
                 majorityDonorFaces=len(approved))
    if refit:
        stats['depthEvidence'] = depth_evidence
    return direction, shown, approved, np.unique(ids[target_pixels]), stats


def _adjacent_candidates(faces, target_ids, candidates):
    if not len(candidates):
        return np.zeros(0, dtype=bool)
    inside = np.zeros(len(faces), dtype=bool)
    inside[target_ids] = True
    inside[candidates] = True
    native_ids = np.flatnonzero(inside)
    local_faces = faces[inside]
    a, b = native_manifold_edges(local_faces)
    edge_keys = native_edge_keys(local_faces[a // 3, a % 3], local_faces[a // 3, (a % 3 + 1) % 3])
    allowed = ~_block_outside_edges(faces, inside, edge_keys)
    graph = coo_matrix((np.ones(np.count_nonzero(allowed), np.uint8), (a[allowed] // 3, b[allowed] // 3)),
                       shape=(len(local_faces), len(local_faces))).tocsr()
    _, pieces = connected_components(graph, directed=False)
    return np.isin(pieces[np.searchsorted(native_ids, candidates)],
                   pieces[np.searchsorted(native_ids, target_ids)])


def propose_detail(scene, donor, target, outlines) -> tuple[list[int], dict]:
    """Return donor faces drawn in at least two separated views, without editing the scene."""
    if not isinstance(outlines, Mapping) or not 2 <= len(outlines) <= 4:
        raise ValueError('Supply outlines on 2-4 distinct close-up views')
    return _propose_detail(scene, donor, target, outlines.items(), refit=False)


def propose_relief_refit(scene, donor, target, view_ids) -> tuple[list[int], dict]:
    """Return visible donor extensions and per-view fit evidence without editing the scene."""
    if (not isinstance(view_ids, Sequence) or isinstance(view_ids, (str, bytes))
            or not 2 <= len(view_ids) <= 4 or any(not isinstance(view, str) for view in view_ids)
            or len(set(view_ids)) != len(view_ids)):
        raise ValueError('Supply 2-4 distinct close-up view IDs')
    return _propose_detail(scene, donor, target, ((view, None) for view in view_ids), refit=True)


def _propose_detail(scene, donor, target, outlines, *, refit):
    donor, target = _label(donor), _label(target)
    if donor == target or any(not label or not scene.names.get(label) for label in (donor, target)):
        raise ValueError('Use distinct positive named donor and target labels')

    revision = scene.revision
    labels = scene.regions.labels
    target_faces = np.flatnonzero(labels == target)
    if not len(target_faces) or not np.any(labels == donor):
        raise ValueError('The donor and target must both contain native faces')
    target_normals, target_area2 = _face_geometry(scene.v, scene.f[target_faces])
    visible = np.zeros(len(labels), dtype=np.uint8)
    approved = np.zeros_like(visible)
    directions, target_sightings, reports = [], [], []
    for i, (view, polygon) in enumerate(outlines):
        direction, shown, selected, anchored, stats = _view_evidence(
            scene, view, polygon, donor, target_faces, target_normals, refit=refit)
        directions.append(direction)
        target_sightings.append(anchored)
        reports.append(stats)
        visible[shown] |= 1 << i
        approved[selected] |= 1 << i
    separated = [((1 << i) | (1 << j)) for i, j in combinations(range(len(directions)), 2)
                 if abs(directions[i] @ directions[j]) <= _MIN_PARALLAX_COSINE + 1e-12]
    if not separated:
        raise ValueError('Use two viewing directions 20-160 degrees apart')

    consensus = np.zeros_like(visible, dtype=bool)
    for pair in separated:
        consensus |= (approved & pair) == pair
    candidate_ids = np.flatnonzero(consensus & (visible == approved))
    normals, candidate_area2 = _face_geometry(scene.v, scene.f[candidate_ids])
    front = np.ones(len(candidate_ids), dtype=bool)
    for i, direction in enumerate(directions):
        front &= ((visible[candidate_ids] & (1 << i)) == 0) | (normals @ direction > 0)
    front_ids = candidate_ids[front]
    connected = _adjacent_candidates(scene.f, target_faces[target_area2 > 0], front_ids)
    selected_ids = front_ids[connected]
    if len(selected_ids) == np.count_nonzero(labels == donor):
        raise ValueError('Detail repair must leave a remainder in the donor')

    # Count each native target triangle seen from any accepted view once.
    visible_targets = np.unique(np.concatenate(target_sightings))
    visible_target_area = float(target_area2[np.searchsorted(target_faces, visible_targets)].sum() / 2)
    selected_area = float(candidate_area2[front][connected].sum() / 2)
    if selected_area > visible_target_area:
        raise ValueError('Proposed donor area exceeds the current target area visible in these views')
    if scene.revision != revision:
        raise ValueError('The preview changed during detail repair')
    return selected_ids.tolist(), dict(donor=donor, target=target, views=reports, selectedFaces=len(selected_ids),
                                       consensusFaces=len(candidate_ids), frontFacingFaces=len(front_ids),
                                       selectedArea=selected_area, visibleTargetArea=visible_target_area)
