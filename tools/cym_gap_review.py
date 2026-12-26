"""Review and replay assignment of one native unnamed residual component."""

import json
import re
from base64 import b64decode
from copy import deepcopy
from hashlib import sha256

import numpy as np
from cym_gap_competition import summarize_gap_competition
from cym_gap_geometry import _named_contacts, propose_gap_components
from cym_piece_row_review import _raster_digest
from cym_regions import _label
from cym_review_views import (
    _MIN_PIXELS,
    _camera_values,
    _check_current,
    _replay_raster,
    _separated,
    _snapshot_views,
    _verify_recorded_cameras,
    _view_ids,
)
from cym_semantics import _group_color
from cym_surface import _face_geometry
from cym_views import SIZE, _image
from scipy.ndimage import maximum_filter

_OPERATION = "gap_assign"
_LIMIT = 8
_CANDIDATE = re.compile(r"gap-[0-9a-f]{64}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_GAP_COLOR = "#ef288b"
# A 4-pixel neighborhood allows the exact seam's two triangles to fall in different pixels.
_SEAM_WINDOW = 9


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _candidate(value):
    if not isinstance(value, str) or not _CANDIDATE.fullmatch(value):
        raise ValueError("Choose a listed gap candidate")
    return value


def _digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _state(scene):
    return scene.revision, scene.regions.labels.copy(), scene.names.copy()


def _check_state(scene, state):
    revision, labels, names = state
    if (scene.revision != revision or scene.names != names
            or not np.array_equal(scene.regions.labels, labels)):
        raise ValueError("The gap scene changed. Render and inspect current views.")


def _catalog(scene, state):
    revision, labels, names = state
    rows, diagnostics = propose_gap_components(scene.v, scene.f, labels, named=names, limit=_LIMIT)
    if not rows:
        return [], diagnostics
    fingerprint = sha256(_json([_OPERATION, 1, scene.fingerprint, revision, sorted(names.items())]))
    fingerprint.update(np.ascontiguousarray(labels, dtype="<u4").data)
    entries = []
    for ids, facts in rows:
        digest = fingerprint.copy()
        digest.update(np.ascontiguousarray(ids, dtype="<u4").data)
        entries.append(("gap-" + digest.hexdigest(), ids, facts))
    return entries, diagnostics


def _source_totals(scene, labels, parents):
    parents = np.unique(parents)
    use = np.isin(labels, parents)
    slots = np.searchsorted(parents, labels[use])
    counts = np.bincount(slots, minlength=len(parents))
    areas = .5 * _face_geometry(scene.v.astype(float, copy=False), scene.f[use])[1]
    area_by_parent = np.bincount(slots, weights=areas, minlength=len(parents))
    return {int(p): (int(n), float(a)) for p, n, a in zip(parents, counts, area_by_parent, strict=True)}


def _summary(token, facts, names, totals, **geometry):
    source_faces, source_area = totals[facts["parent"]]
    return {
        **facts,
        "competition": summarize_gap_competition(facts, **geometry),
        "candidate": token,
        "displayColor": _GAP_COLOR,
        "sourceArea": source_area,
        "sourceFaceCount": source_faces,
        "areaFraction": min(1., facts["area"] / source_area),
        "neighbors": {
            str(label): {**evidence, "label": label, "name": names[label],
                         "displayColor": _group_color(i)}
            for i, (label, evidence) in enumerate(facts["neighbors"].items())
        },
    }


def _directions(cameras):
    if not isinstance(cameras, list) or not 2 <= len(cameras) <= 4:
        raise ValueError("Choose two to four exact gap review cameras")
    directions = [_camera_values(camera) for camera in cameras]
    if not _separated(directions):
        raise ValueError("Use directions at least 30 degrees apart")
    return directions


def _ready_targets(gap_pixels, neighbors, directions):
    return sorted(
        int(label) for label, evidence in neighbors.items()
        if _separated([
            direction
            for gap, seam, direction in zip(gap_pixels, evidence["visibleSeamPixels"],
                                             directions, strict=True)
            if min(gap, seam) >= _MIN_PIXELS
        ])
    )


def _proposal(data):
    payload = [_OPERATION, 1, data["candidate"], data["cameras"], data["images"],
               data["rasterSha256"], data["visibleGapPixels"], data["readyTargets"],
               sorted((int(k), v["visibleSeamPixels"]) for k, v in data["neighbors"].items())]
    return sha256(_json(payload)).hexdigest()


def _overlay(scene, labels, ids, neighbors):
    """Paint unfiltered context. Only certified seam faces count as local evidence."""
    target_ids = np.array(sorted(map(int, neighbors)), dtype=np.uint32)
    interpolated = np.searchsorted(target_ids, labels)
    padded = np.r_[target_ids, np.uint32(0)]
    use = (interpolated < len(target_ids)) & (padded[interpolated] == labels)
    overlay = np.zeros(len(labels), dtype=np.uint32)
    overlay[use] = interpolated[use] + 2
    neighbors_mask = np.isin(labels, target_ids)
    _, touching, _, _, _ = _named_contacts(scene.v.astype(float, copy=False), scene.f, labels,
                                            neighbors_mask, ids)
    seam = np.zeros(len(labels) + 1, dtype=np.uint32)
    seam[touching] = overlay[touching]
    overlay[ids] = 1
    colors = {0: "#c4ccd4", 1: _GAP_COLOR}
    colors.update({i: neighbors[str(label)]["displayColor"] for i, label in enumerate(target_ids, 2)})
    return overlay, seam, colors, target_ids


def _sample(scene, candidate, cameras, *, frames=None):
    directions = _directions(cameras)
    state = _state(scene)
    revision, labels, names = state
    catalog, _ = _catalog(scene, state)
    selected = next(((ids, facts) for token, ids, facts in catalog if token == candidate), None)
    if selected is None:
        raise ValueError("Unknown or stale native gap candidate")
    ids, facts = selected
    # Competition is advisory. Keep fold analysis off the replay and authorization path.
    geometry = {} if frames is None else {"vertices": scene.v, "faces": scene.f, "labels": labels, "ids": ids}
    summary = _summary(candidate, facts, names, _source_totals(scene, labels, [facts["parent"]]), **geometry)
    neighbors = summary["neighbors"]
    overlay, seam, colors, target_ids = _overlay(scene, labels, ids, neighbors)
    selected_faces = np.r_[overlay == 1, False]
    for context in neighbors.values():
        context["visibleSeamPixels"] = []
    frames = [None] * len(cameras) if frames is None else frames
    jpegs, rasters, gap_pixels = [], [], []
    for camera, frame in zip(cameras, frames, strict=True):
        raster, depth, basis = _replay_raster(scene, camera, frame)
        gap = selected_faces[raster]
        gap_pixels.append(int(gap.sum()))
        near = maximum_filter(gap, size=_SEAM_WINDOW)
        seam_visible = np.bincount(seam[raster[near]], minlength=len(colors))
        for i, label in enumerate(target_ids, 2):
            neighbors[str(label)]["visibleSeamPixels"].append(int(seam_visible[i]))
        rasters.append(_raster_digest(raster, depth))
        jpegs.append(_image(raster, depth, scene.views._normals, basis, overlay, "labels", colors))
    ready = _ready_targets(gap_pixels, neighbors, directions)
    data = {
        **summary, "revision": revision, "cameras": cameras,
        "visibleGapPixels": gap_pixels, "readyTargets": ready, "ready": bool(ready),
        "rasterSha256": rasters, "images": [sha256(image).hexdigest() for image in jpegs],
    }
    data["proposal"] = _proposal(data) if ready else None
    if not ready:
        data["reason"] = "insufficient_visible_support" if neighbors else "no_named_native_neighbor"
    _check_state(scene, state)
    return ids, data, jpegs, state


def inspect_gaps(scene, candidate=None, view_ids=None):
    """List residual islands, or review one island in two to four unfiltered views."""
    scene._gap_review = None
    if candidate is None and view_ids is None:
        state = _state(scene)
        revision, labels, names = state
        catalog, diagnostics = _catalog(scene, state)
        totals = _source_totals(scene, labels, [facts["parent"] for _, _, facts in catalog])
        listed = [_summary(token, facts, names, totals) for token, _, facts in catalog]
        _check_state(scene, state)
        return {"revision": revision, "candidates": listed, "diagnostics": diagnostics,
                "requiredViews": 2, "minSeparationDegrees": 30}, []
    candidate = _candidate(candidate)
    views = _view_ids(view_ids)
    revision, original, history, metadata, frames, cameras, _ = _snapshot_views(scene, views)
    _, data, jpegs, _ = _sample(scene, candidate, cameras, frames=frames)
    _check_current(scene, views, revision, original, history, metadata)
    data["views"] = views
    if data["ready"]:
        scene._gap_review = deepcopy(data)
    return data, jpegs


def _parameters(receipt, proposal, target):
    if (not isinstance(receipt, dict) or not _digest(proposal)
            or receipt.get("proposal") != proposal or receipt.get("ready") is not True):
        raise ValueError("Inspect a gap with visible named context in current views first")
    target = _label(target)
    if not target or target not in receipt["readyTargets"]:
        raise ValueError("Choose an existing neighbor visible next to the gap in two independent views")
    return {
        "candidate": _candidate(receipt["candidate"]), "target": target, "proposal": proposal,
        "cameras": deepcopy(receipt["cameras"]), "image_hashes": list(receipt["images"]),
    }


def assign_gap(scene, proposal, target):
    """Accept the reviewed assignment using a current unfiltered visual receipt."""
    review = getattr(scene, "_gap_review", None)
    params = _parameters(review, proposal, target)
    views = _view_ids(review["views"])
    revision, original, history, metadata, _, cameras, _ = _snapshot_views(scene, views)
    if revision != review["revision"] or cameras != review["cameras"]:
        raise ValueError("The gap review expired")
    _check_current(scene, views, revision, original, history, metadata)
    result = scene.modify(_OPERATION, **params)
    scene._gap_review = None
    return result


def apply_gap_assignment(scene, *, candidate, target, proposal, cameras, image_hashes):
    """Rebuild the exact component and frontmost images for native replay."""
    candidate, target = _candidate(candidate), _label(target)
    if not target or target not in scene.names or not _digest(proposal):
        raise ValueError("Choose a reviewed existing named neighbor")
    ids, data, _, state = _sample(scene, candidate, cameras)
    if data["proposal"] != proposal or data["images"] != image_hashes:
        raise ValueError("Stale or tampered gap proposal or images")
    _parameters(data, proposal, target)
    parent = data["parent"]
    labels = scene.regions.labels
    _check_state(scene, state)
    if parent in scene.names or not np.all(labels[ids] == parent):
        raise ValueError("The gap selection crosses its current unnamed parent")
    labels[ids] = target
    return {"candidate": candidate, "parent": parent, "target": target,
            "targetName": scene.names[target], "proposal": proposal, "faces": len(ids)}


def _pixels(counts, length):
    return (isinstance(counts, list) and len(counts) == length
            and all(type(value) is int and 0 <= value <= SIZE**2 for value in counts))


def verify_review(views, args, data, result, *, camera_arguments=None):
    """Check the audit receipt against exact delivered images and native camera calls."""
    ids = _view_ids(args.get("view_ids"))
    candidate = _candidate(args.get("candidate"))
    cameras = data.get("cameras")
    directions = _directions(cameras)
    _verify_recorded_cameras(ids, cameras, camera_arguments)
    if any(camera_arguments[key].get(option) is not None
           for key in ids for option in ("only", "hide", "clip")):
        raise ValueError("Gap review requires unfiltered recorded cameras")
    images = [
        sha256(b64decode(block["data"], validate=True)).hexdigest()
        for block in result.get("content", ())
        if block.get("type") == "image" and block.get("data")
    ]
    revision, parent = data.get("revision"), data.get("parent")
    face_count = data.get("faceCount")
    rasters, pixels = data.get("rasterSha256"), data.get("visibleGapPixels")
    neighbors = data.get("neighbors")
    count = len(ids)
    if (
        candidate != data.get("candidate") or data.get("views") != ids
        or count != len(directions) or type(revision) is not int or revision < 0
        or type(parent) is not int or not 0 < parent < 2**32
        or type(face_count) is not int or face_count <= 0
        or len(images) != count or images != data.get("images")
        or not isinstance(rasters, list) or len(rasters) != count or not all(map(_digest, rasters))
        or not _pixels(pixels, count) or not isinstance(neighbors, dict)
        or any(view not in views or views[view][0] != revision
               or not np.allclose(views[view][1], direction)
               for view, direction in zip(ids, directions, strict=True))
    ):
        raise ValueError("Stale or incomplete native gap review")
    for key, evidence in neighbors.items():
        label = evidence.get("label") if isinstance(evidence, dict) else None
        if (type(label) is not int or not 0 < label < 2**32 or label == parent or str(label) != key
                or not isinstance(evidence.get("name"), str) or not evidence["name"].strip()
                or type(evidence.get("sharedEdges")) is not int or evidence["sharedEdges"] <= 0
                or not _pixels(evidence.get("visibleSeamPixels"), count)):
            raise ValueError("Invalid named seam visibility evidence")
    per_view = [p + sum(n["visibleSeamPixels"][i] for n in neighbors.values())
                for i, p in enumerate(pixels)]
    ready = _ready_targets(pixels, neighbors, directions)
    offered = data.get("readyTargets")
    if (max(per_view) > SIZE**2 or not isinstance(offered, list)
            or any(type(label) is not int for label in offered) or offered != ready
            or data.get("ready") is not bool(ready)
            or data.get("proposal") != (_proposal(data) if ready else None)):
        raise ValueError("Invalid gap readiness or native image proof")
    return deepcopy(data)


def verify_edit(receipt, args, data):
    """Match the completed native assignment to its earlier visual receipt."""
    from cym_mcp import parse_index

    params = _parameters(receipt, args.get("proposal"), parse_index(args.get("target")))
    label = params["target"]
    if (
        data.get("candidate") != params["candidate"] or data.get("proposal") != params["proposal"]
        or any(type(data.get(key)) is not int for key in ("parent", "target", "revision", "changedFaces", "faces"))
        or data.get("parent") != receipt["parent"] or data.get("target") != label
        or data.get("targetName") != receipt["neighbors"][str(label)]["name"]
        or data.get("revision") != receipt["revision"] + 1
        or data.get("changedFaces") != receipt["faceCount"] or data.get("faces") != receipt["faceCount"]
    ):
        raise ValueError("Gap assignment differs from its reviewed native component")
    return {"operation": _OPERATION, "parameters": params}
