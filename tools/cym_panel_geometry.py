"""Geometry-only native crease and opposed slab-layer proposals."""

import itertools
from dataclasses import dataclass, replace
from time import perf_counter

import numpy as np
from cym_fold_candidates import _BudgetExceeded, _facet_hinges
from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _label
from cym_surface import _block_outside_edges, _face_geometry
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

MAX_NATIVE_FACES = 2_000_000
MAX_BATCH_LEAF_FACES = 150_000
MAX_SCOPE_FACES = 75_000
MAX_RAW_HYPOTHESES = 45
_SURFACES_PER_LEAF = 8
MAX_PROPOSALS_PER_LEAF = _SURFACES_PER_LEAF + 1
MAX_PROPOSALS_PER_PLATE = 48
MAX_SHEET_FACES = 45_000
MAX_SHEET_TRIANGLE_VISITS = 4_000_000
MAX_SHEET_VISITS_PER_RAY = 2_400
MIN_AREA_FRACTION = 0.018
ANGLE_LEVELS = (8.0, 13.0, 20.0, 29.0, 43.0, 62.0)
CAP_LEVELS = (0.54, 0.65, 0.77, 0.88)


@dataclass
class Mesh:
    vertices: np.ndarray
    faces: np.ndarray
    area: np.ndarray
    normals: np.ndarray
    center: np.ndarray
    a: np.ndarray
    b: np.ndarray
    edge: np.ndarray
    length: np.ndarray
    angle: np.ndarray
    prominence: np.ndarray
    diameter: float
    component: np.ndarray


def _components(n, a, b):
    graph = coo_matrix((np.ones(len(a), dtype=np.uint8), (a, b)), shape=(n, n)).tocsr()
    return connected_components(graph, directed=False)


def _weighted_quantile(x, w, probability):
    order = np.argsort(x, kind="stable")
    weights = w[order]
    return float(np.interp(probability * weights.sum(), np.cumsum(weights), x[order]))


def _mesh(vertices, faces, ids, paired=None):
    own = faces[ids]
    paired_a, paired_b = native_manifold_edges(own) if paired is None else paired
    source, target = paired_a // 3, paired_b // 3
    side = paired_a % 3
    v0, v1 = own[source, side], own[source, (side + 1) % 3]
    keys = native_edge_keys(v0, v1)
    valid = np.ones(len(keys), dtype=bool)
    if paired is None and len(ids) < len(faces):
        parent = np.zeros(len(faces), dtype=bool)
        parent[ids] = True
        valid = ~_block_outside_edges(faces, parent, keys)
    lengths = np.linalg.norm(vertices[v1] - vertices[v0], axis=1)
    normals, area2 = _face_geometry(vertices, own)
    valid &= (area2[source] > 0) & (area2[target] > 0) & (lengths > 0)
    source, target = source[valid], target[valid]
    edge = np.column_stack((v0[valid], v1[valid]))
    lengths = lengths[valid]
    angle = np.rad2deg(
        np.arctan2(
            np.linalg.norm(np.cross(normals[source], normals[target]), axis=1),
            np.einsum("ij,ij->i", normals[source], normals[target]),
        )
    )
    prominence = angle.copy()
    try:
        prominence, _ = _facet_hinges(
            vertices,
            own,
            normals,
            area2,
            source,
            target,
            edge,
            lengths,
            angle,
            angle < 175.0,
        )
    except _BudgetExceeded:
        pass
    _, component = _components(len(own), source, target)
    referred = vertices[np.unique(own)]
    centers = vertices[own].mean(axis=1)
    midpoint = (
        np.average(centers, axis=0, weights=area2)
        if area2.sum() > 0
        else referred.mean(axis=0)
    )
    diameter = float(2 * np.linalg.norm(referred - midpoint, axis=1).max(initial=0))
    return Mesh(
        vertices,
        own,
        area2 * 0.5,
        normals,
        centers,
        source,
        target,
        edge,
        lengths,
        angle,
        prominence,
        diameter,
        component,
    )


def _area_iou(mesh, a, b):
    u = mesh.area[a | b].sum()
    return float(mesh.area[a & b].sum() / u) if u else 0.0


