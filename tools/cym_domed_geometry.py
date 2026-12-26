"""Optional native selections for small round protrusions on one labeled surface."""

from dataclasses import dataclass
from functools import cached_property
from hashlib import blake2s

import numpy as np
from cym_dome_boundary import dome_boundary_repairs
from cym_dome_topology import (
    DomeTopologyBudget,
    _IndexedFaces,
    compact_topology,
    contracted_levels,
    foreign_seams,
)
from cym_fit_geometry import (
    _basis,
    _camera,
    _components,
    _native_digest,
    _profile_solid,
    _topology,
)
from cym_panel_geometry import _inputs
from cym_patch import native_manifold_edges
from cym_regions import _label
from cym_surface import _face_geometry
from scipy.spatial import ConvexHull, QhullError

_MAX_NATIVE_FACES = 2_000_000
_MAX_VERTICES = 2_700_000
_MAX_PARENT_FACES = 240_000
_MAX_LARGE_PARENT_FACES = 800_000
_MAX_LARGE_SEEDS = 240
_MAX_SEEDS_PER_SCALE = 34
_MAX_OPTIONS = 16
# Below this size, scanning the small mesh costs less than retaining an index.
_MIN_INDEX_FACES = 60_000
# A tiny isolated scope may finish before a cold whole-mesh sort would.
_MIN_COLD_INDEX_PARENT_FACES = 4_096
_CREASE_LEVELS = (52, 48, 43, 39, 35, 32, 29, 26, 23, 20)
_CONCAVITY_LEVELS = (43, 35, 29, 23)


@dataclass
class _Seams:
    inside: np.ndarray
    edges: np.ndarray
    length: np.ndarray
    fold: np.ndarray
    outside_normal: np.ndarray
    outside_label: np.ndarray


