"""Find circular arrays of existing native islands within a single named leaf."""

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_piece_rows import (
    _CAMERA_SIZE,
    _MAX_CAMERA_SCENE_FACES,
    _MAX_CAMERA_SCENE_VERTICES,
    _MAX_SCENE_FACES,
    _MAX_SCENE_VERTICES,
    _inventory,
    _projected_hint,
    _Row,
    _row_evidence,
    _scope,
    _visible_pixels,
    _Work,
)
from cym_regions import _label

_MIN_MEMBERS = 5
_MAX_FAMILIES = 8
_MAX_TRIPLE_TRIALS = 90_000
_MAX_ROWS = 24
_COS_SEPARATION = np.cos(np.deg2rad(30))


@dataclass
class _Circle:
    members: np.ndarray
    center: np.ndarray
    axis: np.ndarray
    radial: np.ndarray
    radius: float
    angles: np.ndarray
    angular_error: float
    radial_error: float
    height_error: float
    shape_error: float


def _families(pieces):
    area = np.array([item.area for item in pieces])
    spans = np.array([item.span for item in pieces])
    spectrum = np.array([item.spread / item.spread[-1] for item in pieces])
    same_role = (
        (np.minimum.outer(area, area) >= 0.64 * np.maximum.outer(area, area))
        & (
            np.minimum.outer(spans[:, -1], spans[:, -1])
            >= 0.75 * np.maximum.outer(spans[:, -1], spans[:, -1])
        )
        & (np.max(abs(spectrum[:, None] - spectrum[None, :]), axis=2) <= 0.18)
    )
    groups = {
        tuple(np.flatnonzero(compatible))
        for compatible in same_role
        if compatible.sum() >= _MIN_MEMBERS
    }
    retained = []
    for group in sorted(groups, key=lambda item: (-len(item), item)):
        membership = frozenset(group)
        if not any(membership <= old for old in retained):
            yield np.asarray(group, dtype=np.intp)
            retained.append(membership)
        if len(retained) >= _MAX_FAMILIES:
            break


def _bounded_triples(points, remaining):
    triples = np.array(list(combinations(range(len(points)), 3)), dtype=np.intp)
    if len(triples) > remaining:
        return None, 0
    origin = points[triples[:, 0]]
    a = points[triples[:, 1]] - origin
    b = points[triples[:, 2]] - origin
    normal = np.cross(a, b)
    magnitude = np.linalg.norm(normal, axis=1)
    a2, b2 = np.einsum("ij,ij->i", a, a), np.einsum("ij,ij->i", b, b)
    keep = magnitude > 0.22 * np.sqrt(a2 * b2)
    origin, a, b, normal = (x[keep] for x in (origin, a, b, normal))
    magnitude, a2, b2 = (x[keep] for x in (magnitude, a2, b2))
    offset = a2[:, None] * np.cross(b, normal) + b2[:, None] * np.cross(normal, a)
    offset /= (2.0 * magnitude**2)[:, None]
    radius = np.linalg.norm(offset, axis=1)
    scale = np.linalg.norm(np.ptp(points, axis=0))
    keep = (radius >= 0.10 * scale) & (radius <= 0.84 * scale)
    return (
        (origin + offset)[keep],
        (normal / magnitude[:, None])[keep],
        radius[keep],
    ), len(triples)


def _candidate_members(points, pieces, hypotheses):
    centers, axes, radii = hypotheses
    seen = set()
    for start in range(0, len(centers), 128):
        batch = slice(start, start + 128)
        delta = points[None, :, :] - centers[batch, None, :]
        height = np.einsum("ijk,ik->ij", delta, axes[batch])
        squared = np.einsum("ijk,ijk->ij", delta, delta) - height**2
        radius = radii[batch]
        closer = (np.abs(height) <= 0.081 * radius[:, None]) & (
            abs(np.sqrt(np.maximum(squared, 0.0)) - radius[:, None])
            <= 0.095 * radius[:, None]
        )
        for i in np.flatnonzero(closer.sum(axis=1) >= _MIN_MEMBERS):
            members = np.flatnonzero(closer[i])
            key = tuple(members)
            if key in seen:
                continue
            seen.add(key)
            depth = height[i, members]
            order = np.argsort(depth, kind="stable")
            sizes = [
                float(piece.span @ abs(piece.axes.T @ axes[start + i]))
                for piece in (pieces[j] for j in members)
            ]
            tolerance = max(0.012 * radius[i], 0.20 * np.median(sizes))
            breaks = np.flatnonzero(np.diff(depth[order]) > tolerance) + 1
            for layer in np.split(members[order], breaks):
                if len(layer) >= _MIN_MEMBERS:
                    yield np.sort(layer)