def _largest_overlaps(mesh, mask, comps, count):
    areas = np.bincount(comps[mask], weights=mesh.area[mask], minlength=count)
    largest = int(areas.argmax())
    return _area_iou(mesh, mask, comps == largest)


def _segments(mask, mesh):
    selected = mask[mesh.a] != mask[mesh.b]
    return selected, mesh.edge[selected]


def _closed(mask, mesh):
    """A valid existing shell or a whole rim in the native triangle mesh."""
    owns = mesh.faces[mask]
    keys, multiplicity = np.unique(
        native_edge_keys(owns.ravel(), owns[:, (1, 2, 0)].ravel()), return_counts=True
    )
    if (multiplicity > 2).any():
        return False
    boundary = keys[multiplicity == 1]
    if not len(boundary):
        return True
    points = np.r_[boundary >> 32, boundary & 0xFFFFFFFF]
    _, valence = np.unique(points, return_counts=True)
    return bool((valence == 2).all())


def _orientation_supported(mesh, mask, crossing, domain):
    """Compare normals on each side at two fixed world scales."""
    where = np.flatnonzero(crossing)
    lengths = mesh.length[where]
    total = lengths.sum()
    if total <= 0:
        return None
    # Weight samples by physical seam length, independent of tessellation.
    if len(where) > 112:
        cumulative = np.cumsum(lengths)
        choice = np.searchsorted(cumulative, (np.arange(112) + 0.5) * total / 112)
        samples = np.unique(choice)
        where = where[samples]
        weights = np.bincount(choice, minlength=len(lengths))[samples]
    else:
        weights = lengths
    mids = mesh.vertices[mesh.edge[where]].mean(axis=1)
    rings = (domain & mask & (mesh.area > 0), domain & ~mask & (mesh.area > 0))
    trees = [cKDTree(mesh.center[test]) for test in rings]
    ids = [np.flatnonzero(test) for test in rings]
    left = np.where(mask[mesh.a[where]], mesh.a[where], mesh.b[where])
    right = np.where(mask[mesh.a[where]], mesh.b[where], mesh.a[where])
    refs = (left, right)
    angles = []
    for scale in (0.014, 0.032):
        radius = scale * mesh.diameter
        representatives = []
        for side in range(2):
            ball = trees[side].query_ball_point(mids, radius)
            out = []
            for j, points in enumerate(ball):
                local = ids[side][np.asarray(points, dtype=int)]
                ref = mesh.normals[refs[side][j]]
                local = local[(mesh.normals[local] @ ref) >= 0.52]
                if not len(local):
                    out.append(ref)
                    continue
                distance = np.linalg.norm(mesh.center[local] - mids[j], axis=1)
                q = mesh.area[local] * np.exp(-0.5 * (distance / radius) ** 2)
                mean = np.sum(mesh.normals[local] * q[:, None], axis=0)
                size = np.linalg.norm(mean)
                out.append(mean / size if size else ref)
            representatives.append(np.asarray(out))
        cosine = np.einsum("ij,ij->i", *representatives).clip(-1.0, 1.0)
        angles.append(np.rad2deg(np.arccos(cosine)))
    small, large = angles
    coherent = (large >= 32.0) & (small >= 19.0) & (small >= 0.52 * large)
    return {
        "multiscaleFraction": float(weights[coherent].sum() / weights.sum()),
        "shortTurnDeg": _weighted_quantile(small, weights, 0.50),
        "longTurnDeg": _weighted_quantile(large, weights, 0.50),
    }


def _triangle_axes(mesh, domain):
    """Area-integrated second moment of the triangular surface, about its centroid."""
    tri = mesh.vertices[mesh.faces[domain]]
    w = mesh.area[domain]
    center = np.average(tri.mean(axis=1), axis=0, weights=w)
    x = tri - center
    s = x.sum(axis=1)
    exact = (np.einsum("fki,fkj->fij", x, x) + np.einsum("fi,fj->fij", s, s)) / 12.0
    covariance = (exact * w[:, None, None]).sum(axis=0) / w.sum()
    return np.linalg.eigh(covariance)


