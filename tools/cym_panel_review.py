"""Present competing surface and bend hypotheses on a named part, and replay exact cuts."""

import json
from base64 import b64decode
from copy import deepcopy
from hashlib import sha256

import numpy as np
from cym_local_surfaces import (
    fitting_options,
    local_request,
    relief_options,
    verify_fits,
)
from cym_preview import name_key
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
from cym_surface_context import describe_surface_context
from cym_views import SIZE, _image

# Limit the number of simultaneous colors. Overlapping alternatives need separate views.
_MAX_SHOWN = 6


# A clipped global legacy list may need scoped lookups to recover exact IDs.
_MAX_FASCIA_LOOKUPS = 8
_MAX_FASCIA_LOOKUP_FACES = 100_000
_FASCIA_FIELDS = (
    "fasciaMethod",
    "fasciaEvidence",
    "fasciaNew",
    "suggestedViews",
    "fasciaFamily",
    "oppositeId",
    "reviewSeparately",
    "physicalJoinVerified",
)


def _number_legacy(options):
    groups = {}
    for ids, facts in options:
        group = groups.setdefault(facts["parent"], [])
        group.append((ids, dict(facts, id=len(group) + 1)))
    return groups


def _mask_key(ids):
    return np.ascontiguousarray(ids, dtype="<u4").tobytes()


def _merge_fascia(legacy, matches):
    """Keep the first original ID for exact native masks and append genuinely new ones."""
    by_mask = {}
    for ids, facts in legacy:
        by_mask.setdefault(_mask_key(ids), (ids, facts))
    by_id = {}
    next_id = len(legacy) + 1
    for ids, facts in matches:
        key = _mask_key(ids)
        origin = by_mask.get(key)
        if origin is None:
            origin = ids, dict(facts, id=next_id, fasciaNew=True)
            by_mask[key] = origin
            next_id += 1
        else:
            origin[1].setdefault("fasciaNew", False)
        by_id[facts["id"]] = origin
        origin[1].update(
            fasciaMethod=facts["method"],
            fasciaEvidence=facts["geometryEvidence"],
            suggestedViews=[
                dict(zip(("azimuth", "elevation", "zoom", "focus"), camera, strict=True))
                for camera in facts["suggestedViews"]
            ],
        )
    for _, facts in matches:
        if "oppositeId" not in facts:
            continue
        by_id[facts["id"]][1].update(
            fasciaFamily=facts["family"],
            oppositeId=by_id[facts["oppositeId"]][1]["id"],
            reviewSeparately=True,
            physicalJoinVerified=False,
        )
    return list({facts["id"]: (ids, facts) for ids, facts in by_id.values()}.values())


def _global_fascia(legacy, matches, limit):
    # Promote the new evidence without emitting one side of a pair on its own.
    groups = {}
    for ids, facts in matches:
        key = facts["parent"], facts.get("fasciaFamily", facts["id"])
        groups.setdefault(key, []).append((ids, facts))
    selected, annotated = [], set()
    for group in groups.values():
        annotated.update((facts["parent"], facts["id"]) for _, facts in group)
        if len(selected) + len(group) <= limit:
            selected.extend(group)
    selected.extend((ids, facts) for ids, facts in legacy if (facts["parent"], facts["id"]) not in annotated)
    return selected[:limit]


