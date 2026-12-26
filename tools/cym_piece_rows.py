"""Suggest ordered rows of independent, repeated native pieces for visual review."""

from dataclasses import dataclass
from hashlib import blake2s
from itertools import combinations, islice
from types import SimpleNamespace

import numpy as np
from cym_disagreement_views import _raster_faces
from cym_islands import _islands
from cym_regions import _label
from cym_views import MARGIN, SIZE, _rasterize
from cym_views import _camera as camera_basis
from scipy.spatial import cKDTree

# All eligible labels share one native adjacency pass. Scene and active-work
# limits bound the global edge scan, feature storage and row comparisons.
_MAX_SCENE_FACES = 1_500_000
_MAX_SCENE_VERTICES = 2_500_000
_MAX_PARENT_FACES = 250_000
_MAX_BATCH_FACES = 320_000
_MAX_PIECES = 64
_MAX_FEATURES = 2400
_MAX_PIECE_FACES = 24_000
_MAX_ROWS = 32
_MAX_FAMILIES_PER_PARENT = 8
_MAX_PAIRS_PER_FRAME = 384
_MAX_ALIGNMENT_VISITS = 480_000
_MAX_CAMERA_FACE_VISITS = 2_000_000
_MAX_CAMERA_SCENE_FACES = 80_000
_MAX_CAMERA_SCENE_VERTICES = 150_000
_MAX_CAMERA_PIXEL_TESTS = 940_000
_CAMERA_SIZE = 256
_MIN_ROW_PIECES = 3


@dataclass
class _Work:
    alignment: int = 0
    camera: int = 0
    limited: bool = False

    def accept_camera(self, faces):
        if self.camera + faces > _MAX_CAMERA_FACE_VISITS:
            return False
        self.camera += faces
        return True

    def accept_pair(self, members):
        if self.alignment + members > _MAX_ALIGNMENT_VISITS:
            self.limited = True
            return False
        self.alignment += members
        return True


@dataclass(frozen=True)
class _Piece:
    parent: int
    piece_id: int
    native: np.ndarray
    area: float
    center: np.ndarray
    axes: np.ndarray
    span: np.ndarray
    spread: np.ndarray

    @property
    def shape(self):
        if self.spread[2] >= 2.5 * self.spread[1]:
            return "elongated"
        if self.spread[1] >= 1.55 * self.spread[0] and self.spread[2] <= 1.4 * self.spread[1]:
            return "disc"
        return "compact"


@dataclass(frozen=True)
class _Row:
    members: np.ndarray
    axis: np.ndarray
    anchors: np.ndarray
    gaps: np.ndarray
    deviation: float
    spacing: str
    mode: str
    arrangement: str = "line"


def _scope(labels, parent):
    keys, counts = np.unique(labels, return_counts=True)
    eligible = (keys > 0) & (counts >= 4) & (counts <= _MAX_PARENT_FACES)
    if parent is not None:
        index = np.searchsorted(keys, parent)
        if index >= len(keys) or keys[index] != parent or parent == 0:
            return [], "parent_empty", 0
        if counts[index] > _MAX_PARENT_FACES:
            return [], "parent_face_budget", 1
    targets = np.flatnonzero(eligible)
    order = np.lexsort(
        (
            keys[targets],
            counts[targets],
            keys[targets] != parent if parent is not None else np.zeros(len(targets)),
        )
    )
    scanned, included = 0, []
    for index in targets[order]:
        count = int(counts[index])
        if scanned + count > _MAX_BATCH_FACES:
            continue
        included.append(int(keys[index]))
        scanned += count
    return included, "ok", int(np.count_nonzero(keys > 0)) - len(included)


def _describe_piece(vertices, faces, ids, area, parent, piece_id):
    triangles = vertices[faces[ids]]
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    weights = np.hypot.reduce(cross, axis=1)
    center = np.average(triangles.mean(axis=1), axis=0, weights=weights)
    delta = triangles - center
    point_sum = delta.sum(axis=1)
    second = (np.einsum("fki,fkj->fij", delta, delta) + np.einsum("fi,fj->fij", point_sum, point_sum)) / 12.0
    eig, axes = np.linalg.eigh(np.average(second, axis=0, weights=weights))
    span = np.ptp(delta.reshape(-1, 3) @ axes, axis=0)
    if not np.isfinite(span).all() or not span[2] > 0:
        return None
    return _Piece(parent, piece_id, ids, area, center, axes, span, np.sqrt(np.maximum(eig, 0.0)))