def _candidate_network_islands(mesh, domain, values, levels, method):
    own_a = domain[mesh.a] & domain[mesh.b]
    n = len(mesh.faces)
    hierarchy = []
    for threshold in levels:
        passed = own_a & (values <= threshold)
        total, labels = _components(n, mesh.a[passed], mesh.b[passed])
        histogram = np.bincount(labels, weights=mesh.area * domain, minlength=total)
        hierarchy.append((total, labels, histogram))
    domain_area = mesh.area[domain].sum()
    out = []
    for t, (size, labels, area) in enumerate(hierarchy):
        seeds = np.flatnonzero(
            (area >= MIN_AREA_FRACTION * domain_area) & (area < 0.98 * domain_area)
        )
        if not len(seeds):
            continue
        chosen = seeds[np.argsort(area[seeds])[-8:][::-1]]
        for key in chosen:
            mask = domain & (labels == key)
            scores = [
                _largest_overlaps(mesh, mask, hierarchy[i][1], hierarchy[i][0])
                for i in (t - 1, t + 1)
                if 0 <= i < len(hierarchy)
            ]
            out.append((mask, method, levels[t], max(scores, default=0.0)))
    return out


def _slab_layers(mesh, domain):
    eig, axes = _triangle_axes(mesh, domain)
    if eig[0] <= 0 or eig[1] < 7.5 * eig[0]:
        return []
    axis = axes[:, 0]
    align = mesh.normals @ axis
    base = mesh.area[domain].sum()
    opposed = [mesh.area[domain & (p * align >= 0.65)].sum() / base for p in (-1, 1)]
    if min(opposed) < 0.17:
        return []
    out = []
    for polarity in (-1, 1):
        bands = []
        for threshold in CAP_LEVELS:
            allowed = domain & (polarity * align >= threshold - 1.0e-9)
            on = allowed[mesh.a] & allowed[mesh.b]
            _, joined = _components(len(mesh.faces), mesh.a[on], mesh.b[on])
            stats = np.bincount(joined, weights=mesh.area * allowed)
            target = int(stats.argmax())
            bands.append(allowed & (joined == target))
        for t, mask in enumerate(bands):
            stable = max(
                (
                    _area_iou(mesh, mask, bands[i])
                    for i in (t - 1, t + 1)
                    if 0 <= i < len(bands)
                ),
                default=0.0,
            )
            out.append((mask, "slab_facing_layer", CAP_LEVELS[t], stable))
    return out


@dataclass(frozen=True)
class _Sheet:
    opposite: np.ndarray
    thickness: float
    orientation: float


def _ray_target_tiers(centers, radius, travel):
    """Cover each short segment with tighter spheres for small triangles."""
    tier = np.digitize(radius, (0.006, 0.012, 0.024, 0.048, 0.096, 0.192))
    for level in np.unique(tier):
        ids = np.flatnonzero(tier == level)
        span = float(radius[ids].max())
        intervals = int(np.clip(np.ceil(travel / max(span * 1.6, 0.012)), 1, 9))
        steps = np.linspace(0.0, travel, intervals + 1)
        # The maximal distance from an on-segment projection to a sampled
        # center is half a step. Both endpoints cover exterior projections.
        support = np.hypot(span, 0.5 * travel / intervals) + 1.0e-8
        yield cKDTree(centers[ids]), ids, steps, support