def _generate(v, f, labels, *, parent, named):
    from cym_fascia_geometry import propose_fascia_candidates
    from cym_panel_geometry import (
        MAX_BATCH_LEAF_FACES,
        MAX_PROPOSALS_PER_LEAF,
        MAX_PROPOSALS_PER_PLATE,
        MAX_SCOPE_FACES,
        propose_panel_candidates,
    )

    legacy, stats = propose_panel_candidates(v, f, labels, parent=parent, named=named)
    if not named:
        return legacy, stats
    fascia, fascia_stats = propose_fascia_candidates(v, f, labels, parent=parent, named=named)
    if not fascia:
        return legacy, stats
    base = _number_legacy(legacy)
    by_parent = {}
    for ids, facts in fascia:
        by_parent.setdefault(facts["parent"], []).append((ids, facts))
    annotated = []
    omitted = lookups = lookup_faces = 0
    legacy_before_cap = stats.get("candidatesBeforeCap", len(legacy))
    clipped = legacy_before_cap > len(legacy)
    may_have_skipped = stats.get("budgetedLeaves", 0) > 0
    scanned = stats.get("scannedFaces", MAX_BATCH_LEAF_FACES)
    for label, rows in by_parent.items():
        old = base.get(label, [])
        incomplete = parent is None and clipped and len(old) < MAX_PROPOSALS_PER_LEAF
        size = 0
        if parent is None and (incomplete or may_have_skipped and not old):
            size = int(np.count_nonzero(labels == label))
            incomplete |= size <= MAX_SCOPE_FACES and scanned + size > MAX_BATCH_LEAF_FACES
        if incomplete:
            if lookups >= _MAX_FASCIA_LOOKUPS or lookup_faces + size > _MAX_FASCIA_LOOKUP_FACES:
                omitted += 1
                continue
            lookups += 1
            lookup_faces += size
            scoped, _ = propose_panel_candidates(v, f, labels, parent=label, named=named)
            full = _number_legacy(scoped).get(label, [])
            # Avoid promoting an ambiguous ID if a legacy global mask was reordered.
            if len(full) < len(old) or any(
                not np.array_equal(left, right) for (left, _), (right, _) in zip(old, full)
            ):
                omitted += 1
                continue
            old = full
        annotated.extend(_merge_fascia(old, rows))
    if parent is None:
        # Respect the original priority between different legacy parents.
        ordered = {label: iter(rows) for label, rows in base.items()}
        numbered = [next(ordered[facts["parent"]]) for _, facts in legacy]
        result = _global_fascia(numbered, annotated, MAX_PROPOSALS_PER_PLATE)
    else:
        rows = {facts["id"]: (ids, facts) for ids, facts in base.get(parent, ())}
        rows.update((facts["id"], (ids, facts)) for ids, facts in annotated)
        result = list(rows.values())
    return result, {
        **stats,
        "candidatesBeforeCap": legacy_before_cap + sum(facts["fasciaNew"] for _, facts in annotated),
        "candidates": len(result),
        "fasciaCandidates": sum("fasciaMethod" in facts for _, facts in result),
        "fasciaStatus": fascia_stats["status"],
        "fasciaScopedLookups": lookups,
        "fasciaBudgetedParents": omitted,
    }


_CURRENT_DETAIL = {"fittings": 3, "plaque": 2, "domes": 3}


def _current_options(scene, parent, feature=None):
    return _options(scene, parent, feature, detail_version=_CURRENT_DETAIL.get(feature))