def _fit(pieces, all_points, ids):
    points = all_points[ids]
    mean = points.mean(axis=0)
    off = points - mean
    _, axes = np.linalg.eigh(off.T @ off)
    axis = axes[:, 0]
    if axis[np.argmax(abs(axis))] < 0:
        axis = -axis
    reference = np.eye(3)[np.argmin(abs(axis))]
    u = reference - float(reference @ axis) * axis
    u /= np.linalg.norm(u)
    tangents = np.column_stack((u, np.cross(axis, u)))
    xy = off @ tangents
    magnitude = np.linalg.norm(xy, axis=1).max()
    if magnitude <= 0:
        return None
    normalized = xy / magnitude
    matrix = np.column_stack((2.0 * normalized, np.ones(len(xy))))
    rhs = np.einsum("ij,ij->i", normalized, normalized)
    middle = magnitude * np.linalg.lstsq(matrix, rhs, rcond=None)[0][:2]
    vec = xy - middle
    lengths = np.linalg.norm(vec, axis=1)
    radius = float(np.median(lengths))
    if radius <= 0:
        return None
    radial_error = float(np.max(abs(lengths - radius)) / radius)
    height_error = float(np.max(abs(off @ axis)) / radius)
    if radial_error > 0.072 or height_error > 0.045:
        return None
    bearing = np.arctan2(vec[:, 1], vec[:, 0]) % (2 * np.pi)
    # A member on the start direction should not jump to the end on round-off.
    bearing[bearing > 2 * np.pi - 1.0e-8] = 0.0
    cycle = np.argsort(bearing, kind="stable")
    pitches = np.diff(np.r_[bearing[cycle], bearing[cycle][0] + 2 * np.pi])
    pitch = 2 * np.pi / len(ids)
    angular_error = float(np.max(abs(pitches - pitch)) / pitch)
    if angular_error > 0.27:
        return None

    center = mean + tangents @ middle
    elsewhere = all_points - center
    elevation = elsewhere @ axis
    planar = np.linalg.norm(elsewhere - elevation[:, None] * axis, axis=1)
    if np.count_nonzero(
        (abs(elevation) <= 0.055 * radius) & (planar < 0.79 * radius)
    ) > max(2, len(ids) // 4):
        return None
    radial = (vec[cycle] @ tangents.T) / lengths[cycle, None]
    ordered = ids[cycle]
    selected = [pieces[i] for i in ordered]
    tangential = np.cross(axis, radial)
    span = np.array(
        [
            piece.span @ abs(piece.axes.T @ side)
            for piece, side in zip(selected, tangential, strict=True)
        ]
    )
    clearances = np.linalg.norm(
        np.roll(points[cycle], -1, axis=0) - points[cycle], axis=1
    )
    if np.any((span + np.roll(span, -1)) / 2.0 > 0.86 * clearances):
        return None

    ellipse = np.array([item.spread / item.spread[-1] for item in selected])
    shape_error = float(np.ptp(ellipse, axis=0).max())
    if shape_error > 0.18 or min(p.area for p in selected) < 0.64 * max(
        p.area for p in selected
    ):
        return None
    alignment = []
    for piece, outward, side in zip(selected, radial, tangential, strict=True):
        frame = np.column_stack((outward, side, axis))
        # Eigenvector order within a nearly equal eigenspace is not a shape cue.
        if piece.spread[-1] >= 1.43 * piece.spread[1]:
            alignment.append(abs(frame.T @ piece.axes[:, -1]))
        elif piece.spread[1] >= 1.6 * piece.spread[0]:
            alignment.append(abs(frame.T @ piece.axes[:, 0]))
    if len(alignment) > len(selected) / 2 and np.ptp(alignment, axis=0).max() > 0.25:
        return None
    return _Circle(
        ordered,
        center,
        axis,
        radial,
        radius,
        pitches,
        angular_error,
        radial_error,
        height_error,
        shape_error,
    )


class _Joints:
    """Distinguish separate native bodies and compact pre-existing contacts."""

    def __init__(self, vertices, faces, labels):
        self.vertices = vertices
        self.keys = native_edge_keys(faces, faces[:, [1, 2, 0]])
        self.all_keys, self.counts = np.unique(self.keys, return_counts=True)
        a, b = native_manifold_edges(faces)
        crossed = labels[a // 3] != labels[b // 3]
        a, b = a[crossed], b[crossed]
        self.shared = {
            int(self.keys[i // 3, i % 3]): (int(labels[i // 3]), int(labels[j // 3]))
            for i, j in zip(a, b, strict=True)
        }

    def inspect(self, piece):
        keys, local = np.unique(self.keys[piece.native], return_counts=True)
        full = self.counts[np.searchsorted(self.all_keys, keys)]
        if np.any(full > 2):
            return None
        foreign = keys[full != local].tolist()
        if not foreign:
            return {"topology": "detached", "edges": 0}
        if len(foreign) < 3 or any(edge not in self.shared for edge in foreign):
            return None
        hosts = {
            other if first == piece.parent else first
            for first, other in (self.shared[k] for k in foreign)
        }
        if len(hosts) != 1 or piece.parent in hosts:
            return None
        points, counts = np.unique(
            [(edge >> 32, edge & 0xFFFFFFFF) for edge in foreign], return_counts=True
        )
        if np.any(counts != 2):
            return None
        positions = self.vertices[points].astype(float)
        along = (positions - piece.center) @ piece.axes[:, -1]
        support = float(np.ptp(along) / piece.span[-1])
        displacement = float(abs(along.mean()) / piece.span[-1])
        if support > 0.41 or displacement < 0.17:
            return None
        return {
            "topology": "localized_host_joint",
            "parentLabel": hosts.pop(),
            "edges": len(foreign),
            "nativeJointSpanFraction": support,
            "nativeJointOffsetFraction": displacement,
            "jointCenterWorld": positions.mean(axis=0).tolist(),
        }


def _joint_evidence(selected, circle, joints):
    evidence = [joints.inspect(piece) for piece in selected]
    if any(row is None for row in evidence):
        return None
    kinds = {row["topology"] for row in evidence}
    if len(kinds) != 1:
        return None
    if "localized_host_joint" in kinds:
        if len({row["parentLabel"] for row in evidence}) != 1:
            return None
        links = np.array([row["jointCenterWorld"] for row in evidence]) - np.array(
            [p.center for p in selected]
        )
        angular = np.cross(circle.axis, circle.radial)
        direction = np.column_stack(
            (
                np.einsum("ij,ij->i", links, circle.radial),
                np.einsum("ij,ij->i", links, angular),
                links @ circle.axis,
            )
        )
        direction /= np.maximum(np.linalg.norm(direction, axis=1), 1.0e-30)[:, None]
        if np.ptp(direction, axis=0).max() > 0.34:
            return None
    return evidence


def _directions(circle):
    axis = circle.axis
    across = circle.radial[0]
    around = np.cross(axis, across)
    yield axis
    yield -axis
    for side in (across, around, -across, -around):
        for sign in (1, -1):
            value = side + sign * 1.1 * axis
            yield value / np.linalg.norm(value)


def _cameras(vertices, faces, labels, selected, circle, work):
    hints, observed = [], []
    # Always give both axial directions, even when no full-depth probe can run.
    for view in (circle.axis, -circle.axis):
        x, y, z = view
        hints.append(
            {
                "azimuth": float(np.degrees(np.arctan2(x, -y)) % 360),
                "elevation": float(np.degrees(np.arcsin(np.clip(z, -1, 1)))),
                "focus": circle.center.tolist(),
                "viewDirectionWorld": view.tolist(),
            }
        )
    parents = labels == selected[0].parent
    if (
        len(faces) > _MAX_CAMERA_SCENE_FACES
        or len(vertices) > _MAX_CAMERA_SCENE_VERTICES
    ):
        return hints, {"status": "camera_budget"}
    point_ids = np.unique(faces[parents])
    native = np.arange(len(faces), dtype=np.int32)
    count = len(selected)
    overlay = np.zeros(len(faces), dtype=np.uint8)
    overlay[parents] = count + 1
    for rank, piece in enumerate(selected, 1):
        overlay[piece.native] = rank
    for direction in _directions(circle):
        if not work.accept_camera(len(vertices)):
            break
        hint, projected, span = _projected_hint(vertices, point_ids, direction)
        for zoom in dict.fromkeys(
            (hint["zoom"], min(hint["zoom"], 1.25), min(hint["zoom"], 0.75))
        ):
            if not work.accept_camera(2 * len(faces)):
                break
            pixels = _visible_pixels(projected, faces, native, overlay, zoom, span)
            if pixels is None:
                continue
            if np.any(pixels[:count]):
                display = dict(
                    hint, zoom=zoom, probePixelsByMember=pixels[:count].tolist()
                )
                if len(pixels) > count:
                    display["probeRemainderPixels"] = int(pixels[-1])
                observed.append((display, direction, pixels))
            break
    pairs = [
        (i, j)
        for i, j in combinations(range(len(observed)), 2)
        if observed[i][1] @ observed[j][1] <= _COS_SEPARATION
    ]
    best = None
    for size in range(2, min(4, len(observed)) + 1):
        for chosen in combinations(range(len(observed)), size):
            distinct = [
                np.minimum(observed[i][2], observed[j][2])
                for i, j in pairs
                if i in chosen and j in chosen
            ]
            if not distinct:
                continue
            proof = np.maximum.reduce(distinct)
            supported = int(np.count_nonzero(proof[:count] >= 2))
            remainder = len(proof) == count or proof[-1] >= 2
            grade = (supported, bool(remainder), -size, int(proof[:count].sum()))
            if best is None or grade > best[0]:
                best = grade, chosen
    if best is None:
        return hints, {"status": "insufficient_visibility"}
    grade, chosen = best
    return [observed[i][0] for i in chosen], {
        "status": "observed"
        if grade[0] == count and grade[1]
        else "partial_visibility",
        "membersSeenTwice": grade[0],
        "remainderSeenTwice": grade[1],
        "probeSize": _CAMERA_SIZE,
    }


def propose_circular_pieces(vertices, faces, labels, *, parent=None, camera_hints=True):
    """Return ordered exact native-island circles and inspection diagnostics.

    The same parent-relative piece IDs used by the linear piece tool are
    retained. Atomic islands only; no face masks are cut by angular position.
    """
    vertices, faces, labels = map(np.asarray, (vertices, faces, labels))
    parent = _label(parent) if parent is not None else None
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or vertices.dtype.kind not in "fiu"
        or not np.isfinite(vertices).all()
    ):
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
    owners, status, skipped = _scope(labels, parent)
    if not owners:
        return [], {"status": status, "rows": 0, "skippedParents": skipped}
    mask = np.isin(labels, owners)
    pieces, fragments, limited = _inventory(
        vertices.astype(float, copy=False), faces, labels, mask, parent
    )
    per_parent = defaultdict(list)
    for item in pieces:
        if parent is None or item.parent == parent:
            per_parent[item.parent].append(item)
    rows = []
    tested = 0
    jobs = []
    for pieces_by_label in per_parent.values():
        if len(pieces_by_label) < _MIN_MEMBERS:
            continue
        seen = set()
        for family in _families(pieces_by_label):
            role = [pieces_by_label[i] for i in family]
            coordinates = np.array([item.center for item in role])
            hypotheses, rounds = _bounded_triples(
                coordinates, _MAX_TRIPLE_TRIALS - tested
            )
            if hypotheses is None:
                limited = True
                continue
            tested += rounds
            for members in _candidate_members(coordinates, role, hypotheses):
                key = tuple(sorted(family[members]))
                if key in seen:
                    continue
                seen.add(key)
                circle = _fit(role, coordinates, members)
                if circle is not None:
                    jobs.append((circle, role))
    jobs.sort(
        key=lambda job: (
            -len(job[0].members),
            job[0].angular_error,
            job[0].radial_error,
        )
    )
    work = _Work()
    joints = _Joints(vertices, faces, labels) if jobs else None
    used = set()
    for circle, role in jobs:
        selected = [role[i] for i in circle.members]
        membership = {(member.parent, member.piece_id) for member in selected}
        if used & membership:
            continue
        mounting = _joint_evidence(selected, circle, joints)
        if mounting is None:
            continue
        centers = np.array([item.center for item in selected])
        gaps = np.linalg.norm(np.roll(centers, -1, axis=0) - centers, axis=1)
        native_row = _Row(
            circle.members,
            circle.axis,
            centers,
            gaps,
            circle.angular_error,
            "uniform",
            "native_equivalent_islands",
            arrangement="circular_pieces",
        )
        row = _row_evidence(role, native_row)
        row["rowId"] = "circle-" + row["rowId"][4:]
        row.update(
            centerWorld=circle.center.tolist(),
            radiusWorld=circle.radius,
            startDirectionWorld=circle.radial[0].tolist(),
            orderConvention="counterclockwise_from_positive_axis",
            angularSpacingDegrees=np.rad2deg(circle.angles).tolist(),
            radialRelativeError=circle.radial_error,
            axialRelativeError=circle.height_error,
            roleShapeError=circle.shape_error,
        )
        for (_, info), attachment in zip(row["members"], mounting, strict=True):
            info["attachment"] = attachment
        if camera_hints:
            row["cameraHints"], row["cameraEvidence"] = _cameras(
                vertices, faces, labels, selected, circle, work
            )
        used.update(membership)
        rows.append(row)
        if len(rows) >= _MAX_ROWS:
            break
    return rows, {
        "status": "budget" if limited else "ok",
        "rows": len(rows),
        "trialTriples": tested,
        "cameraProjectionVisits": work.camera,
        "skippedParents": skipped,
        "fragmentedParents": fragments,
    }
