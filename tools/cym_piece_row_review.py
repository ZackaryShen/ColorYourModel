"""Review ordered native pieces and explicitly requested angular selections."""

import json
import re
from base64 import b64decode
from copy import deepcopy
from hashlib import sha256

import numpy as np
from cym_circular_pieces import propose_circular_pieces
from cym_control_bank import CONTROL_BANK, propose_control_bank
from cym_interlock import (
    could_be_closed_ring,
    propose_interlock_evidence,
    within_visual_budget,
)
from cym_irregular_controls import propose_irregular_controls
from cym_island_review import _mark, _next_label, _pieces
from cym_local_surfaces import reviewable_views
from cym_piece_rows import propose_piece_rows
from cym_preview import name_key
from cym_radial_arms import MIN_RADIAL_ARMS, RADIAL_ARMS, propose_radial_arms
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
from cym_row_context import row_context
from cym_semantics import _group_color
from cym_staggered_pieces import propose_staggered_pieces
from cym_views import SIZE, _image

_OPERATION = "piece_row_split"
_ROW_ID = re.compile(r"(?:row|circle|bank|radial)-[0-9a-f]{20}")
_RING_ID = re.compile(r"ring-[0-9a-f]{20}")
_CIRCUMFERENTIAL = "circumferential"
_CIRCULAR_PIECES = "circular_pieces"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_PIECES = 64
_MAX_GLOBAL_INTERLOCK_PARENTS = 6
_MAX_CACHED_INTERLOCK_PARENTS = 12
_MAX_EXTENDED_VIEWS = 6


def _row_id(value, arrangement=None):
    pattern = _RING_ID if arrangement == _CIRCUMFERENTIAL else _ROW_ID
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("Choose a listed selection of the requested arrangement")
    return value


def _reported_arrangement(row_id, arrangement):
    if isinstance(row_id, str):
        if row_id.startswith("circle-"):
            return _CIRCULAR_PIECES
        if row_id.startswith("bank-"):
            return CONTROL_BANK
        if row_id.startswith("radial-"):
            return RADIAL_ARMS
    return arrangement


def _check_arrangement(arrangement, label):
    if arrangement is None:
        return
    if arrangement != _CIRCUMFERENTIAL or label is None:
        raise ValueError("Circumferential selections require an explicitly selected parent")


def _extended(extended, row_id, arrangement):
    if type(extended) is not bool or (
        extended and (_reported_arrangement(row_id, arrangement) is not None or not row_id.startswith("row-"))
    ):
        raise ValueError("Extended views require a native linear or parallel row")
    return extended


def _review_ids(ids, arrangement, *, extended=False):
    if arrangement != _CIRCUMFERENTIAL and not extended:
        return _view_ids(ids)
    smallest, largest = (5, _MAX_EXTENDED_VIEWS) if extended else (4, 8)
    if not isinstance(ids, (tuple, list)) or not smallest <= len(ids) <= largest:
        if extended:
            raise ValueError("Choose five or six distinct current row views")
        raise ValueError("Choose four to eight distinct current orbit views")
    _view_ids(ids[:4])
    _view_ids(ids[-4:])
    if len(set(ids)) != len(ids):
        raise ValueError("Choose distinct current orbit views")
    return list(ids)


def _digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _parent(scene, label):
    label = _label(label)
    if label not in scene.names:
        raise ValueError("Choose an existing named parent")
    return label


def _ring_geometry(scene, parent, labels, *, camera_hints):
    from cym_circumferential_geometry import propose_circumferential_sections

    return propose_circumferential_sections(
        scene.v, scene.f, labels, parent=parent, camera_hints=camera_hints
    )


_ARRAY_FIELDS = ("arrayId", "lane", "laneCenterWorld", "arrayEvidence")


def _add_array_rows(previous, arrays):
    """Preserve a legacy choice and enrich it when the same islands form a new lane."""
    result = list(previous)
    by_pieces = {
        (row["parent"], tuple(sorted(item["pieceId"] for _, item in row["members"]))): i
        for i, row in enumerate(result)
    }
    for array in arrays:
        key = array["parent"], tuple(sorted(item["pieceId"] for _, item in array["members"]))
        index = by_pieces.get(key)
        fields = {name: array[name] for name in _ARRAY_FIELDS}
        fields["arrayArrangement"] = array["arrangement"]
        if index is None:
            by_pieces[key] = len(result)
            result.append({**array, **fields})
        else:
            result[index] = {**result[index], **fields}
    return result