def _options(scene, parent, feature=None, *, detail_version=None):
    if parent is not None and (
        type(parent) is not int or parent <= 0 or (parent not in scene.names and feature != "domes")
    ):
        raise ValueError("Choose an existing named part")
    # Keep just one leaf cached. Replaying in a fresh scene regenerates every mask.
    key = scene.revision, parent, feature, detail_version
    previous = getattr(scene, "_last_panels", None)
    if previous is not None and previous[0] == key:
        return previous[1]
    if feature in ("fittings", "domes"):
        result = fitting_options(scene, parent, feature, detail_version=detail_version)
        scene._last_panels = key, result
        return result
    options, stats = _generate(
        scene.v, scene.f, scene.regions.labels, parent=parent, named=scene.names
    )
    from cym_panel_roles import bend_reference, working_face

    by_parent = {}
    for ids, facts in options:
        label = facts["parent"]
        if label not in scene.names:
            continue
        group = by_parent.setdefault(label, [])
        row = {
            k: facts[k]
            for k in (
                "method",
                "family",
                "stability",
                "areaFraction",
                "area",
                "normalWorld",
                "centerWorld",
                "alternatives",
                "squareRimFraction",
                "rawMedianAngle",
                "surroundingBands",
                "recessRatio",
                *_FASCIA_FIELDS,
            )
            if k in facts
        }
        if (
            row.get("family") == "sheet"
            and 0.18 < row["areaFraction"] < 0.60
            and row.get("squareRimFraction", 1.0) < 0.80
        ):
            evidence = working_face(scene.v, scene.f, scene.regions.labels, label, ids, row["normalWorld"])
            if evidence:
                row["workingFace"] = evidence
        if "normalWorld" in row:
            x, y, z = row["normalWorld"]
            row["camera"] = [
                round(float(np.degrees(np.arctan2(x, -y)) % 360), 1),
                round(float(np.degrees(np.arcsin(np.clip(z, -1, 1)))), 1),
            ]
        row.update(id=facts.get("id", len(group) + 1), faceCount=len(ids))
        group.append((ids, row))
    for label, group in by_parent.items():
        group.sort(key=lambda item: item[1]["id"])
        families = {}
        for ids, row in group:
            if row["method"] == "bend_end":
                families.setdefault(row["family"], []).append((ids, row))
        for ends in families.values():
            if len(ends) == 2:
                first, second = (ids for ids, _ in ends)
                remaining = np.count_nonzero(scene.regions.labels == label) - len(first) - len(second)
                if remaining <= 0 or np.intersect1d(first, second, assume_unique=True).size:
                    for _, row in ends:
                        row["reviewSeparately"] = True
                    continue
            anchor = bend_reference(
                scene.v, scene.f, scene.regions.labels, scene.names, label, [ids for ids, _ in ends]
            )
            if anchor:
                for (_, row), hint in zip(ends, anchor, strict=True):
                    row["bendReference"] = hint
    result = by_parent, {k: v for k, v in stats.items() if k != "seconds"}
    scene._last_panels = key, result
    return result


# Context is advisory. Charge each candidate's parent once per assessment.
_MAX_SURFACE_MENU = 12
_MAX_SURFACE_SCOPE = 8
_MAX_SURFACE_FACE_VISITS = 60_000
_MAX_SURFACE_CACHE = 64


def _surface_priority(row):
    if "fasciaMethod" in row or "workingFace" in row:
        return 0
    if row["method"] == "crease_island" and 0.10 <= row.get("areaFraction", 0.0) <= 0.90:
        return 1
    return None


def _surface_contexts(scene, groups, *, scoped):
    eligible = []
    for parent, options in groups.items():
        for native, row in options:
            priority = _surface_priority(row)
            if priority is not None and "normalWorld" in row:
                eligible.append((priority, parent, native, row))
    if not eligible:
        return {}
    labels = scene.regions.labels
    if scoped:
        counts = {parent: np.count_nonzero(labels == parent) for parent in groups}
    else:
        owners, sizes = np.unique(labels, return_counts=True)
        counts = dict(zip(owners, sizes, strict=True))
    cached = getattr(scene, "_last_surface_contexts", None)
    if cached is None or cached[0] != scene.revision:
        cached = scene.revision, {}
        scene._last_surface_contexts = cached
    _, cache = cached
    limit = _MAX_SURFACE_SCOPE if scoped else _MAX_SURFACE_MENU
    output = {}
    examined = visited = 0
    # Beyond explicit geometry evidence, describe the first substantive face per parent before alternates.
    eligible.sort(key=lambda item: (
        item[0], item[3]["id"] != 1, -item[3].get("areaFraction", 0.0), item[1], item[3]["id"],
    ))
    for priority, parent, native, row in eligible:
        if examined >= limit:
            break
        count = int(counts.get(parent, 0))
        if not count or visited + count > _MAX_SURFACE_FACE_VISITS:
            continue
        examined += 1
        visited += count
        key = parent, row["id"], priority, sha256(_mask_key(native)).digest()
        if key not in cache:
            context = describe_surface_context(
                scene.v,
                scene.f,
                labels,
                parent=parent,
                native=native,
                normal=row["normalWorld"],
                require_compact_planar=priority == 1,
            )
            if len(cache) >= _MAX_SURFACE_CACHE:
                cache.pop(next(iter(cache)))
            cache[key] = context if context["status"] == "ok" else None
        if cache[key] is not None:
            output[parent, row["id"]] = deepcopy(cache[key])
    return output