def _first_hits(triangles, centers, inward, radius):
    """Cast bounded batches of short rays in coordinates normalized by diameter."""
    travel = 0.11
    trees = list(_ray_target_tiers(centers, radius, travel))
    count = len(triangles)
    opposite = np.full(count, -1, dtype=np.intp)
    separation = np.zeros(count)
    opposition = np.zeros(count)
    visits = 0
    for first in range(0, count, 96):
        batch = np.arange(first, min(first + 96, count))
        origins, targets = [], []
        for tree, ids, steps, support in trees:
            probes = (
                centers[batch, None] + inward[batch, None] * steps[None, :, None]
            ).reshape(-1, 3)
            sizes = tree.query_ball_point(probes, support, return_length=True)
            visits += sizes.sum()
            if visits > MAX_SHEET_TRIANGLE_VISITS:
                return None
            groups = tree.query_ball_point(
                probes[sizes > 0], support, return_sorted=False
            )
            owner = np.repeat(np.repeat(batch, len(steps)), sizes)
            lookup = ids[np.concatenate(groups)] if len(groups) else ids[:0]
            # The same triangle may lie in consecutive broad-phase spheres.
            unique = np.unique(owner * count + lookup)
            origins.append(unique // count)
            targets.append(unique % count)
        a, b = np.concatenate(origins), np.concatenate(targets)
        delta = centers[b] - centers[a]
        projection = np.einsum("ij,ij->i", delta, inward[a]).clip(0.0, travel)
        gap = delta - inward[a] * projection[:, None]
        close = np.einsum("ij,ij->i", gap, gap) <= (radius[b] + 1.0e-8) ** 2
        a, b = a[close], b[close]
        per_ray = np.bincount(a - first, minlength=len(batch))
        allowed = per_ray[a - first] <= MAX_SHEET_VISITS_PER_RAY
        a, b = a[allowed], b[allowed]
        if not len(a):
            continue
        triangle = triangles[b]
        e1, e2 = triangle[:, 1] - triangle[:, 0], triangle[:, 2] - triangle[:, 0]
        direction = inward[a]
        normal = np.cross(direction, e2)
        determinant = np.einsum("ij,ij->i", e1, normal)
        scale = np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1)
        valid = abs(determinant) > 1.0e-10 * scale
        inverse = np.divide(
            1.0, determinant, out=np.zeros_like(determinant), where=valid
        )
        offset = centers[a] - triangle[:, 0]
        cross = np.cross(offset, e1)
        u = np.einsum("ij,ij->i", offset, normal) * inverse
        v = np.einsum("ij,ij->i", direction, cross) * inverse
        distance = np.einsum("ij,ij->i", e2, cross) * inverse
        contact = (
            valid
            & (distance > 1.0e-8)
            & (distance <= travel)
            & (u >= -1.0e-8)
            & (v >= -1.0e-8)
            & (u + v <= 1.0 + 1.0e-8)
        )
        a, b, distance = a[contact], b[contact], distance[contact]
        if not len(a):
            continue
        facing = -np.einsum("ij,ij->i", inward[a], inward[b])
        # A side wall can occlude a skin. Resolve first contact before using
        # the orientation; ties at the same native edge favor its facing side.
        order = np.lexsort((b, -facing, np.round(distance, 9), a))
        keys = a[order]
        first_hit = order[np.r_[True, keys[1:] != keys[:-1]]]
        good = first_hit[facing[first_hit] >= 0.70]
        opposite[a[good]], separation[a[good]], opposition[a[good]] = (
            b[good],
            distance[good],
            facing[good],
        )
    return opposite, separation, opposition