def _add_periodic_rows(previous, periodic):
    """Keep the regular and array menu stable when they already cover a periodic row."""
    result = list(previous)
    memberships = {}
    for row in result:
        pieces = {item["pieceId"] for _, item in row["members"]}
        memberships.setdefault(row["parent"], []).append(pieces)
    for row in periodic:
        pieces = {item["pieceId"] for _, item in row["members"]}
        candidates = memberships.setdefault(row["parent"], [])
        if any(len(existing & pieces) >= 0.65 * min(len(existing), len(pieces)) for existing in candidates):
            continue
        candidates.append(pieces)
        result.append(row)
    return result


def _add_control_rows(previous, controls):
    """Present the small attached groups before the array supplying their evidence."""
    if not controls:
        return previous
    existing = {(row["parent"], frozenset(item["pieceId"] for _, item in row["members"])) for row in previous}
    banks = {}
    for group in controls:
        membership = group["parent"], frozenset(item["pieceId"] for _, item in group["members"])
        if membership in existing:
            continue
        existing.add(membership)
        facts = {
            k: group[k]
            for k in ("bankId", "bankParent", "anchorLanes", "anchorPieces", "pitchWorld", "sideAmbiguous")
        }
        facts["maxLinksToAnchor"] = max(item["linksToAnchor"] for _, item in group["members"])
        banks.setdefault(group["bankId"], []).append({**group, "controlBankEvidence": facts})
    result, shown = [], set()
    for row in previous:
        key = row.get("arrayId")
        if key in banks:
            if key not in shown:
                result.extend(banks[key])
                shown.add(key)
            row = {**row, "dependentControlRows": [group["rowId"] for group in banks[key]]}
        result.append(row)
    return result + [row for key, groups in banks.items() if key not in shown for row in groups]


def _interlock_cache(scene, revision):
    entry = getattr(scene, "_piece_interlocks", None)
    if entry is not None and entry[0] == revision:
        return entry[1]
    entries = {}
    if scene.revision == revision:
        scene._piece_interlocks = revision, entries
    return entries


def _parent_interlocks(scene, parent, labels, revision):
    cache = _interlock_cache(scene, revision)
    if parent not in cache:
        pairs, diagnostics = propose_interlock_evidence(scene.v, scene.f, labels, parent=parent)
        if len(cache) >= _MAX_CACHED_INTERLOCK_PARENTS:
            cache.pop(next(iter(cache)))
        cache[parent] = pairs, diagnostics, {}
    pairs, diagnostics, _ = cache[parent]
    if not pairs:
        return None
    return {
        "parent": parent,
        "parentName": scene.names.get(parent),
        "pairs": pairs,
        "diagnostics": diagnostics,
    }


def _interlock_catalog(scene, parent, labels, revision, rows):
    if not within_visual_budget(scene.v, scene.f):
        return {}
    targets = {parent} if parent is not None else set()
    for row in rows if parent is None else ():
        label = row["parent"]
        if row["arrangement"] in (CONTROL_BANK, RADIAL_ARMS) or label in targets or label not in scene.names:
            continue
        if any(could_be_closed_ring(scene.f, native) for native, _ in row["members"]):
            targets.add(label)
        if len(targets) == _MAX_GLOBAL_INTERLOCK_PARENTS:
            break
    return {
        label: evidence
        for label in sorted(targets)
        if (evidence := _parent_interlocks(scene, label, labels, revision)) is not None
    }


def _row_interlock(row, pairs, siblings):
    selected = {piece["pieceId"] for piece in row["pieces"]}
    within, outside, partners, relevant = [], [], set(), []
    for pair in pairs:
        linked = set(pair["pieceIds"])
        if not (selected & linked):
            continue
        relevant.append(pair)
        if linked <= selected:
            within.append(pair["pairId"])
        else:
            outside.append(pair["pairId"])
            partners.update(linked - selected)
    if not relevant:
        return None, []
    return {
        "withinRowPairIds": within,
        "outsideRowPairIds": outside,
        "crossRowIds": sorted(
            key for key, pieces in siblings.items() if key != row["rowId"] and pieces & partners
        ),
    }, relevant


def _vote_agreement(members, votes, sizes):
    """Count complete patches and unions, without authorizing any projected cuts."""
    exact = contained = 0
    for ids, _ in members:
        labels, counts = np.unique(votes[ids], return_counts=True)
        if len(labels) and labels[0] > 0 and all(
            sizes[int(label)] == count for label, count in zip(labels, counts, strict=True)
        ):
            contained += 1
            exact += int(len(labels) == 1)
    return {"exactPieces": exact, "containedPieces": contained, "totalPieces": len(members)}


