"""Find small native control groups supported by a nearby geometric array."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import blake2s
from itertools import islice
from types import SimpleNamespace

import numpy as np
from cym_islands import _islands
from cym_panel_geometry import _inputs
from cym_piece_rows import (
    _MAX_SCENE_FACES,
    _MAX_SCENE_VERTICES,
    _camera_review,
    _inventory,
    _Row,
    _scope,
    _Work,
)
from cym_staggered_pieces import propose_staggered_pieces

_MAX_BANKS = 6
_MAX_ANCHOR_FACES = 24_000
_MAX_SMALL_FACES = 80_000
_MAX_SMALL_MEMBERS = 9
_MAX_STEPS = 2
_MAX_NEARBY_PIECES = 128
_MIN_LANES = 3
_MIN_ANCHORS = 15
CONTROL_BANK = "control_bank"


@dataclass
class _Footprint:
    low: np.ndarray
    high: np.ndarray
    cap: np.ndarray


@dataclass
class _Bank:
    id: str
    parent: int
    lanes: int
    anchors: int
    pitch: float
    origin: np.ndarray
    basis: np.ndarray
    low: np.ndarray
    high: np.ndarray
    extent: np.ndarray
    lane_stations: np.ndarray


def _footprint(triangles):
    vertices = triangles.reshape(-1, 3)
    low, high = vertices.min(axis=0), vertices.max(axis=0)
    extent = high - low
    footprint = np.prod(extent[:2])
    if footprint <= 0 or extent[2] <= 0:
        return _Footprint(low, high, np.zeros(2))
    double_area = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    area = 0.5 * np.linalg.norm(double_area, axis=1)
    axial = abs(double_area[:, 2]) >= 1.9 * area
    caps = [
        (axial & (abs(triangles[:, :, 2] - level).max(axis=1) <= 0.11 * extent[2]))
        for level in (low[2], high[2])
    ]
    return _Footprint(low, high, np.array([area[mask].sum() / footprint for mask in caps]))


def _banks(v, f, labels, rows):
    grouped = defaultdict(list)
    for row in rows:
        if row.get("arrangement") == "staggered_array":
            grouped[row["arrayId"]].append(row)
    ordered = sorted(grouped.items(), key=lambda group: -sum(len(r["members"]) for r in group[1]))
    for bank_id, lanes in ordered[:_MAX_BANKS]:
        members = [ids for row in lanes for ids, _ in row["members"]]
        if len(lanes) < _MIN_LANES or len(members) < _MIN_ANCHORS:
            continue
        source = lanes[0]
        parent = source["parent"]
        if any(row["parent"] != parent for row in lanes):
            continue
        evidence = source["arrayEvidence"]
        if evidence["planeDeviationInPitches"] > 0.17:
            continue
        pitch = float(evidence["stationPitchWorld"])
        axis = np.asarray(source["axisWorld"])
        across = np.asarray(evidence["transverseWorld"])
        normal = np.cross(axis, across)
        if pitch <= 0 or np.linalg.norm(normal) < 0.98:
            continue
        basis = np.c_[axis, across, normal]
        selected = np.concatenate(members)
        if (
            selected.ndim != 1
            or selected.dtype.kind not in "iu"
            or not 0 < len(selected) <= _MAX_ANCHOR_FACES
            or selected.min() < 0
            or selected.max() >= len(f)
            or len(selected) != len(np.unique(selected))
            or not np.all(labels[selected] == parent)
        ):
            continue
        origin = v[np.unique(f[selected])].mean(axis=0)
        footprints = [_footprint((v[f[ids]] - origin) @ basis / pitch) for ids in members]
        low = np.array([item.low for item in footprints])
        high = np.array([item.high for item in footprints])
        caps = np.array([item.cap for item in footprints])
        extent = np.median(high - low, axis=0)
        thickness = high[:, 2] - low[:, 2]
        if (
            np.any(high <= low)
            or np.quantile(thickness, 0.1) < 0.75 * np.quantile(thickness, 0.9)
            or not 0 < extent[2] <= 0.48 * min(extent[:2])
            or np.min(extent[:2]) < 0.45
            or np.max(extent[:2]) > 1.15
            or np.max(np.mean(caps >= 0.72, axis=0)) < 0.8
        ):
            continue
        stations = np.sort([(np.asarray(row["laneCenterWorld"]) - origin) @ across / pitch for row in lanes])
        stations = np.r_[2 * stations[0] - stations[1], stations, 2 * stations[-1] - stations[-2]]
        yield _Bank(
            bank_id, parent, len(lanes), len(members), pitch, origin, basis, low, high, extent, stations
        )


def _gap(low_a, high_a, low_b, high_b):
    return np.linalg.norm(np.maximum(0, np.maximum(low_a - high_b, low_b - high_a)), axis=-1)


def _overlap(low_a, high_a, low_b, high_b):
    extent = np.maximum(0, np.minimum(high_a, high_b) - np.maximum(low_a, low_b))
    return np.prod(extent, axis=-1) / np.minimum(
        np.prod(high_a - low_a, axis=-1), np.prod(high_b - low_b, axis=-1)
    )


def _potential(v, f, bank, pieces):
    lower, upper = bank.low.min(axis=0), bank.high.max(axis=0)
    margin = np.array([1.50, 1.50, 0.60 * bank.extent[2]])
    for piece in pieces:
        if piece.parent == bank.parent or abs(piece.axes[:, 0] @ bank.basis[:, 2]) < 0.94:
            continue
        center = (piece.center - bank.origin) @ bank.basis / bank.pitch
        if np.any(center < lower - margin) or np.any(center > upper + margin):
            continue
        box = _footprint((v[f[piece.native]] - bank.origin) @ bank.basis / bank.pitch)
        ratios = (box.high - box.low) / bank.extent
        if (
            not (0.45 <= ratios[0] <= 3.65 and 0.35 <= ratios[1] <= 1.40 and 0.55 <= ratios[2] <= 1.35)
            or np.any(box.low[:2] < lower[:2] - margin[:2])
            or np.any(box.high[:2] > upper[:2] + margin[:2])
            or np.max(_overlap(box.low[:2], box.high[:2], bank.low[:, :2], bank.high[:, :2])) > 0.10
        ):
            continue
        plane_height = np.array(
            [
                abs(box.low[2] - np.median(bank.low[:, 2])),
                abs(box.high[2] - np.median(bank.high[:, 2])),
            ]
        )
        if not np.any((box.cap >= 0.72) & (plane_height <= 0.22 * bank.extent[2])):
            continue
        nearest = float(np.min(_gap(box.low[:2], box.high[:2], bank.low[:, :2], bank.high[:, :2])))
        yield piece, box, nearest


def _side(bank, potentials, side, blocked):
    anchor_levels = bank.low[:, 2] if side == 0 else bank.high[:, 2]
    plane = float(np.median(anchor_levels))
    if np.quantile(abs(anchor_levels - plane), 0.90) > 0.20 * bank.extent[2]:
        return {}
    items = []
    for p, box, gap in potentials:
        if (p.parent, p.piece_id) in blocked or box.cap[side] < 0.72:
            continue
        level = (box.low if side == 0 else box.high)[2]
        height = abs(level - plane) / bank.extent[2]
        if height <= 0.22:
            items.append((p, box, gap, height))
    if not items:
        return {}
    lo = np.array([b.low[:2] for _, b, _, _ in items])
    hi = np.array([b.high[:2] for _, b, _, _ in items])
    overlap = _overlap(lo[:, None], hi[:, None], lo[None], hi[None])
    np.fill_diagonal(overlap, 0)
    clear = overlap.max(axis=1) <= 0.10
    adj = _gap(lo[:, None], hi[:, None], lo[None], hi[None]) <= 0.43
    levels = np.array([(box.low if side == 0 else box.high)[2] for _, box, _, _ in items])
    adj &= abs(levels[:, None] - levels[None]) <= 0.24 * bank.extent[2]
    adj &= clear[:, None] & clear[None]
    depth = np.full(len(items), _MAX_STEPS + 1)
    # A close patch beside a staggered edge still needs a real row station.
    # Off-row directional caps may join through already supported neighbors.
    y = (lo[:, 1] + hi[:, 1]) * 0.5
    lane_distance = np.min(abs(y[:, None] - bank.lane_stations), axis=1)
    frontier = clear & (lane_distance <= 0.30) & np.array([gap <= 0.48 for _, _, gap, _ in items])
    depth[frontier] = 0
    for step in range(1, _MAX_STEPS + 1):
        frontier = adj[:, frontier].any(axis=1) & (depth > _MAX_STEPS)
        depth[frontier] = step
    return {
        (p.parent, p.piece_id): (p, b, gap, height, int(n))
        for n, (p, b, gap, height) in zip(depth, items, strict=True)
        if n <= _MAX_STEPS
    }


def _assign(bank, potentials, blocked):
    low = _side(bank, potentials, 0, blocked)
    high = _side(bank, potentials, 1, blocked)
    if low.keys() < high.keys():
        return high, 1, False
    if high.keys() < low.keys():
        return low, 0, False
    # When opposite planes disagree, keep only what has independent paths on both.
    if low.keys() != high.keys():
        conflicting = low.keys() ^ high.keys()
        common_low = _side(bank, potentials, 0, blocked | conflicting)
        common_high = _side(bank, potentials, 1, blocked | conflicting)
        return {key: value for key, value in common_high.items() if key in common_low}, 1, True
    return high, 1, True


def _row_id(bank, label, members):
    digest = blake2s(bank.id.encode("ascii"), digest_size=10)
    digest.update(label.to_bytes(4, "little"))
    for piece, *_ in members:
        digest.update(len(piece.native).to_bytes(4, "little"))
        digest.update(piece.native.astype("<u4", copy=False).data)
    return f"bank-{digest.hexdigest()}"


def _review_cameras(v, f, labels, bank, group, members, work):
    pieces = [member[0] for member in members]
    centers = np.array([piece.center for piece in pieces])
    axis = bank.basis[:, 0]
    if all(piece.shape == "elongated" for piece in pieces):
        long_axes = np.array([piece.axes[:, 2] for piece in pieces])
        _, frame = np.linalg.eigh(long_axes.T @ long_axes)
        transverse = np.cross(frame[:, -1], bank.basis[:, 2])
        if np.linalg.norm(transverse) > 0.1:
            axis = transverse / np.linalg.norm(transverse)
    row = _Row(
        np.arange(len(pieces)),
        axis,
        centers,
        np.linalg.norm(np.diff(centers, axis=0), axis=1),
        0.0,
        "bank_context",
        group["method"],
        CONTROL_BANK,
    )
    return _camera_review(v, f, labels, (group, row, pieces), work)


def propose_control_bank(
    vertices, faces, labels, *, parent=None, named=(), anchor_rows=None, camera_hints=False
):
    """Find whole small pieces supported by a nearby dense staggered array."""
    v, f = np.asarray(vertices), np.asarray(faces)
    if v.ndim == f.ndim == 2 and (len(f) > _MAX_SCENE_FACES or len(v) > _MAX_SCENE_VERTICES):
        return [], {"status": "native_face_budget"}
    v, f, labels, parent = _inputs(v, f, labels, parent)
    named = set(named)
    if parent is not None:
        mask = labels == parent
        if not 8 <= mask.sum() <= _MAX_SMALL_FACES:
            return [], {"status": "not_small_parent", "banks": 0, "groups": 0}
        region = SimpleNamespace(_vertices=v, _faces=f, labels=labels)
        _, _, sizes, _, _ = _islands(region, mask)
        if not 2 <= len(sizes) <= _MAX_SMALL_MEMBERS:
            return [], {"status": "not_small_parent", "banks": 0, "groups": 0}
    arrays = anchor_rows
    if arrays is None:
        arrays, _ = propose_staggered_pieces(v, f, labels, camera_hints=False)
    if named:
        arrays = [row for row in arrays if row["parent"] in named]
    banks = list(_banks(v, f, labels, arrays))
    if not banks:
        return [], {"status": "ok", "banks": 0, "groups": 0}
    owners, _, _ = _scope(labels, None)
    pieces, _, limited = _inventory(v, f, labels, np.isin(labels, owners), None)
    keys, total = np.unique(labels, return_counts=True)
    counts = dict(zip(map(int, keys), map(int, total), strict=True))
    by_owner = defaultdict(list)
    for piece in pieces:
        if not named or piece.parent in named:
            by_owner[piece.parent].append(piece)
    small = [
        p
        for owner, items in by_owner.items()
        if 1 <= len(items) <= _MAX_SMALL_MEMBERS and sum(len(p.native) for p in items) == counts[owner]
        for p in items
    ]
    if limited or sum(len(p.native) for p in small) > _MAX_SMALL_FACES:
        return [], {"status": "small_piece_budget", "banks": len(banks), "groups": 0}
    potentials = []
    skipped = 0
    for bank in banks:
        options = list(islice(_potential(v, f, bank, small), _MAX_NEARBY_PIECES + 1))
        if len(options) > _MAX_NEARBY_PIECES:
            options = []
            skipped += 1
        potentials.append(options)
    seen = Counter((piece.parent, piece.piece_id) for options in potentials for piece, _, _ in options)
    blocked = {key for key, count in seen.items() if count > 1}
    assigned = [_assign(bank, options, blocked) for bank, options in zip(banks, potentials, strict=True)]
    groups = []
    work = _Work()
    for bank, (matching, side, ambiguous) in zip(banks, assigned, strict=True):
        found = defaultdict(list)
        for key, member in matching.items():
            if parent is None or parent == key[0]:
                found[key[0]].append(member)
        for label, members in found.items():
            if len(members) < 2:
                continue
            # A small group can occupy several distinct stations. Name order is
            # read across a lane before passing to the next transverse lane.
            members.sort(
                key=lambda m: (round((m[1].low[1] + m[1].high[1]) / 0.8), m[1].low[0], m[0].piece_id)
            )
            group = {
                "parent": label,
                "rowId": _row_id(bank, label, members),
                "arrangement": CONTROL_BANK,
                "spacing": "bank_context",
                "method": "supported_control_caps",
                "bankId": bank.id,
                "bankParent": bank.parent,
                "anchorLanes": bank.lanes,
                "anchorPieces": bank.anchors,
                "pitchWorld": bank.pitch,
                "normalWorld": (bank.basis[:, 2] * (1 if side else -1)).tolist(),
                "sideAmbiguous": ambiguous,
                "remainderFaces": counts[label] - sum(len(m[0].native) for m in members),
                "members": [
                    (
                        p.native,
                        {
                            "pieceId": p.piece_id,
                            "rank": i,
                            "faces": len(p.native),
                            "anchorGapPitches": gap,
                            "heightErrorInThickness": float(height),
                            "capCoverage": float(b.cap[side]),
                            "linksToAnchor": depth,
                        },
                    )
                    for i, (p, b, gap, height, depth) in enumerate(members, 1)
                ],
            }
            if camera_hints:
                group["cameraHints"], group["cameraEvidence"] = _review_cameras(
                    v, f, labels, bank, group, members, work
                )
            groups.append(group)
    return groups, {
        "status": "ok",
        "banks": len(banks),
        "smallPieces": len(small),
        "ambiguousPieces": len(blocked),
        "skippedBanks": skipped,
        "cameraProjectionVisits": work.camera,
        "groups": len(groups),
    }