def _curved_sheets(mesh, domain):
    """Find native opposing skins across a short inward segment on one shell.

    Triangle radius tiers bound queries without excluding very coarse faces.
    No other leaf or native shell can act as the opposite skin.
    """
    ids = np.flatnonzero(domain & (mesh.area > 0))
    if len(ids) > MAX_SHEET_FACES:
        return [], None, True
    if len(ids) < 24:
        return [], None, False
    shell = mesh.faces[ids]
    if len(native_manifold_edges(shell)[0]) * 2 != len(shell) * 3:
        return [], None, False
    tri = mesh.vertices[shell]
    origin = mesh.center[ids].mean(axis=0)
    tri = (tri - origin) / mesh.diameter
    centers = (mesh.center[ids] - origin) / mesh.diameter
    volume = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum()
    if abs(volume) < 1.0e-8:
        return [], None, False
    normal = mesh.normals[ids] * np.sign(volume)
    radius = np.linalg.norm(tri - centers[:, None], axis=2).max(axis=1)
    hits = _first_hits(tri, centers, -normal, radius)
    if hits is None:
        return [], None, True
    opposite, separation, opposition = hits
    local = np.flatnonzero(opposite >= 0)
    if len(local) < 12:
        return [], None, False
    matched = opposite[local]
    paired = opposite[matched] >= 0
    back = local[paired]
    twice = opposite[opposite[back]]
    return_dist = np.linalg.norm(centers[back] - centers[twice], axis=1)
    reciprocal = np.zeros(len(ids), bool)
    reciprocal[back] = return_dist <= np.maximum(0.020, 1.7 * radius[back])
    robust = reciprocal & (opposition >= 0.77)
    if mesh.area[ids[robust]].sum() < 0.53 * mesh.area[domain].sum():
        return [], None, False
    typical = _weighted_quantile(separation[robust], mesh.area[ids[robust]], 0.5)
    if typical <= 0:
        return [], None, False

    hypotheses = []
    runs = []
    # Vary the physical thickness and normal agreement together. Coherent
    # sheets survive both bounds, whereas independent folded patches do not.
    for factor in (1.38, 1.72, 2.07):
        supported = (
            reciprocal
            & (opposition >= 0.78)
            & (separation >= 0.42 * typical)
            & (separation <= factor * typical)
        )
        eligible = np.zeros(len(mesh.faces), bool)
        eligible[ids[supported]] = True
        live = eligible[mesh.a] & eligible[mesh.b]
        total, groups = _components(len(mesh.faces), mesh.a[live], mesh.b[live])
        mass = np.bincount(groups, weights=mesh.area * eligible, minlength=total)
        runs.append((eligible, groups, mass))
    for t, (eligible, groups, mass) in enumerate(runs):
        for owner in np.argsort(mass, kind="stable")[-6:][::-1]:
            if mass[owner] < 0.14 * mesh.area[domain].sum():
                continue
            mask = eligible & (groups == owner)
            agreements = [
                _largest_overlaps(mesh, mask, group, len(area))
                for _, group, area in [
                    runs[i] for i in (t - 1, t + 1) if 0 <= i < len(runs)
                ]
            ]
            hypotheses.append(
                (mask, "curved_opposing_sheet", typical, max(agreements, default=0.0))
            )
    source = np.flatnonzero(robust)
    target = np.full(len(mesh.faces), -1, dtype=np.intp)
    target[ids[source]] = ids[opposite[source]]
    return (
        hypotheses,
        _Sheet(target, typical * mesh.diameter, float(np.sign(volume))),
        False,
    )


def _opposite_coverage(mesh, selection, sheet):
    if sheet is None:
        return 0.0
    own = np.flatnonzero(selection & (sheet.opposite >= 0))
    outside = own[~selection[sheet.opposite[own]]]
    return float(mesh.area[outside].sum() / mesh.area[selection].sum())


def _distinct_panels(mesh, candidates):
    """Spend the shortlist on distinct surfaces before small shifts across one bevel."""
    remaining = sorted(candidates, key=lambda row: -row[1]["geometryScore"])
    chosen = []
    while remaining:
        anchor = remaining.pop(0)
        same = [anchor]
        others = []
        for row in remaining:
            # A tenth of the smaller panel is already a substantial extra strip.
            (same if _area_iou(mesh, anchor[0], row[0]) >= 0.90 else others).append(row)
        remaining = others
        # Real crease loops delineate an inset. A slab threshold often runs along a fillet.
        rim = [
            row
            for row in same
            if row[1]["method"] in ("crease_island", "prominent_fold")
        ]
        winner = rim[0] if rim else anchor
        chosen.append((winner[0], dict(winner[1], alternatives=len(same) - 1)))
    return chosen


