"""Find depth-tested native camera hints for a particular residual-to-part seam."""

from itertools import combinations
from time import perf_counter

import numpy as np
from cym_disagreement_views import _raster_faces
from cym_gap_geometry import _named_contacts
from cym_gap_review import _SEAM_WINDOW, _candidate, _catalog, _check_state, _state
from cym_panel_geometry import _components
from cym_regions import _integer, _label
from cym_review_views import _MIN_PIXELS, _separated
from cym_views import SIZE, _rasterize
from scipy.ndimage import maximum_filter

_ROI_SIZE = 192
_MAX_TESTS = 18
_TILT = np.tan(np.deg2rad(36))
_MORE_TILT = np.tan(np.deg2rad(52))


def _unit(vector, fallback):
    norm = np.linalg.norm(vector)
    return vector / norm if norm > 1e-8 else fallback


def _seam_frames(v, edges, own_normals, neighbor_normals):
    """Use at most two strongest native chains, each with a real seam anchor."""
    unique, inverse = np.unique(edges, return_inverse=True)
    local = inverse.reshape(-1, 2)
    _, codes = _components(len(unique), local[:, 0], local[:, 1])
    runs = codes[local[:, 0]]
    endpoints = v[edges]
    edge_vectors = endpoints[:, 1] - endpoints[:, 0]
    lengths = np.hypot.reduce(edge_vectors, axis=1)
    weights = np.bincount(runs, weights=lengths)
    centers = endpoints.mean(axis=1)
    for run in np.argsort(-weights, kind="stable")[:2]:
        take = runs == run
        native = np.flatnonzero(take)
        strongest = native[np.argmax(lengths[take])]
        weight = lengths[take] / weights[run]
        midpoint = weight @ centers[take]
        anchor = centers[native[np.argmin(np.linalg.norm(centers[take] - midpoint, axis=1))]]
        toward_target = _unit(weight @ neighbor_normals[take], neighbor_normals[strongest])
        toward_gap = _unit(weight @ own_normals[take], own_normals[strongest])
        direction = _unit(toward_target + toward_gap, toward_target)
        reference = edge_vectors[strongest] / lengths[strongest]
        tangent = reference - (reference @ direction) * direction
        axis = np.eye(3)[np.argmin(np.abs(direction))]
        tangent = _unit(tangent, _unit(np.cross(axis, direction), axis))
        side = np.cross(direction, tangent)
        yield anchor, direction, tangent, side, toward_target, toward_gap


def _orbits(frame):
    anchor, direction, tangent, side, target, gap = frame
    yield anchor, direction
    for radial in (tangent, side):
        yield anchor, direction + _TILT * radial
        yield anchor, direction - _TILT * radial
    yield anchor, target
    yield anchor, gap
    for radial in (tangent + side, tangent - side):
        yield anchor, direction + _MORE_TILT * radial / np.sqrt(2)
        yield anchor, direction - _MORE_TILT * radial / np.sqrt(2)
    yield anchor, -direction


def _camera_dict(direction, focus, zoom):
    return {
        "azimuth": float(np.rad2deg(np.arctan2(direction[0], -direction[1])) % 360),
        "elevation": float(np.rad2deg(np.arctan2(direction[2], np.hypot(*direction[:2])))),
        "zoom": zoom, "focus": focus.tolist(),
    }