def _summary(scene, parent, labels, arrangement, revision):
    context = {}
    if arrangement == _CIRCUMFERENTIAL:
        rows, diagnostics = _ring_geometry(scene, parent, labels, camera_hints=True)
    else:
        linear, diagnostics = propose_piece_rows(scene.v, scene.f, labels, parent=parent)
        context = row_context(scene.v, scene.f, labels, linear)
        circular, circular_diagnostics = propose_circular_pieces(scene.v, scene.f, labels, parent=parent)
        arrays, array_diagnostics = propose_staggered_pieces(scene.v, scene.f, labels, parent=parent)
        periodic, periodic_diagnostics = propose_irregular_controls(scene.v, scene.f, labels, parent=parent)
        controls, control_diagnostics = propose_control_bank(
            scene.v,
            scene.f,
            labels,
            parent=parent,
            named=scene.names,
            anchor_rows=arrays if parent is None else None,
            camera_hints=True,
        )
        radial, radial_diagnostics = propose_radial_arms(
            scene.v, scene.f, labels, parent=parent, named=scene.names
        )
        rows = _add_control_rows(
            _add_periodic_rows(_add_array_rows(linear + circular, arrays), periodic), controls
        )
        rows.extend(radial)
        diagnostics = dict(
            diagnostics,
            circularPieces=circular_diagnostics,
            staggeredPieces=array_diagnostics,
            periodicPieces=periodic_diagnostics,
            controlBank=control_diagnostics,
            radialArms=radial_diagnostics,
        )
    interlocks = {} if arrangement else _interlock_catalog(scene, parent, labels, revision, rows)
    peer = getattr(scene, "peer", None)
    if peer is not None and rows:
        sizes = dict(zip(*np.unique(peer.labels, return_counts=True), strict=True))
    counts = {int(label): int(count) for label, count in zip(*np.unique(labels, return_counts=True))}
    public = []
    for row in rows:
        key = row["parent"]
        if key not in scene.names:
            continue
        members = [
            {"pieceId": item["pieceId"], "rank": item["rank"], "faces": len(ids)}
            for ids, item in row["members"]
        ]
        data = {
            **{
                field: row[field]
                for field in (
                    "rowId",
                    "parent",
                    "arrangement",
                    "spacing",
                    "periodicEvidence",
                    "controlBankEvidence",
                    "dependentControlRows",
                    "radialArmEvidence",
                    "arrayArrangement",
                    *_ARRAY_FIELDS,
                )
                if field in row
            },
            "parentName": scene.names[key],
            "pieces": members,
            "remainderFaces": counts[key] - sum(member["faces"] for member in members),
            "cameras": [
                {
                    field: camera[field]
                    for field in ("azimuth", "elevation", "zoom", "focus")
                    if field in camera
                }
                for camera in row.get("cameraHints", ())
            ],
            "cameraEvidence": row.get("cameraEvidence", {}),
        }
        if row["rowId"] in context:
            data["context"] = context[row["rowId"]]
        if peer is not None:
            data["peerAgreement"] = _vote_agreement(row["members"], peer.labels, sizes)
        if row.get("arrangement") == _CIRCULAR_PIECES:
            data["geometryEvidence"] = {
                field: row[field]
                for field in (
                    "centerWorld",
                    "axisWorld",
                    "radiusWorld",
                    "startDirectionWorld",
                    "orderConvention",
                    "angularSpacingDegrees",
                    "radialRelativeError",
                    "axialRelativeError",
                    "roleShapeError",
                )
            }
        if arrangement == _CIRCUMFERENTIAL:
            data["geometryEvidence"] = row["geometryEvidence"]
            data["cameraEvidence"] = {"status": "suggested_orbit", "reviewViewRange": [4, 8]}
        else:
            for camera in data["cameras"]:
                camera.setdefault("zoom", 1.0)
            reviewed = reviewable_views(scene, data["cameras"])
            if reviewed != data["cameras"]:
                # The geometry probe attested the original zoom, not its replacement.
                data["cameraEvidence"] = {
                    "status": "budget_reframed" if len(reviewed) >= 2 else "camera_budget"
                }
                data["cameras"] = reviewed
        public.append(data)
    if interlocks:
        by_parent = {}
        for row in public:
            by_parent.setdefault(row["parent"], {})[row["rowId"]] = {p["pieceId"] for p in row["pieces"]}
        cache = _interlock_cache(scene, revision)
        for label in interlocks.keys() & cache.keys():
            cache[label][2].update(by_parent.get(label, {}))
        for row in public:
            label = row["parent"]
            if label in interlocks:
                linked, _ = _row_interlock(row, interlocks[label]["pairs"], by_parent[label])
                if linked is not None:
                    row["interlock"] = linked
    return public, diagnostics, deepcopy(list(interlocks.values()))


