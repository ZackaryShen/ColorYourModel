"""Suggest intact tube walls and two unambiguous coaxial end rims as one selectable part."""

from collections import Counter
from dataclasses import dataclass
from math import atan2, degrees
from operator import index

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_surface import _face_geometry
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

_MAX_FACES = 250_000
_MAX_NAMED = 128
_MAX_CONTACT_TRIALS = 192
_MAX_TRIANGLES_PER_LEAF = 18_000
_SECTORS = 24
_SECTOR_ANGLES = 2 * np.pi * np.arange(_SECTORS) / _SECTORS
_CIRCLE = np.column_stack((np.cos(_SECTOR_ANGLES), np.sin(_SECTOR_ANGLES)))
# Ratios come from measured bilateral rim contacts. Keep gaps and transverse
# distances relative to the radius of the candidate assembly.
_MIN_ROUNDNESS = 0.86
_MAX_RADIAL_OFFSET = 0.035
_CONTACT_GAP = 0.03
_MIN_CONTACT_SPAN = 0.80


@dataclass(frozen=True)
class _Leaf:
    key: int
    faces: np.ndarray
    points: np.ndarray
    triangles: np.ndarray
    normals: np.ndarray
    areas: np.ndarray
    center: np.ndarray
    axes: np.ndarray


@dataclass(frozen=True)
class _Section:
    center: np.ndarray
    radius: float
    roundness: float
    inner_radius: float
    lo: float
    hi: float

    @property
    def height(self):
        return self.hi - self.lo


def _basis(axis):
    right = np.cross(axis, np.eye(3)[np.argmin(abs(axis))])
    right /= np.linalg.norm(right)
    return np.stack((right, np.cross(axis, right)))


def _section(points, axis, basis):
    xy = points @ basis.T
    center = (xy.min(axis=0) + xy.max(axis=0)) / 2
    sizes = np.ptp((xy - center) @ _CIRCLE.T, axis=0)
    if sizes.max() <= 0:
        return None
    z = points @ axis
    radius = float(np.median(sizes) / 2)
    rho = np.linalg.norm(xy - center, axis=1)
    return _Section(
        center,
        radius,
        float(sizes.min() / sizes.max()),
        float(np.quantile(rho, 0.20)),
        float(z.min()),
        float(z.max()),
    )


def _describe(v, f, labels, wanted):
    normal, area = _face_geometry(v, f)
    ordering = np.argsort(labels, kind="stable")
    sorted_labels = labels[ordering]
    result = []
    bounds = np.searchsorted(sorted_labels, wanted)
    stops = np.searchsorted(sorted_labels, wanted, side="right")
    for key, start, stop in zip(wanted, bounds, stops, strict=True):
        ids = ordering[start:stop]
        if not 6 <= len(ids) <= _MAX_TRIANGLES_PER_LEAF or np.any(area[ids] <= 0):
            continue
        triangles = v[f[ids]]
        weights = area[ids]
        center = np.average(triangles.mean(axis=1), weights=weights, axis=0)
        r = triangles - center
        sums = r.sum(axis=1)
        moment = np.einsum("fki,fkj->fij", r, r) + np.einsum("fi,fj->fij", sums, sums)
        _, axes = np.linalg.eigh(np.average(moment, weights=weights, axis=0))
        result.append(_Leaf(key, f[ids], v[np.unique(f[ids])], triangles, normal[ids], weights, center, axes))
    return result