def _inventory(vertices, faces, labels, mask, requested):
    # _islands is the existing native topology shared by inspect_named_pieces.
    # Its read-only subset interface does not require a second copy of the mesh.
    regions = SimpleNamespace(_vertices=vertices, _faces=faces, labels=labels)
    _, components, sizes, areas, owners = _islands(regions, mask)
    native = np.flatnonzero(mask).astype(np.uint32)
    first = np.full(len(sizes), len(faces), dtype=np.intp)
    np.minimum.at(first, components, native)
    order = np.lexsort((first, owners))
    limits = np.flatnonzero(np.diff(owners[order])) + 1
    by_owner = np.split(order, limits) if len(order) else []
    members_order = np.argsort(components, kind="stable")
    memberships = np.r_[0, sizes.cumsum()]
    pieces, skipped = [], 0
    by_owner.sort(key=lambda group: int(owners[group[0]]) != requested)
    for group in by_owner:
        if len(group) > _MAX_PIECES:
            skipped += 1
            continue
        parent = int(owners[group[0]])
        for piece_id, component in enumerate(group, 1):
            if not 4 <= sizes[component] <= _MAX_PIECE_FACES or areas[component] <= 0:
                continue
            if len(pieces) >= _MAX_FEATURES:
                return pieces, skipped, True
            subset = slice(memberships[component], memberships[component + 1])
            ids = native[members_order[subset]]
            item = _describe_piece(vertices, faces, ids, float(areas[component]), parent, piece_id)
            if item is not None:
                pieces.append(item)
    return pieces, skipped, False


def _projected_span(piece, axis):
    return float(piece.span @ abs(piece.axes.T @ axis))


def _stacked_layers(pieces):
    """Exclude superposed coaxial layers and small pieces of one control."""
    blocked = np.zeros(len(pieces), dtype=bool)
    if len(pieces) < 2:
        return blocked
    centers = np.array([p.center for p in pieces])
    nearby = cKDTree(centers).query(centers, k=min(20, len(pieces)))[1]
    for index, piece in enumerate(pieces):
        if piece.shape == "compact":
            continue
        anchor_axis = 0 if piece.shape == "disc" else 2
        axis = piece.axes[:, anchor_axis]
        diameter = float(np.mean(np.delete(piece.span, anchor_axis)))
        for j in nearby[index]:
            if j == index:
                continue
            other = pieces[j]
            other_axis = int(np.argmax(abs(other.axes.T @ axis)))
            alignment = abs(other.axes[:, other_axis] @ axis)
            if alignment < (0.82 if other.shape == "compact" else 0.91):
                continue
            if other.shape == "elongated" and other_axis != 2 or other.shape == "disc" and other_axis != 0:
                continue
            radial = float(np.mean(np.delete(other.span, other_axis)))
            if not 0.32 <= radial / diameter <= 2.6:
                continue
            displacement = other.center - piece.center
            axial = float(displacement @ axis)
            transverse = np.linalg.norm(displacement - axial * axis)
            thickness = (piece.span[anchor_axis] + other.span[other_axis]) * 0.5
            flange_gap = 1.65 if piece.shape == "disc" and other.shape == "elongated" else 0.78
            if transverse > 0.31 * min(diameter, radial) or abs(axial) > thickness + flange_gap * min(
                diameter, radial
            ):
                continue
            ratio = other.area / piece.area
            # Two similarly sized disks or caps on one axis are ambiguous.
            # A substantial elongated or compact body survives a small collar.
            if piece.shape == "disc" and 0.52 <= ratio <= 1.95 and 0.56 <= radial / diameter <= 1.67:
                blocked[index] = True
                blocked[j] = True
            elif ratio > 1.50 and radial >= 0.60 * diameter:
                blocked[index] = True
    return blocked