def _choose(mesh, domain, hypotheses, sheet):
    area = mesh.area[domain].sum()
    verified = []
    pending = []
    for mask, method, threshold, stability in hypotheses:
        selected = mesh.area[mask].sum()
        ratio = selected / area
        if not MIN_AREA_FRACTION <= ratio <= 1 - MIN_AREA_FRACTION or stability < 0.58:
            continue
        crossing, _ = _segments(mask, mesh)
        crossing &= domain[mesh.a] & domain[mesh.b]
        length = mesh.length[crossing].sum()
        if length <= 0:
            continue
        angles = mesh.angle[crossing]
        weights = mesh.length[crossing]
        raw = float(weights[angles >= 20.0].sum() / length)
        turn = _weighted_quantile(angles, weights, 0.5)
        paired = _opposite_coverage(mesh, mask, sheet)
        priority = float(
            stability
            * (0.4 + 0.42 * max(raw, min(turn / 25.0, 1.0)) + 0.18 * paired)
            * min(0.44, ratio, 1.0 - ratio) ** 0.25
        )
        pending.append(
            (
                priority,
                mask,
                method,
                threshold,
                stability,
                ratio,
                crossing,
                float(length),
                raw,
                turn,
                paired,
            )
        )
    pending.sort(key=lambda row: -row[0])
    evaluated = []
    for (
        priority,
        mask,
        method,
        threshold,
        stable,
        ratio,
        crossing,
        length,
        raw,
        turn,
        paired,
    ) in pending:
        if len(evaluated) >= MAX_RAW_HYPOTHESES:
            break
        if any(_area_iou(mesh, mask, old) > 0.995 for old in evaluated):
            continue
        evaluated.append(mask)
        closed = _closed(mask, mesh)
        if not closed:
            continue
        evidence = _orientation_supported(mesh, mask, crossing, domain)
        if evidence is None:
            continue
        if raw < 0.48 and paired < 0.72 and evidence["multiscaleFraction"] < 0.65:
            continue
        if stable < 0.76:
            continue
        # A uniformly square perimeter is often just the junction with a sidewall.
        rim_angles = mesh.angle[crossing]
        square = np.abs(rim_angles - 90.0) <= 5.0
        facts = dict(
            method=method,
            threshold=float(threshold),
            stability=float(stable),
            areaFraction=float(ratio),
            creaseLength=length,
            creaseFraction=float(raw),
            rawMedianAngle=turn,
            squareRimFraction=float(mesh.length[crossing][square].sum() / length),
            geometryScore=priority
            * (0.60 + 0.4 * max(raw, evidence["multiscaleFraction"])),
            nativeBoundaryClosed=closed,
            oppositeCoverage=paired,
            family="sheet"
            if paired >= 0.64 or method == "slab_facing_layer"
            else "crease",
            **evidence,
        )
        verified.append((mask, facts))
    return _distinct_panels(mesh, verified)


def _camera(mesh, mask, orientation):
    ids = np.flatnonzero(mask)
    center = np.average(mesh.center[ids], axis=0, weights=mesh.area[ids])
    resultant = np.average(mesh.normals[ids], axis=0, weights=mesh.area[ids])
    norm = np.linalg.norm(resultant)
    score = np.linalg.norm(mesh.center[ids] - center, axis=1) / mesh.diameter
    if norm > 0.32:
        score += 0.5 * (1 - mesh.normals[ids] @ (resultant / norm))
    representative = ids[np.argmin(score)]
    point = mesh.center[representative].tolist()
    normal = (orientation * mesh.normals[representative]).tolist()
    return {
        "centerWorld": point,
        "normalWorld": normal,
        "representativeFace": int(representative),
        "cameraHint": {"targetWorld": point, "viewDirectionWorld": normal},
    }


def _closed_orientation(mesh, domain, sheet):
    if sheet is not None:
        return sheet.orientation
    faces = mesh.faces[domain]
    if len(native_manifold_edges(faces)[0]) * 2 != len(faces) * 3:
        return 1.0
    origin = np.average(mesh.center[domain], axis=0, weights=mesh.area[domain])
    tri = (mesh.vertices[faces] - origin) / mesh.diameter
    volume = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum()
    return -1.0 if volume < 0 else 1.0


def _leaf_groups(labels, parent, named):
    if parent is not None:
        ids = np.flatnonzero(labels == parent).astype(np.uint32)
        return [(parent, ids)] if len(ids) else []
    order = np.arange(len(labels), dtype=np.uint32)
    if named is not None:
        order = order[np.isin(labels, list(named))]
        if not len(order):
            return []
    order = order[np.argsort(labels[order], kind="stable")]
    owners = labels[order]
    bounds = np.r_[0, np.flatnonzero(owners[1:] != owners[:-1]) + 1, len(owners)]
    return [(int(owners[a]), order[a:b]) for a, b in itertools.pairwise(bounds)]


