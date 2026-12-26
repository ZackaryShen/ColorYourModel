"""Find optional connected radial arms supported by native tip and root geometry."""

from hashlib import blake2s
from itertools import combinations

import numpy as np
from cym_panel_geometry import _components, _inputs, _leaf_groups
from cym_patch import native_manifold_edges
from cym_piece_rows import (
    _CAMERA_SIZE,
    _MAX_CAMERA_SCENE_FACES,
    _MAX_CAMERA_SCENE_VERTICES,
    _MAX_SCENE_FACES,
    _MAX_SCENE_VERTICES,
    _projected_hint,
    _visible_pixels,
    _Work,
)

RADIAL_ARMS = "radial_arms"
MIN_RADIAL_ARMS = 5
_MAX_ARMS = 24
_MIN_PARENT_FACES = 20
_MAX_PARENT_FACES = 40_000
_MAX_GLOBAL_FACES = 240_000
_MAX_GLOBAL_ACTIVE_FACES = 85_000
_MAX_GLOBAL_PARENTS = 24


def may_have_arms(face_count, label_sizes):
    """A connected support may have arms even if the island inventory is empty."""
    return face_count <= _MAX_GLOBAL_FACES and any(
        _MIN_PARENT_FACES <= size <= _MAX_PARENT_FACES for size in label_sizes
    )


def _angle_distance(a, b):
    return np.abs(np.angle(np.exp(1j * (np.asarray(a) - np.asarray(b)))))


def _frame(vertices, triangles):
    a, b, c = vertices[triangles].transpose(1, 0, 2)
    normals = np.cross(b - a, c - a)
    double_area = np.linalg.norm(normals, axis=1)
    if np.any(double_area <= 0):
        return None
    center = np.average((a + b + c) / 3, weights=double_area, axis=0)
    delta = vertices[triangles] - center
    summed = delta.sum(axis=1)
    moment = np.einsum("fki,fkj->fij", delta, delta) + np.einsum("fi,fj->fij", summed, summed)
    eigen, axis = np.linalg.eigh(np.average(moment, weights=double_area, axis=0))
    if not 0 < eigen[0] < 0.45 * eigen[1] or eigen[2] > 1.45 * eigen[1]:
        return None
    return center, axis, normals / double_area[:, None], double_area * 0.5


def _distal_tips(radius, angles, start, end, outer):
    distal = radius >= 0.62 * outer
    active = distal[start] & distal[end]
    _, connected = _components(len(radius), start[active], end[active])
    tips = np.flatnonzero(distal)
    roots = np.unique(connected[tips])
    if not MIN_RADIAL_ARMS <= len(roots) <= _MAX_ARMS:
        return None
    groups = [tips[connected[tips] == root] for root in roots]
    if any(len(group) < 2 for group in groups):
        return None
    phases = np.array([np.angle(np.exp(1j * angles[group]).mean()) for group in groups])
    order = np.argsort(phases, kind="stable")
    phases = phases[order]
    groups = [groups[i] for i in order]
    pitch = 2 * np.pi / len(phases)
    gaps = np.diff(np.r_[phases, phases[0] + 2 * np.pi])
    if np.max(abs(gaps / pitch - 1)) > 0.12 or any(
        np.max(_angle_distance(angles[group], phase)) > 0.22 * pitch
        for group, phase in zip(groups, phases, strict=True)
    ):
        return None
    return groups, phases + gaps / 2, pitch, float(np.max(abs(gaps / pitch - 1)))


