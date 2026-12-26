"""Suggest budgeted, independently visible close-ups for relief on curved surfaces."""

from itertools import combinations

import numpy as np
from cym_fit_geometry import _camera as orbit
from cym_local_surfaces import _detail_samples, local_request
from cym_relief_geometry import (
    _MIN_FACE_FRACTION,
    _MIN_FACE_SAMPLES,
    MIN_RELIEF_VIEW_ANGLE,
    _screen_candidate,
)
from cym_review_views import (
    _MIN_PIXELS,
    _check_current,
    _current_views,
    _replay_raster,
    _separated,
)
from cym_surface import _face_geometry
from cym_views import SIZE

_TILT = np.tan(np.deg2rad(24))
_MIN_VOTE_AGREEMENT = .45
_MIN_ANGLES_COSINE = np.cos(np.deg2rad(MIN_RELIEF_VIEW_ANGLE)) + 1e-9


def _visible_frame(scene, raster, camera, box, allowed):
    """Estimate a tangent frame from visible native normals across the whole box."""
    ids, depth, basis = raster
    _, _, origin, scale = scene.views._project(*camera)
    left, top, right, bottom = box
    width, height = right - left + 1, bottom - top + 1
    if min(width, height) < 24:
        return None
    step = max(1, int(np.ceil(max(width, height) / 96)))
    y, x = np.mgrid[top:bottom + 1:step, left:right + 1:step]
    native = ids[y, x]
    visible = (native >= 0) & allowed[native]
    if np.count_nonzero(visible) < max(20, .35 * visible.size):
        return None
    y, x, native = y[visible], x[visible], native[visible]
    points = np.c_[x + .5 - SIZE / 2, y + .5 - SIZE / 2, depth[y, x]] @ basis / scale + origin
    # Ignore back-facing winding inconsistencies when estimating camera orientation.
    normals = scene.views._normals[native].astype(float)
    facing = normals @ basis[2]
    mean = np.mean(normals * np.sign(facing)[:, None], axis=0)
    coherence = np.linalg.norm(mean)
    if coherence < .5:
        return None
    normal = mean / coherence
    if normal @ basis[2] < .50:
        return None
    vertical = basis[1] - (basis[1] @ normal) * normal
    vertical /= np.linalg.norm(vertical)
    return normal, vertical, np.cross(normal, vertical), points, min(width, height) / scale


def _framing(scene, camera, points, width):
    _, basis, origin, scale = scene.views._project(*camera)
    projected = (points - origin) @ basis[:2].T * scale + SIZE / 2
    low, high = np.quantile(projected, [.02, .98], axis=0)
    center = (low + high) / 2
    # Preserve the search box and surrounding support rather than fitting the ridge itself.
    radius = .55 * np.maximum(high - low, .8 * width * scale)
    box = np.rint(np.r_[center - radius, center + radius]).astype(int)
    if np.any(box < 0) or np.any(box >= SIZE) or min(box[2:] - box[:2]) < 24:
        return None
    return box.tolist()


def _votes(scene, camera, box, allowed, raster):
    ids, depth, _ = raster
    mask, stats = _screen_candidate(ids, depth, box, allowed)
    if not mask.any():
        return None, stats
    high, _ = _detail_samples(scene, camera, box)
    valid = (high >= 0) & allowed[high]
    seen = np.bincount(high[valid], minlength=len(scene.f))
    hits = np.bincount(high[valid & mask], minlength=len(scene.f))
    vote = (seen >= _MIN_FACE_SAMPLES) & (hits >= _MIN_FACE_FRACTION * seen)
    return vote, stats


def _parent_hits(raster, allowed):
    ids = raster[0]
    return ids[(ids >= 0) & allowed[ids]]


def _visibility(shared, hits):
    selected = int(shared[hits].sum())
    return [selected, len(hits) - selected]


