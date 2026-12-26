"""Suggest optional groups of existing labels from the native white mesh."""

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from math import asin, atan2, degrees

import numpy as np
from cym_coaxial_groups import propose_coaxial_groups
from cym_patch import native_manifold_edges
from cym_regions import _label
from cym_surface import _face_geometry
from cym_views import _camera, _rasterize
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

_MAX_FACES = 250_000
_MAX_NAMED = 128
_MAX_STACK_CONTEXT_FACES = 120_000
_MAX_STACK_VISIBILITY_TRIALS = 8


@dataclass(frozen=True)
class _Leaf:
    key: int
    area: float
    center: np.ndarray
    spans: np.ndarray
    axes: np.ndarray
    normal: np.ndarray
    vertices: np.ndarray
    owner: int


def _describe(vertices, faces, labels, named):
    normals, area2 = _face_geometry(vertices, faces)
    total = float(area2.sum())
    if total <= 0:
        return {}, {}, {}, 0.0
    left_slot, right_slot = native_manifold_edges(faces)
    left, right = left_slot // 3, right_slot // 3
    connected = (area2[left] > 0) & (area2[right] > 0)
    graph = coo_matrix(
        (np.ones(np.count_nonzero(connected), np.uint8), (left[connected], right[connected])),
        shape=(len(faces), len(faces)),
    ).tocsr()
    _, components = connected_components(graph, directed=False)

    order = np.argsort(labels, kind="stable")
    sorted_labels = labels[order]
    leaves = {}
    for key in named:
        start = np.searchsorted(sorted_labels, key, side="left")
        stop = np.searchsorted(sorted_labels, key, side="right")
        ids = order[start:stop]
        ids = ids[area2[ids] > 0]
        weights = area2[ids]
        mass = float(weights.sum())
        if mass <= 0:
            continue
        indexed = faces[ids]
        triangles = vertices[indexed]
        center = np.average(triangles.mean(axis=1), weights=weights, axis=0)
        offsets = triangles - center
        # The second moment of a uniformly filled triangle is exact, regardless
        # of tessellation and of triangle or vertex order.
        means = offsets.mean(axis=1)
        offsets = offsets.reshape(-1, 3)
        moment = (offsets * np.repeat(weights, 3)[:, None]).T @ offsets / 12
        eigenvalues, axes = np.linalg.eigh((moment + 0.75 * (means * weights[:, None]).T @ means) / mass)
        spans = np.sqrt(np.maximum(0.0, eigenvalues))
        normal = np.average(normals[ids], weights=weights, axis=0)
        owners, owner_index = np.unique(components[ids], return_inverse=True)
        component_mass = np.bincount(owner_index, weights=weights)
        winner = int(component_mass.argmax())
        if component_mass[winner] < 0.96 * mass:
            continue
        leaf_vertices = vertices[np.unique(indexed)]
        leaves[key] = _Leaf(key, mass, center, spans, axes, normal, leaf_vertices, int(owners[winner]))

    contact = defaultdict(dict)
    if len(leaves) < 2:
        return leaves, contact, {}, total
    boundary = connected & (labels[left] != labels[right])
    slot = left_slot[boundary]
    first, second = labels[left[boundary]], labels[right[boundary]]
    endpoints = faces[slot // 3, slot % 3], faces[slot // 3, (slot + 1) % 3]
    lengths = np.linalg.norm(vertices[endpoints[0]] - vertices[endpoints[1]], axis=1)
    codes = (np.minimum(first, second).astype(np.uint64) << 32) | np.maximum(first, second).astype(np.uint64)
    unique, inverse = np.unique(codes, return_inverse=True)
    shared_lengths = np.bincount(inverse, weights=lengths)
    perimeter = defaultdict(float)
    for code, length in zip(unique.tolist(), shared_lengths.tolist()):
        a, b = code >> 32, code & 0xFFFFFFFF
        if a in leaves:
            contact[a][b] = length
            perimeter[a] += length
        if b in leaves:
            contact[b][a] = length
            perimeter[b] += length

    # An open, inconsistent, degenerate or non-manifold edge cannot support a join.
    used = np.zeros(3 * len(faces), bool)
    used[left_slot[connected]] = True
    used[right_slot[connected]] = True
    unmatched = np.flatnonzero((~used) & np.repeat(area2 > 0, 3))
    if len(unmatched):
        f = faces[unmatched // 3]
        i = np.arange(len(unmatched))
        lengths = np.linalg.norm(vertices[f[i, unmatched % 3]] - vertices[f[i, (unmatched + 1) % 3]], axis=1)
        keys, inverse = np.unique(labels[unmatched // 3], return_inverse=True)
        for key, length in zip(keys.tolist(), np.bincount(inverse, weights=lengths).tolist()):
            perimeter[key] += length
    return leaves, contact, perimeter, total


def _planar(leaf):
    return leaf.spans[0] <= 0.12 * leaf.spans[1] and np.linalg.norm(leaf.normal) >= 0.78


def _similar(a, b):
    ratio = a.area / b.area
    shape = a.spans[1:] / np.maximum(b.spans[1:], 1.0e-12)
    return 0.67 <= ratio <= 1.5 and np.min(shape) >= 0.73 and np.max(shape) <= 1.37


def _camera_directions(axis, transverse, *, full=False):
    if np.linalg.norm(transverse) < 1.0e-12:
        return []
    transverse = transverse / np.linalg.norm(transverse)
    side = np.cross(axis, transverse)
    if np.linalg.norm(side) < 1.0e-12:
        return []
    side /= np.linalg.norm(side)
    directions = (transverse + 0.55 * axis, side - 0.55 * axis)
    if full:
        directions += (-transverse + 0.55 * axis, -side - 0.55 * axis)
    return [
        {
            "azimuth": degrees(atan2(d[0], -d[1])),
            "elevation": degrees(asin(np.clip(d[2] / np.linalg.norm(d), -1.0, 1.0))),
        }
        for d in directions
    ]


def _radial_ring(group, host):
    centers = np.array([leaf.center for leaf in group])
    center = centers.mean(axis=0)
    points = centers - center
    _, basis = np.linalg.eigh(points.T @ points)
    axis = basis[:, 0]
    planar = points @ basis[:, 1:]
    radii = np.linalg.norm(planar, axis=1)
    radius = float(np.median(radii))
    if radius <= 0 or np.ptp(points @ axis) > 0.19 * radius or np.ptp(radii) > 0.31 * radius:
        return None
    angles = np.sort(np.arctan2(planar[:, 1], planar[:, 0]))
    gaps = np.diff(np.r_[angles, angles[0] + 2 * np.pi])
    pitch = 2 * np.pi / len(group)
    gap_error = float(np.max(abs(gaps - pitch)) / pitch)
    if gap_error > 0.30:
        return None
    normal = np.array([leaf.normal for leaf in group]) @ basis[:, 1:]
    radial = np.einsum("ij,ij->i", normal, planar) / np.maximum(
        np.linalg.norm(normal, axis=1) * radii, 1.0e-12
    )
    if np.min(abs(radial)) < 0.89 or abs(np.mean(np.sign(radial))) < 0.99:
        return None
    offset = float(np.linalg.norm((host.center - center) @ basis[:, 1:]) / radius)
    if offset > 0.34:
        return None
    return (
        center,
        axis,
        radius,
        {
            "maxGapError": gap_error,
            "hostAxisOffset": offset,
            "radialNormalAgreement": float(np.min(abs(radial))),
        },
    )


def _rings(leaves, contact, perimeter, total):
    rows = []
    for host in leaves.values():
        pool = [
            leaf
            for key, joint in contact[host.key].items()
            if (leaf := leaves.get(key)) is not None
            and 0.003 * total <= leaf.area <= 0.75 * host.area
            and joint >= 0.15 * perimeter[key]
            and joint >= 0.45 * np.sqrt(leaf.area)
            and _planar(leaf)
        ]
        if not 3 <= len(pool) <= 16:
            continue
        visited = set()
        for anchor in pool:
            group = [anchor]
            for leaf in sorted(pool, key=lambda row: abs(np.log(row.area / anchor.area))):
                if leaf is not anchor and all(_similar(leaf, peer) for peer in group):
                    group.append(leaf)
            members = tuple(sorted(leaf.key for leaf in group))
            if not 3 <= len(group) <= 10 or members in visited:
                continue
            visited.add(members)
            ring = _radial_ring(group, host)
            if ring is None:
                continue
            center, axis, radius, evidence = ring
            panel_area = sum(leaf.area for leaf in group)
            depth = np.concatenate([(leaf.vertices - center) @ axis for leaf in group])
            lo, hi = depth.min(), depth.max()
            host_depth = (host.vertices - center) @ axis
            frame_inside = np.mean((host_depth >= lo - 0.28 * radius) & (host_depth <= hi + 0.28 * radius))
            caps = []
            if (
                frame_inside >= 0.83
                and host.area <= 2.1 * panel_area
                and panel_area + host.area <= 0.62 * total
            ):
                members = (*members, host.key)
                method = "planar_assembly_enclosure"
                for key, joint in contact[host.key].items():
                    cap = leaves.get(key)
                    if (
                        cap is None
                        or key in members
                        or joint < 0.16 * perimeter[host.key]
                        or joint < 0.70 * perimeter[key]
                    ):
                        continue
                    if (
                        cap.spans[0] > 0.33 * cap.spans[1]
                        or abs(cap.axes[:, 0] @ axis) < 0.95
                        or cap.area > 3.1 * panel_area
                        or panel_area + host.area + cap.area > 0.58 * total
                    ):
                        continue
                    delta = cap.center - center
                    level = delta @ axis
                    distance = min(abs(level - lo), abs(level - hi))
                    if np.linalg.norm(delta - level * axis) <= 0.32 * radius and distance <= 0.66 * radius:
                        caps.append((float(distance / radius), key))
                caps.sort()
                if caps and (len(caps) == 1 or caps[1][0] >= caps[0][0] + 0.10):
                    members = (*members, caps[0][1])
                    evidence["cap"] = caps[0][1]
                evidence["frame"] = host.key
            elif panel_area <= 0.74 * total:
                method = "radial_planar_ring"
            else:
                continue
            transverse = group[0].center - center
            transverse -= (transverse @ axis) * axis
            evidence.update(host=host.key, panels=sorted(leaf.key for leaf in group), axis=axis.tolist())
            rows.append(
                {
                    "members": sorted(members),
                    "method": method,
                    "evidence": evidence,
                    "cameras": _camera_directions(axis, transverse, full=True),
                    "confidence": 0.98 if "frame" in evidence else 0.95,
                }
            )
    return rows


def _bounds(a, b, axis):
    def projected(leaf):
        return (leaf.axes * leaf.spans**2) @ leaf.axes.T

    plane = np.eye(3) - np.outer(axis, axis)
    _, basis = np.linalg.eigh(plane @ (projected(a) + projected(b)) @ plane)
    right = basis[:, -1]
    up = np.cross(axis, right)
    basis = np.column_stack((right, up, axis))
    x, y = (a.vertices - a.center) @ basis, (b.vertices - a.center) @ basis
    minima = np.array([x.min(axis=0), y.min(axis=0)])
    maxima = np.array([x.max(axis=0), y.max(axis=0)])
    sizes = maxima - minima
    cross = np.maximum(0.0, maxima.min(axis=0) - minima.max(axis=0))
    footprint = sizes[:, 0] * sizes[:, 1]
    axial_width = sizes[:, 2].min()
    axial_overlap = cross[2] / axial_width if axial_width > 1.0e-8 * sizes[:, :2].max() else 0.0
    return {
        "smallCover": float(cross[0] * cross[1] / max(footprint.min(), 1.0e-30)),
        "crossBalance": float(footprint.min() / max(footprint.max(), 1.0e-30)),
        "transverseSize": float(sizes[:, :2].min()),
        "axialOverlap": float(axial_overlap),
        "axialGap": float(max(0.0, minima[:, 2].max() - maxima[:, 2].min())),
    }, right


def _native_join(a, b, axis, joint, perimeter, total):
    fractions = [joint / perimeter[leaf.key] for leaf in (a, b)]
    if min(fractions) < 0.42 or max(fractions) < 0.86 or min(a.area, b.area) < 0.006 * total:
        return None
    if a.area + b.area > 0.74 * total:
        return None
    bounds, transverse = _bounds(a, b, axis)
    thin = [leaf.spans[0] / max(leaf.spans[1], 1.0e-30) for leaf in (a, b)]
    alignment = [float(abs(leaf.axes[:, 0] @ axis)) for leaf in (a, b)]
    evidence = dict(bounds, interfaceRatios=fractions, thinness=thin, shortAxisAlignment=alignment)
    if (
        min(alignment) >= 0.94
        and min(thin) <= 0.085
        and 0.15 <= max(thin) <= 0.62
        and bounds["crossBalance"] >= 0.85
        and bounds["smallCover"] >= 0.92
        and bounds["axialOverlap"] >= 0.73
        and min(fractions) >= 0.49
    ):
        method, confidence = "native_shell_skin", 0.92
    else:
        cap = int(thin[1] < thin[0])
        cap_leaf = (a, b)[cap]
        if (
            thin[cap] > 0.43
            or cap_leaf.spans[1] < 0.86 * cap_leaf.spans[-1]
            or alignment[cap] < 0.96
            or alignment[1 - cap] > 0.35
            or fractions[cap] < 0.90
            or not 0.45 <= bounds["crossBalance"] <= 0.81
            or bounds["smallCover"] < 0.90
            or bounds["axialOverlap"] > 0.42
        ):
            return None
        method, confidence = "native_axial_cap", 0.91
        evidence.update(cap=cap_leaf.key, axis=axis.tolist(), transverse=transverse.tolist())
    return {
        "members": sorted((a.key, b.key)),
        "method": method,
        "confidence": confidence,
        "evidence": evidence,
        "cameras": _camera_directions(axis, transverse),
    }


def _stack(a, b, axis, total):
    # Independent solid leaves need the same geometric axis and close surfaces.
    if a.area + b.area > 0.55 * total:
        return None
    align_a, align_b = abs(a.axes.T @ axis), abs(b.axes.T @ axis)
    shape_a, shape_b = int(align_a.argmax()), int(align_b.argmax())
    isotropic_a, isotropic_b = a.spans[0] > 0.82 * a.spans[-1], b.spans[0] > 0.82 * b.spans[-1]
    if (
        (isotropic_a and isotropic_b)
        or align_a[shape_a] < (0.78 if isotropic_a else 0.91)
        or align_b[shape_b] < (0.78 if isotropic_b else 0.91)
    ):
        return None
    planar = _planar(a) and _planar(b) and align_a[0] > 0.96 and align_b[0] > 0.96
    if not planar:
        side_a, side_b = np.delete(a.spans, shape_a), np.delete(b.spans, shape_b)
        if side_a[0] < 0.67 * side_a[1] or side_b[0] < 0.67 * side_b[1]:
            return None
    bounds, transverse = _bounds(a, b, axis)
    size = bounds["transverseSize"]
    if (
        bounds["smallCover"] < 0.93
        or not 0.24 <= bounds["crossBalance"] <= 0.68
        or size < 0.003
        or bounds["axialGap"] > 0.12 * size
        or bounds["axialOverlap"] > 0.27
    ):
        return None
    # Evaluate both directions to avoid matching an isolated outlier vertex.
    fractions = []
    for first, second in ((a, b), (b, a)):
        distance, _ = cKDTree(first.vertices).query(second.vertices)
        fractions.append(float(np.quantile(distance, 0.05) / size))
    if max(fractions) > 0.17:
        return None
    confidence = 0.69 + 0.11 * bounds["smallCover"] + 0.05 * bounds["crossBalance"] - 0.35 * max(fractions)
    return {
        "members": sorted((a.key, b.key)),
        "method": "aligned_native_stack",
        "confidence": confidence,
        "evidence": dict(bounds, contactGapFractions=fractions, matchingPlanarSkins=bool(planar)),
        "cameras": _camera_directions(axis, transverse, full=True),
    }


def _exclusive(rows):
    ranks = defaultdict(list)
    for row in rows:
        for key in row["members"]:
            ranks[key].append(row["confidence"])
    second_best = {key: sorted(values)[-2] for key, values in ranks.items() if len(values) > 1}
    return [
        row
        for row in rows
        if all(row["confidence"] >= second_best.get(key, 0.0) + 0.025 for key in row["members"])
    ]


def _crop_screen(vertices, selected_points, basis, *, stretch=False):
    screen = vertices @ basis
    projected = selected_points @ basis[:, :2]
    low, high = projected.min(axis=0), projected.max(axis=0)
    width = high - low
    if np.min(width) <= 1.0e-12:
        return None
    scale = 68 / (width if stretch else width.max())
    screen[:, :2] = (screen[:, :2] - (low + high) / 2) * scale + 40
    return screen.astype(np.float32)


def _cap_coverage(vertices, faces, labels, row, cap):
    evidence = row["evidence"]
    axis = np.array(evidence.pop("axis"))
    transverse = np.array(evidence.pop("transverse"))
    basis = np.column_stack((transverse, np.cross(axis, transverse), axis))
    screen = _crop_screen(vertices, cap.vertices, basis, stretch=True)
    if screen is None:
        return 0.0
    selected = np.flatnonzero(labels == cap.key).astype(np.int32)
    raster, _ = _rasterize(screen, faces, selected, None, viewport=(80, 80))
    yy, xx = np.ogrid[:80, :80]
    core = (xx + 0.5 - 40) ** 2 + (yy + 0.5 - 40) ** 2 < 19**2
    return float(np.mean(raster[core] >= 0))


def _stack_visible(vertices, faces, labels, leaves, row):
    selected = np.concatenate([leaves[key].vertices for key in row["members"]])
    face_ids = np.arange(len(faces), dtype=np.int32)
    views = []
    for camera in row["cameras"]:
        basis = _camera(camera["azimuth"], camera["elevation"]).T
        screen = _crop_screen(vertices, selected, basis)
        if screen is None:
            continue
        raster, _ = _rasterize(screen, faces, face_ids, None, viewport=(80, 80))
        seen_labels = labels[raster[raster >= 0]]
        visible = [int(np.count_nonzero(seen_labels == key)) for key in row["members"]]
        if min(visible) >= 16:
            views.append((camera, visible))
    if not views:
        return False
    views.sort(key=lambda item: -min(item[1]))
    row["cameras"] = [camera for camera, _ in views]
    row["evidence"]["visiblePixels"] = [visible for _, visible in views]
    return True


def propose_assembly_groups(vertices, faces, labels, *, named):
    """Return disjoint optional groups and counts without changing native inputs.

    `named` is an iterable of current numeric named-leaf IDs. Camera suggestions
    are orthographic azimuth/elevation degrees in the `cym_views` convention.
    Evidence distances are fractions of the native mesh bounding diagonal.
    """
    vertices, faces, labels = np.asarray(vertices), np.asarray(faces), np.asarray(labels)
    named = sorted({_label(key) for key in named})
    stats = {
        "faces": len(faces),
        "named": len(named),
        "considered": 0,
        "pairTrials": 0,
        "proposed": 0,
        "hiddenStacks": 0,
        "skippedStackVisibility": 0,
    }
    if len(faces) == 0 or len(named) < 2:
        return [], dict(stats, reason="too_few_faces_or_labels")
    if len(faces) > _MAX_FACES or len(named) > _MAX_NAMED:
        return [], dict(stats, reason="geometry_budget")
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or len(vertices) > np.iinfo(np.uint32).max
        or vertices.dtype.kind not in "fiu"
        or faces.ndim != 2
        or faces.shape[1] != 3
        or faces.dtype.kind not in "iu"
        or faces.min() < 0
        or faces.max() >= len(vertices)
        or labels.shape != (len(faces),)
        or labels.dtype.kind not in "iu"
        or labels.min() < 0
        or labels.max() > np.iinfo(np.uint32).max
        or not np.isfinite(vertices).all()
    ):
        raise ValueError("Expected valid native vertices, triangles and uint32 labels")
    vertices = vertices.astype(float)
    origin = vertices.min(axis=0)
    diagonal = float(np.linalg.norm(vertices.max(axis=0) - origin))
    if not np.isfinite(diagonal) or diagonal <= 0:
        return [], dict(stats, reason="degenerate_geometry")
    vertices = (vertices - origin) / diagonal
    leaves, contact, perimeter, total = _describe(vertices, faces, labels, named)
    stats["considered"] = len(leaves)
    if len(leaves) < 2:
        return [], stats
    rings = _rings(leaves, contact, perimeter, total)
    coaxial, stats["coaxial"] = propose_coaxial_groups(vertices, faces, labels, named=named)
    pairs = []
    for a, b in combinations(leaves.values(), 2):
        delta = b.center - a.center
        distance = float(np.linalg.norm(delta))
        if distance <= 1.0e-5 or min(a.area, b.area) < 0.11 * max(a.area, b.area):
            continue
        axis = delta / distance
        joint = contact[a.key].get(b.key, 0.0)
        if joint:
            stats["pairTrials"] += 1
            row = _native_join(a, b, axis, joint, perimeter, total)
        elif a.owner != b.owner and distance < min(0.27, 7 * max(a.spans[-1], b.spans[-1])):
            stats["pairTrials"] += 1
            row = _stack(a, b, axis, total)
        else:
            continue
        if row is not None:
            pairs.append(row)
    pairs = _exclusive(pairs)
    stack_count = sum(row["method"] == "aligned_native_stack" for row in pairs)
    stack_budget = len(faces) <= _MAX_STACK_CONTEXT_FACES and stack_count <= _MAX_STACK_VISIBILITY_TRIALS
    result = []
    used = set()
    for row in sorted(_exclusive(rings) + pairs + coaxial, key=lambda item: -item["confidence"]):
        if not used.isdisjoint(row["members"]):
            continue
        if row["method"] == "native_axial_cap":
            coverage = _cap_coverage(vertices, faces, labels, row, leaves[row["evidence"]["cap"]])
            if coverage < 0.65:
                continue
            row["evidence"]["capCoreCoverage"] = coverage
        if row["method"] == "aligned_native_stack":
            if not stack_budget:
                stats["skippedStackVisibility"] += 1
                continue
            if not _stack_visible(vertices, faces, labels, leaves, row):
                stats["hiddenStacks"] += 1
                continue
        used.update(row["members"])
        result.append(row)
    stats["proposed"] = len(result)
    return result, stats