def _arms(vertices, faces, native):
    vertex_ids, inverse = np.unique(faces[native], return_inverse=True)
    triangles = inverse.reshape(-1, 3)
    points = vertices[vertex_ids]
    layout = _frame(points, triangles)
    if layout is None:
        return None
    center, basis, normals, area = layout
    if np.linalg.det(basis) < 0:
        basis[:, 2] *= -1
    local = (points - center) @ basis
    radial = np.linalg.norm(local[:, 1:], axis=1)
    outer = radial.max()
    if not outer > 0 or radial.min() >= 0.5 * outer:
        return None
    angles = np.arctan2(local[:, 2], local[:, 1])
    start = triangles.ravel()
    end = triangles[:, [1, 2, 0]].ravel()
    tips = _distal_tips(radial, angles, start, end, outer)
    if tips is None:
        return None
    groups, boundaries, pitch, pitch_error = tips
    first, second = native_manifold_edges(triangles)
    a, b = first // 3, second // 3
    if _components(len(triangles), a, b)[0] != 1:
        return None
    edge = np.c_[start[first], end[first]]
    fold = np.degrees(np.arccos(np.clip((normals[a] * normals[b]).sum(axis=1), -1, 1)))
    proximal = (radial[edge].max(axis=1) <= 0.48 * outer) & (radial[edge].min(axis=1) > 0.05 * outer)
    creases = np.flatnonzero(proximal & (fold >= 42))
    aligned = _angle_distance(angles[edge[creases]][:, :, None], boundaries).max(axis=1) <= 0.13 * pitch
    if not np.all(aligned.any(axis=0)):
        return None
    cut = np.zeros(len(edge), dtype=bool)
    cut[creases[aligned.any(axis=1)]] = True
    count, zone = _components(len(triangles), a[~cut], b[~cut])
    if count != len(groups):
        return None
    weights = np.bincount(zone, weights=area)
    if weights.min() < 0.65 * weights.max():
        return None
    ordered, clearance = [], []
    for tip in groups:
        touches = np.isin(triangles, tip).any(axis=1)
        membership = np.unique(zone[touches])
        if len(membership) != 1 or membership[0] in ordered:
            return None
        member = membership[0]
        ordered.append(member)
        vertex = np.unique(triangles[zone == member])
        root = vertex[radial[vertex] <= 0.45 * outer]
        if not len(root):
            return None
        # A planar star can have the same tip pattern and steep sidewall corners.
        # Require coherent axial rise or drop between each root and its tip.
        rise = local[tip, 0].min() - local[root, 0].max()
        drop = local[root, 0].min() - local[tip, 0].max()
        clearance.append((rise - drop > 0, max(rise, drop) / outer))
    if len({sign for sign, _ in clearance}) != 1 or min(value for _, value in clearance) < 0.03:
        return None
    members = [native[zone == member] for member in ordered]
    if clearance[0][0]:
        basis[:, [0, 2]] *= -1
        members.reverse()
    # A symmetric frame permits arbitrary yaw. Anchor the order to the first
    # native face, going around the axis pointing from tips to roots.
    first_member = min(range(len(members)), key=lambda i: int(members[i][0]))
    members = members[first_member:] + members[:first_member]
    evidence = {
        "tipCount": len(members),
        "pitchDegrees": float(np.degrees(pitch)),
        "maxRelativePitchError": pitch_error,
        "proximalFoldEdges": int(cut.sum()),
        "minFoldDegrees": float(fold[cut].min()),
        "rootToTipAxialClearance": float(min(value for _, value in clearance)),
    }
    # Map local half-edge slots back to the untouched mesh for manifold attestation.
    world_slots = native[first // 3].astype(np.int64) * 3 + first % 3
    return members, evidence, center, basis, world_slots


def _cameras(v, f, members, center, basis, work):
    points = np.unique(f[np.concatenate(members)])
    normal, across, along = basis.T
    directions = [normal.copy(), -normal] + [
        sign * normal + offset
        for sign in (1, -1)
        for offset in (0.63 * across, -0.63 * across, 0.63 * along, -0.63 * along)
    ]
    overlay = np.zeros(len(f), dtype=np.uint8)
    for index, ids in enumerate(members, 1):
        overlay[ids] = index
    native = np.arange(len(f), dtype=np.int32)
    photos, fallback = [], []
    can_probe = len(v) <= _MAX_CAMERA_SCENE_VERTICES and len(f) <= _MAX_CAMERA_SCENE_FACES
    for direction in directions:
        direction /= np.linalg.norm(direction)
        if not work.accept_camera(len(v)):
            break
        hint, screen, span = _projected_hint(v, points, direction)
        fallback.append(hint)
        if can_probe:
            for zoom in dict.fromkeys((hint["zoom"], min(hint["zoom"], 1.0))):
                if not work.accept_camera(2 * len(f)):
                    break
                pixels = _visible_pixels(screen, f, native, overlay, zoom, span)
                if pixels is not None:
                    photos.append((direction, dict(hint, zoom=zoom), pixels))
                    break
        elif len(fallback) >= 3:
            break
        if len(fallback) == len(photos) == 2 and np.minimum(photos[0][2], photos[1][2]).min() >= 6:
            return [photo[1] for photo in photos], {
                "status": "observed",
                "membersSeenTwice": len(members),
                "probeSize": _CAMERA_SIZE,
            }
    pairs = []
    for a, b in combinations(photos, 2):
        if a[0] @ b[0] > np.cos(np.deg2rad(30)):
            continue
        minimum = np.minimum(a[2], b[2])
        score = int(np.count_nonzero(minimum >= 2)), int(minimum.min()), int(minimum.sum())
        pairs.append((score, a[1], b[1]))
    if pairs:
        score, a, b = max(pairs, key=lambda pair: pair[0])
        return [a, b], {"status": "observed", "membersSeenTwice": score[0], "probeSize": _CAMERA_SIZE}
    if fallback:
        return fallback[:3], {"status": "camera_budget" if not can_probe else "insufficient_views"}
    targeted = []
    for direction in directions[:3]:
        direction /= np.linalg.norm(direction)
        x, y, z = direction
        targeted.append(
            {
                "azimuth": float(np.degrees(np.arctan2(x, -y)) % 360),
                "elevation": float(np.degrees(np.arcsin(np.clip(z, -1, 1)))),
                "zoom": 1.0,
                "focus": center.tolist(),
            }
        )
    return targeted, {"status": "camera_budget"}


def propose_radial_arms(vertices, faces, labels, *, parent=None, named=(), camera_hints=True):
    """Suggest ordered whole-face sectors, requiring separated tips and native root folds."""
    v, f = np.asarray(vertices), np.asarray(faces)
    if v.ndim == f.ndim == 2 and (
        len(f) > _MAX_SCENE_FACES
        or len(v) > _MAX_SCENE_VERTICES
        or parent is None
        and len(f) > _MAX_GLOBAL_FACES
    ):
        return [], {"status": "native_face_budget", "rows": 0}
    v, f, labels, parent = _inputs(v, f, labels, parent)
    named = tuple(named) if named is not None else ()
    groups = sorted(_leaf_groups(labels, parent, named or None), key=lambda entry: len(entry[1]))
    groups = [(k, ids) for k, ids in groups if k > 0 and _MIN_PARENT_FACES <= len(ids) <= _MAX_PARENT_FACES]
    if parent is not None and named and parent not in named:
        groups = []
    rows, slots, scanned = [], None, 0
    work = _Work()
    for key, native in groups[:_MAX_GLOBAL_PARENTS]:
        if scanned + len(native) > _MAX_GLOBAL_ACTIVE_FACES:
            break
        scanned += len(native)
        candidate = _arms(v, f, native)
        if candidate is None:
            continue
        members, evidence, center, basis, world_slots = candidate
        # The local folds must still be manifold when the rest of the mesh is
        # restored. A competing third incidence cannot authorize any section.
        if slots is None:
            slots = native_manifold_edges(f)[0]
        if not np.isin(world_slots, slots, assume_unique=True).all():
            continue
        digest = blake2s(key.to_bytes(4, "little"), digest_size=10)
        numbered = []
        for rank, ids in enumerate(members, 1):
            ids = ids.astype("<u4", copy=False)
            digest.update(len(ids).to_bytes(4, "little"))
            digest.update(ids.data)
            numbered.append((ids, {"pieceId": rank, "rank": rank, "faces": len(ids)}))
        row = {
            "rowId": f"radial-{digest.hexdigest()}",
            "parent": key,
            "arrangement": RADIAL_ARMS,
            "spacing": "angular_regular",
            "centerWorld": center.tolist(),
            "axisWorld": basis[:, 0].tolist(),
            "radialArmEvidence": evidence,
            "members": numbered,
        }
        if camera_hints:
            row["cameraHints"], row["cameraEvidence"] = _cameras(v, f, members, center, basis, work)
        rows.append(row)
    return rows, {
        "status": "ok",
        "rows": len(rows),
        "analyzedFaces": scanned,
        "cameraProjectionVisits": work.camera,
    }