def _choose(views, weights, seed_vote):
    best = None
    for indices in combinations(range(len(views)), 3):
        rows = [views[i] for i in indices]
        directions = [row[1] for row in rows]
        if not _separated(directions) or any(
            a @ b > _MIN_ANGLES_COSINE for a, b in combinations(directions, 2)
        ):
            continue
        a, b, c = (row[2] for row in rows)
        shared = (a & b) | (a & c) | (b & c)
        overlap = float(weights[shared & seed_vote].sum())
        total = float(weights[shared | seed_vote].sum())
        if not total:
            continue
        jaccard = overlap / total
        if jaccard < _MIN_VOTE_AGREEMENT:
            continue
        samples = [_visibility(shared, row[3]) for row in rows]
        if any(min(sample) < _MIN_PIXELS for sample in samples):
            continue
        score = (overlap, jaccard)
        if best is None or score > best[0]:
            best = score, indices, shared, samples
    return best


def plan_relief_views(scene, label, view_id, box):
    """Plan three ordinary relief views from one current unfiltered source view."""
    local_request("relief", [box], label, [view_id])
    if label not in scene.names or not isinstance(view_id, str) or not 1 <= len(view_id) <= 96:
        raise ValueError("Choose one named parent and a current unfiltered view")
    revision, labels, history, metadata, frames, cameras, directions = _current_views(scene, [view_id])
    allowed = labels == label
    seed = cameras[0]
    out = {"parent": label, "revision": revision, "seed": view_id, "status": "undetermined", "views": []}

    def finish(reason=None):
        _check_current(scene, [view_id], revision, labels, history, metadata)
        return {**out, "reason": reason} if reason else out

    raster = _replay_raster(scene, seed, frames[0])
    visible = _visible_frame(scene, raster, seed, box, allowed)
    if visible is None:
        return finish("insufficient_visible_parent")
    try:
        seed_vote, _ = _votes(scene, seed, box, allowed, raster)
    except ValueError:
        return finish("seed_raster_budget")
    if seed_vote is None or not seed_vote.any():
        return finish("no_confident_seed_relief")

    normal, vertical, lateral, world_points, width = visible
    focus = np.median(world_points, axis=0)
    rays = (normal, normal - _TILT * vertical, normal + _TILT * lateral,
            normal - _TILT * lateral, normal + _TILT * vertical)
    ready = [({"camera": dict(zip(("azimuth", "elevation", "zoom", "focus"), seed, strict=True)),
               "box": list(box)}, directions[0], seed_vote, _parent_hits(raster, allowed))]
    tested = skipped = 0
    for ray in rays:
        ray = ray / np.linalg.norm(ray)
        if any(ray @ row[1] > _MIN_ANGLES_COSINE for row in ready):
            continue
        for zoom in dict.fromkeys((min(10., 1.25 * seed[2]), seed[2])):
            camera = list(orbit(ray, zoom, focus))
            trials = _framing(scene, camera, world_points, width)
            if trials is None:
                skipped += 1
                continue
            tested += 1
            try:
                raster = _replay_raster(scene, camera)
                vote, stats = _votes(scene, camera, trials, allowed, raster)
            except ValueError:
                skipped += 1
                continue
            if vote is not None and vote.any():
                estimate = {
                    "sampledNativeFaces": int(vote.sum()),
                    "screenAcceptedPixels": stats["screenAcceptedPixels"],
                }
                ready.append(({
                    "camera": dict(zip(("azimuth", "elevation", "zoom", "focus"), camera, strict=True)),
                    "box": trials, "evidence": estimate,
                }, raster[2][2], vote, _parent_hits(raster, allowed)))
                break
    candidate_faces = np.logical_or.reduce([row[2] for row in ready])
    weights = np.zeros(len(scene.f))
    weights[candidate_faces] = _face_geometry(scene.v, scene.f[candidate_faces])[1] / 2
    choice = _choose(ready, weights, seed_vote)
    out["evidence"] = {"testedViews": tested, "budgetOrFramingSkips": skipped,
                       "seedNativeFaces": int(seed_vote.sum()),
                       "supportedViews": len(ready), "normalWorld": normal.tolist()}
    if choice is None:
        return finish("insufficient_shared_relief")
    (area, agreement), chosen, shared, samples = choice
    out["status"] = "ready"
    out["views"] = [ready[i][0] for i in chosen]
    out["evidence"].update(sharedNativeFaces=int(shared.sum()), seedSharedAreaWorld=area,
                           seedAgreement=agreement, visiblePixels=samples)
    return finish()
