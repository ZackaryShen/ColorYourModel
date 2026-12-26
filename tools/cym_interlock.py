"""Conservative native ring interlock evidence for separate piece review."""

from dataclasses import dataclass
from hashlib import blake2s
from itertools import combinations

import numpy as np
from cym_disagreement_views import _raster_faces
from cym_panel_geometry import _inputs
from cym_piece_rows import (
    _MAX_CAMERA_SCENE_FACES,
    _MAX_CAMERA_SCENE_VERTICES,
    _MAX_SCENE_FACES,
    _MAX_SCENE_VERTICES,
    _inventory,
    _Piece,
    _projected_hint,
    _scope,
)
from cym_views import SIZE, Views, _orbit_angle, _rasterize

_MAX_RING_FACES = 2_400
_MAX_RING_PAIRS = 2_400
_MAX_VISUAL_PAIRS = 18
_MAX_VISUAL_PAIRS_PER_PARENT = 6
_MAX_VISUAL_FACE_VISITS = 2_000_000
_VIEW_SIZE = 256
_RAY_ANGLES = 2.0 * np.pi * np.arange(64) / 64 + 0.017
_RAYS = np.c_[np.cos(_RAY_ANGLES), np.sin(_RAY_ANGLES)]


@dataclass(frozen=True)
class _Ring:
    piece: _Piece
    center: np.ndarray
    plane: np.ndarray
    normal: np.ndarray
    inner: np.ndarray
    outer: np.ndarray
    core: np.ndarray
    radius: float
    tube: float


@dataclass
class _VisualBudget:
    faces: int = 0
    limited: bool = False

    def reserve(self, count):
        if self.faces + count > _MAX_VISUAL_FACE_VISITS:
            self.limited = True
            return False
        self.faces += count
        return True


def _cross(a, b):
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def _area(loop):
    return 0.5 * float(np.sum(_cross(loop, np.roll(loop, -1, axis=0))))


def _centroid(loop):
    following = np.roll(loop, -1, axis=0)
    weights = _cross(loop, following)
    return np.sum((loop + following) * weights[:, None], axis=0) / (3 * weights.sum())


def _radii(loop, directions):
    segment = np.roll(loop, -1, axis=0) - loop
    cross = _cross(directions[:, None], segment)
    with np.errstate(divide="ignore", invalid="ignore"):
        distance = _cross(loop, segment) / cross
        fraction = _cross(loop, directions[:, None]) / cross
    valid = (distance > 0) & (fraction >= -1e-11) & (fraction < 1.0 - 1e-11) & (abs(cross) > 1e-14)
    if not np.all(valid.sum(axis=1) == 1):
        return None
    return np.sum(np.where(valid, distance, 0.0), axis=1)


def could_be_closed_ring(faces, native):
    """Cheap necessary condition F = 2V for a closed triangulated torus."""
    count = len(native)
    return 12 <= count <= _MAX_RING_FACES and count % 2 == 0 and count == 2 * len(np.unique(faces[native]))


def within_visual_budget(vertices, faces):
    return 0 < len(faces) <= _MAX_CAMERA_SCENE_FACES and len(vertices) <= _MAX_CAMERA_SCENE_VERTICES


def _closed_torus(faces):
    native = np.column_stack((faces.ravel(), np.roll(faces, -1, axis=1).ravel()))
    edges, inverse, counts = np.unique(
        np.sort(native, axis=1), axis=0, return_inverse=True, return_counts=True
    )
    vertex_count = len(np.unique(faces))
    if vertex_count - len(edges) + len(faces) != 0 or np.any(counts != 2):
        return None
    orientation = np.bincount(inverse, weights=np.sign(native[:, 1] - native[:, 0]))
    if np.any(orientation):
        return None
    # Reject pinched vertices with more than one closed fan of triangles.
    links = {}
    for triangle in faces:
        for vertex, first, second in zip(triangle, np.roll(triangle, 1), np.roll(triangle, -1), strict=True):
            fan = links.setdefault(int(vertex), {})
            fan.setdefault(int(first), set()).add(int(second))
            fan.setdefault(int(second), set()).add(int(first))
    for fan in links.values():
        pending = [next(iter(fan))]
        reached = set()
        while pending:
            vertex = pending.pop()
            if vertex in reached:
                continue
            reached.add(vertex)
            pending.extend(fan[vertex] - reached)
        if len(reached) != len(fan):
            return None
    return edges, inverse.reshape(-1, 3)


