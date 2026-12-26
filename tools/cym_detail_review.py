"""Inspect a local solid feature and split only a replayable native-face candidate."""

import json
from hashlib import sha256
from itertools import combinations

import numpy as np
from cym_preview import name_key
from cym_semantics import outline
from cym_views import SIZE


def _query(scene, kind, parent, view_id, pixel, neighbor=None):
    if type(parent) is not int or parent not in scene.names:
        raise ValueError("Choose a single named parent")
    query = dict(kind=kind, parent=parent)
    if neighbor is not None:
        query["neighbor"] = neighbor
    if kind == "bore":
        # Persist the policy in the operation so core-only previews still replay.
        query["extendMouth"] = True
    if kind == "bore" and view_id is None and pixel is None:
        return query
    meta = scene.frames.get(view_id)
    if not meta or meta["filtered"] or meta["revision"] != scene.revision or pixel is None:
        raise ValueError("Choose a pixel on a fresh unfiltered model view")
    camera = meta["camera"]
    pick = scene.views.pick(view_id, *pixel)
    if kind == "outer_band":
        if not pick or pick["label"] != parent:
            raise ValueError("Pick the exposed flat body of the selected parent")
        point = pick["point"]
    else:
        # A ray through an opening normally sees the background.
        uv = (np.array(pixel) + 0.5 - SIZE / 2) / camera["pixels_per_unit"]
        point = (camera["origin"] + uv @ np.array([camera["right"], camera["down"]])).tolist()
    return dict(query, point=point, direction=camera["toward_camera"])


def _compute(scene, query):
    labels = scene.regions.labels
    parent = query["parent"]
    if type(parent) is not int or parent not in scene.names:
        raise ValueError("Missing named parent")
    scope = np.flatnonzero(labels == parent)
    kind = query["kind"]
    neighbor = query.get("neighbor")
    extra = None
    if neighbor is not None:
        if (
            kind != "outer_band"
            or type(neighbor) is not int
            or neighbor == parent
            or neighbor not in scene.names
        ):
            raise ValueError("Only an exterior band may continue into one other named leaf")
        extra = np.flatnonzero(labels == neighbor)
    if kind == "bore":
        from cym_bores import inspect_bore

        result = inspect_bore(
            scene.v,
            scene.f,
            scope,
            point_world=query.get("point"),
            direction_world=query.get("direction"),
            search=True,
        )
        if query.get("extendMouth") is True and _sufficient(kind, result.report):
            from cym_bore_extension import extend_bore

            wall, extra = extend_bore(scene.v, scene.f, scope, result.face_ids, result.report)
            return wall, dict(result.report, wallExtension=extra)
        return result.face_ids, result.report
    if kind != "outer_band":
        raise ValueError("Unsupported surface detail")
    if len(scope) + (len(extra) if extra is not None else 0) > 125_000 or len(scene.f) > 5_000_000:
        return np.empty(0, np.uint32), dict(status="scope_budget")
    from cym_shell_band import propose_shell_band

    return propose_shell_band(scene.v, scene.f, scope, query["point"], query["direction"], neighbor_ids=extra)


def _proposal(scene, query):
    prefix = json.dumps([scene.fingerprint, scene.revision, query], sort_keys=True, allow_nan=False)
    key = sha256(prefix.encode())
    key.update(scene.regions.labels.astype("<u4", copy=False).tobytes())
    token = key.hexdigest()
    previous, result = getattr(scene, "_detail_cache", (None, None))
    if previous == token:
        return result
    ids, proof = _compute(scene, query)
    key.update(ids.astype("<u4", copy=False).tobytes())
    result = (ids, proof, key.hexdigest() if len(ids) else None)
    scene._detail_cache = (token, result)
    return result


def _sufficient(kind, proof):
    if kind == "bore":
        growth = proof.get("wallExtension", {})
        return (
            proof.get("status") == "verified"
            and proof.get("adjacentRay", {}).get("status") == "corroborated"
            and proof.get("assemblyRay", {}).get("status") == "clear"
            and (
                not growth.get("added")
                or (
                    growth.get("status") == "extended"
                    and growth.get("assemblyRay", {}).get("status") == "clear"
                )
            )
        )
    return kind == "outer_band" and proof.get("status") == "candidate"