def _connected_leaf(faces):
    # A disconnected sector, duplicated face, or nonmanifold seam cannot be a whole rim.
    keys = native_edge_keys(faces.ravel(), faces[:, [1, 2, 0]].ravel())
    _, multiplicity = np.unique(keys, return_counts=True)
    a, b = native_manifold_edges(faces)
    if (
        np.any(multiplicity > 2)
        or np.count_nonzero(multiplicity == 2) != len(a)
        or len(np.unique(np.sort(faces, axis=1), axis=0)) != len(faces)
    ):
        return False
    graph = coo_matrix((np.ones(len(a), dtype=bool), (a // 3, b // 3)), shape=(len(faces), len(faces)))
    return connected_components(graph, directed=False, return_labels=False) == 1


def _open_core(leaf, axis, basis, profile):
    # Vertex radii alone miss a solid disk triangulated using only its rim.
    tri = (leaf.triangles[abs(leaf.normals @ axis) >= 0.65] @ basis.T - profile.center) / profile.radius
    if not len(tri):
        return True
    first = tri[:, 1] - tri[:, 0]
    second = tri[:, 2] - tri[:, 0]
    cross = first[:, 0] * second[:, 1] - first[:, 1] * second[:, 0]
    good = abs(cross) > 1.0e-10
    if not good.any():
        return True
    first, second, cross = first[good], second[good], cross[good]
    points = np.vstack((np.zeros((1, 2)), 0.33 * _CIRCLE[::4]))
    relative = points[:, None, :] - tri[good, 0]
    u = (relative[:, :, 0] * second[:, 1] - relative[:, :, 1] * second[:, 0]) / cross
    v = (first[:, 0] * relative[:, :, 1] - first[:, 1] * relative[:, :, 0]) / cross
    return not np.any((u >= -1.0e-8) & (v >= -1.0e-8) & (u + v <= 1 + 1.0e-8))


def _wall_fraction(leaf, axis, basis, profile):
    rho = np.linalg.norm(leaf.triangles @ basis.T - profile.center, axis=2) / profile.radius
    wall = (abs(leaf.normals @ axis) < 0.43) & (np.ptp(rho, axis=1) < 0.18)
    return float(leaf.areas[wall].sum() / leaf.areas.sum())


def _radial_samples(leaf, axis, endpoint, narrow):
    depth = leaf.triangles @ axis
    near = (depth.max(axis=1) >= endpoint - narrow) & (depth.min(axis=1) <= endpoint + narrow)
    triangles = leaf.triangles[near]
    if not len(triangles):
        return np.empty((0, 3))
    xy = np.concatenate(
        (
            triangles.reshape(-1, 3),
            triangles.mean(axis=1),
            (0.5 * (triangles + np.roll(triangles, 1, axis=1))).reshape(-1, 3),
        )
    )
    return np.unique(xy, axis=0)


def _contact(host, rim, axis, basis, center, end, radius, reach):
    first = _radial_samples(host, axis, end, reach)
    second = _radial_samples(rim, axis, end, reach)
    if min(len(first), len(second)) < _SECTORS:
        return 0.0
    angular = []
    for a, b in ((first, second), (second, first)):
        near = cKDTree(b).query(a, workers=1)[0] <= _CONTACT_GAP * radius
        xy = a[near] @ basis.T - center
        theta = np.arctan2(xy[:, 1], xy[:, 0])
        sectors = np.floor(_SECTORS * (theta + np.pi) / (2 * np.pi)).astype(int) % _SECTORS
        angular.append(set(sectors))
    return len(angular[0] & angular[1]) / _SECTORS


def _rim(host, item, axis, basis, tube):
    collar = _section(item.points, axis, basis)
    if collar is None or collar.roundness < _MIN_ROUNDNESS or collar.inner_radius < 0.86 * collar.radius:
        return None
    radius = max(tube.radius, collar.radius)
    if (
        min(tube.radius, collar.radius) < 0.90 * radius
        or np.linalg.norm(tube.center - collar.center) > _MAX_RADIAL_OFFSET * radius
        or not 0.015 <= collar.height / radius <= 0.28
    ):
        return None
    offset = (collar.lo + collar.hi - tube.lo - tube.hi) / 2
    if not 0.37 <= abs(offset) / tube.height <= 0.67:
        return None
    sign = 1 if offset > 0 else -1
    end = tube.hi if sign > 0 else tube.lo
    gap = min(abs(collar.lo - end), abs(collar.hi - end))
    if gap > 0.08 * radius or not _open_core(item, axis, basis, collar):
        return None
    return sign, end, radius, gap, collar.height


def _cameras(axis, basis):
    directions = (basis[0] + 0.60 * axis, basis[1] - 0.60 * axis)
    return [
        {"azimuth": degrees(atan2(d[0], -d[1])), "elevation": degrees(atan2(d[2], np.linalg.norm(d[:2])))}
        for d in directions
    ]


def propose_coaxial_groups(vertices, faces, labels, *, named):
    """Return disjoint optional assembly suggestions without changing native labels.

    Geometry must support one open wall and exactly one attached narrow rim per end.
    Ambiguous attachments produce no suggestion. Review may keep each leaf individually selectable.
    """
    v, f, labels = map(np.asarray, (vertices, faces, labels))
    wanted = tuple(sorted({index(key) for key in named}))
    max_index = np.iinfo(np.uint32).max
    stats = {"named": len(wanted), "considered": 0, "contactTrials": 0, "proposed": 0, "ambiguousHosts": 0}
    if (
        v.ndim != 2
        or v.shape[1] != 3
        or v.dtype.kind not in "fiu"
        or f.ndim != 2
        or f.shape[1] != 3
        or f.dtype.kind not in "iu"
        or len(v) > max_index
        or (f.size and (f.min() < 0 or f.max() >= len(v)))
        or labels.shape != (len(f),)
        or labels.dtype.kind not in "iu"
        or (labels.size and (labels.min() < 0 or labels.max() > max_index))
        or not np.isfinite(v).all()
        or any(not 0 < key <= max_index for key in wanted)
    ):
        raise ValueError("Expected native XYZ vertices, triangle indices and positive named leaf IDs")
    if len(wanted) < 3 or not len(f):
        return [], stats
    if len(f) > _MAX_FACES or len(wanted) > _MAX_NAMED:
        return [], dict(stats, reason="geometry_budget")
    v = v.astype(float, copy=False)
    scale = float(np.linalg.norm(np.ptp(v, axis=0)))
    if not np.isfinite(scale) or scale <= 0:
        return [], dict(stats, reason="degenerate_geometry")
    v = (v - v.min(axis=0)) / scale
    leaves = _describe(v, f, labels, wanted)
    stats["considered"] = len(leaves)
    if len(leaves) < 3:
        return [], stats
    positions = cKDTree(np.stack([leaf.center for leaf in leaves]))
    choices = []
    connected = {}
    by_key = {leaf.key: leaf for leaf in leaves}
    for host in leaves:
        host_options = {}
        for axis in host.axes.T:
            basis = _basis(axis)
            tube = _section(host.points, axis, basis)
            if (
                tube is None
                or tube.roundness < _MIN_ROUNDNESS
                or tube.height < 0.65 * tube.radius
                or tube.inner_radius < 0.86 * tube.radius
                or _wall_fraction(host, axis, basis, tube) < 0.72
                or not _open_core(host, axis, basis, tube)
            ):
                continue
            ends = {-1: [], 1: []}
            neighbors = positions.query_ball_point(host.center, max(tube.height, 1.5 * tube.radius))
            for i in sorted(neighbors):
                item = leaves[i]
                if item.key == host.key:
                    continue
                evidence = _rim(host, item, axis, basis, tube)
                if evidence is None:
                    continue
                stats["contactTrials"] += 1
                if stats["contactTrials"] > _MAX_CONTACT_TRIALS:
                    return [], dict(stats, reason="contact_budget")
                sign, end, radius, gap, thickness = evidence
                reach = max(0.04 * radius, thickness + gap)
                contact = _contact(host, item, axis, basis, tube.center, end, radius, reach)
                if contact >= _MIN_CONTACT_SPAN:
                    ends[sign].append(
                        {"leaf": item.key, "coverage": contact, "endGapOverRadius": gap / radius}
                    )
            if all(len(options) == 1 for options in ends.values()):
                rims = [options[0] for options in ends.values()]
                member_ids = tuple(sorted([host.key, *(rim["leaf"] for rim in rims)]))
                host_options[member_ids] = (axis, basis, tube, rims)
            elif any(len(options) > 1 for options in ends.values()):
                # A secondary axis cannot resolve a valid ring competing on this one.
                host_options.clear()
                stats["ambiguousHosts"] += 1
                break
        if len(host_options) != 1:
            stats["ambiguousHosts"] += int(len(host_options) > 1)
            continue
        members, (axis, basis, tube, rims) = next(iter(host_options.items()))
        for key in members:
            if key not in connected:
                connected[key] = _connected_leaf(by_key[key].faces)
        if not all(connected[key] for key in members):
            continue
        choices.append(
            {
                "members": list(members),
                "method": "paired_coaxial_rims",
                "confidence": 0.90,
                "evidence": {
                    "host": host.key,
                    "axialDirection": axis.tolist(),
                    "wallHeightOverRadius": tube.height / tube.radius,
                    "rims": rims,
                },
                "cameras": _cameras(axis, basis),
            }
        )
    membership = Counter(key for group in choices for key in group["members"])
    accepted = [g for g in choices if all(membership[key] == 1 for key in g["members"])]
    stats["proposed"] = len(accepted)
    return accepted, stats