def _slice(vertices, edges, face_edges, level, tolerance):
    height = vertices[:, 2] - level
    if np.min(abs(height)) <= tolerance:
        return []
    ends = height[edges]
    crosses = (ends[:, 0] > 0) != (ends[:, 1] > 0)
    face_crosses = crosses[face_edges]
    pairs = face_edges[face_crosses].reshape(-1, 2)
    adjacency = {}
    for a, b in pairs:
        adjacency.setdefault(int(a), []).append(int(b))
        adjacency.setdefault(int(b), []).append(int(a))
    if any(len(neighbors) != 2 for neighbors in adjacency.values()):
        return []
    seen, output = set(), []
    for first in adjacency:
        if first in seen:
            continue
        previous, current = first, adjacency[first][0]
        loop = [first]
        seen.add(first)
        while current not in seen:
            loop.append(current)
            seen.add(current)
            one, two = adjacency[current]
            previous, current = current, one if two == previous else two
        if current != first or len(loop) < 4:
            return []
        delta = ends[loop]
        fraction = delta[:, 0] / (delta[:, 0] - delta[:, 1])
        a, b = vertices[edges[loop], :2].transpose(1, 0, 2)
        output.append(a + (b - a) * fraction[:, None])
    return output


def _ring(vertices, faces, piece):
    if len(piece.native) > _MAX_RING_FACES or piece.span[0] > 0.62 * piece.span[1]:
        return None
    native = faces[piece.native]
    point_ids, indices = np.unique(native, return_inverse=True)
    if len(native) != 2 * len(point_ids):
        return None
    local_faces = indices.reshape(-1, 3)
    topology = _closed_torus(local_faces)
    if topology is None:
        return None
    edges, face_edges = topology
    frame = piece.axes[:, [2, 1, 0]]
    projected = (vertices[point_ids] - piece.center) @ frame / piece.span[2]
    thickness = float(np.ptp(projected[:, 2]))
    middle = 0.5 * (projected[:, 2].min() + projected[:, 2].max())
    for fraction in (0.027, -0.027, 0.105, -0.105):
        level = middle + fraction * thickness
        loops = _slice(projected, edges, face_edges, level, 1e-9)
        if len(loops) != 2:
            continue
        inner, outer = sorted(loops, key=lambda loop: abs(_area(loop)))
        outer_area = abs(_area(outer))
        if outer_area <= 0 or abs(_area(inner)) < 0.17 * outer_area:
            continue
        origin = _centroid(inner)
        inner, outer = inner - origin, outer - origin
        inside, outside = _radii(inner, _RAYS), _radii(outer, _RAYS)
        if inside is None or outside is None or np.min(outside - inside) < 0.018:
            continue
        plane = frame[:, :2]
        size = float(piece.span[2])
        center = piece.center + np.r_[origin, level] @ frame.T * size
        core = center + (_RAYS * (0.5 * (inside + outside) * size)[:, None]) @ plane.T
        tube = max(0.5 * thickness, 0.5 * float(np.median(outside - inside))) * size
        return _Ring(
            piece,
            center,
            plane,
            frame[:, 2],
            inner * size,
            outer * size,
            core,
            float(outside.max()) * size,
            tube,
        )
    return None


def _border_distance(point, loop):
    edge = np.roll(loop, -1, axis=0) - loop
    offset = point - loop
    position = np.clip(np.sum(offset * edge, axis=1) / np.einsum("ij,ij->i", edge, edge), 0.0, 1.0)
    return float(np.linalg.norm(offset - position[:, None] * edge, axis=1).min())


def _pierce(into, moving):
    """A centreline passes through the actual hole and returns outside the material."""
    offset = moving.core - into.center
    first = offset @ into.normal
    second = np.roll(first, -1)
    crossing = (first > 0) != (second > 0)
    if np.count_nonzero(crossing) != 2:
        return None
    a, b = offset[crossing], np.roll(offset, -1, axis=0)[crossing]
    t = first[crossing] / (first[crossing] - second[crossing])
    crossings = a + (b - a) * t[:, None]
    points = crossings @ into.plane
    lengths = np.linalg.norm(points, axis=1)
    headings = points / np.maximum(lengths, 1e-20)[:, None]
    headings[lengths < 1e-20] = [1.0, 0.0]
    inner, outer = _radii(into.inner, headings), _radii(into.outer, headings)
    if inner is None or outer is None:
        return None
    enters, returns = lengths < inner, lengths > outer
    if np.count_nonzero(enters) != 1 or np.count_nonzero(returns) != 1:
        return None
    index, rest = int(np.argmax(enters)), int(np.argmax(returns))
    hole_clearance = _border_distance(points[index], into.inner) / moving.tube
    outside_clearance = _border_distance(points[rest], into.outer) / moving.tube
    # Reject grazes too close to the material relative to the passing tube.
    if min(hole_clearance, outside_clearance) < 0.75:
        return None
    return crossings[index] + into.center, hole_clearance, outside_clearance