def panel_summary(scene, parent=None, *, feature=None):
    query = local_request(feature, None, parent, None)
    revision = scene.revision
    groups, stats = _current_options(scene, parent, feature)
    contexts = _surface_contexts(scene, groups, scoped=parent is not None) if feature is None else {}

    def summary(label, row):
        if feature in ("fittings", "domes"):
            from cym_local_surfaces import reviewable_views

            return {**row, "suggestedViews": reviewable_views(scene, row["suggestedViews"])}
        context = contexts.get((label, row["id"]))
        if context is not None:
            row = {**row, "surfaceContext": context}
        if parent is not None:
            return dict(row)
        # Keep the first pass small enough for a full plate. Scoped requests include 3D anchors.
        return {
            k: round(v, 4) if isinstance(v, float) else v
            for k, v in row.items()
            if k not in ("normalWorld", "centerWorld", "area")
            and (k != "alternatives" or v)
        }

    parents = [
        {
            "label": k,
            "name": scene.names.get(k),
            "candidates": [summary(k, row) for _, row in group],
        }
        for k, group in groups.items()
    ]
    if revision != scene.revision:
        raise ValueError("The preview changed during panel discovery")
    return {"revision": revision, "parents": parents, "diagnostics": stats, **query}


def _overlay(scene, parent, candidates, rows, *, legacy_fascia=False):
    known = {row["id"] for _, row in rows}
    if candidates is not None and (
        not isinstance(candidates, list)
        or not 1 <= len(candidates) <= _MAX_SHOWN
        or any(type(i) is not int or i not in known for i in candidates)
        or len(set(candidates)) != len(candidates)
    ):
        raise ValueError("Choose distinct panel candidate numbers for this part")
    # Keys 0, 1 and 2+ distinguish the rest of the object, the remainder and each cut.
    overlay = (scene.regions.labels == parent).astype(np.uint8)
    selected = []
    exclusive = set()
    for indices, row in rows:
        if candidates is not None and row["id"] not in candidates:
            continue
        if legacy_fascia and row.get("fasciaNew"):
            raise ValueError("A new fascia candidate requires geometry evidence")
        if row["id"] in exclusive:
            if candidates is not None:
                raise ValueError("Review opposite fascia sides separately")
            continue
        if not np.all(overlay[indices] == 1) or len(indices) >= np.count_nonzero(
            overlay == 1
        ):
            if candidates is not None:
                raise ValueError(
                    "Alternatives overlap or leave no remainder. Inspect them separately."
                )
            continue
        overlay[indices] = len(selected) + 2
        selected.append(dict(row, color=_group_color(len(selected)), visiblePixels=[]))
        if not legacy_fascia and "oppositeId" in row:
            exclusive.add(row["oppositeId"])
        if len(selected) == _MAX_SHOWN:
            break
    if not selected:
        raise ValueError("No supported cuts in this part")
    return overlay, selected


def _camera_directions(cameras):
    if not isinstance(cameras, list) or not 2 <= len(cameras) <= 4:
        raise ValueError("Require two to four review cameras")
    directions = [_camera_values(c) for c in cameras]
    if not _separated(directions):
        raise ValueError("Use views at least 30 degrees apart")
    return directions


