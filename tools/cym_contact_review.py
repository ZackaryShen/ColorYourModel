"""Review a contact seam on real views, then replay it from pixels and the original mesh."""

import hashlib
import json
from copy import deepcopy
from itertools import combinations

import numpy as np
from cym_preview import name_key
from cym_review_views import (
    _MIN_PIXELS,
    _SEPARATION,
    _camera_values,
    _check_current,
    _current_views,
    _verify_recorded_cameras,
    _view_ids,
)
from cym_views import SIZE


def _request(parents, views, positive, negative, cameras):
    if (
        not isinstance(parents, list)
        or not 1 <= len(parents) <= 4
        or any(type(k) is not int or not 0 < k < 2**32 for k in parents)
        or len(set(parents)) != len(parents)
    ):
        raise ValueError("Choose one to four distinct positive parent labels")
    if not isinstance(cameras, list) or len(cameras) != len(views):
        raise ValueError("Need one camera per view")
    directions = [_camera_values(c) for c in cameras]
    if not any(abs(a @ b) <= _SEPARATION for a, b in combinations(directions, 2)):
        raise ValueError("Use two contact views 30 to 150 degrees apart")
    samples = []
    for view in views:
        sample = {}
        for key, picks in (("positive", positive), ("negative", negative)):
            if not isinstance(picks, dict) or set(picks) != set(views):
                raise ValueError("Use the same views for positive and negative points")
            points = picks[view]
            if (
                not isinstance(points, list)
                or not 1 <= len(points) <= 16
                or any(
                    not isinstance(p, (tuple, list))
                    or len(p) != 2
                    or any(type(i) is not int or not 0 <= i < SIZE for i in p)
                    for p in points
                )
            ):
                raise ValueError(f"Pick 1-16 {key} pixels per view")
            sample[key] = [list(p) for p in points]
        samples.append(sample)
    return {"parents": sorted(parents), "cameras": cameras, "points": samples}


def _sample_ids(scene, camera, sample, frame):
    """Replay only the neighborhoods of the picks at the original pixel centers."""
    from cym_disagreement_views import _raster_faces
    from cym_views import _rasterize

    # Count local support over a 9x9 patch rather than faraway pixels.
    region = np.zeros((SIZE, SIZE), bool)
    for x, y in sample["positive"] + sample["negative"]:
        region[max(0, y - 4) : y + 5, max(0, x - 4) : x + 5] = True
    if frame is not None:
        return np.where(region, frame.ids, -1)

    # Cull only original triangle boxes disjoint from every target patch.
    # Retain the complete occluder stack and the normal native raster budget.
    renderer = scene.views
    screen = renderer._project(*camera)[0]
    offered = _raster_faces(screen, renderer._f, renderer._face_ids, sample_region=region)
    if offered is None:
        raise ValueError("Contact points exceed the raster budget. Use a wider view.")
    ids, _ = _rasterize(screen, renderer._f, offered, None)
    return np.where(region, ids, -1)


