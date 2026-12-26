"""Extend a verified bore wall toward its mouth using native mesh geometry."""

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np
from cym_bores import (
    _MAX_MESH_FACES,
    _MAX_SCOPE_FACES,
    _assembly_ray,
    _axis_triangle_intervals,
    _basis_for,
)
from cym_patch import native_edge_keys, native_manifold_edges
from cym_surface import _block_outside_edges, _face_geometry

# Area from more than one adjacent angular sector supports irregular hole profiles.
_ANGULAR_SECTORS = 32
_MAX_FOLD_DEGREES = 24.0
_MAX_GROWTH_TESTS = 3_400
_MAX_RADIAL_FACE_VISITS = 6_000_000


@dataclass(frozen=True)
class _Axis:
    point: np.ndarray
    direction: np.ndarray
    hits: np.ndarray
    radial_agreement: float
    tangent_deviation: float


def _face_ids(values):
    ids = np.asarray(values)
    if ids.ndim != 1 or (
        len(ids) and (ids.dtype.kind not in "iu" or ids.min() < 0 or ids.max() > np.iinfo(np.uint32).max)
    ):
        raise ValueError("Expected a one-dimensional array of native face IDs")
    return ids


def _proof_axis(proof):
    try:
        ends = np.asarray(proof["mouthWorld"], dtype=float)
        axis = np.asarray(proof["axisWorld"], dtype=float)
        depth = float(proof["axialDepth"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if (
        ends.shape != (2, 3)
        or axis.shape != (3,)
        or not np.isfinite(ends).all()
        or not np.isfinite(axis).all()
        or not 0 < depth < np.finfo(np.float32).max
    ):
        return None
    if abs(np.linalg.norm(axis) - 1.0) > 1.0e-6:
        return None
    expected = depth * axis
    if np.linalg.norm((ends[1] - ends[0]) - expected) > 1.0e-5 * depth:
        return None
    return ends, axis


def _neighbors(faces, leaf):
    selected = faces[leaf]
    a, b = native_manifold_edges(selected)
    if len(leaf) != len(faces):
        parent = np.zeros(len(faces), dtype=bool)
        parent[leaf] = True
        keys = native_edge_keys(selected[a // 3, a % 3], selected[a // 3, (a % 3 + 1) % 3])
        allowed = ~_block_outside_edges(faces, parent, keys)
        a, b = a[allowed], b[allowed]
    neighbors = np.full((len(leaf), 3), -1, np.int64)
    neighbors[a // 3, a % 3] = b // 3
    neighbors[b // 3, b % 3] = a // 3
    return neighbors


def _component(neighbors, seed):
    reached = np.zeros(len(neighbors), bool)
    reached[seed] = True
    pending = deque([seed])
    while pending:
        for face in neighbors[pending.popleft()]:
            if face >= 0 and not reached[face]:
                reached[face] = True
                pending.append(face)
    return reached


def _ray_hits(triangles, point, direction, eps):
    """Return signed Möller–Trumbore distances on a transverse ray."""
    a, b, c = triangles.transpose(1, 0, 2)
    e1, e2 = b - a, c - a
    cross = np.cross(direction, e2)
    scale = np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1)
    det = np.einsum("ij,ij->i", e1, cross)
    valid = np.abs(det) > 1.0e-10 * np.maximum(scale, eps * eps)
    hit = np.flatnonzero(valid)
    a, e1, e2, cross, det = a[valid], e1[valid], e2[valid], cross[valid], det[valid]
    delta = point - a
    u = np.einsum("ij,ij->i", delta, cross) / det
    other = np.cross(delta, e1)
    v = (other @ direction) / det
    t = np.einsum("ij,ij->i", e2, other) / det
    inside = (u >= -1.0e-8) & (v >= -1.0e-8) & (u + v <= 1.0 + 1.0e-8)
    return hit[inside], t[inside]


def _reference_axis(triangles, centers, normals, areas, wall, ends, original, eps):
    normal = normals[wall]
    area = areas[wall]
    values, vectors = np.linalg.eigh((normal.T * area) @ normal)
    fitted = vectors[:, 0]
    if fitted @ original < 0:
        fitted = -fitted
    try_fitted = values[0] < 0.20 * values[1] and fitted @ original >= np.cos(np.deg2rad(28.0))
    directions = (fitted, original) if try_fitted else (original,)

    center = np.average(centers[wall], axis=0, weights=area)
    candidates = []
    for direction in directions:
        basis = _basis_for(direction)
        projected = (triangles[wall].reshape(-1, 3) - center) @ basis[:2].T
        lo, hi = np.quantile(projected, [0.015, 0.985], axis=0)
        inset = center + ((lo + hi) * 0.5) @ basis[:2]
        for point in (inset, center, ends.mean(axis=0)):
            interval = (ends - point) @ direction
            _, hits = _ray_hits(triangles, point, direction, eps)
            if ((hits > interval.min() + eps) & (hits < interval.max() - eps)).any():
                continue
            relative = centers[wall] - point
            radial = relative - (relative @ direction)[:, None] * direction
            distance = np.linalg.norm(radial, axis=1)
            facing = -np.einsum("ij,ij->i", normal, radial) / np.maximum(distance, eps)
            agreement = float(np.average(np.clip(facing, -1, 1), weights=area))
            deviation = float(np.average(np.abs(normal @ direction), weights=area))
            candidates.append(_Axis(point, direction, hits, agreement, deviation))
    if not candidates:
        return None
    best = max(candidates, key=lambda axis: axis.radial_agreement - 0.8 * axis.tangent_deviation)
    return best if best.radial_agreement >= 0.48 and best.tangent_deviation <= 0.43 else None


def _radial_support(radial, wall):
    length = np.linalg.norm(radial, axis=1)
    angles = np.arctan2(radial[:, 1], radial[:, 0])
    sector = np.floor((angles + np.pi) * _ANGULAR_SECTORS / (2 * np.pi)).astype(int) % _ANGULAR_SECTORS
    lo, hi = np.quantile(length[wall], [0.015, 0.985])
    inside = np.zeros(len(length), bool)
    for bucket in range(_ANGULAR_SECTORS):
        offset = (sector - bucket + _ANGULAR_SECTORS // 2) % _ANGULAR_SECTORS - _ANGULAR_SECTORS // 2
        reference = wall & (np.abs(offset) <= 1)
        minimum, maximum = np.quantile(length[reference], [0.05, 0.95]) if reference.sum() >= 5 else (lo, hi)
        same = sector == bucket
        inside[same] = (length[same] >= 0.82 * minimum) & (length[same] <= 1.18 * maximum)
    return inside, length, float(np.median(length[wall]))


def _grow(local, centroids, normals, neighbors, wall, eligible, eps):
    lower, upper = local[:, :, 2].min(axis=1), local[:, :, 2].max(axis=1)
    by_lower = np.argsort(lower, kind="stable")
    sorted_lower = lower[by_lower]
    selected = wall.copy()
    considered = wall.copy()
    pending = deque(np.flatnonzero(wall))
    fold = np.cos(np.deg2rad(_MAX_FOLD_DEGREES))
    checked = blocked = visited = 0
    while pending:
        current = pending.popleft()
        for candidate in neighbors[current]:
            if (
                candidate < 0
                or considered[candidate]
                or not eligible[candidate]
                or normals[current] @ normals[candidate] < fold
            ):
                continue
            considered[candidate] = True
            checked += 1
            if checked > _MAX_GROWTH_TESTS:
                return None, checked, blocked, visited
            at = centroids[candidate, 2]
            possible = by_lower[: np.searchsorted(sorted_lower, at + eps, side="right")]
            nearby = possible[upper[possible] >= at - eps]
            visited += len(nearby)
            if visited > _MAX_RADIAL_FACE_VISITS:
                return None, checked, blocked, visited
            foot = np.array((0.0, 0.0, at))
            radial = centroids[candidate] - foot
            distance = np.linalg.norm(radial)
            hit, parameter = _ray_hits(local[nearby], foot, radial / distance, eps)
            first = np.min(parameter[parameter > eps], initial=np.inf)
            reaches_candidate = (nearby[hit] == candidate) & (abs(parameter - distance) <= 5 * eps)
            if not reaches_candidate.any() or first < distance - 5 * eps:
                blocked += 1
                continue
            selected[candidate] = True
            pending.append(candidate)
    return selected, checked, blocked, visited


def extend_bore(vertices, faces, leaf_ids, known_wall, proof):
    """Return sorted native uint32 IDs and diagnostic metadata for an optional extension.

    Pass a verified inspect_bore report from the same geometry and leaf. The
    return always retains known_wall. It adds faces only when status is
    "extended". No inputs are mutated.
    """
    original = np.unique(_face_ids(known_wall)).astype(np.uint32)

    def abstain(reason, **facts):
        return original, dict(status=reason, added=0, **facts)

    if not len(original) or not isinstance(proof, Mapping) or proof.get("status") != "verified":
        return abstain("no_verified_inner_wall")
    assembly = proof.get("assemblyRay")
    if not isinstance(assembly, Mapping) or assembly.get("status") != "clear":
        return abstain("no_clear_assembly_axis")
    guide = _proof_axis(proof)
    if guide is None:
        return abstain("invalid_axis_proof")

    vertices, faces = np.asarray(vertices), np.asarray(faces)
    leaf = _face_ids(leaf_ids)
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or vertices.dtype.kind not in "fiu"
        or not len(vertices)
        or len(vertices) > np.iinfo(np.uint32).max
    ):
        raise ValueError("Expected finite world-space XYZ vertices")
    if faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in "iu" or not len(faces):
        raise ValueError("Expected finite indexed native triangle faces")
    if (
        not 0 < len(leaf) <= _MAX_SCOPE_FACES
        or len(faces) > _MAX_MESH_FACES
        or len(vertices) > 3 * _MAX_MESH_FACES
        or len(original) > _MAX_SCOPE_FACES
    ):
        return abstain("scope_budget")
    if faces.min() < 0 or faces.max() >= len(vertices) or not np.isfinite(vertices).all():
        raise ValueError("Expected finite vertices with valid native triangle indices")
    if leaf.max() >= len(faces) or original.max() >= len(faces):
        raise ValueError("Face ID lies outside the native mesh")
    leaf = np.unique(leaf).astype(np.uint32)
    if np.setdiff1d(original, leaf, assume_unique=True).size:
        return abstain("wall_outside_leaf")

    neighbors = _neighbors(faces, leaf)
    known = np.searchsorted(leaf, original)
    connected = _component(neighbors, known[0])
    if not connected[known].all():
        return abstain("disconnected_original_wall")
    scope = leaf[connected]
    remap = np.cumsum(connected) - 1
    neighbors = neighbors[connected]
    neighbors = np.where(neighbors >= 0, remap[neighbors], -1)
    wall = np.isin(scope, original)
    referenced, compact = np.unique(faces[scope], return_inverse=True)
    compact = compact.reshape(-1, 3)
    points = vertices[referenced].astype(float)
    world = points[compact]
    extent = float(np.linalg.norm(np.ptp(world.reshape(-1, 3), axis=0)))
    if not 0 < extent < np.finfo(np.float32).max:
        return abstain("degenerate_scope")
    eps = max(1.0e-8 * extent, 1.0e-8)
    centered = world - world.reshape(-1, 3).mean(axis=0)
    volume_sign = np.sign(
        np.einsum("ij,ij->i", centered[:, 0], np.cross(centered[:, 1], centered[:, 2])).sum()
    )
    if not np.isfinite(volume_sign) or volume_sign == 0:
        return abstain("unoriented_scope")
    normals, double_area = _face_geometry(points, compact)
    areas = double_area * 0.5
    if not (areas[wall] > 0).all():
        return abstain("degenerate_original_wall")
    normals *= volume_sign
    reference = _reference_axis(world, world.mean(axis=1), normals, areas, wall, *guide, eps)
    if reference is None:
        return abstain("no_supported_local_axis")

    basis = _basis_for(reference.direction)
    local = (world - reference.point) @ basis.T
    centroids = local.mean(axis=1)
    axial = local[:, :, 2]
    along = centroids[:, 2]
    radial_ok, distance, radius = _radial_support(centroids[:, :2], wall)
    trusted_min, trusted_max = float(axial[wall].min()), float(axial[wall].max())
    padding = min(0.72 * radius, 0.24 * (trusted_max - trusted_min))
    prior_hits = reference.hits[reference.hits < trusted_min]
    later_hits = reference.hits[reference.hits > trusted_max]
    minimum = max(trusted_min - padding, np.max(prior_hits, initial=-np.inf) + eps)
    maximum = min(trusted_max + padding, np.min(later_hits, initial=np.inf) - eps)
    axis_normal = abs(normals @ reference.direction)
    threshold = float(np.clip(np.quantile(axis_normal[wall], 0.90) + 0.13, 0.20, 0.42))
    inward = -np.einsum("ij,ij->i", normals @ basis[:2].T, centroids[:, :2]) / np.maximum(distance, eps)
    eligible = (
        (along >= minimum)
        & (along <= maximum)
        & (axis_normal <= threshold)
        & (inward >= 0.35)
        & radial_ok
        & (distance > eps)
        & (neighbors >= 0).all(axis=1)
        & (areas > 0)
    )
    selected, checked, blocked, visited = _grow(local, centroids, normals, neighbors, wall, eligible, eps)
    work = {"checked": checked, "radialFaceVisits": visited, "radialOcclusionRejected": blocked}
    if selected is None:
        return abstain("growth_budget", **work)
    new = selected & ~wall
    if not new.any():
        return abstain("no_supported_continuation", **work)

    # Check the full length reached by the added triangles, including beyond
    # the initial verified axis segment, against both the leaf and other parts.
    min_center, max_center = float(along[selected].min()), float(along[selected].max())
    start = min(min_center, float(axial[new].min()))
    end = max(max_center, float(axial[new].max()))
    first, last = _axis_triangle_intervals(local, eps)
    if ((first <= end) & (last >= start)).any():
        return abstain("continuation_blocked_in_leaf", **work)
    endpoints = reference.point + np.array((start, end))[:, None] * reference.direction
    audit = _assembly_ray(
        vertices,
        faces,
        SimpleNamespace(size=extent, ids=scope),
        {
            "mouthWorld": endpoints.tolist(),
            "axisWorld": reference.direction.tolist(),
            "axialDepth": end - start,
            "axialEndpointUncertainty": [0.0, 0.0],
        },
    )
    if audit["status"] != "clear":
        return abstain("continuation_occluded", assemblyRay=audit, **work)
    return scope[selected], dict(
        status="extended",
        added=int(new.sum()),
        wallAreaAdded=float(areas[new].sum()),
        originalWallArea=float(areas[wall].sum()),
        radialAgreement=reference.radial_agreement,
        axialNormalAgreement=reference.tangent_deviation,
        axisWorld=reference.direction.tolist(),
        referenceRadius=radius,
        sectorAxisMaxNormal=threshold,
        axialGrowthBound=padding,
        extendedCenterDepth=max_center - min_center,
        assemblyRay=audit,
        **work,
    )