def _fascia_digest(rows):
    """Bind optional geometry proof while preserving the legacy raster digest."""
    evidence = []
    offered = {row["id"] for row in rows}
    for row in rows:
        if "fasciaMethod" not in row:
            continue
        method = row["fasciaMethod"]
        if (
            method not in ("recessed_fascia", "paired_rim_skin")
            or type(row.get("fasciaNew")) is not bool
            or not isinstance(row.get("fasciaEvidence"), dict)
            or not row["fasciaEvidence"]
        ):
            raise ValueError("Invalid fascia geometry evidence")
        if method == "paired_rim_skin":
            opposite = row.get("oppositeId")
            if (
                type(opposite) is not int
                or opposite <= 0
                or opposite in offered
                or not isinstance(row.get("fasciaFamily"), str)
                or not row["fasciaFamily"]
                or row.get("reviewSeparately") is not True
                or row.get("physicalJoinVerified") is not False
            ):
                raise ValueError("Invalid or simultaneous opposite fascia sides")
        fields = {"id": row["id"], "faceCount": row["faceCount"]}
        fields.update({key: row[key] for key in _FASCIA_FIELDS if key in row})
        evidence.append(fields)
    if evidence:
        encoded = json.dumps(evidence, sort_keys=True, allow_nan=False, separators=(",", ":"))
        return sha256(encoded.encode()).hexdigest()
    return None