def _similar(piece, peer):
    if piece.shape != peer.shape:
        return False
    ratios = (
        min(piece.area, peer.area) / max(piece.area, peer.area),
        min(piece.span[2], peer.span[2]) / max(piece.span[2], peer.span[2]),
    )
    if ratios[0] < 0.34 or ratios[1] < 0.61:
        return False
    if piece.shape == "elongated":
        if abs(piece.axes[:, 2] @ peer.axes[:, 2]) < 0.88:
            return False
        # Variable lengths and cross sections are normal in a graduated row.
        a, b = max(piece.spread[1], 0.00001 * piece.spread[2]), max(peer.spread[1], 0.00001 * peer.spread[2])
        return min(a, b) >= 0.21 * max(a, b)
    if piece.shape == "disc" and abs(piece.axes[:, 0] @ peer.axes[:, 0]) < 0.86:
        return False
    shape_a = piece.spread / piece.spread[2]
    shape_b = peer.spread / peer.spread[2]
    return bool(np.max(abs(shape_a - shape_b)) <= 0.28 and ratios[0] >= 0.48)


def _families(pieces):
    # Start with the largest shape-compatible neighborhoods. Line fitting
    # can still select subsets within them, without retrying each anchor.
    signatures = {tuple(i for i, item in enumerate(pieces) if _similar(anchor, item)) for anchor in pieces}
    maximal = []
    for member in sorted(signatures, key=lambda group: (-len(group), group)):
        if len(member) < _MIN_ROW_PIECES:
            break
        ids = set(member)
        if any(ids <= larger for larger in maximal):
            continue
        maximal.append(ids)
        yield member
        if len(maximal) >= _MAX_FAMILIES_PER_PARENT:
            break


def _axes(points):
    centered = points - points.mean(axis=0)
    _, basis = np.linalg.eigh(centered.T @ centered)
    return centered, basis


def _closed_round_layout(points):
    if len(points) < 4:
        return False
    relative, basis = _axes(points)
    projected = relative @ basis[:, 1:]
    size = np.linalg.norm(projected, axis=1).max()
    if not size > 0 or np.linalg.norm(relative @ basis[:, 0]).max() > 0.11 * size:
        return False
    q = projected / size
    matrix = np.column_stack((2 * q, np.ones(len(q))))
    ideal = np.linalg.lstsq(matrix, np.sum(q**2, axis=1), rcond=None)[0][:2]
    delta = q - ideal
    median = np.median(np.linalg.norm(delta, axis=1))
    if not median > 0:
        return False
    relative_error = np.abs(np.linalg.norm(delta, axis=1) - median) / median
    headings = np.sort(np.arctan2(delta[:, 1], delta[:, 0]))
    gap = np.diff(np.r_[headings, headings[0] + 2 * np.pi]).max()
    # A complete circular fastener pattern is not several short linear rows.
    return bool(relative_error.max() < 0.092 and gap < np.deg2rad(116.0))


def _section_layout(pieces, centers):
    if any(p.shape != "elongated" for p in pieces):
        return []
    axes = np.array([p.axes[:, 2] for p in pieces])
    _, basis = np.linalg.eigh(axes.T @ axes)
    axis = basis[:, -1]
    if np.min(abs(axes @ axis)) < 0.91:
        return []
    origin = centers.mean(axis=0)
    axial = (centers - origin) @ axis
    spans = np.array([_projected_span(p, axis) for p in pieces])
    lower, upper = np.max(axial - 0.5 * spans), np.min(axial + 0.5 * spans)
    span = upper - lower
    if span < 0.57 * np.min(spans):
        return []
    locations = []
    for fraction in (0.28, 0.50, 0.72):
        t = lower + fraction * span
        locations.append(centers + ((t - axial) / (axes @ axis))[:, None] * axes)
    return locations


def _spacing(gaps):
    median = np.median(gaps)
    if not median > 0 or gaps.min() < 0.43 * median or gaps.max() > 2.35 * median:
        return None
    if gaps.max() / gaps.min() <= 1.68:
        return "regular"
    if len(gaps) < 3:
        return None
    slope = np.diff(np.log(gaps))
    if np.max(abs(slope)) > np.log(1.95):
        return None
    if min(np.count_nonzero(slope > 0.15), np.count_nonzero(slope < -0.15)) > 1:
        return None
    return "graduated"


