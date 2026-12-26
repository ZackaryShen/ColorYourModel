"""Find optional geometric arrays of independently connected controls."""

from dataclasses import replace
from hashlib import blake2s
from itertools import pairwise

import numpy as np
from cym_panel_geometry import _inputs
from cym_piece_rows import (
    _MAX_ROWS,
    _MAX_SCENE_FACES,
    _MAX_SCENE_VERTICES,
    _camera_review,
    _closed_round_layout,
    _families,
    _inventory,
    _projected_span,
    _row_evidence,
    _row_pool,
    _scope,
    _stacked_layers,
    _Work,
)

_MAX_DIRECTIONS = 12
_MAX_LANES = 8
_PARALLEL = np.cos(np.deg2rad(10.0))


def _normalized_rows(pieces, candidates, seed, minimum):
    """Keep distinct rows in one direction, with non-overlapping adjacent footprints."""
    lanes, used = [], set()
    for row in candidates:
        if len(row.members) < minimum or abs(row.axis @ seed.axis) < _PARALLEL:
            continue
        members = set(row.members.tolist())
        if members & used:
            continue
        extent = np.array([_projected_span(pieces[i], row.axis) for i in row.members])
        if np.max((extent[:-1] + extent[1:]) / (2 * row.gaps)) > 1.01:
            continue
        lanes.append(row)
        used.update(members)
        if len(lanes) >= _MAX_LANES:
            break
    return lanes, used


def _axial_overlap(coordinates):
    lower = np.array([float(t.min()) for t in coordinates])
    upper = np.array([float(t.max()) for t in coordinates])
    return (np.minimum(upper[:-1], upper[1:]) - np.maximum(lower[:-1], lower[1:])) / np.minimum(
        upper[:-1] - lower[:-1], upper[1:] - lower[1:]
    )


def _stagger(first, second, pitch):
    lower = max(first.min(), second.min())
    upper = min(first.max(), second.max())
    first_inside = first[(first >= lower) & (first <= upper)]
    second_inside = second[(second >= lower) & (second <= upper)]
    distances = np.r_[
        np.min(abs(first_inside[:, None] - second), axis=1),
        np.min(abs(second_inside[:, None] - first), axis=1),
    ]
    return float(np.median(distances) / pitch) if len(distances) else 0.0


def _array_layout(pieces, lanes, coverage, *, banks):
    if len(lanes) < (2 if banks else 3) or coverage < 0.86:
        return None
    axis = lanes[0].axis
    anchors = np.vstack([row.anchors for row in lanes])
    origin = anchors.mean(axis=0)
    _, _, frame = np.linalg.svd(anchors - origin, full_matrices=False)
    across = np.cross(frame[-1], axis)
    length = np.linalg.norm(across)
    if not length > 0.01:
        return None
    across /= length
    lanes.sort(key=lambda row: float((row.anchors.mean(axis=0) - origin) @ across))
    if int(lanes[0].members.min()) > int(lanes[-1].members.min()):
        lanes.reverse()
        across = -across
    centers = np.array([row.anchors.mean(axis=0) for row in lanes])
    widths = np.diff((centers - origin) @ across)
    axial = [(row.anchors - origin) @ axis for row in lanes]
    overlap = _axial_overlap(axial)
    pitch = float(np.median(np.concatenate([row.gaps for row in lanes])))
    plane_deviation = float(np.max(abs((anchors - origin) @ frame[-1])) / pitch)
    extent = np.array([_projected_span(pieces[i], across) for row in lanes for i in row.members])
    if plane_deviation > 0.19 or overlap.min() < 0.64:
        return None
    offsets = [_stagger(a, b, pitch) for a, b in pairwise(axial)]
    if banks:
        # A wide pair needs complete station correspondence and controls that
        # extend across the array. This excludes arbitrary lines of fasteners.
        if (
            len(lanes) != 2
            or len(axial[0]) != len(axial[1])
            or not 4.2 < widths[0] / pitch < 12
            or overlap[0] < 0.91
            or np.max(abs(np.sort(axial[0]) - np.sort(axial[1]))) > 0.13 * pitch
            or not 0.24 <= np.median(extent) / widths[0] <= 0.61
            or any(
                pieces[i].shape != "compact" or abs(pieces[i].axes[:, 2] @ across) < 0.83
                for row in lanes
                for i in row.members
            )
        ):
            return None
        arrangement = "paired_banks"
    else:
        # Require a well-defined long direction and actual lane offset or
        # graduated stations. An ordinary square grid has no preferred row.
        axial_length = np.median([np.ptp(locations) for locations in axial])
        if (
            widths.min() < max(0.54 * pitch, 0.98 * np.quantile(extent, 0.9))
            or widths.max() > 2.75 * pitch
            or widths.max() > 2.10 * widths.min()
            or axial_length < 1.25 * widths.sum()
            or sum(offset >= 0.11 for offset in offsets) < 2
            and sum(row.spacing == "graduated" for row in lanes) < 2
        ):
            return None
        arrangement = "staggered_array"
    return arrangement, {
        "lineCount": len(lanes),
        "familyCoverage": coverage,
        "stationPitchWorld": pitch,
        "laneSpacingWorld": widths.tolist(),
        "lanePhaseInPitches": offsets,
        "minimumAxialOverlap": float(overlap.min()),
        "planeDeviationInPitches": plane_deviation,
        "transverseWorld": across.tolist(),
    }


