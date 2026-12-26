"""Find optional native piece rows with a repeating sequence of two pitches."""

import numpy as np
from cym_panel_geometry import _inputs
from cym_piece_rows import (
    _MAX_PARENT_FACES,
    _MAX_ROWS,
    _MAX_SCENE_FACES,
    _MAX_SCENE_VERTICES,
    _axes,
    _camera_review,
    _families,
    _inventory,
    _Piece,
    _projected_span,
    _Row,
    _row_evidence,
    _scope,
    _spacing,
    _stacked_layers,
    _Work,
)

_MIN_MEMBERS = 9
_MAX_PITCH_PERIOD = 8
_MIN_CYCLES = 3
_ARRANGEMENT = "periodic_pitches"


def _pitch_pattern(gaps):
    if np.any(gaps <= 0) or _spacing(gaps) is not None:
        return None
    ordered = np.sort(gaps)
    split = int(np.argmax(ordered[1:] / ordered[:-1])) + 1
    short, long = ordered[:split], ordered[split:]
    if min(len(short), len(long)) < _MIN_CYCLES:
        return None
    levels = np.array([np.median(short), np.median(long)])
    if not 1.4 <= levels[1] / levels[0] <= 3.0:
        return None
    classes = (gaps >= long[0]).astype(np.intp)
    relative_error = float(np.max(abs(gaps / levels[classes] - 1)))
    if relative_error > 0.22:
        return None
    for period in range(2, min(_MAX_PITCH_PERIOD, len(gaps) // _MIN_CYCLES) + 1):
        if np.array_equal(classes[period:], classes[:-period]):
            return levels, classes, period, relative_error
    return None


def _periodic(pieces: list[_Piece]):
    points = np.array([piece.center for piece in pieces])
    relative, frame = _axes(points)
    axis = frame[:, -1]
    axial = relative @ axis
    order = np.argsort(axial, kind="stable")
    if pieces[order[0]].piece_id > pieces[order[-1]].piece_id:
        axis = -axis
        axial = -axial
        order = order[::-1]
    gaps = np.diff(axial[order])
    unaligned = np.linalg.norm(relative - axial[:, None] * axis, axis=1)
    if np.max(unaligned) > 0.16 * np.median(gaps):
        return None
    pattern = _pitch_pattern(gaps)
    if pattern is None:
        return None
    levels, classes, period, error = pattern
    # A stack or a string of end-to-end rods shares a component's axis
    # with the proposed row. Repeated stations should lie beside each other.
    main_axes = [
        piece.axes[:, 2 if piece.shape == "elongated" else 0] for piece in pieces
    ]
    if all(
        piece.shape != "compact" and abs(direction @ axis) > 0.88
        for piece, direction in zip(pieces, main_axes, strict=True)
    ):
        return None
    width = np.array([_projected_span(pieces[i], axis) for i in order])
    coverage = 0.5 * (width[:-1] + width[1:]) / gaps
    areas = np.array([piece.area for piece in pieces])
    if (
        width.max() > 1.5 * width.min()
        or areas.max() > 1.6 * areas.min()
        or coverage.max() > 1.04
        or np.median(coverage[classes == 0]) < 0.52
    ):
        return None
    row = _Row(
        order,
        axis,
        points[order],
        gaps,
        float(unaligned.max() / np.median(gaps)),
        "periodic",
        "repeating_two_pitch_sequence",
        _ARRANGEMENT,
    )
    return row, {
        "pitchWorld": levels.tolist(),
        "pattern": ["long" if i else "short" for i in classes[:period]],
        "completeCycles": len(gaps) // period,
        "maxRelativePitchError": error,
        "medianShortSpanCoverage": float(np.median(coverage[classes == 0])),
    }


def _parent_row(pieces):
    if len(pieces) < _MIN_MEMBERS:
        return None
    for family in _families(pieces):
        if len(family) < max(_MIN_MEMBERS, 0.80 * len(pieces)):
            break
        options = [pieces[i] for i in family]
        result = _periodic(options)
        if result is not None:
            geometry, evidence = result
            row = _row_evidence(options, geometry)
            row["periodicEvidence"] = evidence
            return row, geometry, options
    return None


def propose_irregular_controls(
    vertices, faces, labels, *, parent=None, camera_hints=True
):
    """Return optional periodic rows in the native piece-review format."""
    v, f = np.asarray(vertices), np.asarray(faces)
    if v.ndim == f.ndim == 2 and (
        len(f) > _MAX_SCENE_FACES or len(v) > _MAX_SCENE_VERTICES
    ):
        return [], {"status": "native_face_budget", "rows": 0}
    v, f, labels, parent = _inputs(v, f, labels, parent)
    if parent is not None:
        mask = labels == parent
        if mask.sum() > _MAX_PARENT_FACES:
            return [], {"status": "parent_face_budget", "rows": 0, "skippedParents": 1}
        skipped = 0
    else:
        owners, status, skipped = _scope(labels, None)
        if not owners:
            return [], {"status": status, "rows": 0, "skippedParents": skipped}
        keys, counts = np.unique(labels, return_counts=True)
        eligible = keys[counts >= 4 * _MIN_MEMBERS]
        mask = np.isin(labels, np.intersect1d(owners, eligible, assume_unique=True))
    if mask.sum() < 4 * _MIN_MEMBERS:
        return [], {"status": "ok", "rows": 0, "skippedParents": skipped}
    pieces, fragmented, limited = _inventory(v, f, labels, mask, parent)
    parents = {}
    for piece in pieces:
        if parent is None or piece.parent == parent:
            parents.setdefault(piece.parent, []).append(piece)
    choices = []
    for items in parents.values():
        if len(items) < _MIN_MEMBERS:
            continue
        viable = [
            piece
            for piece, layered in zip(items, _stacked_layers(items), strict=True)
            if not layered
        ]
        option = _parent_row(viable)
        if option is not None:
            choices.append(option)
    choices.sort(
        key=lambda option: (
            -len(option[0]["members"]),
            option[0]["maxDeviationInSpacings"],
        )
    )
    rows = []
    work = _Work()
    for option in choices[:_MAX_ROWS]:
        row = option[0]
        if camera_hints:
            row["cameraHints"], row["cameraEvidence"] = _camera_review(
                v, f, labels, option, work
            )
        rows.append(row)
    return rows, {
        "status": "piece_budget" if limited else "ok",
        "rows": len(rows),
        "cameraProjectionVisits": work.camera,
        "analyzedFaces": int(mask.sum()),
        "fragmentedParents": fragmented,
        "skippedParents": skipped,
    }