def _fit_line(pieces, points, membership, mode):
    anchor = points[membership]
    residual, basis = _axes(anchor)
    axis = basis[:, -1]
    locations = residual @ axis
    order = np.argsort(locations, kind="stable")
    if pieces[membership[order[0]]].piece_id > pieces[membership[order[-1]]].piece_id:
        axis = -axis
        order = order[::-1]
    members = membership[order]
    gaps = np.abs(np.diff(locations[order]))
    spacing = _spacing(gaps)
    if spacing is None:
        return None
    deviation = np.linalg.norm(residual - locations[:, None] * basis[:, -1], axis=1).max()
    relative = float(deviation / np.median(gaps))
    threshold = 0.32 if mode == "shared_sections" else 0.24
    if relative > threshold or (len(members) == 3 and relative > 0.095):
        return None
    footprint = np.array([0.5 * _projected_span(pieces[i], axis) for i in members])
    # Strongly overlapping successive stations do not define independently
    # selectable pieces even if their centroids appear evenly split.
    cover = (footprint[:-1] + footprint[1:]) / gaps
    if np.median(cover) > (3.0 if mode == "shared_sections" else 0.96):
        return None
    if mode != "shared_sections":
        aligned = []
        for i in members:
            p = pieces[i]
            if p.shape == "disc":
                aligned.append(abs(p.axes[:, 0] @ axis) >= 0.82)
            elif p.shape == "elongated":
                aligned.append(abs(p.axes[:, 2] @ axis) >= 0.88)
        if len(aligned) == len(members) and all(aligned):
            return None
    return _Row(members, axis, points[members], gaps, relative, spacing, mode)