def _pack(pieces, work):
    centers = np.array([piece.center for piece in pieces])
    if _closed_round_layout(centers):
        return None
    candidates = _row_pool(pieces, centers, [], work)
    proposals, axes = [], []
    for seed in candidates:
        if any(abs(seed.axis @ axis) >= _PARALLEL for axis in axes):
            continue
        axes.append(seed.axis)
        for banks in (False, True):
            rows, used = _normalized_rows(pieces, candidates, seed, 3 if banks else 4)
            packed = _array_layout(pieces, rows, len(used) / len(pieces), banks=banks)
            if packed is not None:
                proposals.append((rows, used, *packed))
        if len(axes) >= _MAX_DIRECTIONS:
            break
    if not proposals:
        return None
    return max(
        proposals,
        key=lambda item: (len(item[1]), np.mean([len(row.members) for row in item[0]])),
    )


def _parent_arrays(pieces, work):
    for family in _families(pieces):
        if work.limited:
            break
        options = [pieces[i] for i in family]
        if len(options) < 6 or any(piece.shape == "elongated" for piece in options):
            continue
        packed = _pack(options, work)
        if packed is None:
            continue
        lanes, used, arrangement, proof = packed
        native = np.sort(np.concatenate([options[i].native for i in sorted(used)]))
        signature = blake2s(native.astype("<u4", copy=False).data, digest_size=10).hexdigest()
        rows = []
        for lane, row in enumerate(lanes, 1):
            row = replace(row, arrangement=arrangement)
            evidence = _row_evidence(options, row)
            evidence.update(
                arrayId=f"array-{signature}",
                lane=lane,
                laneCenterWorld=row.anchors.mean(axis=0).tolist(),
                arrayEvidence=proof,
            )
            rows.append((evidence, row, options))
        yield {options[i].piece_id for i in used}, rows


def propose_staggered_pieces(vertices, faces, labels, *, parent=None, camera_hints=True):
    """Suggest independently selectable lanes. Native piece and row IDs follow piece review."""
    v, f = np.asarray(vertices), np.asarray(faces)
    if v.ndim == f.ndim == 2 and (len(f) > _MAX_SCENE_FACES or len(v) > _MAX_SCENE_VERTICES):
        return [], {"status": "native_face_budget", "rows": 0}
    v, f, labels, parent = _inputs(v, f, labels, parent)
    owners, status, skipped = _scope(labels, parent)
    if not owners:
        return [], {"status": status, "rows": 0, "skippedParents": skipped}
    mask = np.isin(labels, owners)
    pieces, fragmented, limited = _inventory(v, f, labels, mask, parent)
    per_parent = {}
    for piece, layered in zip(pieces, _stacked_layers(pieces), strict=True):
        if not layered and (parent is None or piece.parent == parent):
            per_parent.setdefault(piece.parent, []).append(piece)
    groups = []
    work = _Work()
    for key in sorted(per_parent, key=lambda label: (len(per_parent[label]), label)):
        choices = sorted(_parent_arrays(per_parent[key], work), key=lambda item: -len(item[0]))
        used = set()
        for members, rows in choices:
            if members & used:
                continue
            groups.append((members, rows))
            used.update(members)
        if work.limited:
            break
    result, saved = [], 0
    for _, group in sorted(groups, key=lambda item: -len(item[0])):
        if len(result) + len(group) > _MAX_ROWS:
            continue
        for option in group:
            row = option[0]
            if camera_hints:
                row["cameraHints"], row["cameraEvidence"] = _camera_review(v, f, labels, option, work)
            result.append(row)
        saved += 1
    return result, {
        "status": "alignment_budget" if work.limited else "piece_budget" if limited else "ok",
        "rows": len(result),
        "arrays": saved,
        "arraysBeforeCap": len(groups),
        "alignmentVisits": work.alignment,
        "cameraProjectionVisits": work.camera,
        "analyzedFaces": int(mask.sum()),
        "fragmentedParents": fragmented,
        "skippedParents": skipped,
    }