def _native_row(scene, parent, row_id, old_labels, *, extended=False):
    mode = _reported_arrangement(row_id, None)
    if mode == CONTROL_BANK:
        rows, _ = propose_control_bank(scene.v, scene.f, old_labels, parent=parent, named=scene.names)
        matches = [row for row in rows if row["rowId"] == row_id]
    else:
        if extended:
            detectors = (propose_piece_rows,)
        elif mode == _CIRCULAR_PIECES:
            detectors = (propose_circular_pieces,)
        else:
            detectors = (propose_piece_rows, propose_staggered_pieces, propose_irregular_controls)
        for detect in detectors:
            rows, _ = detect(scene.v, scene.f, old_labels, parent=parent, camera_hints=False)
            matches = [row for row in rows if row["rowId"] == row_id]
            if matches:
                break
    if len(matches) != 1:
        raise ValueError("Unknown or stale native piece row")
    row = matches[0]
    if extended and row.get("arrangement") not in ("line", "parallel_array"):
        raise ValueError("Extended views require a native linear or parallel row")
    islands, table, reason, parent_count = _pieces(scene, parent)
    if reason is not None:
        raise ValueError(f"Cannot review native row: {reason}")
    total = len(row["members"])
    if not (2 if mode == CONTROL_BANK else 3) <= total <= _MAX_PIECES:
        raise ValueError("Invalid row geometry")
    mapping = np.zeros(len(table) + 1, dtype=np.uint8)
    mapping[1:] = total + 1
    seen = set()
    visible = []
    for rank, (native, member) in enumerate(row["members"], 1):
        piece = member["pieceId"]
        if (
            type(piece) is not int
            or not 1 <= piece <= len(table)
            or piece in seen
            or member["rank"] != rank
            or len(native) != table[piece - 1]["faceCount"]
            or not np.all(islands[native] == piece)
            or table[piece - 1]["area"] <= 0
        ):
            raise ValueError("Row geometry differs from its native island membership")
        seen.add(piece)
        mapping[piece] = rank
        visible.append(
            {
                "id": rank,
                "rank": rank,
                "pieceId": piece,
                "faces": len(native),
                "displayColor": _group_color(rank - 1),
                "visiblePixels": [],
            }
        )
    leftovers = [part for part in table if part["id"] not in seen]
    return (
        mapping[islands],
        visible,
        parent_count,
        sum(part["faceCount"] for part in leftovers),
        any(part["area"] > 0 for part in leftovers),
    )


def _native_sections(scene, parent, row_id, labels, arrangement):
    radial = arrangement == RADIAL_ARMS
    if radial:
        rows, _ = propose_radial_arms(
            scene.v, scene.f, labels, parent=parent, named=scene.names, camera_hints=False
        )
    else:
        rows, _ = _ring_geometry(scene, parent, labels, camera_hints=False)
    description = "radial arms" if radial else "circumferential selection"
    if len(rows) != 1 or rows[0]["rowId"] != row_id:
        raise ValueError(f"Unknown or stale {description}")
    group = rows[0]["members"]
    original = labels == parent
    overlay = np.zeros(len(labels), dtype=np.uint8)
    for rank, (native, evidence) in enumerate(group, 1):
        if (
            evidence["pieceId"] != rank
            or not len(native)
            or radial
            and np.any(native[1:] <= native[:-1])
            or not original[native].all()
            or overlay[native].any()
        ):
            raise ValueError(f"{description.capitalize()} native faces overlap or cross the parent")
        overlay[native] = rank
    leftover = original & (overlay == 0)
    if arrangement == RADIAL_ARMS and np.any(leftover):
        raise ValueError("The radial arms must cover the current parent")
    overlay[leftover] = len(group) + 1
    rest = scene.v[scene.f[leftover]].astype(float)
    area = np.cross(rest[:, 1] - rest[:, 0], rest[:, 2] - rest[:, 0])
    positive = bool(np.any(area))
    pieces = [
        {
            "id": rank,
            "rank": rank,
            "pieceId": rank,
            "faces": len(native),
            "displayColor": _group_color(rank - 1),
            "visiblePixels": [],
        }
        for rank, (native, _) in enumerate(group, 1)
    ]
    return overlay, pieces, int(original.sum()), int(leftover.sum()), positive


def _directions(cameras, arrangement=None, *, extended=False):
    lo, hi = (4, 8) if arrangement == _CIRCUMFERENTIAL else (2, 4)
    if extended:
        lo, hi = (5, _MAX_EXTENDED_VIEWS)
    if not isinstance(cameras, list) or not lo <= len(cameras) <= hi:
        raise ValueError(f"Require {lo} to {hi} exact row-review cameras")
    values = [_camera_values(camera) for camera in cameras]
    if not _separated(values):
        raise ValueError("Use current cameras at least 30 degrees apart")
    return values