def _directions(kind, diagnosis):
    axis = np.asarray(diagnosis["axisWorld" if kind == "bore" else "outward"], dtype=float)
    side = np.cross(axis, np.eye(3)[np.argmin(np.abs(axis))])
    side /= np.linalg.norm(side)
    # Straight-on rays can see through a tube without exposing any of its walls.
    if kind == "bore":
        offsets = [(1, 0.27), (1, -0.40), (-1, 0.31)]
    else:
        offsets = [(1, 0), (0.5, 1), (0.5, -1)]
    for a, b in offsets:
        yield (a * axis + b * side) / np.hypot(a, b)


def _independent(views):
    # Each inset must expose both sides, at least a 3x3-pixel equivalent.
    good = []
    for card in views:
        direction = np.asarray(card["direction"], float)
        samples = card["pixels"]
        if (
            direction.shape != (3,)
            or not np.isclose(np.linalg.norm(direction), 1.0)
            or len(samples) != 2
            or any(type(n) is not int or not 0 <= n <= SIZE**2 for n in samples)
            or sum(samples) > SIZE**2
        ):
            raise ValueError("Invalid detail camera or support")
        if min(samples) >= 9:
            good.append(direction)
    return any(x @ y <= np.cos(np.deg2rad(30.0)) for x, y in combinations(good, 2))


def _exposed(data):
    if data["query"]["kind"] != "outer_band":
        return True
    if data["query"].get("neighbor") is not None:
        if not data["proof"].get("continuation"):
            return False
        joint = []
        for item in data["checks"]:
            pixels = item.get("fromNeighbor")
            total = item["pixels"][0]
            if type(pixels) is not int or not 0 <= pixels <= total:
                return False
            joint.append(dict(direction=item["direction"], pixels=[total - pixels, pixels]))
        if not _independent(joint):
            return False
    # Match the single-part cap support floor, with all nearby parts present.
    front = data["checks"][0]
    size = front.get("footprint")
    return (
        type(size) is int
        and 0 < size <= SIZE**2
        and 0.65 * size <= front["pixels"][0] <= size
        and np.allclose(front["direction"], data["proof"]["outward"])
    )


def inspect_detail(scene, kind, parent, view_id=None, pixel=None, neighbor=None):
    scene.detail_receipt = None
    query = _query(scene, kind, parent, view_id, pixel, neighbor)
    data, images = _review(scene, query)
    if data["ready"]:
        scene.detail_receipt = (scene.revision, data["proposal"], query)
    return data, images


def _review(scene, query):
    kind, parent = query["kind"], query["parent"]
    ids, proof, token = _proposal(scene, query)
    data = dict(
        revision=scene.revision,
        query=query,
        proposal=None,
        faceCount=len(ids),
        proof=proof,
        ready=False,
        checks=[],
    )
    if not len(ids):
        return data, []
    surfaces = scene.v[scene.f[ids].ravel()].astype(float)
    focus = (surfaces.max(axis=0) + surfaces.min(axis=0)) / 2
    radius = float(np.linalg.norm(surfaces - focus, axis=1).max())
    keys = (scene.regions.labels == parent).astype(np.uint8)
    keys[ids] = 2
    neighbor = query.get("neighbor")
    if neighbor is not None:
        keys[ids[scene.regions.labels[ids] == neighbor]] = 3
    selected_keys = (2, 3) if neighbor is not None else 2
    images = []
    for direction in _directions(kind, proof):
        try:
            jpeg, counts, footprint = scene.views.detail_card(
                direction,
                focus,
                radius,
                keys,
                {0: "#c9d0da", 1: "#5b7797", 2: "#ff982e", 3: "#c146ad"},
                compare_key=selected_keys if not images and kind == "outer_band" else None,
            )
        except ValueError as error:
            if "budget" not in str(error):
                raise
            data.update(reason="detail_raster_budget", checks=[], proposal=None)
            return data, []
        data["checks"].append(dict(direction=direction.tolist(), pixels=[int(counts[2]), int(counts[1])]))
        if neighbor is not None:
            data["checks"][-1]["pixels"][0] += int(counts[3])
            data["checks"][-1]["fromNeighbor"] = int(counts[3])
        if footprint is not None:
            data["checks"][-1]["footprint"] = footprint
        images.append(jpeg)
    if proof.get("assemblyRay", {}).get("status") == "occluded_in_assembly" or not _exposed(data):
        data.update(reason="occluded_in_assembly")
    elif not _sufficient(kind, proof):
        data.update(reason="uncertain_under_axis_change")
    elif not _independent(data["checks"]):
        data.update(reason="insufficient_visible_support")
    else:
        data.update(ready=True, proposal=token)
    return data, images