def _observe(renderer, camera, anchor, gap_by_face, seam_by_face):
    """Rasterize a fixed crop at native viewport scale with every mesh layer present."""
    screen, basis, origin, scale = renderer._project(**camera)
    pixel = (anchor - origin) @ basis[:2].T * scale + SIZE / 2
    if np.any(pixel < 0) or np.any(pixel >= SIZE):
        return None, False
    offset = np.clip(np.floor(pixel).astype(int) - _ROI_SIZE // 2, 0, SIZE - _ROI_SIZE)
    screen[:, :2] -= offset
    offered = _raster_faces(screen, renderer._f, renderer._face_ids, viewport=_ROI_SIZE)
    if offered is None:
        return None, True
    raster, _ = _rasterize(screen, renderer._f, offered, None, viewport=(_ROI_SIZE, _ROI_SIZE))
    gap = gap_by_face[raster]
    seam = seam_by_face[raster] & maximum_filter(gap, size=_SEAM_WINDOW)
    evidence = {
        "gapPixelsLowerBound": int(gap.sum()),
        "seamPixels": int(seam.sum()),
        "residualSeamCrop": [*map(int, offset), _ROI_SIZE, _ROI_SIZE],
        "directionWorld": basis[2].tolist(),
    }
    if min(evidence["gapPixelsLowerBound"], evidence["seamPixels"]) < _MIN_PIXELS:
        return evidence, False
    # Check that the suggested close-up also fits the full native review budget.
    screen[:, :2] += offset
    if _raster_faces(screen, renderer._f, renderer._face_ids) is None:
        return evidence, True
    return evidence, False


def _pick(rows, limit):
    def strength(row):
        evidence = row[1]
        return min(evidence["gapPixelsLowerBound"], evidence["seamPixels"])

    rows.sort(key=strength, reverse=True)
    pairs = [
        (min(strength(a), strength(b)), strength(a) + strength(b), a, b)
        for a, b in combinations(rows, 2)
        if _separated([a[2], b[2]])
    ]
    if not pairs:
        return rows[:1], False
    _, _, first, second = max(pairs, key=lambda pair: pair[:2])
    chosen = [first, second]
    distinct = np.cos(np.deg2rad(15))
    for row in rows:
        if len(chosen) == limit:
            break
        if all(row[2] @ previous[2] < distinct for previous in chosen):
            chosen.append(row)
    return chosen, True


def suggest_gap_seam_views(scene, candidate, target, *, limit=4):
    """Return camera hints for one current candidate and its certified named neighbor.

    Support is measured in the reported native-resolution crop. The ordinary
    gap review still checks the resulting full unfiltered images independently.
    """
    start = perf_counter()
    candidate, target = _candidate(candidate), _label(target)
    limit = _integer(limit, "limit")
    if not 2 <= limit <= 4:
        raise ValueError("Choose a limit between two and four seam views")
    state = _state(scene)
    revision, labels, names = state
    if not target or target not in names:
        raise ValueError("Choose an existing named gap neighbor")
    catalog, _ = _catalog(scene, state)
    selected = next(((ids, facts) for token, ids, facts in catalog if token == candidate), None)
    if selected is None:
        raise ValueError("Unknown or stale native gap candidate")
    ids, facts = selected
    if target not in facts["neighbors"]:
        raise ValueError("The target has no native seam with this gap")
    v = scene.v.astype(float, copy=False)
    own, other, left, right, normals = _named_contacts(v, scene.f, labels, labels == target, ids)
    if not len(own):
        raise ValueError("The target has no native seam with this gap")
    frames = list(_seam_frames(v, np.column_stack((left, right)), scene.views._normals[own], normals))
    gap_by_face = np.zeros(len(labels) + 1, dtype=bool)
    seam_by_face = gap_by_face.copy()
    gap_by_face[ids] = True
    seam_by_face[other] = True
    center = np.asarray(facts["centerWorld"])
    zoom = float(np.clip(1.55 * facts["suggestedViews"][0]["zoom"], .75, 6.))
    wider = float(max(.6, .68 * zoom))
    tested = blocked = 0
    accepted = []
    sufficient = False
    for frame in frames:
        already = []
        for anchor, ray in _orbits(frame):
            direction = _unit(ray, frame[1])
            if any(direction @ old > .999 for old in already):
                continue
            already.append(direction)
            focus = .65 * center + .35 * anchor
            for scale in (zoom, wider):
                if tested >= _MAX_TESTS:
                    break
                camera = _camera_dict(direction, focus, scale)
                evidence, budget = _observe(scene.views, camera, anchor, gap_by_face, seam_by_face)
                tested += 1
                blocked += budget
                if budget:
                    continue
                if evidence and min(evidence["gapPixelsLowerBound"], evidence["seamPixels"]) >= _MIN_PIXELS:
                    accepted.append((camera, evidence, direction))
                    sufficient = len(accepted) >= limit and _separated([r[2] for r in accepted])
                break
            if sufficient or tested >= _MAX_TESTS:
                break
        if sufficient or tested >= _MAX_TESTS:
            break

    choices, ready = _pick(accepted, limit)
    _check_state(scene, state)
    return {
        "candidate": candidate, "parent": facts["parent"], "target": target,
        "targetName": names[target], "revision": revision, "ready": ready,
        "status": "pair_found" if ready else ("raster_budget" if blocked else "insufficient_visible_support"),
        "suggestedViews": [camera for camera, _, _ in choices],
        "visibilityEstimates": [evidence for _, evidence, _ in choices],
        "testedViews": tested, "rasterBudgetSkips": blocked, "minSeparationDegrees": 30,
        "elapsedSeconds": perf_counter() - start,
    }