def _pair(first, second):
    alignment = float(abs(first.normal @ second.normal))
    distance = float(np.linalg.norm(first.center - second.center))
    if alignment > 0.95 or distance > first.radius + second.radius:
        return None
    through_first, through_second = _pierce(first, second), _pierce(second, first)
    if through_first is None or through_second is None:
        return None
    return through_first, through_second, alignment


def _native_pairs(vertices, faces, labels, parent):
    owners, status, skipped = _scope(labels, parent)
    if not owners:
        return [], {"status": status, "testedPairs": 0, "skippedParents": skipped}
    active = owners if parent is None else [parent]
    mask = np.isin(labels, active)
    inventory, fragmented, limited = _inventory(vertices, faces, labels, mask, parent)
    by_parent = {}
    for piece in inventory:
        if (ring := _ring(vertices, faces, piece)) is not None:
            by_parent.setdefault(piece.parent, []).append(ring)
    pairs, tested = [], 0
    for group in by_parent.values():
        for first, second in combinations(group, 2):
            if tested >= _MAX_RING_PAIRS:
                limited = True
                break
            tested += 1
            evidence = _pair(first, second)
            if evidence is not None:
                pairs.append((first, second, evidence))
        if tested >= _MAX_RING_PAIRS:
            break
    return pairs, {
        "status": "budget" if limited else "ok",
        "testedPairs": tested,
        "closedRings": sum(len(group) for group in by_parent.values()),
        "linkedPairs": len(pairs),
        "fragmentedParents": fragmented,
        "skippedParents": skipped,
    }


def _pair_evidence(first, second, evidence):
    through_first, through_second, alignment = evidence
    digest = blake2s(digest_size=10)
    digest.update(first.piece.parent.to_bytes(4, "little"))
    for ring in (first, second):
        digest.update(len(ring.piece.native).to_bytes(4, "little"))
        digest.update(ring.piece.native.astype("<u4", copy=False).data)
    return {
        "pairId": f"interlock-{digest.hexdigest()}",
        "parent": first.piece.parent,
        "pieceIds": [first.piece.piece_id, second.piece.piece_id],
        "faceCounts": [len(first.piece.native), len(second.piece.native)],
        "normalAgreement": alignment,
        "crossingsWorld": [through_first[0].tolist(), through_second[0].tolist()],
        "holeClearanceInTubeRadii": [through_first[1], through_second[1]],
        "outsideClearanceInTubeRadii": [through_first[2], through_second[2]],
    }