def _proof(scene, parent, overlay, cameras, rows, query, fascia_digest):
    keys = [(r["id"], r["faceCount"], r["visiblePixels"]) for r in rows]
    fields = [
        scene.fingerprint,
        scene.revision,
        parent,
        scene.names.get(parent),
        cameras,
        keys,
    ]
    if query:
        fields.append(query)
    if fascia_digest is not None:
        fields.append({"fasciaSha256": fascia_digest})
    h = sha256(
        json.dumps(
            fields, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
    )
    h.update(np.ascontiguousarray(scene.regions.labels, dtype="<u4").data)
    h.update(overlay.data)
    return h.hexdigest()


def _supported(samples, directions):
    views = [
        v
        for pair, v in zip(samples, directions, strict=True)
        if min(pair) >= _MIN_PIXELS
    ]
    return _separated(views)


def _detail_rule(feature, version):
    # Pre-version previews are replayed against the original strict mask.
    if version is None:
        return {}
    if type(version) is not int or not (
        version == _CURRENT_DETAIL.get(feature) or (feature == "fittings" and version == 2)
    ):
        raise ValueError("Unsupported native detail revision")
    return {"detail_version": version}


def _sample(scene, parent, candidates, cameras, frames=None, *, query, legacy_fascia=False):
    directions = _camera_directions(cameras)
    if parent not in scene.names and query.get("feature") != "domes":
        raise ValueError("Choose an existing named part")
    rasters = None
    complete = "detail_version" in query
    if query.get("feature") in ("relief", "plaque"):
        options, rasters = relief_options(
            scene, parent, cameras, query["boxes"], frames, plaque=query["feature"] == "plaque", complete=complete
        )
    else:
        groups, _ = _options(scene, parent, query.get("feature"), detail_version=query.get("detail_version"))
        options = groups.get(parent, [])
    overlay, rows = _overlay(scene, parent, candidates, options, legacy_fascia=legacy_fascia)
    if frames is not None and not query:
        chosen = {row["id"] for row in rows}
        source = [(native, row) for native, row in options if row["id"] in chosen]
        contexts = _surface_contexts(scene, {parent: source}, scoped=True)
        for row in rows:
            if (context := contexts.get((parent, row["id"]))) is not None:
                row["surfaceContext"] = context
    display = overlay
    if parent not in scene.names:
        display = overlay.copy()
        display[display == 1] = 0
        display[np.isin(scene.regions.labels, [r["backingLabel"] for r in rows])] = 1
    colors = {
        0: "#c3cbd2",
        1: "#485c70",
        **{i: r["color"] for i, r in enumerate(rows, 2)},
    }
    images = []
    for i, camera in enumerate(cameras):
        ids, depth, basis = rasters[i] if rasters is not None else _replay_raster(
            scene, camera, None if frames is None else frames[i]
        )
        visible = ids[ids >= 0]
        counts = np.bincount(overlay[visible], minlength=len(colors))
        for j, row in enumerate(rows, 2):
            context = counts[1]
            if "backingLabel" in row:
                context = np.count_nonzero(scene.regions.labels[visible] == row["backingLabel"])
            row["visiblePixels"].append([int(counts[j]), int(context)])
        if frames is not None:
            images.append(
                _image(
                    ids, depth, scene.views._normals, basis, display, "labels", colors
                )
            )
    for row in rows:
        row["ready"] = _supported(row["visiblePixels"], directions)
    fascia_digest = None if legacy_fascia else _fascia_digest(rows)
    return _proof(scene, parent, overlay, cameras, rows, query, fascia_digest), overlay, rows, images


def inspect_panels(scene, label=None, view_ids=None, candidates=None, *, feature=None, boxes=None):
    scene._panel_review = None
    query = local_request(feature, boxes, label, view_ids)
    if view_ids is None:
        if candidates is not None:
            raise ValueError("Render two or more views to preview candidates")
        return panel_summary(scene, label, feature=feature), []
    if label is None:
        raise ValueError("Specify the parent of the panel candidates")
    ids = _view_ids(view_ids)
    query.update(_detail_rule(feature, _CURRENT_DETAIL.get(feature)))
    rev, labels, history, meta, frames, cameras, _ = _snapshot_views(scene, ids)
    token, _, rows, images = _sample(scene, label, candidates, cameras, frames, query=query)
    _check_current(scene, ids, rev, labels, history, meta)
    report = {
        "parent": label,
        "parentName": scene.names.get(label),
        "revision": rev,
        "views": ids,
        "cameras": cameras,
        "proposal": token,
        "candidates": rows,
        "images": [sha256(i).hexdigest() for i in images],
        **query,
    }
    if (fascia_digest := _fascia_digest(rows)) is not None:
        report["fasciaSha256"] = fascia_digest
    scene._panel_review = report
    return report, images


def _names(names, allowed):
    if (
        not isinstance(names, dict)
        or not names
        or any(type(i) is not int or i not in allowed for i in names.values())
        or len(set(names.values())) != len(names)
        or any(
            not isinstance(n, str)
            or n.strip() != n
            or n == "?"
            or not 1 <= len(n) <= 96
            for n in names
        )
        or len({name_key(n) for n in names}) != len(names)
    ):
        raise ValueError("Give each selected ready candidate one unique name")
    return {i: n for n, i in names.items()}


def _params(receipt, proposal, names):
    if not receipt or not proposal or proposal != receipt.get("proposal"):
        raise ValueError("Inspect panels in current views first")
    rows = receipt["candidates"]
    _names(names, {r["id"] for r in rows if r["ready"]})
    fascia_digest = _fascia_digest(rows)
    if fascia_digest != receipt.get("fasciaSha256"):
        raise ValueError("Panel receipt has different fascia geometry evidence")
    return {
        **({"fascia_digest": fascia_digest} if fascia_digest is not None else {}),
        "parent": receipt["parent"],
        "cameras": receipt["cameras"],
        "proposal": proposal,
        "candidates": [r["id"] for r in rows],
        "names": names,
        **local_request(receipt.get("feature"), receipt.get("boxes"), receipt["parent"], receipt["views"]),
        **_detail_rule(receipt.get("feature"), receipt.get("detail_version")),
    }


def accept_panels(scene, proposal, names):
    params = _params(getattr(scene, "_panel_review", None), proposal, names)
    return scene.modify("panel_cuts", **params)


def partition_panels(
    scene, *, parent, candidates, cameras, proposal, names, feature=None, boxes=None, fascia_digest=None,
    detail_version=None,
):
    """Recompute occlusion and geometry even when replay has no frame history."""
    query = local_request(feature, boxes, parent, cameras)
    query.update(_detail_rule(feature, detail_version))
    digest, overlay, rows, _ = _sample(
        scene,
        parent,
        candidates,
        cameras,
        query=query,
        legacy_fascia=fascia_digest is None,
    )
    if digest != proposal or (fascia_digest is not None and fascia_digest != _fascia_digest(rows)):
        raise ValueError("Stale or tampered panel proposal")
    chosen = _names(names, {r["id"] for r in rows if r["ready"]})
    labels = scene.regions.labels
    first = max(int(labels.max()), *scene.names) + 1
    if first + len(chosen) > 2**32 or {name_key(n) for n in names} & {
        name_key(n) for n in scene.names.values()
    }:
        raise ValueError("Panel labels or names conflict with existing parts")
    if feature in ("fittings", "domes"):
        verify_fits(scene, parent, rows, overlay, chosen, feature, detail_version=detail_version)
    splits = []
    for key, row in enumerate(rows, 2):
        i = row["id"]
        if i in chosen:
            label = first + len(splits)
            labels[overlay == key] = label
            scene.names[label] = chosen[i]
            splits.append(
                {
                    "candidate": i,
                    "label": label,
                    "name": chosen[i],
                    "faces": row["faceCount"],
                }
            )
    return {"parent": parent, "proposal": proposal, "splits": splits}


def verify_review(views, args, data, result, *, camera_arguments=None):
    from cym_mcp import parse_index

    ids = _view_ids(args.get("view_ids"))
    directions = _camera_directions(data.get("cameras"))
    boxes = args.get("boxes")
    if boxes is not None:
        boxes = [[parse_index(x) for x in b] for b in boxes]
    requested = local_request(args.get("feature"), boxes, parse_index(args.get("label")), ids)
    _detail_rule(data.get("feature"), data.get("detail_version"))
    if requested != local_request(data.get("feature"), data.get("boxes"), data.get("parent"), ids):
        raise ValueError("Panel request differs from the reviewed feature")
    images = [
        sha256(b64decode(b["data"], validate=True)).hexdigest()
        for b in result.get("content", ())
        if b.get("type") == "image" and b.get("data")
    ]
    rows = data.get("candidates")
    rev = data.get("revision")
    if (
        data.get("views") != ids
        or len(ids) != len(directions)
        or len(images) != len(ids)
        or images != data.get("images")
        or data.get("parent") != parse_index(args.get("label"))
        or type(rev) is not int
        or not isinstance(rows, list)
        or not 1 <= len(rows) <= _MAX_SHOWN
        or any(
            k not in views or views[k][0] != rev or not np.allclose(views[k][1], v)
            for k, v in zip(ids, directions, strict=True)
        )
    ):
        raise ValueError("Stale or incomplete panel review")
    offered = [r["id"] for r in rows]
    if (
        offered != sorted(set(offered))
        or args.get("candidates") is not None
        and offered != sorted(map(parse_index, args["candidates"]))
    ):
        raise ValueError("Panel review shows different candidates")
    fascia_digest = _fascia_digest(rows)
    if fascia_digest != data.get("fasciaSha256"):
        raise ValueError("Panel review has different fascia geometry evidence")
    if requested or fascia_digest is not None:
        _verify_recorded_cameras(ids, data["cameras"], camera_arguments)
    for row in rows:
        samples = row.get("visiblePixels")
        if (
            not isinstance(samples, list)
            or len(samples) != len(ids)
            or any(
                not isinstance(p, list)
                or len(p) != 2
                or any(type(n) is not int or n < 0 for n in p)
                or sum(p) > SIZE**2
                for p in samples
            )
            or _supported(samples, directions) is not row.get("ready")
        ):
            raise ValueError("Invalid panel visibility evidence")
    return data


def verify_edit(receipt, args, data):
    from cym_mcp import parse_index

    args_names = {k: parse_index(v) for k, v in args["names"].items()}
    params = _params(receipt, args.get("proposal"), args_names)
    sizes = {r["id"]: r["faceCount"] for r in receipt["candidates"]}
    implied = [(i, name, sizes[i]) for name, i in args_names.items()]
    observed = [(r["candidate"], r["name"], r["faces"]) for r in data["splits"]]
    if (
        params["proposal"] != data.get("proposal")
        or params["parent"] != data.get("parent")
        or receipt["revision"] + 1 != data.get("revision")
        or observed != sorted(implied)
        or data.get("changedFaces") != sum(row[2] for row in implied)
    ):
        raise ValueError("Panel split differs from its visible preview")
    return {"operation": "panel_cuts", "parameters": params}