def _visible(counts, directions):
    eligible = [view for count, view in zip(counts, directions, strict=True) if count >= _MIN_PIXELS]
    return _separated(eligible)


def _raster_digest(ids, depth):
    digest = sha256(np.ascontiguousarray(ids, dtype="<i8").data)
    digest.update(np.ascontiguousarray(depth, dtype="<f8").data)
    return digest.hexdigest()


def _proof(scene, labels, names, overlay, row, cameras):
    head = [
        _OPERATION,
        1,
        scene.fingerprint,
        row["revision"],
        names,
        row["parent"],
        row["rowId"],
        row["nextLabel"],
        row["parentFaceCount"],
        row["remainderFaces"],
        row["hasRemainder"],
        cameras,
        row["rasterSha256"],
        row["images"],
        row["remainderVisiblePixels"],
        [(item["pieceId"], item["faces"], item["visiblePixels"]) for item in row["pieces"]],
    ]
    if row.get("arrangement") == _CIRCUMFERENTIAL:
        head.append(_CIRCUMFERENTIAL)
    if row.get("extended") is True:
        head.append({"extended": True})
    digest = sha256(json.dumps(head, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())
    digest.update(np.ascontiguousarray(labels, dtype="<u4").data)
    digest.update(overlay.data)
    return digest.hexdigest()


def _sample(scene, parent, row_id, cameras, arrangement=None, *, extended=False):
    direction = _directions(cameras, arrangement, extended=_extended(extended, row_id, arrangement))
    revision = scene.revision
    names = sorted(scene.names.items())
    labels = scene.regions.labels.copy()
    reported = _reported_arrangement(row_id, arrangement)
    if reported in (_CIRCUMFERENTIAL, RADIAL_ARMS):
        selection = _native_sections(scene, parent, row_id, labels, reported)
    else:
        selection = _native_row(scene, parent, row_id, labels, extended=extended)
    overlay, pieces, old_count, remaining_count, positive_remainder = selection
    rest = len(pieces) + 1
    colors = {0: "#c4ccd4", rest: "#526277", **{p["rank"]: p["displayColor"] for p in pieces}}
    pictures, raster_proofs, remainder = [], [], []
    for camera in cameras:
        raster, depth, basis = _replay_raster(scene, camera)
        # Use actual frontmost native triangle identities from unfiltered views.
        shown = np.zeros(raster.shape, dtype=np.uint8)
        hit = raster >= 0
        shown[hit] = overlay[raster[hit]]
        counts = np.bincount(shown.ravel(), minlength=rest + 1)
        for rank, row in enumerate(pieces, 1):
            row["visiblePixels"].append(int(counts[rank]))
        remainder.append(int(counts[rest]))
        raster_proofs.append(_raster_digest(raster, depth))
        masks = np.where(shown < rest, shown, 0)
        photo = _image(raster, depth, scene.views._normals, basis, overlay, "labels", colors)
        pictures.append(_mark(photo, masks, pieces))
    if (
        revision != scene.revision
        or names != sorted(scene.names.items())
        or not np.array_equal(labels, scene.regions.labels)
    ):
        raise ValueError("The named row or native labels changed during review")
    for member in pieces:
        member["ready"] = _visible(member["visiblePixels"], direction)
    ready = all(member["ready"] for member in pieces) and (
        not positive_remainder or _visible(remainder, direction)
    )
    first = _next_label(scene)
    new_labels = len(pieces) - (not positive_remainder)
    label_budget = first + new_labels <= 2**32
    data = {
        "revision": revision,
        "rowId": row_id,
        "parent": parent,
        "parentName": scene.names[parent],
        "pieces": pieces,
        "parentFaceCount": old_count,
        "remainderFaces": remaining_count,
        "hasRemainder": positive_remainder,
        "remainderVisiblePixels": remainder,
        "nextLabel": first,
        "rasterSha256": raster_proofs,
        "images": [sha256(image).hexdigest() for image in pictures],
        "ready": ready and label_budget,
        "cameras": cameras,
    }
    if reported is not None:
        data["arrangement"] = reported
    if extended:
        data["extended"] = True
    data["proposal"] = _proof(scene, labels, names, overlay, data, cameras) if data["ready"] else None
    if not data["ready"]:
        data["reason"] = "label_budget" if not label_budget else "insufficient_visible_support"
    return overlay, data, pictures


def _review_interlocks(scene, row, overlay, revision, labels):
    if not within_visual_budget(scene.v, scene.f):
        return
    parent = row["parent"]
    cached = _interlock_cache(scene, revision)
    if parent not in cached and not any(
        piece["faces"] % 2 == 0 and could_be_closed_ring(scene.f, np.flatnonzero(overlay == piece["rank"]))
        for piece in row["pieces"]
    ):
        return
    evidence = _parent_interlocks(scene, parent, labels, revision)
    if evidence is not None:
        _, _, siblings = cached.get(parent, ([], {}, {}))
        linked, relevant = _row_interlock(row, evidence["pairs"], siblings)
        if linked is not None:
            row["interlock"] = {**linked, "pairs": deepcopy(relevant)}


def plan_piece_row_views(scene, label, row, *, extended=False):
    """Search one native linear row only. Hints never create a split receipt."""
    from cym_row_cameras import suggest_row_cameras

    parent, token = _parent(scene, label), _row_id(row)
    _extended(extended, token, None)
    revision = scene.revision
    original = scene.regions.labels.copy()
    options, _ = propose_piece_rows(scene.v, scene.f, original, parent=parent)
    match = next((item for item in options if item["rowId"] == token), None)
    if match is None:
        raise ValueError("Unknown, non-linear or stale native piece row")
    hints = [
        {key: hint[key] for key in ("azimuth", "elevation", "zoom", "focus") if key in hint}
        for hint in match.get("cameraHints", [])
    ]
    for hint in hints:
        hint.setdefault("zoom", 1.0)
    cameras, evidence = suggest_row_cameras(
        scene,
        match,
        existing=reviewable_views(scene, hints),
        max_views=_MAX_EXTENDED_VIEWS if extended else 4,
    )
    if revision != scene.revision or not np.array_equal(original, scene.regions.labels):
        raise ValueError("The row changed during view planning")
    result = {
        "parent": parent,
        "rowId": token,
        "revision": revision,
        "cameras": cameras,
        "cameraEvidence": evidence,
    }
    if len(cameras) > 4:
        result["extended"] = True
    return result


def inspect_piece_rows(scene, label=None, row=None, view_ids=None, arrangement=None, *, extended=False):
    """List geometric rows or review an exact row in fresh unfiltered views."""
    scene._piece_row_review = None
    _check_arrangement(arrangement, label)
    parent = _parent(scene, label) if label is not None else None
    if view_ids is None:
        if extended is not False:
            raise ValueError("Extended views require a specified native row and fresh cameras")
        if row is not None:
            raise ValueError("Render fresh views before choosing one piece row")
        revision = scene.revision
        catalog, diagnostics, interlocks = _summary(
            scene, parent, scene.regions.labels.copy(), arrangement, revision
        )
        if revision != scene.revision:
            raise ValueError("The preview changed during row discovery")
        report = {"revision": revision, "rows": catalog, "diagnostics": diagnostics}
        if interlocks:
            report["interlocks"] = interlocks
        return report, []
    if parent is None:
        raise ValueError("Specify the current parent of the piece row")
    chosen = _row_id(row, arrangement)
    _extended(extended, chosen, arrangement)
    ids = _review_ids(view_ids, arrangement, extended=extended)
    revision, original, history, metadata, _, cameras, _ = _snapshot_views(scene, ids)
    overlay, data, images = _sample(scene, parent, chosen, cameras, arrangement, extended=extended)
    if arrangement is None:
        _review_interlocks(scene, data, overlay, revision, original)
    _check_current(scene, ids, revision, original, history, metadata)
    data["views"] = ids
    if data["ready"]:
        scene._piece_row_review = deepcopy(data)
    return data, images


def _prefix(value):
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 90
        or value.strip() != value
        or (value == "?" or not value.isprintable())
    ):
        raise ValueError("Choose a short, trimmed part name prefix")
    return value


