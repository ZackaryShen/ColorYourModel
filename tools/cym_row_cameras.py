"""Suggest unfiltered views for existing ordered native pieces in a recess."""

from dataclasses import dataclass
from itertools import combinations, product

import numpy as np
from cym_piece_rows import (
    _MAX_CAMERA_SCENE_FACES,
    _MAX_CAMERA_SCENE_VERTICES,
    _projected_hint,
    _visible_pixels,
)
from cym_review_views import _MIN_PIXELS, _SEPARATION, _camera_values, _replay_raster
from cym_views import SIZE, _orbit_angle

_MAX_PROBE_FACE_VISITS = 2_400_000
_MAX_FULL_VIEWS = 24
# Observe nearly along an opening, then add tilt in either in-plane direction.
_SLOPES = (
    (0.0, 0.0),
    (0.10, 0.0),
    (0.0, 0.10),
    (0.67, 0.0),
    (0.0, 0.67),
    (0.20, 0.0),
    (0.0, 0.20),
    (0.38, 0.10),
    (0.10, 0.38),
    (0.67, 0.20),
    (0.20, 0.67),
)


@dataclass
class _Observation:
    camera: dict
    direction: np.ndarray
    counts: np.ndarray


def _frame(row):
    along = np.asarray(row.get("axisWorld"), dtype=float)
    major = np.asarray([member["localAxesWorld"][-1] for _, member in row["members"]], dtype=float)
    if along.shape != (3,) or not np.isclose(np.linalg.norm(along), 1.0) or not np.isfinite(major).all():
        return None
    _, directions = np.linalg.eigh(major.T @ major)
    across = directions[:, -1]
    across -= along * (along @ across)
    width = np.linalg.norm(across)
    if width < 0.24:
        return None
    across /= width
    return along, across, np.cross(along, across)


def _directions(frame):
    for tilt_a, tilt_b in _SLOPES:
        for i, j, k in ((0, 1, 2), (1, 0, 2), (2, 0, 1)):
            left = (-tilt_a, tilt_a) if tilt_a else (0.0,)
            right = (-tilt_b, tilt_b) if tilt_b else (0.0,)
            for sign, a, b in product((1, -1), left, right):
                vector = sign * frame[i] + a * frame[j] + b * frame[k]
                yield vector / np.linalg.norm(vector)


def _camera_key(camera):
    return (
        _orbit_angle(float(camera["azimuth"])),
        _orbit_angle(float(camera["elevation"])),
        float(camera.get("zoom", 1.0)),
        tuple(camera["focus"]) if camera.get("focus") is not None else None,
    )


def _observation(scene, camera, overlay, regions):
    key = _camera_key(camera)
    arguments = [*key[:3], list(key[3]) if key[3] is not None else None]
    try:
        direction = _camera_values(arguments)
        native, _, _ = _replay_raster(scene, arguments)
    except ValueError:
        return None
    shown = native[native >= 0]
    counts = np.bincount(overlay[shown], minlength=regions + 1)[1 : regions + 1]
    return _Observation(camera, direction, counts)


def _mask(values):
    return sum(1 << int(i) for i in np.flatnonzero(values))


def _pair_masks(observations, threshold):
    for a, b in combinations(range(len(observations)), 2):
        first, second = observations[a], observations[b]
        if first.direction @ second.direction > _SEPARATION:
            continue
        shared = np.minimum(first.counts, second.counts)
        supported = shared >= threshold
        mask = _mask(supported)
        if mask:
            quality = int(shared[supported].min()), int(shared[supported].sum())
            yield a, b, mask, quality


def _options(observations, threshold):
    """Represent each independent pair by the exact regions they both see."""
    groups = {}
    for a, b, mask, quality in _pair_masks(observations, threshold):
        if mask not in groups or quality > groups[mask][0]:
            groups[mask] = quality, (a, b)
    ordered = sorted(groups, key=lambda mask: (mask.bit_count(), *groups[mask][0]), reverse=True)
    return ordered, groups


def _plan(observations, threshold, regions, *, exact=True):
    ordered, groups = _options(observations, threshold)
    needed = (1 << regions) - 1
    if needed in groups:
        return groups[needed][1]
    matches = (
        tuple(dict.fromkeys((*groups[a][1], *groups[b][1])))
        for a, b in combinations(ordered, 2)
        if a | b == needed
    )
    promising = min(matches, key=len, default=())
    if not exact or len(promising) == 3:
        return promising
    edges = {(a, b): mask for a, b, mask, _ in _pair_masks(observations, threshold)}
    available = 0
    for mask in edges.values():
        available |= mask
    if available != needed:
        return ()
    for size in (3, 4):
        if size == 4 and promising:
            return promising
        for indices in combinations(range(len(observations)), size):
            mask = 0
            for edge in combinations(indices, 2):
                mask |= edges.get(edge, 0)
            if mask == needed:
                return indices
    return ()