def _evaluate(scene, query, frames=None):
    from cym_contact_envelope import build_contact_envelope
    from cym_contact_seams import propose_contact_seam

    parents, cameras, points = query["parents"], query["cameras"], query["points"]
    if not isinstance(points, list) or not 2 <= len(points) <= 4:
        raise ValueError("Need two to four contact views")
    keys = list(range(len(points)))
    if query != _request(
        parents,
        keys,
        {k: p["positive"] for k, p in enumerate(points)},
        {k: p["negative"] for k, p in enumerate(points)},
        cameras,
    ):
        raise ValueError("Invalid contact request")
    labels = scene.regions.labels
    observations, rasters = [], []
    for i, (camera, sample) in enumerate(zip(cameras, points, strict=True)):
        ids = _sample_ids(scene, camera, sample, frames[i] if frames else None)
        observation = {}
        for key, pixels in sample.items():
            hits = [int(ids[y, x]) for x, y in pixels]
            if min(hits) < 0:
                raise ValueError(f"View {i + 1} has a {key} pick on the background")
            observation[key] = hits
        observations.append(observation)
        rasters.append(ids)

    # Fit the envelope before computing the seam. Never trim a leaking mask to force a fit.
    cutters, inside = build_contact_envelope(scene, cameras, observations)
    selected, evidence = propose_contact_seam(scene, observations, parents=parents)
    details = {
        "evidence": evidence,
        "pickedLabels": [{side: labels[hits].tolist() for side, hits in row.items()} for row in observations],
    }
    if not len(selected):
        return None, {**details, "reason": evidence["reason"]}
    if not inside[selected].all():
        return None, {**details, "reason": "outside_envelope", "outsideFaces": int((~inside[selected]).sum())}
    mask = np.zeros(len(labels), bool)
    mask[selected] = True
    sources = np.unique(labels[mask])
    if not np.isin(sources, labels[~mask]).all():
        return None, {**details, "reason": "would_consume_parent"}
    pixels = []
    for ids in rasters:
        shown = ids[ids >= 0]
        hits = int(mask[shown].sum())
        pixels.append([hits, len(shown) - hits])
    if min(min(p) for p in pixels) < _MIN_PIXELS:
        return None, {**details, "reason": "insufficient_visibility"}
    native = hashlib.sha256(selected.astype("<u4", copy=False).tobytes()).hexdigest()
    proof = [scene.fingerprint, scene.revision, query, observations, cutters, native, sources.tolist()]
    proposal = hashlib.sha256(json.dumps(proof, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return selected, {
        **details,
        "proposal": proposal,
        "nativeFaceSha256": native,
        "cutters": cutters,
        "sourceLabels": sources.tolist(),
        "visiblePixels": pixels,
        "faceCount": len(selected),
    }


def inspect_contact_seam(scene, parents, positive, negative):
    scene._contact_review = None
    ids = _view_ids(list(positive))
    rev, labels, history, metadata, frames, cameras, _ = _current_views(scene, ids)
    query = _request(parents, ids, positive, negative, cameras)
    selected, report = _evaluate(scene, query, frames)
    report.update(revision=rev, views=ids, query=query, ready=selected is not None)
    if selected is None:
        return report, []
    colors = np.isin(labels, report["sourceLabels"]).astype(np.uint32)
    colors[selected] = 2
    palette = {0: "#dadce2", 1: "#537fa8", 2: "#ffac36"}
    images = [scene.views.render_variant(key, colors, palette)[0] for key in ids]
    _check_current(scene, ids, rev, labels, history, metadata)
    scene._contact_review = deepcopy(report)
    return report, images


def accept_contact_seam(scene, proposal, name):
    reviewed = getattr(scene, "_contact_review", None)
    if not reviewed or reviewed["revision"] != scene.revision or reviewed["proposal"] != proposal:
        raise ValueError("Inspect the current contact seam before accepting it")
    return scene.modify(
        "contact_seam", query=reviewed["query"], cutters=reviewed["cutters"], proposal=proposal, name=name
    )


def apply_contact_seam(scene, *, query, cutters, proposal, name):
    from cym_semantics import outline

    if name_key(name) in {name_key(n) for n in scene.names.values()}:
        raise ValueError("Choose a new name for the contact seam")
    faces, report = _evaluate(scene, query)
    if faces is None or proposal != report["proposal"] or cutters != report["cutters"]:
        raise ValueError("Contact evidence no longer matches its native selection")
    scene.names, label = outline(scene.regions, scene.names, report["sourceLabels"], name, faces.tolist())
    return {"proposal": proposal, "label": label, "nativeFaceSha256": report["nativeFaceSha256"]}


def verify_review(args, data, result, views, camera_args):
    from cym_mcp import Index
    from pydantic import TypeAdapter

    ids = _view_ids(data["views"])
    if any(key not in views or views[key][0] != data["revision"] for key in ids):
        raise ValueError("Contact review used stale or filtered views")
    cameras = data["query"]["cameras"]
    _verify_recorded_cameras(ids, cameras, camera_args)
    picks = TypeAdapter(dict[str, list[tuple[Index, Index]]])
    query = _request(
        TypeAdapter(list[Index]).validate_python(args["parents"]),
        ids,
        picks.validate_python(args["positive"]),
        picks.validate_python(args["negative"]),
        cameras,
    )
    images = [item for item in result["content"] if item["type"] == "image" and item.get("data")]
    if (
        query != data["query"]
        or len(images) != len(ids)
        or len(data["visiblePixels"]) != len(ids)
        or any(len(pair) != 2 or min(pair) < _MIN_PIXELS for pair in data["visiblePixels"])
        or data["faceCount"] <= 0
    ):
        raise ValueError("Contact review lacks matching visible selections")
    return data


def verify_edit(review, args, data):
    if (
        not review
        or data["revision"] != review["revision"] + 1
        or not args["proposal"] == data["proposal"] == review["proposal"]
        or data["nativeFaceSha256"] != review["nativeFaceSha256"]
        or data["changedFaces"] != review["faceCount"]
    ):
        raise ValueError("Unreviewed contact seam")
    return {
        "operation": "contact_seam",
        "parameters": {
            "query": review["query"],
            "proposal": args["proposal"],
            "name": args["name"],
            "cutters": review["cutters"],
        },
    }
