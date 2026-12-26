"""Review and replay a whole spatially ordered row of existing native islands."""

import json
import re
from base64 import b64decode
from copy import deepcopy
from hashlib import sha256

import numpy as np
from cym_island_review import _mark, _next_label, _pieces
from cym_piece_rows import propose_piece_rows
from cym_preview import name_key
from cym_regions import _label
from cym_review_views import (
    _MIN_PIXELS,
    _camera_values,
    _check_current,
    _replay_raster,
    _separated,
    _snapshot_views,
    _view_ids,
)
from cym_semantics import _group_color
from cym_views import SIZE, _image

_OPERATION = "piece_row_split"
_ROW_ID = re.compile(r"row-[0-9a-f]{20}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_PIECES = 64


def _row_id(value):
    if not isinstance(value, str) or not _ROW_ID.fullmatch(value):
        raise ValueError("Choose a listed native piece row")
    return value


def _digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _parent(scene, label):
    label = _label(label)
    if label not in scene.names:
        raise ValueError("Choose an existing named parent")
    return label


def _summary(scene, parent, labels):
    rows, diagnostics = propose_piece_rows(scene.v, scene.f, labels, parent=parent)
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
                for field in ("rowId", "parent", "arrangement", "spacing", "arrayId")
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
        public.append(data)
    return public, diagnostics


def _native_row(scene, parent, row_id, old_labels):
    rows, _ = propose_piece_rows(scene.v, scene.f, old_labels, parent=parent, camera_hints=False)
    matches = [row for row in rows if row["rowId"] == row_id]
    if len(matches) != 1:
        raise ValueError("Unknown or stale native piece row")
    row = matches[0]
    islands, table, reason, parent_count = _pieces(scene, parent)
    if reason is not None:
        raise ValueError(f"Cannot review native row: {reason}")
    total = len(row["members"])
    if not 3 <= total <= _MAX_PIECES:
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


def _directions(cameras):
    if not isinstance(cameras, list) or not 2 <= len(cameras) <= 4:
        raise ValueError("Require two to four exact row-review cameras")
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
    digest = sha256(json.dumps(head, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())
    digest.update(np.ascontiguousarray(labels, dtype="<u4").data)
    digest.update(overlay.data)
    return digest.hexdigest()


def _sample(scene, parent, row_id, cameras):
    direction = _directions(cameras)
    revision = scene.revision
    names = sorted(scene.names.items())
    labels = scene.regions.labels.copy()
    overlay, pieces, old_count, remaining_count, positive_remainder = _native_row(
        scene, parent, row_id, labels
    )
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
    data["proposal"] = _proof(scene, labels, names, overlay, data, cameras) if data["ready"] else None
    if not data["ready"]:
        data["reason"] = "label_budget" if not label_budget else "insufficient_visible_support"
    return overlay, data, pictures


def inspect_piece_rows(scene, label=None, row=None, view_ids=None):
    """List geometric rows or review an exact row in fresh unfiltered views."""
    scene._piece_row_review = None
    parent = _parent(scene, label) if label is not None else None
    if view_ids is None:
        if row is not None:
            raise ValueError("Render fresh views before choosing one piece row")
        revision = scene.revision
        catalog, diagnostics = _summary(scene, parent, scene.regions.labels.copy())
        if revision != scene.revision:
            raise ValueError("The preview changed during row discovery")
        return {"revision": revision, "rows": catalog, "diagnostics": diagnostics}, []
    if parent is None:
        raise ValueError("Specify the current parent of the piece row")
    chosen = _row_id(row)
    ids = _view_ids(view_ids)
    revision, original, history, metadata, _, cameras, _ = _snapshot_views(scene, ids)
    _, data, images = _sample(scene, parent, chosen, cameras)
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


def _parameters(receipt, proposal, prefix, keep):
    if (
        not isinstance(receipt, dict)
        or not _digest(proposal)
        or receipt.get("proposal") != proposal
        or receipt.get("ready") is not True
    ):
        raise ValueError("Review all pieces of one row in two current views first")
    parent, prefix = _label(receipt["parent"]), _prefix(prefix)
    pieces = [part["pieceId"] for part in receipt["pieces"]]
    keep = _label(keep) if keep is not None else None
    if receipt["hasRemainder"]:
        if keep is not None:
            raise ValueError("Leave the non-row remainder under the existing label")
    elif keep is None:
        keep = pieces[-1]
    elif keep not in pieces:
        raise ValueError("Keep exactly one original piece ID from the reviewed row")
    return {
        "parent": parent,
        "row_id": _row_id(receipt["rowId"]),
        "proposal": proposal,
        "prefix": prefix,
        "keep": keep,
        "cameras": deepcopy(receipt["cameras"]),
        "image_hashes": list(receipt["images"]),
    }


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


def accept_piece_row(scene, proposal, prefix, keep=None):
    review = getattr(scene, "_piece_row_review", None)
    params = _parameters(review, proposal, prefix, keep)
    revision, _, _, _, _, cameras, _ = _snapshot_views(scene, _view_ids(review["views"]))
    if (
        revision != review["revision"]
        or cameras != review["cameras"]
        or scene.names.get(params["parent"]) != review["parentName"]
    ):
        raise ValueError("The piece row review expired")
    result = scene.modify(_OPERATION, **params)
    scene._piece_row_review = None
    return result


def partition_piece_row(scene, *, parent, row_id, proposal, prefix, keep, cameras, image_hashes):
    """Replay the exact visible ordered row, preserving a used original label."""
    parent, row_id = _parent(scene, parent), _row_id(row_id)
    overlay, data, _ = _sample(scene, parent, row_id, cameras)
    if data["images"] != image_hashes:
        raise ValueError("The row review images do not match native replay")
    params = _parameters(data, proposal, prefix, keep)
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
    return {
        "parent": parent,
        "rowId": row_id,
        "proposal": proposal,
        "keptPiece": keep,
        "remainderFaces": data["remainderFaces"],
        "splits": result,
    }


def _pixels(counts, length):
    return (
        isinstance(counts, list)
        and len(counts) == length
        and all(type(x) is int and 0 <= x <= SIZE**2 for x in counts)
    )


def verify_review(views, args, data, result):
    """Bind ordered review metadata to raw MCP images and observed cameras."""
    from cym_mcp import parse_index

    ids = _view_ids(args.get("view_ids"))
    directions = _directions(data.get("cameras"))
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
        or _row_id(data.get("rowId")) != _row_id(args.get("row"))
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
        or not 3 <= len(pieces) <= _MAX_PIECES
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
    params = _parameters(receipt, args.get("proposal"), args.get("prefix"), keep)
    expected = _numbered(receipt, params["prefix"], params["keep"])
    changed = sum(item["faces"] for item in expected if item["label"] != params["parent"])
    if (
        data.get("parent") != params["parent"]
        or data.get("rowId") != params["row_id"]
        or data.get("proposal") != params["proposal"]
        or data.get("keptPiece") != params["keep"]
        or data.get("remainderFaces") != receipt["remainderFaces"]
        or data.get("revision") != receipt["revision"] + 1
        or data.get("splits") != expected
        or data.get("changedFaces") != changed
    ):
        raise ValueError("Row split differs from the reviewed native island order")
    return {"operation": _OPERATION, "parameters": params}