@dataclass
class _Scope:
    v: np.ndarray
    f: np.ndarray
    labels: np.ndarray
    ids: np.ndarray
    parent: int
    compact: bool = False
    indexed: _IndexedFaces | None = None

    @cached_property
    def adjacent_diameters(self):
        return {}

    def adjacent_diameter(self, key):
        if key not in self.adjacent_diameters:
            ids = np.unique(self.f[self.labels == key])
            points = self.v[ids]
            self.adjacent_diameters[key] = float(
                2 * np.linalg.norm(points - points.mean(axis=0), axis=1).max()
            )
        return self.adjacent_diameters[key]

    @cached_property
    def outside(self):
        """Indexed manifold connections supply evidence, never selectable faces."""
        if self.indexed is not None:
            return self.indexed.outside(self.v, self.labels, self.ids, self.parent)
        if self.compact:
            return foreign_seams(self.v, self.f, self.labels, self.ids, self.parent)
        a, b = native_manifold_edges(self.f)
        from_a, from_b = self.labels[a // 3] == self.parent, self.labels[b // 3] == self.parent
        cross = from_a != from_b
        a, b = a[cross], b[cross]
        inside = np.where(from_a[cross], a // 3, b // 3)
        outside = np.where(from_a[cross], b // 3, a // 3)
        edge = np.c_[self.f[a // 3, a % 3], self.f[a // 3, (a + 1) % 3]]
        delta = self.v[edge[:, 1]] - self.v[edge[:, 0]]
        length = np.linalg.norm(delta, axis=1)
        left, first_area = _face_geometry(self.v, self.f[a // 3])
        right, second_area = _face_geometry(self.v, self.f[b // 3])
        valid = (length > 0) & (first_area > 0) & (second_area > 0)
        sign = np.einsum("ij,ij->i", np.cross(left[valid], right[valid]), delta[valid]) / length[valid]
        cosine = np.einsum("ij,ij->i", left[valid], right[valid])
        other = np.where(from_a[cross, None], right, left)
        return _Seams(
            np.searchsorted(self.ids, inside[valid]),
            edge[valid],
            length[valid],
            np.degrees(np.arctan2(sign, cosine)),
            other[valid],
            self.labels[outside[valid]],
        )


@dataclass
class _Rim:
    center: np.ndarray
    frame: np.ndarray
    radius: float
    evidence: dict


def _weighted(values, weights, quantile):
    order = np.argsort(values, kind="stable")
    return float(np.interp(quantile * weights.sum(), weights[order].cumsum(), values[order]))


def _basal_rim(scope, mesh, keep, signed):
    cut = keep[mesh.a] != keep[mesh.b]
    lengths = mesh.lengths[cut]
    total = lengths.sum()
    open_length = mesh.open_lengths[keep].sum()
    wholly_scoped_piece = not len(lengths) and bool(open_length > 0)
    if len(lengths) < 5 and not wholly_scoped_piece:
        return None
    edges = mesh.edges[cut]
    neighboring = np.where(keep[mesh.a[cut]], mesh.b[cut], mesh.a[cut])
    normals, folds = mesh.normals[neighboring], signed[cut]
    across = 0.0
    parents = []
    if open_length > 0.007 * total:
        outside = scope.outside
        match = keep[outside.inside]
        across = float(outside.length[match].sum())
        if across > 0.39 * total and not wholly_scoped_piece:
            return None
        if across <= 0 or open_length - across > 0.025 * (total + across):
            return None
        edges = np.vstack((edges, outside.edges[match]))
        lengths = np.r_[lengths, outside.length[match]]
        normals = np.vstack((normals, outside.outside_normal[match]))
        folds = np.r_[folds, outside.fold[match]]
        total += across
        parents = [int(label) for label in np.unique(outside.outside_label[match])]
    points, links, degree = np.unique(edges, return_inverse=True, return_counts=True)
    links = links.reshape(-1, 2)
    if np.any(degree % 2):
        return None
    branch = float(lengths[(degree[links] > 2).any(axis=1)].sum() / total)
    contours = _components(len(points), *links.T)
    length_by_loop = np.bincount(contours[links[:, 0]], weights=lengths)
    closure = float(length_by_loop.max() / total)
    if closure < 0.84 or branch > 0.25:
        return None
    steep_concave = float(lengths[folds < -19.0].sum() / total)
    convex_gap = float(lengths[folds > 18.0].sum() / total)
    if steep_concave < 0.52 or convex_gap > 0.37:
        return None
    if wholly_scoped_piece and (len(parents) != 1 or branch > 0 or closure < 0.98 or steep_concave < 0.78):
        return None

    xyz = scope.v[edges]
    mids = xyz.mean(axis=1)
    center = np.average(mids, axis=0, weights=lengths)
    m = mids - center
    end = (xyz[:, 1] - xyz[:, 0]) * 0.5
    covariance = ((m * lengths[:, None]).T @ m + (end * lengths[:, None]).T @ end / 3) / total
    _, frame = np.linalg.eigh(covariance)
    normal = frame[:, 0]
    rise = np.average((mesh.centers[keep] - center) @ normal, weights=mesh.area[keep])
    if rise < 0:
        normal = -normal
    frame = _basis(normal)
    points = (scope.v[points] - center) @ frame
    try:
        footprint = ConvexHull(points[:, :2])
    except QhullError:
        return None
    radius = float(np.sqrt(footprint.volume / np.pi))
    diameter = mesh.size
    if wholly_scoped_piece:
        # The enclosing label can be a catch-all spanning remote objects.
        # The base already has a single, verified native backing surface.
        diameter = min(diameter, scope.adjacent_diameter(parents[0]))
    if not 0.0036 * diameter <= radius <= 0.079 * diameter:
        return None
    circle = float(4.0 * np.pi * footprint.volume / footprint.area**2)
    radii = np.linalg.norm(points[footprint.vertices, :2], axis=1) / radius
    low, high = np.quantile(radii, (0.08, 0.92))
    warp = float(np.ptp(points[:, 2]) / radius)
    around = float(np.average(normals @ normal, weights=lengths))
    # A circular cap can be clipped by an existing label boundary. Keep
    # the compactness threshold above that of a square projected contour.
    if circle < 0.82 or low < 0.70 or high > 1.35 or warp > 1.05 or around < 0.39:
        return None
    evidence = {
        "apertureWidthWorld": 2.0 * radius,
        "nativeRimEdges": len(edges),
        "mainLoopFraction": closure,
        "branchRimFraction": branch,
        "concaveRimFraction": steep_concave,
        "circularity": circle,
        "normalizedRimDepth": warp,
        "rimHostNormalAgreement": around,
        "otherParentContactFraction": float(across / total),
        "entireBaseBordersAdjacentParent": wholly_scoped_piece,
        "adjacentParents": parents,
    }
    return _Rim(center, frame, radius, evidence)


def _sphere(points, normals, weights, radius):
    # Fit the common origin of the oriented normals. This separates a
    # round convex cap from an inward pocket with similar outline.
    projection = (normals * weights[:, None]).T @ normals / weights.sum()
    matrix = np.eye(3) - projection
    if np.linalg.eigvalsh(matrix)[0] < 0.010:
        return None
    relative = points - normals * np.einsum("ij,ij->i", points, normals)[:, None]
    center = np.linalg.solve(matrix, np.average(relative, axis=0, weights=weights))
    delta = points - center
    along = np.einsum("ij,ij->i", delta, normals)
    signed_radius = float(np.average(along, weights=weights))
    if not 0.55 * radius < signed_radius < 3.25 * radius:
        return None
    error = np.linalg.norm(delta - signed_radius * normals, axis=1) / radius
    mean = float(np.average(error, weights=weights))
    percentile = _weighted(error, weights, 0.85)
    if mean > 0.225 or percentile > 0.42:
        return None
    return center, signed_radius, mean, percentile


def _radial_button(points, normal, weights, rim, peak):
    if rim.evidence["normalizedRimDepth"] > 0.45 or rim.evidence["concaveRimFraction"] < 0.66:
        return None
    xy = points[:, :2]
    r = np.linalg.norm(xy, axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        outward = np.divide(np.sum(normal[:, :2] * xy, axis=1), r, out=np.zeros_like(r), where=r > 0)
    side = (r > 0.63 * rim.radius) & (outward > 0.70) & (normal[:, 2] < 0.72) & (normal[:, 2] > -0.21)
    top = (normal[:, 2] > 0.88) & (points[:, 2] > 0.52 * peak)
    wall, crown = float(weights[side].sum() / weights.sum()), float(weights[top].sum() / weights.sum())
    sector = np.floor((np.arctan2(xy[:, 1], xy[:, 0]) % (2 * np.pi)) * 8 / (2 * np.pi)).astype(int)
    coverage = np.count_nonzero(np.bincount(sector[side], weights=weights[side], minlength=8)) / 8
    if wall < 0.16 or crown < 0.22 or coverage < 0.75 or peak > 0.90 * rim.radius:
        return None
    return {"radialWallAreaFraction": wall, "topAreaFraction": crown, "radialWallSectors": coverage}


def _dome(scope, mesh, keep, signed):
    rim = _basal_rim(scope, mesh, keep, signed)
    if rim is None:
        return None
    axis = rim.frame[:, 2]
    nodes = (mesh.triangles[keep].reshape(-1, 3) - rim.center) @ rim.frame
    centers = (mesh.centers[keep] - rim.center) @ rim.frame
    weights = mesh.area[keep]
    directions = mesh.normals[keep] @ rim.frame
    peak = float(np.max(nodes[:, 2]))
    high = _weighted(centers[:, 2], weights, 0.78)
    signed_extension = nodes[:, 2].min()
    direction = float(np.average(directions[:, 2], weights=weights))
    broad = _weighted(np.linalg.norm(centers[:, :2], axis=1), weights, 0.90)
    if (
        not 0.16 * rim.radius <= peak <= 1.38 * rim.radius
        or high < 0.12 * rim.radius
        or signed_extension < -0.48 * rim.radius
        or direction < 0.28
        or broad > 1.23 * rim.radius
    ):
        return None
    sphere = _sphere(centers, directions, weights, rim.radius)
    evidence = {
        **rim.evidence,
        "heightWorld": peak,
        "heightToRadius": peak / rim.radius,
        "capNormalAgreement": direction,
        "nativeRimClosed": True,
    }
    if sphere is not None:
        center, radius, error, p85 = sphere
        evidence.update(
            surfaceModel="sphericalCap",
            sphereCenterWorld=(rim.center + rim.frame @ center).tolist(),
            sphereRadiusWorld=radius,
            sphereNormalResidual=error,
            sphereResidualP85=p85,
        )
        fit_score = 1.0 - error
    else:
        button = _radial_button(centers, directions, weights, rim, peak)
        if button is None:
            return None
        evidence.update(button, surfaceModel="circularRaisedHead")
        fit_score = 0.81

    center = rim.center + axis * high
    zoom = float(np.clip(0.17 * mesh.size / rim.radius, 1.0, 3.8))
    ids = scope.ids[keep]
    profile = _profile_solid(nodes, 2.0 * rim.radius)
    guard = 0.033 * rim.radius
    shape = {
        "kind": "profile_extrusion",
        "originWorld": rim.center.tolist(),
        "basisWorld": rim.frame.tolist(),
        "profile": profile,
        "bounds": [float(signed_extension - guard), peak + guard],
    }
    score = (
        0.36 * evidence["concaveRimFraction"]
        + 0.27 * fit_score
        + 0.19 * evidence["circularity"]
        + 0.12 * evidence["rimHostNormalAgreement"]
        + 0.06 * evidence["mainLoopFraction"]
    )
    cameras = [_camera(axis, zoom, center), _camera(axis + 0.82 * rim.frame[:, 0], zoom, center)]
    facts = {
        "parent": scope.parent,
        "method": "domed_detail",
        "family": "domed_detail",
        "area": float(weights.sum()),
        "normalWorld": axis.tolist(),
        "centerWorld": center.tolist(),
        "cameraHint": {"targetWorld": center.tolist(), "viewDirectionWorld": axis.tolist()},
        "cameras": cameras,
        "geometryScore": float(score),
        "faceCount": len(ids),
        "evidence": evidence,
        "constraint": shape,
        "nativeDigest": _native_digest(ids, scope.f[ids]),
    }
    return ids, facts


def _seed_shape(size, perimeter, support):
    return (size >= 9) & (perimeter > 0) & (support >= 0.35 * perimeter)


def _admitted_regions(possible, mass, perimeter, support, low, high):
    eligible = np.flatnonzero(possible & (mass >= low) & (mass <= high) & (mass > 0.021 * perimeter**2))
    priorities = support[eligible] / perimeter[eligible]
    order = np.lexsort((-mass[eligible], -priorities))[:_MAX_SEEDS_PER_SCALE]
    return eligible[order]


def _competitive_seeds(mesh, signed, *, large=False):
    area = mesh.area.sum()
    low, high = 0.000055 * area, 0.041 * area
    # Prior labels can already surround the entire feature at its native
    # crease. That small component is a seed, provided its real neighbors
    # account for the closed rim when _basal_rim verifies it.
    component_mass = np.bincount(mesh.shell, weights=mesh.area)
    component_count = np.bincount(mesh.shell)
    component_open = np.bincount(mesh.shell, weights=mesh.open_lengths)
    independent = np.flatnonzero(
        (component_mass >= low)
        & (component_mass <= high)
        & (component_count >= 9)
        & (component_open > 0)
        & (component_mass > 0.021 * component_open**2)
    )
    order = np.argsort(-component_mass[independent], kind="stable")[:_MAX_SEEDS_PER_SCALE]
    yield from (mesh.shell == part for part in independent[order])
    for levels, angle in ((_CREASE_LEVELS, np.abs(signed)), (_CONCAVITY_LEVELS, -signed)):
        if large:
            for components, mass, possible, perimeter, support in contracted_levels(
                mesh, signed, levels, angle, high, _seed_shape
            ):
                yield from (
                    components == key
                    for key in _admitted_regions(possible, mass, perimeter, support, low, high)
                )
            continue
        for threshold in levels:
            edges = angle <= threshold
            components = _components(len(mesh.faces), mesh.a[edges], mesh.b[edges])
            left, right = components[mesh.a], components[mesh.b]
            cut = left != right
            adjacency = np.r_[left[cut], right[cut]]
            length = mesh.lengths[cut]
            size = np.bincount(components)
            perimeter = np.bincount(adjacency, weights=np.tile(length, 2), minlength=len(size))
            support = np.bincount(
                adjacency, weights=np.tile(length * (signed[cut] < -19.0), 2), minlength=len(size)
            )
            mass = np.bincount(components, weights=mesh.area)
            possible = _seed_shape(size, perimeter, support)
            yield from (
                components == key for key in _admitted_regions(possible, mass, perimeter, support, low, high)
            )


def _repeat_counts(rows):
    for _, facts in rows:
        anchor = np.asarray(facts["centerWorld"])
        direction = np.asarray(facts["normalWorld"])
        width = facts["evidence"]["apertureWidthWorld"]
        height = facts["evidence"]["heightToRadius"]
        peers = 0
        for _, other in rows:
            if (
                np.linalg.norm(anchor - other["centerWorld"]) >= 0.88 * width
                and 0.73 <= other["evidence"]["apertureWidthWorld"] / width <= 1.37
                and abs(other["evidence"]["heightToRadius"] - height) <= 0.41
                and direction @ other["normalWorld"] >= 0.62
            ):
                peers += 1
        facts["evidence"]["similarlyShapedNeighbors"] = peers


def propose_domed_candidates(
    vertices, faces, labels, *, parent, repair_boundaries=False, topology_index=None
):
    """Find raised caps and optionally reuse a scene's native-edge index."""
    parent = _label(parent)
    if not parent:
        raise ValueError("Choose a positive parent for domed detail")
    if len(faces) > _MAX_NATIVE_FACES or len(vertices) > _MAX_VERTICES:
        return [], {"status": "native_face_budget"}
    v, f, labels, _ = _inputs(vertices, faces, labels, parent)
    own = labels == parent
    count = int(own.sum())
    if not 22 <= count <= _MAX_LARGE_PARENT_FACES:
        return [], {"status": "parent_face_budget_or_empty", "activeFaces": count}
    large = count > _MAX_PARENT_FACES
    ids = np.flatnonzero(own).astype(np.uint32)
    indexed = None
    if topology_index is not None and len(f) >= _MIN_INDEX_FACES and count < len(f):
        indexed = topology_index.for_faces(f, build=count >= _MIN_COLD_INDEX_PARENT_FACES)
    scope = _Scope(v, f, labels, ids, parent, compact=large, indexed=indexed)
    if indexed is not None:
        mesh = compact_topology(v, f, own, indexed=indexed)
    else:
        mesh = (compact_topology if large else _topology)(v, f, own)
    if mesh.area.sum() <= 0:
        return [], {"status": "no_positive_area", "activeFaces": count}
    center = np.average(mesh.centers, weights=mesh.area, axis=0)
    mesh.size = float(2 * np.linalg.norm(v[np.unique(mesh.faces)] - center, axis=1).max())
    angle = np.degrees(np.arctan2(mesh.folds, mesh.cosine))
    candidates, seen = [], set()
    try:
        for keep in _competitive_seeds(mesh, angle, large=large):
            token = blake2s(np.packbits(keep).data, digest_size=12).digest()
            if token in seen:
                continue
            if large and len(seen) >= _MAX_LARGE_SEEDS:
                return [], {
                    "status": "large_verification_budget",
                    "activeFaces": count,
                    "distinctSeeds": len(seen),
                }
            seen.add(token)
            found = _dome(scope, mesh, keep, angle)
            if found is not None:
                candidates.append(found)
    except DomeTopologyBudget:
        return [], {"status": "large_topology_budget", "activeFaces": count}
    ranked, removed = [], 0
    for native, facts in sorted(candidates, key=lambda row: (-row[1]["geometryScore"], int(row[0][0]))):
        if any(
            np.intersect1d(native, old, assume_unique=True).size >= 0.48 * min(len(native), len(old))
            for old, _ in ranked
        ):
            removed += 1
            continue
        ranked.append((native, facts))
        if len(ranked) >= _MAX_OPTIONS:
            break
    if repair_boundaries:
        for index, (native, facts) in enumerate(ranked):
            keep = np.zeros(len(ids), dtype=bool)
            keep[np.searchsorted(ids, native)] = True
            filled, trimmed = dome_boundary_repairs(mesh, keep, facts)
            if not len(filled) and not len(trimmed):
                continue
            keep[filled] = True
            keep[trimmed] = False
            repaired = _dome(scope, mesh, keep, angle)
            if repaired is not None:
                repaired[1]["evidence"]["boundaryRepair"] = {
                    "filledInteriorTriangles": len(filled),
                    "trimmedNeedleTriangles": len(trimmed),
                }
                ranked[index] = repaired
    _repeat_counts(ranked)
    for rank, (_, facts) in enumerate(ranked, 1):
        facts["id"] = rank
    return ranked, {
        "status": "ok",
        "activeFaces": count,
        "distinctSeeds": len(seen),
        "candidates": len(ranked),
        "overlappingAlternatives": removed,
    }


def validate_domed_constraint(vertices, faces, ids, facts):
    """Compile the bounded OpenSCAD volume and check only the regenerated native mask."""
    from cym_fit_geometry import validate_fit_constraint

    if facts.get("method") != "domed_detail":
        raise ValueError("Expected a regenerated domed-detail selection")
    shape = facts["constraint"]
    certified = {
        **facts,
        "centerWorld": shape["originWorld"],
        "width": facts["evidence"]["apertureWidthWorld"],
    }
    return validate_fit_constraint(vertices, faces, ids, certified)