def _parameters(receipt, proposal, prefix, keep, arrangement=None, label=None):
    _check_arrangement(arrangement, label)
    if (
        not isinstance(receipt, dict)
        or not _digest(proposal)
        or receipt.get("proposal") != proposal
        or receipt.get("ready") is not True
        or receipt.get("arrangement") != _reported_arrangement(receipt.get("rowId"), arrangement)
    ):
        raise ValueError("Review all pieces of the selected arrangement in current views first")
    parent, prefix = _label(receipt["parent"]), _prefix(prefix)
    if arrangement == _CIRCUMFERENTIAL and _label(label) != parent:
        raise ValueError("The circumferential review belongs to a different parent")
    pieces = [part["pieceId"] for part in receipt["pieces"]]
    keep = _label(keep) if keep is not None else None
    if receipt["hasRemainder"]:
        if keep is not None:
            raise ValueError("Leave the non-row remainder under the existing label")
    elif keep is None:
        keep = pieces[-1]
    elif keep not in pieces:
        raise ValueError("Keep exactly one original piece ID from the reviewed row")
    params = {
        "parent": parent,
        "row_id": _row_id(receipt["rowId"], arrangement),
        "proposal": proposal,
        "prefix": prefix,
        "keep": keep,
        "cameras": deepcopy(receipt["cameras"]),
        "image_hashes": list(receipt["images"]),
    }
    if arrangement == _CIRCUMFERENTIAL:
        params["arrangement"] = arrangement
    if receipt.get("extended") is True:
        _extended(True, params["row_id"], arrangement)
        params["extended"] = True
    return params