def _row_pool(pieces, centers, sections, work):
    attempts = [(centers, "centroids"), *((points, "shared_sections") for points in sections)]
    results = {}
    for points, mode in attempts:
        length = np.linalg.norm(points[:, None] - points[None, :], axis=2)
        np.fill_diagonal(length, np.inf)
        nn = length.min(axis=1)
        scale = float(np.median(nn))
        if not scale > 0:
            continue
        tested = set()
        first, last = np.triu_indices(len(points), k=1)
        viable = np.flatnonzero(length[first, last] >= 0.85 * scale)
        order = viable[np.argsort(-length[first[viable], last[viable]], kind="stable")]
        if len(order) > _MAX_PAIRS_PER_FRAME:
            # Keep long spans and a bounded set of short local hypotheses.
            order = np.r_[order[: _MAX_PAIRS_PER_FRAME * 3 // 4], order[-_MAX_PAIRS_PER_FRAME // 4 :]]
        for u, v in zip(first[order], last[order], strict=True):
            if not work.accept_pair(len(points)):
                break
            direction = (points[v] - points[u]) / length[u, v]
            offset = points - points[u]
            distance = np.linalg.norm(offset - (offset @ direction)[:, None] * direction, axis=1)
            own = np.flatnonzero(distance <= (0.62 if mode == "shared_sections" else 0.40) * scale)
            if len(own) < _MIN_ROW_PIECES:
                continue
            key = tuple(own)
            if key in tested:
                continue
            tested.add(key)
            row = _fit_line(pieces, points, own, mode)
            if row is None:
                continue
            if mode == "shared_sections" and any(
                not np.all(np.diff(s[row.members] @ row.axis) > 0.28 * np.median(row.gaps)) for s in sections
            ):
                continue
            previous = results.get(key)
            if previous is None or row.deviation < previous.deviation:
                results[key] = row
    return sorted(results.values(), key=lambda row: (-len(row.members), row.deviation, tuple(row.members)))


def _choose_rows(pieces, rows):
    count = len(pieces)
    output, used = [], set()
    for row in rows:
        group = set(row.members.tolist())
        if group & used:
            continue
        if len(group) < 0.61 * count:
            continue
        if len(group) == 3 and count > 3:
            continue
        output.append(row)
        used.update(group)
    if output:
        return output
    for first, second in combinations(rows[:12], 2):
        common = np.intersect1d(first.members, second.members)
        if len(common) or len(first.members) + len(second.members) < 0.80 * count:
            continue
        if abs(first.axis @ second.axis) < 0.92:
            continue
        offset = second.anchors.mean(axis=0) - first.anchors.mean(axis=0)
        transversal = np.linalg.norm(offset - (offset @ first.axis) * first.axis)
        gap = min(np.median(first.gaps), np.median(second.gaps))
        if not 0.55 * gap < transversal < 4.2 * gap:
            continue
        return [
            _Row(r.members, r.axis, r.anchors, r.gaps, r.deviation, r.spacing, r.mode, "parallel_array")
            for r in (first, second)
        ]
    return []


def _view_directions(pieces, row):
    axis = row.axis
    rods = all(p.shape == "elongated" for p in pieces)
    axes = np.array([p.axes[:, 2 if rods else 0] for p in pieces])
    _, basis = np.linalg.eigh(axes.T @ axes)
    transverse = basis[:, -1]
    toward = np.cross(axis, transverse) if rods else transverse - axis * float(axis @ transverse)
    norm = np.linalg.norm(toward)
    if norm <= 0.25:
        toward = np.cross(axis, np.eye(3)[np.abs(axis).argmin()])
        norm = np.linalg.norm(toward)
    toward /= norm
    side = np.cross(axis, toward)
    for angle in (0.0, 42.0, -42.0, 180.0, 138.0, 222.0):
        angle = np.deg2rad(angle)
        yield toward * np.cos(angle) + side * np.sin(angle)


def _projected_hint(vertices, piece_vertices, view):
    x, y, z = view
    azimuth = float(np.degrees(np.arctan2(x, -y)) % 360.0)
    elevation = float(np.degrees(np.arcsin(np.clip(z, -1, 1))))
    basis = camera_basis(azimuth, elevation)
    origin = vertices[piece_vertices[0]].astype(float)
    projected = (vertices - origin) @ basis.T
    section = projected[piece_vertices]
    center = 0.5 * (section.max(axis=0) + section.min(axis=0))
    part_span = np.ptp(section[:, :2], axis=0).max()
    model_span = np.ptp(projected[:, :2], axis=0).max()
    zoom = float(np.clip(0.90 * model_span / part_span, 0.40, 50.0)) if part_span > 0 else 1.0
    focus = (origin + center @ basis).tolist()
    hint = {
        "targetWorld": focus,
        "focus": focus,
        "viewDirectionWorld": view.tolist(),
        "azimuth": azimuth,
        "elevation": elevation,
        "zoom": zoom,
    }
    return hint, projected - center, model_span


def _visible_pixels(projected, faces, native, overlay, zoom, span):
    if not span > 0:
        return None
    scale = (SIZE - 2 * MARGIN) * zoom / span
    full = projected * scale
    if not np.isfinite(full).all() or np.max(abs(full)) > np.finfo(np.float32).max:
        return None
    full = full.astype(np.float32)
    full[:, :2] += SIZE * 0.5
    # Use the same bounding-box budget as the eventual review camera. A
    # cheap small preview alone could endorse an unusably expensive zoom.
    offered = _raster_faces(full, faces, native)
    if offered is None:
        return None
    screen = full * (_CAMERA_SIZE / SIZE)
    xy = screen[faces[offered], :2]
    lo = np.clip(np.ceil(xy.min(axis=1) - 0.5), 0, _CAMERA_SIZE)
    hi = np.clip(np.floor(xy.max(axis=1) - 0.5) + 1, 0, _CAMERA_SIZE)
    counts = np.prod(np.maximum(hi - lo, 0), axis=1)
    if counts.sum() > _MAX_CAMERA_PIXEL_TESTS:
        return None
    ids, _ = _rasterize(screen, faces, offered[counts > 0], None, viewport=(_CAMERA_SIZE, _CAMERA_SIZE))
    return np.bincount(overlay[ids[ids >= 0]], minlength=int(overlay.max()) + 1)[1:]


def _directional_hints(pieces, geometry):
    center = np.array([p.center for p in pieces]).mean(axis=0).tolist()
    hints = []
    for direction in islice(_view_directions(pieces, geometry), 2):
        x, y, z = direction
        hints.append(
            {
                "targetWorld": center,
                "focus": center,
                "viewDirectionWorld": direction.tolist(),
                "azimuth": float(np.degrees(np.arctan2(x, -y)) % 360.0),
                "elevation": float(np.degrees(np.arcsin(np.clip(z, -1.0, 1.0)))),
            }
        )
    return hints


def _camera_review(vertices, faces, labels, row, work):
    pieces = [row[2][i] for i in row[1].members]
    geometry = row[1]
    # Large scenes retain fit-based hints; the optional small native raster
    # can attest practical visibility on modest inputs within a separate budget.
    if len(faces) > _MAX_CAMERA_SCENE_FACES or len(vertices) > _MAX_CAMERA_SCENE_VERTICES:
        return _directional_hints(pieces, geometry), {"status": "scene_budget"}
    overlay = np.zeros(len(faces), dtype=np.uint8)
    # The parent can include another row across the object. Its residual faces
    # need two visible views just as much as the numbered members do.
    parent = labels == pieces[0].parent
    point_ids = np.unique(faces[parent])
    overlay[parent] = len(pieces) + 1
    for rank, piece in enumerate(pieces, 1):
        overlay[piece.native] = rank
    options, fallback = [], []
    native = np.arange(len(faces), dtype=np.int32)
    for direction in _view_directions(pieces, geometry):
        if not work.accept_camera(len(vertices)):
            break
        hint, projected, span = _projected_hint(vertices, point_ids, direction)
        fallback.append(hint)
        zoom = hint["zoom"]
        attempts = dict.fromkeys((zoom, min(zoom, 2.0), min(zoom, 1.0), min(zoom, 0.68)))
        for wider in attempts:
            if not work.accept_camera(2 * len(faces)):
                break
            pixels = _visible_pixels(projected, faces, native, overlay, wider, span)
            if pixels is None:
                continue
            if pixels.sum():
                supported = dict(hint, zoom=wider, probePixelsByMember=pixels[: len(pieces)].tolist())
                if len(pixels) > len(pieces):
                    supported["probeRemainderPixels"] = int(pixels[-1])
                options.append((supported, direction, pixels))
            break
    pairs = []
    for first, second in combinations(options, 2):
        if first[1] @ second[1] > np.cos(np.deg2rad(30.0)):
            continue
        floor = np.minimum(first[2], second[2])
        count = int(np.count_nonzero(floor[: len(pieces)] >= 2))
        rest = len(floor) == len(pieces) or floor[-1] >= 2
        score = (count == len(pieces) and bool(rest), count, bool(rest), int(floor[: len(pieces)].sum()))
        pairs.append((score, first[0], second[0]))
    if pairs:
        score, a, b = max(pairs, key=lambda value: value[0])
        return [a, b], {"status": "observed", "membersSeenTwice": score[1], "probeSize": _CAMERA_SIZE}
    if len(fallback) < 2:
        return _directional_hints(pieces, geometry), {"status": "camera_budget"}
    return fallback[:2], {"status": "insufficient_views"}


def _row_evidence(pieces, row):
    selected = [pieces[i] for i in row.members]
    parent = selected[0].parent
    token = blake2s(digest_size=10)
    token.update(parent.to_bytes(4, "little"))
    for piece in selected:
        token.update(len(piece.native).to_bytes(4, "little"))
        token.update(piece.native.astype("<u4", copy=False).data)
    members = []
    for i, item in enumerate(selected):
        member = blake2s(item.native.astype("<u4", copy=False).data, digest_size=10).hexdigest()
        members.append(
            (
                item.native,
                {
                    "pieceId": item.piece_id,
                    "memberId": f"piece-{member}",
                    "rank": i + 1,
                    "nativeFirstFace": int(item.native[0]),
                    "faces": len(item.native),
                    "area": item.area,
                    "centerWorld": item.center.tolist(),
                    "rowAnchorWorld": row.anchors[i].tolist(),
                    "localAxesWorld": item.axes.T.tolist(),
                    "extent": item.span.tolist(),
                    "spacingAfter": float(row.gaps[i]) if i < len(row.gaps) else None,
                },
            )
        )
    return {
        "rowId": f"row-{token.hexdigest()}",
        "parent": parent,
        "axisWorld": row.axis.tolist(),
        "members": members,
        "spacing": row.spacing,
        "spacingWorld": row.gaps.tolist(),
        "maxDeviationInSpacings": row.deviation,
        "arrangement": row.arrangement,
        "evidence": row.mode,
    }


def _propose_parent(pieces, work):
    accepted = []
    for family in _families(pieces):
        if work.limited:
            break
        options = [pieces[i] for i in family]
        centers = np.array([p.center for p in options])
        sections = _section_layout(options, centers)
        if _closed_round_layout(centers) and not sections:
            continue
        rows = _choose_rows(options, _row_pool(options, centers, sections, work))
        array_id = None
        if len(rows) == 2 and all(row.arrangement == "parallel_array" for row in rows):
            indexed = np.sort(np.concatenate([options[i].native for row in rows for i in row.members]))
            array_id = "array-" + blake2s(indexed.astype("<u4", copy=False).data, digest_size=10).hexdigest()
        for row in rows:
            row_pieces = {options[i].piece_id for i in row.members}
            accepted.append((row_pieces, row, options, array_id))
    accepted.sort(key=lambda item: (-len(item[0]), item[1].deviation))
    result, taken = [], []
    for members, row, options, array_id in accepted:
        if any(len(members & other) >= 0.65 * min(len(members), len(other)) for other in taken):
            continue
        taken.append(members)
        evidence = _row_evidence(options, row)
        if array_id is not None:
            evidence["arrayId"] = array_id
        result.append((evidence, row, options))
    return result


def propose_piece_rows(vertices, faces, labels, *, parent=None, camera_hints=True):
    """Return (rows, diagnostics) for positive native labels without mutating inputs.

    Each row stores spatially ordered (uint32 native face IDs, evidence)
    members. pieceId matches the current island-review table in that parent.
    """
    vertices, faces, labels = map(np.asarray, (vertices, faces, labels))
    parent = _label(parent) if parent is not None else None
    if vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.dtype.kind not in "fiu":
        raise ValueError("Expected finite world-space vertices")
    if (
        faces.ndim != 2
        or faces.shape[1] != 3
        or faces.dtype.kind not in "iu"
        or len(faces)
        and (faces.min() < 0 or faces.max() >= len(vertices))
    ):
        raise ValueError("Expected native triangulated faces")
    if (
        labels.shape != (len(faces),)
        or labels.dtype.kind not in "iu"
        or len(labels)
        and (labels.min() < 0 or labels.max() > np.iinfo(np.uint32).max)
    ):
        raise ValueError("Expected one uint32 label per face")
    if len(faces) > _MAX_SCENE_FACES or len(vertices) > _MAX_SCENE_VERTICES:
        return [], {"status": "native_face_budget", "rows": 0}
    if not np.isfinite(vertices).all():
        raise ValueError("Expected finite world-space vertices")
    owners, status, skipped = _scope(labels, parent)
    if not owners:
        return [], {"status": status, "rows": 0, "skippedParents": skipped}
    mask = np.isin(labels, owners)
    pieces, fragments, limited = _inventory(vertices.astype(float, copy=False), faces, labels, mask, parent)
    stacked = _stacked_layers(pieces)
    per_parent = {}
    for index, piece in enumerate(pieces):
        if not stacked[index] and (parent is None or piece.parent == parent):
            per_parent.setdefault(piece.parent, []).append(piece)
    rows = []
    work = _Work()
    parent_order = sorted(
        per_parent.values(), key=lambda items: (items[0].parent != parent, len(items), items[0].parent)
    )
    for items in parent_order:
        if work.limited:
            break
        rows.extend(_propose_parent(items, work))
    rows.sort(
        key=lambda choice: (
            -len(choice[0]["members"]),
            choice[0]["maxDeviationInSpacings"],
            choice[0]["parent"],
            choice[0]["rowId"],
        )
    )
    retained = []
    for option in rows[:_MAX_ROWS]:
        row = option[0]
        if camera_hints:
            row["cameraHints"], row["cameraEvidence"] = _camera_review(vertices, faces, labels, option, work)
        retained.append(row)
    return retained, {
        "status": "alignment_budget" if work.limited else "piece_budget" if limited else "ok",
        "alignmentVisits": work.alignment,
        "cameraProjectionVisits": work.camera,
        "rows": min(len(rows), _MAX_ROWS),
        "rowsBeforeCap": len(rows),
        "analyzedFaces": int(mask.sum()),
        "pieces": len(pieces),
        "excludedLayers": int(stacked.sum()),
        "skippedParents": skipped,
        "fragmentedParents": fragments,
    }