def accept_detail(scene, proposal, name):
    receipt = getattr(scene, "detail_receipt", None)
    if not receipt or receipt[:2] != (scene.revision, proposal):
        raise ValueError("First inspect a stable, visible detail in this revision")
    return scene.modify("surface_detail", query=receipt[2], proposal=proposal, name=name)


def partition_detail(scene, *, query, proposal, name):
    """Compute the native set again on replay; no caller-supplied face mask."""
    ids, proof, token = _proposal(scene, query)
    if not proposal or token != proposal or not _sufficient(query["kind"], proof):
        raise ValueError("Stale or unsupported surface detail")
    # An offline replay has no live receipt. Check actual assembled visibility again.
    if getattr(scene, "detail_receipt", None) != (scene.revision, proposal, query):
        review, _ = _review(scene, query)
        if review["proposal"] != proposal:
            raise ValueError("Surface detail failed assembly visibility checks")
    if (
        not isinstance(name, str)
        or name == "?"
        or name_key(name) in {name_key(s) for s in scene.names.values()}
    ):
        raise ValueError("Use a distinct new detail name")
    parents = [query["parent"]]
    if query.get("neighbor") is not None:
        parents.append(query["neighbor"])
    scene.names, label = outline(scene.regions, scene.names, parents, name, ids.tolist())
    return dict(label=label, parent=query["parent"], proposal=proposal)


def _matches_camera(args, query, camera):
    from cym_mcp import parse_index

    pixel = args.get("pixel")
    if args.get("view_id") is None:
        return pixel is None and query["kind"] == "bore" and "point" not in query and "direction" not in query
    if not camera or not isinstance(pixel, (tuple, list)) or len(pixel) != 2:
        return False
    xy = [parse_index(v) for v in pixel]
    if any(type(v) is not int or not 0 <= v < SIZE for v in xy):
        return False
    point = np.asarray(query.get("point"), float)
    ray = np.asarray(query.get("direction"), float)
    if point.shape != (3,) or ray.shape != (3,) or not np.allclose(ray, camera["toward_camera"]):
        return False
    offset = point - np.asarray(camera["origin"])
    uv = np.array([camera["right"], camera["down"]]) @ offset
    return np.allclose(uv * camera["pixels_per_unit"] + SIZE / 2, np.array(xy) + 0.5, rtol=0, atol=1e-4)


def verify_review(args, data, result, views, camera=None):
    """Tie a recorded edit to a visible, separately reviewed candidate."""
    from cym_mcp import parse_index

    pictures = sum(b["type"] == "image" and bool(b.get("data")) for b in result.get("content", ()))
    q = data["query"]
    view = args.get("view_id")
    if (
        not data.get("proposal")
        or data.get("ready") is not True
        or parse_index(args["parent"]) != q["parent"]
        or parse_index(args.get("neighbor")) != q.get("neighbor")
        or args["kind"] != q["kind"]
        or (view is not None and (view not in views or views[view][0] != data["revision"]))
        or not _matches_camera(args, q, camera)
        or not _sufficient(q["kind"], data["proof"])
        or pictures != 3
        or len(data["checks"]) != 3
        or not all(
            np.allclose(card["direction"], direction)
            for card, direction in zip(data["checks"], _directions(q["kind"], data["proof"]), strict=True)
        )
        or not _independent(data["checks"])
        or not _exposed(data)
        or type(data["faceCount"]) is not int
        or data["faceCount"] <= 0
    ):
        raise ValueError("Inconsistent surface detail evidence")
    return data


def verify_edit(receipt, args, data):
    if (
        not receipt
        or receipt["proposal"] != args["proposal"]
        or data["proposal"] != args["proposal"]
        or receipt["revision"] + 1 != data["revision"]
        or data["changedFaces"] != receipt["faceCount"]
        or receipt["query"]["parent"] != data["parent"]
    ):
        raise ValueError("Unreviewed or mismatched surface detail")
    return dict(
        operation="surface_detail",
        parameters=dict(query=receipt["query"], proposal=args["proposal"], name=args["name"]),
    )