def _numbered(revision, prefix, keep):
    parent = revision["parent"]
    next_label = revision["nextLabel"]
    rows = []
    for member in revision["pieces"]:
        chosen = member["pieceId"]
        label = parent if chosen == keep else next_label
        if chosen != keep:
            next_label += 1
        rank = member["rank"]
        rows.append(
            {
                "pieceId": chosen,
                "rank": rank,
                "label": label,
                "name": revision["parentName"] if chosen == keep else f"{prefix} {rank}",
                "faces": member["faces"],
            }
        )
    return rows


def accept_piece_row(scene, proposal, prefix, keep=None, arrangement=None, label=None):
    review = getattr(scene, "_piece_row_review", None)
    params = _parameters(review, proposal, prefix, keep, arrangement, label)
    ids = _review_ids(review["views"], arrangement, extended=params.get("extended", False))
    revision, _, _, _, _, cameras, _ = _snapshot_views(scene, ids)
    if (
        revision != review["revision"]
        or cameras != review["cameras"]
        or scene.names.get(params["parent"]) != review["parentName"]
    ):
        raise ValueError("The piece row review expired")
    result = scene.modify(_OPERATION, **params)
    scene._piece_row_review = None
    return result


def partition_piece_row(
    scene, *, parent, row_id, proposal, prefix, keep, cameras, image_hashes, arrangement=None, extended=False
):
    """Replay the exact visible ordered row, preserving a used original label."""
    _check_arrangement(arrangement, parent)
    parent, row_id = _parent(scene, parent), _row_id(row_id, arrangement)
    overlay, data, _ = _sample(scene, parent, row_id, cameras, arrangement, extended=extended)
    if data["images"] != image_hashes:
        raise ValueError("The row review images do not match native replay")
    params = _parameters(data, proposal, prefix, keep, arrangement, parent)
    if params["keep"] != keep:
        raise ValueError("Replay requires the exact retained original piece")
    result = _numbered(data, params["prefix"], params["keep"])
    occupied = {name_key(name) for name in scene.names.values()}
    if any(item["label"] != parent and name_key(item["name"]) in occupied for item in result):
        raise ValueError("The numbered part names conflict with existing names")
    mapping = np.zeros(len(result) + 2, dtype=np.uint32)
    for item in result:
        mapping[item["rank"]] = item["label"]
    selected = (overlay > 0) & (overlay <= len(result))
    labels = scene.regions.labels
    if not np.all(labels[selected] == parent):
        raise ValueError("The row selection crosses its original parent")
    labels[selected] = mapping[overlay[selected]]
    for item in result:
        scene.names[item["label"]] = item["name"]
    evidence = {
        "parent": parent,
        "rowId": row_id,
        "proposal": proposal,
        "keptPiece": keep,
        "remainderFaces": data["remainderFaces"],
        "splits": result,
    }
    reported = _reported_arrangement(row_id, arrangement)
    if reported is not None:
        evidence["arrangement"] = reported
    if extended:
        evidence["extended"] = True
    return evidence


def _pixels(counts, length):
    return (
        isinstance(counts, list)
        and len(counts) == length
        and all(type(x) is int and 0 <= x <= SIZE**2 for x in counts)
    )