def _batch_edges(faces, labels, active):
    first, second = native_manifold_edges(faces)
    owners = labels[first // 3]
    keep = (owners == labels[second // 3]) & np.isin(owners, active)
    first, second, owners = first[keep], second[keep], owners[keep]
    order = np.argsort(owners, kind="stable")
    keys, starts = np.unique(owners[order], return_index=True)
    return {
        int(key): (first[group], second[group])
        for key, group in zip(keys, np.split(order, starts[1:]))
    }


def _inputs(vertices, faces, labels, parent):
    vertices, faces, labels = map(np.asarray, (vertices, faces, labels))
    maximum = np.iinfo(np.uint32).max
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or len(vertices) > maximum
        or vertices.dtype.kind not in "fiu"
        or not np.isfinite(vertices).all()
    ):
        raise ValueError("Expected finite world-space XYZ vertices")
    if (
        faces.ndim != 2
        or faces.shape[1] != 3
        or faces.dtype.kind not in "iu"
        or len(faces)
        and (faces.min() < 0 or faces.max() >= len(vertices))
    ):
        raise ValueError("Expected valid native triangle indices")
    if (
        labels.shape != (len(faces),)
        or labels.dtype.kind not in "iu"
        or len(labels)
        and (labels.min() < 0 or labels.max() > maximum)
    ):
        raise ValueError("Expected one uint32 material label per native face")
    return (
        vertices.astype(float, copy=False),
        faces,
        labels,
        _label(parent) if parent is not None else None,
    )


def _rank(option):
    ids, evidence = option
    return -evidence["plateRank"], evidence["parent"], int(ids[0]), evidence["method"]


def propose_panel_candidates(vertices, faces, labels, *, parent=None, named=None):
    """Return ranked, read-only native selections and JSON-compatible evidence.

    Candidate pairs contain sorted uint32 native face IDs and evidence.
    cameraHint.viewDirectionWorld points from the target toward the camera.
    Bend regions share a family; facing masks remain separately selectable.
    """
    from cym_bend_geometry import bend_regions
    from cym_floor_geometry import assembled_floors

    v, f, labels, parent = _inputs(vertices, faces, labels, parent)
    if not len(f):
        return [], {"status": "empty", "candidates": 0}
    if len(f) > MAX_NATIVE_FACES:
        return [], {"status": "native_face_budget", "candidates": 0}
    start = perf_counter()
    # Filter before spending either budget. Keep the entire mesh for occlusion
    # and to reject non-manifold edges shared with omitted labels.
    leaves = _leaf_groups(labels, parent, named)
    skipped = sum(len(ids) > MAX_SCOPE_FACES for _, ids in leaves)
    eligible = [(key, ids) for key, ids in leaves if 12 <= len(ids) <= MAX_SCOPE_FACES]
    # Reserve batch work for inexpensive leaves even in a very large mesh.
    eligible.sort(key=lambda row: (len(row[1]), row[0]))
    scanned = 0
    chosen_leaves = []
    for position, (key, ids) in enumerate(eligible):
        if parent is None and scanned + len(ids) > MAX_BATCH_LEAF_FACES:
            skipped += len(eligible) - position
            break
        chosen_leaves.append((key, ids))
        scanned += len(ids)
    empty = np.empty(0, dtype=np.intp)
    batches = (
        _batch_edges(f, labels, [key for key, _ in chosen_leaves])
        if len(chosen_leaves) > 2
        else None
    )
    output = []
    sheet_budget = 0
    for key, ids in chosen_leaves:
        paired = None
        if batches is not None:
            paired = tuple(
                3 * np.searchsorted(ids, slots // 3) + slots % 3
                for slots in batches.get(key, (empty, empty))
            )
        leaf = _mesh(v, f, ids, paired)
        if (
            leaf.diameter <= 0
            or not np.isfinite(leaf.diameter)
            or not leaf.area.sum() > 0
        ):
            continue
        size = np.bincount(leaf.component, weights=leaf.area)
        roots = np.argsort(-size, kind="stable")[:8]
        options = []
        for component in roots:
            if size[component] < 0.04 * size.sum():
                break
            domain = leaf.component == component
            if domain.sum() < 12:
                continue
            points = v[np.unique(leaf.faces[domain])]
            centroid = np.average(
                leaf.center[domain], axis=0, weights=leaf.area[domain]
            )
            diameter = float(2 * np.linalg.norm(points - centroid, axis=1).max())
            if not diameter > 0 or not np.isfinite(diameter):
                continue
            mesh = replace(leaf, diameter=diameter)
            hypotheses = list(
                _candidate_network_islands(
                    mesh, domain, mesh.angle, ANGLE_LEVELS, "crease_island"
                )
            )
            if not np.array_equal(mesh.angle, mesh.prominence):
                hypotheses.extend(
                    _candidate_network_islands(
                        mesh, domain, mesh.prominence, ANGLE_LEVELS, "prominent_fold"
                    )
                )
            hypotheses.extend(_slab_layers(mesh, domain))
            shells, sheet, exhausted = _curved_sheets(mesh, domain)
            sheet_budget += int(exhausted)
            hypotheses.extend(shells)
            results = _choose(mesh, domain, hypotheses, sheet)
            if sheet is not None:
                results.extend(
                    bend_regions(
                        mesh,
                        domain,
                        sheet,
                        [*results, *((mask, {}) for mask, *_ in shells)],
                    )
                )
            orientation = _closed_orientation(mesh, domain, sheet)
            anchor = int(ids[np.flatnonzero(domain)[0]])
            for mask, facts in results:
                mass = float(mesh.area[mask].sum())
                rank = (
                    facts["geometryScore"]
                    * min(mass, float(size[component]) - mass) ** 0.5
                )
                if facts["family"].startswith("bend"):
                    facts["family"] = f"bend:{anchor}:{facts['family']}"
                camera = _camera(mesh, mask, orientation)
                camera["representativeFace"] = int(ids[camera["representativeFace"]])
                options.append(
                    (
                        ids[mask],
                        dict(
                            parent=key,
                            faces=int(mask.sum()),
                            area=mass,
                            plateRank=float(rank),
                            **facts,
                            **camera,
                        ),
                    )
                )
        options.sort(key=_rank)
        bends = [row for row in options if row[1]["family"].startswith("bend:")][:4]
        reserved = {id(row[1]) for row in bends}
        other = [row for row in options if id(row[1]) not in reserved]
        selected = bends + other[: _SURFACES_PER_LEAF - len(bends)]
        # Reserve the last slot for a matched pair. Keep earlier IDs stable for replay.
        floors = assembled_floors(v, f, labels, leaf, ids, key)
        selected.extend(itertools.islice(floors, 1))
        output.extend(selected)
    output.sort(key=_rank)
    possible = len(output)
    if possible > MAX_PROPOSALS_PER_PLATE:
        # Offer one per part before alternative loops on already represented parts.
        # Keep each part's local order, so IDs agree with scoped queries.
        counts = {}
        rounds = [[] for _ in range(MAX_PROPOSALS_PER_LEAF)]
        for item in output:
            owner = item[1]["parent"]
            count = counts.get(owner, 0)
            rounds[count].append(item)
            counts[owner] = count + 1
        # Preserve one opportunity per leaf. Include the full prefix up to a
        # paired floor before allocating space to other overlapping alternatives.
        paired = {row["parent"] for _, row in output if row["family"] == "floor_pair"}
        remaining = list(itertools.chain.from_iterable(rounds[1:]))
        remaining.sort(key=lambda item: item[1]["parent"] not in paired)
        output = (rounds[0] + remaining)[:MAX_PROPOSALS_PER_PLATE]
    return output, {
        "status": "ok",
        "seconds": perf_counter() - start,
        "candidatesBeforeCap": possible,
        "candidates": len(output),
        "scannedFaces": scanned,
        "budgetedLeaves": skipped,
        "budgetedSheetSearches": sheet_budget,
    }