def _inside(points, loop):
    x, y = points.T[:, :, None]
    a, b = loop, np.roll(loop, -1, axis=0)
    straddles = (a[:, 1] > y) != (b[:, 1] > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        boundary = a[:, 0] + (b[:, 0] - a[:, 0]) * (y - a[:, 1]) / (b[:, 1] - a[:, 1])
    return np.count_nonzero(straddles & (x < boundary), axis=1) % 2 == 1


def _points_with_value(overlay, code):
    y, x = np.nonzero(overlay == code)
    return np.c_[x, y].astype(float) + 0.5


def _visible_crossing(vertices, faces, renderer, native, points, slots, into, moving, cross, direction, work):
    hints, _, _ = _projected_hint(vertices, points, direction)
    camera = {key: hints[key] for key in ("azimuth", "elevation", "zoom", "focus")}
    camera["azimuth"], camera["elevation"] = map(_orbit_angle, (camera["azimuth"], camera["elevation"]))
    for zoom in dict.fromkeys((camera["zoom"], 0.72 * camera["zoom"])):
        if not work.reserve(len(faces)):
            return None
        camera["zoom"] = zoom
        screen, basis, origin, scale = renderer._project(**camera)
        offered = _raster_faces(screen, faces, native)
        if offered is not None:
            break
    else:
        return None
    ratio = _VIEW_SIZE / SIZE
    raster, _ = _rasterize(screen * ratio, faces, offered, None, viewport=(_VIEW_SIZE, _VIEW_SIZE))
    overlay = np.zeros(raster.shape, dtype=np.uint8)
    hit = raster >= 0
    overlay[hit] = slots[raster[hit]]
    rim = _points_with_value(overlay, 1)
    passing = _points_with_value(overlay, 2)
    if len(rim) < 45 or len(passing) < 8:
        return None
    projection = basis[:2].T * (scale * ratio)
    inner = (into.center + into.inner @ into.plane.T - origin) @ projection + 0.5 * _VIEW_SIZE
    outer = (into.center + into.outer @ into.plane.T - origin) @ projection + 0.5 * _VIEW_SIZE
    crossing = (cross - origin) @ projection + 0.5 * _VIEW_SIZE
    radius = max(2.5, 1.8 * moving.tube * scale * ratio)
    nearby = passing[np.linalg.norm(passing - crossing, axis=1) <= radius]
    visible_crossing = int(np.count_nonzero(_inside(nearby, inner)))
    if visible_crossing < 8:
        return None
    visible_rim = rim[_inside(rim, outer) & ~_inside(rim, inner)]
    center = (into.center - origin) @ projection + 0.5 * _VIEW_SIZE
    sectors = (visible_rim[:, 0] > center[0]) + 2 * (visible_rim[:, 1] > center[1])
    quadrants = int(np.count_nonzero(np.bincount(sectors, minlength=4) >= 7))
    if len(visible_rim) < 45 or quadrants < 3:
        return None
    return {
        "camera": camera,
        "receiverPieceId": into.piece.piece_id,
        "passingPieceId": moving.piece.piece_id,
        "crossingPixels": visible_crossing,
        "rimPixels": len(visible_rim),
        "rimQuadrants": quadrants,
    }


def _camera_directions(receiver, passing):
    normal = receiver.normal
    across = passing.normal - normal * (passing.normal @ normal)
    across /= np.linalg.norm(across)
    for tilt in (0.0, 0.38, -0.38):
        for sign in (1, -1):
            yield (sign * normal + tilt * across) / np.hypot(1.0, tilt)


def _visual_pair(vertices, faces, renderer, native, first, second, evidence, work):
    ids = np.unique(faces[np.r_[first.piece.native, second.piece.native]])
    slots = np.zeros(len(faces), dtype=np.uint8)
    views = []
    for receiver, passing, crossing in zip(
        (first, second), (second, first), (evidence[0][0], evidence[1][0]), strict=True
    ):
        slots[receiver.piece.native] = 1
        slots[passing.piece.native] = 2
        for direction in _camera_directions(receiver, passing):
            if views and direction @ views[0][0] > np.cos(np.deg2rad(30.0)):
                continue
            proof = _visible_crossing(
                vertices, faces, renderer, native, ids, slots, receiver, passing, crossing, direction, work
            )
            if work.limited:
                return None
            if proof is not None:
                views.append((direction, proof))
                break
        else:
            return None
    return [proof for _, proof in views]


def propose_interlock_evidence(vertices, faces, labels, *, parent=None):
    """Return advisory pairs only when both threadings are visible in native unfiltered views."""
    v, f = np.asarray(vertices), np.asarray(faces)
    if v.ndim == f.ndim == 2 and (len(f) > _MAX_SCENE_FACES or len(v) > _MAX_SCENE_VERTICES):
        return [], {"status": "native_face_budget", "linkedPairs": 0, "observedPairs": 0}
    v, f, labels, parent = _inputs(v, f, labels, parent)
    pairs, diagnostics = _native_pairs(v, f, labels, parent)
    if not pairs or not within_visual_budget(v, f):
        return [], {
            **diagnostics,
            "visualStatus": "scene_budget" if pairs else "no_linked_pairs",
            "observedPairs": 0,
        }
    renderer = Views(v, f, labels)
    native = np.arange(len(f), dtype=np.int32)
    inspected_by_parent, output = {}, []
    work = _VisualBudget()
    for first, second, evidence in pairs:
        label = first.piece.parent
        used = inspected_by_parent.get(label, 0)
        if used >= _MAX_VISUAL_PAIRS_PER_PARENT:
            continue
        if sum(inspected_by_parent.values()) >= _MAX_VISUAL_PAIRS:
            break
        inspected_by_parent[label] = used + 1
        observed = _visual_pair(v, f, renderer, native, first, second, evidence, work)
        if work.limited:
            break
        if observed:
            output.append(
                {
                    **_pair_evidence(first, second, evidence),
                    "method": "mutual_native_hole_threading",
                    "cameraEvidence": observed,
                    "rasterSize": _VIEW_SIZE,
                }
            )
    inspected = sum(inspected_by_parent.values())
    return output, {
        **diagnostics,
        "visualStatus": "raster_budget"
        if work.limited
        else "pair_budget"
        if inspected < len(pairs)
        else "ok",
        "visualFaceVisits": work.faces,
        "checkedVisualPairs": inspected,
        "observedPairs": len(output),
    }