def verify_review(views, args, data, result, *, camera_arguments=None):
    """Bind ordered review metadata to raw MCP images and observed cameras."""
    from cym_mcp import parse_index

    arrangement = args.get("arrangement")
    _check_arrangement(arrangement, args.get("label"))
    row_id = _row_id(args.get("row"), arrangement)
    extended = _extended(args.get("extended", False), row_id, arrangement)
    ids = _review_ids(args.get("view_ids"), arrangement, extended=extended)
    directions = _directions(data.get("cameras"), arrangement, extended=extended)
    reported = _reported_arrangement(row_id, arrangement)
    if reported is not None or extended:
        _verify_recorded_cameras(ids, data["cameras"], camera_arguments)
    if extended and any(
        camera_arguments[key].get(option) is not None for key in ids for option in ("only", "hide", "clip")
    ):
        raise ValueError("Extended row review requires unfiltered recorded cameras")
    min_pieces = 2 if reported == CONTROL_BANK else 3
    if reported == RADIAL_ARMS:
        min_pieces = MIN_RADIAL_ARMS
    images = [
        sha256(b64decode(b["data"], validate=True)).hexdigest()
        for b in result.get("content", ())
        if b.get("type") == "image" and b.get("data")
    ]
    parent, revision = data.get("parent"), data.get("revision")
    pieces, remain = data.get("pieces"), data.get("remainderVisiblePixels")
    rasters = data.get("rasterSha256")
    if (
        type(revision) is not int
        or revision < 0
        or parent != parse_index(args.get("label"))
        or data.get("extended", False) is not extended
        or data.get("arrangement") != reported
        or _row_id(data.get("rowId"), arrangement) != row_id
        or data.get("views") != ids
        or len(ids) != len(directions)
        or not isinstance(data.get("parentName"), str)
        or not data["parentName"].strip()
        or not images
        or len(images) != len(ids)
        or images != data.get("images")
        or not isinstance(rasters, list)
        or len(rasters) != len(ids)
        or not all(map(_digest, rasters))
        or any(
            k not in views or views[k][0] != revision or not np.allclose(views[k][1], direction)
            for k, direction in zip(ids, directions, strict=True)
        )
        or not isinstance(pieces, list)
        or not min_pieces <= len(pieces) <= _MAX_PIECES
        or any(not isinstance(piece, dict) for piece in pieces)
        or not _pixels(remain, len(ids))
        or type(data.get("hasRemainder")) is not bool
        or type(data.get("nextLabel")) is not int
        or not 0 < data["nextLabel"] <= 2**32
        or type(data.get("remainderFaces")) is not int
        or data["remainderFaces"] < 0
        or type(data.get("parentFaceCount")) is not int
        or data["parentFaceCount"] <= 0
    ):
        raise ValueError("Stale or incomplete row review")
    seen = set()
    for index, piece in enumerate(pieces, 1):
        code = piece.get("pieceId")
        if (
            type(code) is not int
            or not 1 <= code <= _MAX_PIECES
            or code in seen
            or reported in (_CIRCUMFERENTIAL, RADIAL_ARMS)
            and code != index
            or piece.get("rank") != index
            or piece.get("id") != index
            or type(piece.get("faces")) is not int
            or piece["faces"] <= 0
            or not _pixels(piece.get("visiblePixels"), len(ids))
            or piece.get("ready") is not _visible(piece["visiblePixels"], directions)
        ):
            raise ValueError("Invalid native row visibility")
        seen.add(code)
    total_faces = sum(piece["faces"] for piece in pieces) + data["remainderFaces"]
    per_view = [rest + sum(piece["visiblePixels"][i] for piece in pieces) for i, rest in enumerate(remain)]
    ready = (
        all(row["ready"] for row in pieces)
        and (not data["hasRemainder"] or _visible(remain, directions))
        and data["nextLabel"] + len(pieces) - (not data["hasRemainder"]) <= 2**32
    )
    if (
        total_faces != data["parentFaceCount"]
        or reported == RADIAL_ARMS
        and data["remainderFaces"] != 0
        or max(per_view) > SIZE**2
        or data["hasRemainder"]
        and not data["remainderFaces"]
        or data.get("ready") is not ready
        or (not _digest(data.get("proposal")) if ready else data.get("proposal") is not None)
    ):
        raise ValueError("Invalid row readiness or counts")
    return deepcopy(data)


def verify_edit(receipt, args, data):
    from cym_mcp import parse_index

    keep = parse_index(args["keep"]) if args.get("keep") is not None else None
    arrangement = args.get("arrangement")
    parent = parse_index(args["label"]) if args.get("label") is not None else None
    params = _parameters(receipt, args.get("proposal"), args.get("prefix"), keep, arrangement, parent)
    expected = _numbered(receipt, params["prefix"], params["keep"])
    changed = sum(item["faces"] for item in expected if item["label"] != params["parent"])
    if (
        data.get("parent") != params["parent"]
        or data.get("rowId") != params["row_id"]
        or data.get("arrangement") != _reported_arrangement(params["row_id"], arrangement)
        or data.get("extended", False) is not params.get("extended", False)
        or data.get("proposal") != params["proposal"]
        or data.get("keptPiece") != params["keep"]
        or data.get("remainderFaces") != receipt["remainderFaces"]
        or data.get("revision") != receipt["revision"] + 1
        or data.get("splits") != expected
        or data.get("changedFaces") != changed
    ):
        raise ValueError("Row split differs from the reviewed native island order")
    return {"operation": _OPERATION, "parameters": params}