def _probe(scene, frame, parents, overlay, regions):
    all_faces = scene.views._face_ids
    vertices, faces = scene.v, scene.f
    points = np.unique(faces[parents])
    available = _MAX_PROBE_FACE_VISITS // len(faces)
    observed = []
    for i, direction in enumerate(_directions(frame)):
        # First try the principal axes and the narrow and wide one-axis tilts.
        if i == 54 and _plan(observed, 1, regions, exact=False):
            yield observed, 6
        hint, projected, span = _projected_hint(vertices, points, direction)
        zoom = hint["zoom"]
        for attempt in dict.fromkeys((zoom, min(zoom, 2.0), min(zoom, 1.0))):
            if available <= 0:
                yield observed, _MAX_FULL_VIEWS
                return
            available -= 1
            pixels = _visible_pixels(projected, faces, all_faces, overlay, attempt, span)
            if pixels is not None:
                if pixels.max(initial=0):
                    camera = {
                        "azimuth": hint["azimuth"],
                        "elevation": hint["elevation"],
                        "focus": hint["focus"],
                        "zoom": attempt,
                    }
                    observed.append(_Observation(camera, direction, pixels[:regions]))
                break
    yield observed, _MAX_FULL_VIEWS


def _shortlist(probes, regions, has_remainder):
    # Include a strong pair for each region. Remainder can be visible from
    # a different side of an opening and fall below global coverage ranks.
    pairs, by_mask = _options(probes, 1)
    plan = _plan(probes, 1, regions, exact=False)
    witnesses = [next((mask for mask in pairs if mask & (1 << i)), 0) for i in range(regions)]
    # Protect the remainder even when a long row consumes the shortlist.
    last = witnesses[-1] if has_remainder else 0
    prioritized = by_mask[last][1] if last else ()
    chosen = [index for mask in witnesses if mask for index in by_mask[mask][1]]
    strong = [index for mask in pairs for index in by_mask[mask][1]]
    single = sorted(
        range(len(probes)),
        key=lambda i: (np.count_nonzero(probes[i].counts), int(probes[i].counts.sum())),
        reverse=True,
    )
    return tuple(dict.fromkeys((*plan, *prioritized, *chosen, *strong, *single)))[:_MAX_FULL_VIEWS]


def _verified(observations, plan, pieces, *, preserved=False):
    selected = [observations[i] for i in plan]
    pixels = np.array([item.counts for item in selected]).T.tolist()
    return [item.camera for item in selected], {
        "status": "verified",
        "preservedExisting": preserved,
        "rasterSize": SIZE,
        "membersSeenTwice": pieces,
        "memberPixels": pixels[:pieces],
        "remainderPixels": pixels[pieces] if len(pixels) > pieces else [],
    }


def _verify_probes(scene, batches, overlay, observed, keys, count, has_remainder):
    regions = count + int(has_remainder)
    remaining = _MAX_FULL_VIEWS
    for probes, batch_limit in batches:
        for index in _shortlist(probes, regions, has_remainder):
            camera = probes[index].camera
            key = _camera_key(camera)
            if key in keys:
                continue
            if remaining <= 0:
                return ()
            if batch_limit <= 0:
                break
            batch_limit -= 1
            remaining -= 1
            keys.add(key)
            view = _observation(scene, camera, overlay, regions)
            if view is not None:
                observed.append(view)
                plan = _plan(observed, _MIN_PIXELS, regions)
                if plan:
                    return plan
    return ()


def suggest_row_cameras(scene, row, *, existing=()):
    """Find 2–4 native-visible cameras for an existing linear piece row."""
    from cym_piece_row_review import _native_row

    previous = list(existing)
    if row.get("arrangement") not in (None, "line", "parallel_array"):
        return previous, {"status": "unsupported_row"}
    if len(scene.f) > _MAX_CAMERA_SCENE_FACES or len(scene.v) > _MAX_CAMERA_SCENE_VERTICES:
        return previous, {"status": "scene_budget"}
    revision = scene.revision
    original = scene.regions.labels.copy()
    parent = row["parent"]
    parent_name = scene.names.get(parent)
    if parent_name is None:
        return previous, {"status": "unsupported_row"}
    overlay, pieces, _, _, positive_remainder = _native_row(scene, parent, row["rowId"], original)
    count = len(pieces)
    regions = count + int(positive_remainder)
    existing_cameras = [_observation(scene, camera, overlay, regions) for camera in previous[:4]]
    observed = [view for view in existing_cameras if view is not None]
    keys = {_camera_key(view.camera) for view in observed}
    if len(keys) == len(observed) == len(previous) and _plan(observed, _MIN_PIXELS, regions):
        result = _verified(observed, range(len(observed)), count, preserved=True)
    else:
        frame = _frame(row)
        result = previous, {"status": "insufficient_views"}
        if frame is not None:
            probes = _probe(scene, frame, original == parent, overlay, regions)
            plan = _verify_probes(scene, probes, overlay, observed, keys, count, positive_remainder)
            if plan:
                result = _verified(observed, plan, count)
        if result[1]["status"] == "insufficient_views":
            masks, _ = _options(observed, _MIN_PIXELS)
            visible = 0
            for mask in masks:
                visible |= mask
            result[1].update(
                rasterSize=SIZE,
                membersSeenTwice=(visible & ((1 << count) - 1)).bit_count(),
                remainderSeenTwice=bool(visible & (1 << count)) if positive_remainder else None,
            )
    if (
        scene.revision != revision
        or scene.names.get(parent) != parent_name
        or not np.array_equal(original, scene.regions.labels)
    ):
        raise ValueError("The native row changed during camera discovery")
    return result
