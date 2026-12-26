"""Independent inset fascia and opposed facing selections on native meshes."""

from dataclasses import dataclass
from hashlib import blake2s

import numpy as np
from cym_panel_geometry import (
    _batch_edges,
    _components,
    _inputs,
    _leaf_groups,
    _triangle_axes,
)
from cym_patch import native_edge_keys, native_manifold_edges
from cym_surface import _block_outside_edges, _face_geometry
from cym_views import _rasterize
from scipy.spatial import ConvexHull, QhullError

_MAX_NATIVE_FACES = 1_500_000
_MAX_NATIVE_VERTICES = 2_500_000
_MAX_PARENT_FACES = 72_000
_MAX_BATCH_FACES = 150_000
_MAX_PARENT_CANDIDATES = 10
_MAX_FASCIA_SEEDS = 18
_MAX_RIM_LEVELS = 9
_FLAT_ALIGNMENT = np.cos(np.deg2rad(0.38))
_LOOK = np.arange(36) * (2 * np.pi / 36) + 0.078
_RAYS = np.c_[np.cos(_LOOK), np.sin(_LOOK)]


@dataclass
class _Leaf:
    vertices: np.ndarray
    faces: np.ndarray
    center: np.ndarray
    area: np.ndarray
    normals: np.ndarray
    a: np.ndarray
    b: np.ndarray
    edges: np.ndarray
    lengths: np.ndarray
    angle: np.ndarray
    fold: np.ndarray
    component: np.ndarray
    open_lengths: np.ndarray


def _topology(v, f, ids, paired):
    faces = f[ids]
    normals, doubled = _face_geometry(v, faces)
    first, second = native_manifold_edges(faces) if paired is None else paired
    a, b = first // 3, second // 3
    edges = np.c_[faces[a, first % 3], faces[a, (first + 1) % 3]]
    direction = v[edges[:, 1]] - v[edges[:, 0]]
    lengths = np.linalg.norm(direction, axis=1)
    valid = (lengths > 0) & (doubled[a] > 0) & (doubled[b] > 0)
    if paired is None and len(ids) < len(f):
        selected = np.zeros(len(f), dtype=bool)
        selected[ids] = True
        valid &= ~_block_outside_edges(f, selected, native_edge_keys(edges[:, 0], edges[:, 1]))
    live_a, live_b = a[valid], b[valid]
    dot = np.einsum("ij,ij->i", normals[live_a], normals[live_b]).clip(-1.0, 1.0)
    cross = np.cross(normals[live_a], normals[live_b])
    angles = np.degrees(np.arctan2(np.linalg.norm(cross, axis=1), dot))
    fold = np.einsum("ij,ij->i", cross, direction[valid]) / lengths[valid]
    missing = np.ones(faces.size, dtype=bool)
    missing[first[valid]] = False
    missing[second[valid]] = False
    slots = np.flatnonzero(missing)
    face, side = slots // 3, slots % 3
    loose = np.linalg.norm(v[faces[face, side]] - v[faces[face, (side + 1) % 3]], axis=1)
    open_lengths = np.bincount(face, weights=loose, minlength=len(faces))
    _, comp = _components(len(faces), live_a, live_b)
    center = v[faces].mean(axis=1)
    return _Leaf(
        v,
        faces,
        center,
        doubled * 0.5,
        normals,
        live_a,
        live_b,
        edges[valid],
        lengths[valid],
        angles,
        fold,
        comp,
        open_lengths,
    )


def _weighted(values, weights, quantile=0.5):
    order = np.argsort(values, kind="stable")
    return float(np.interp(quantile * weights.sum(), weights[order].cumsum(), values[order]))


def _boundary(leaf, domain, selected):
    cross = domain[leaf.a] & domain[leaf.b] & (selected[leaf.a] != selected[leaf.b])
    lengths = leaf.lengths[cross]
    if len(lengths) < 3 or leaf.open_lengths[selected].sum() > 0.018 * lengths.sum():
        return None
    points, indices, degree = np.unique(leaf.edges[cross], return_inverse=True, return_counts=True)
    if np.any(degree != 2):
        return None
    number, _ = _components(len(points), *indices.reshape(-1, 2).T)
    return (cross, lengths) if number == 1 else None


def _orientation(leaf, domain):
    if leaf.open_lengths[domain].sum() > 0:
        return 1.0
    center = np.average(leaf.center[domain], axis=0, weights=leaf.area[domain])
    xyz = leaf.vertices[leaf.faces[domain]] - center
    signed = np.einsum("ij,ij->i", xyz[:, 0], np.cross(xyz[:, 1], xyz[:, 2])).sum()
    return -1.0 if signed < 0 else 1.0


def _view(normal, target, close):
    x, y, z = normal / np.linalg.norm(normal)
    return [
        float(np.degrees(np.arctan2(x, -y)) % 360),
        float(np.degrees(np.arcsin(np.clip(z, -1, 1))) % 360),
        close,
        target.tolist(),
    ]


def _facts(leaf, selected, parent, method, norm, tangent, border, evidence):
    weights = leaf.area[selected]
    center = np.average(leaf.center[selected], axis=0, weights=weights)
    indices, lengths = border
    angles = leaf.angle[indices]
    hard = float(lengths[angles >= 20].sum() / lengths.sum())
    support = evidence.get("opposedLongFoldCoverage", evidence.get("projectedOverlap", 0.0))
    score = float(0.45 + 0.27 * hard + 0.28 * min(1.0, support))
    # Looking along a skin's axis can hide the opposite side completely.
    tilt = 0.87 * tangent
    first_view = norm - tilt if method == "paired_rim_skin" else norm
    return {
        "parent": parent,
        "method": method,
        "family": method,
        "stability": float(min(1.0, support)),
        "nativeBoundaryClosed": True,
        "centerWorld": center.tolist(),
        "normalWorld": norm.tolist(),
        "area": float(weights.sum()),
        "areaFraction": float(weights.sum() / leaf.area.sum()),
        "creaseLength": float(lengths.sum()),
        "creaseFraction": hard,
        "squareRimFraction": float(lengths[np.abs(angles - 90) <= 5].sum() / lengths.sum()),
        "rawMedianAngle": _weighted(angles, lengths),
        "geometryScore": score,
        "plateRank": score * float(np.sqrt(weights.sum())),
        "cameraHint": {"targetWorld": center.tolist(), "viewDirectionWorld": norm.tolist()},
        "suggestedViews": [_view(first_view, center, 0.92), _view(norm + tilt, center, 0.92)],
        "geometryEvidence": evidence,
    }


def _fascia_runs(leaf, domain):
    dot = np.einsum("ij,ij->i", leaf.normals[leaf.a], leaf.normals[leaf.b])
    links = domain[leaf.a] & domain[leaf.b] & (dot >= _FLAT_ALIGNMENT)
    count, section = _components(len(domain), leaf.a[links], leaf.b[links])
    mass = np.bincount(section, weights=leaf.area * domain, minlength=count)
    depths = (0.025 * leaf.area[domain].sum(), 0.36 * leaf.area[domain].sum())
    seeds = np.flatnonzero((mass >= depths[0]) & (mass <= depths[1]))
    return [
        (domain & (section == seed))
        for seed in seeds[np.argsort(-mass[seeds], kind="stable")[:_MAX_FASCIA_SEEDS]]
    ]


def _fascia(leaf, domain, parent, orientation):
    for selected in _fascia_runs(leaf, domain):
        border = _boundary(leaf, domain, selected)
        if border is None:
            continue
        rim, lengths = border
        tip = leaf.vertices[np.unique(leaf.faces[selected])]
        center = np.average(leaf.center[selected], axis=0, weights=leaf.area[selected])
        normal = orientation * np.average(leaf.normals[selected], axis=0, weights=leaf.area[selected])
        if np.linalg.norm(normal) < 0.98:
            continue
        normal /= np.linalg.norm(normal)
        _, basis = _triangle_axes(leaf, selected)
        tangent = basis[:, -1] - np.dot(basis[:, -1], normal) * normal
        tangent /= np.linalg.norm(tangent)
        across = np.cross(normal, tangent)
        frame = np.c_[tangent, across, normal]
        local = (tip - center) @ frame
        length, width, thickness = np.ptp(local, axis=0)
        if width <= 0 or length < 2.45 * width or thickness > 0.013 * width:
            continue
        try:
            footprint = ConvexHull(local[:, :2]).volume
        except QhullError:
            continue
        if leaf.area[selected].sum() < 0.84 * footprint or footprint < 0.74 * length * width:
            continue
        segments = leaf.vertices[leaf.edges[rim]]
        mid = (segments.mean(axis=1) - center) @ across
        proj = np.abs((segments[:, 1] - segments[:, 0]) @ tangent)
        straight = proj >= 0.90 * lengths
        turn = orientation * leaf.fold[rim]
        hard = leaf.angle[rim] >= 36.0
        side = mid - 0.5 * (local[:, 1].min() + local[:, 1].max())
        scores = []
        for sign in (-1, 1):
            rail = straight & hard & (sign * side >= 0.30 * width)
            scores.append(
                [float(proj[rail & (turn * side_sign > 0.41)].sum() / length) for side_sign in (-1, 1)]
            )
        match = max(min(scores[0][0], scores[1][1]), min(scores[0][1], scores[1][0]))
        if match < 0.62:
            continue
        concave = float(lengths[hard & (turn < -0.41)].sum() / lengths.sum())
        convex = float(lengths[hard & (turn > 0.41)].sum() / lengths.sum())
        if min(concave, convex) < 0.19:
            continue
        evidence = {
            "longSpan": float(length),
            "shortSpan": float(width),
            "outOfPlaneSpan": float(thickness),
            "opposedLongFoldCoverage": match,
            "concaveRimFraction": concave,
            "convexRimFraction": convex,
        }
        yield selected, _facts(leaf, selected, parent, "recessed_fascia", normal, tangent, border, evidence)


def _cross(a, b):
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def _radial_section(triangles, depth):
    selected = (triangles[:, :, 2].min(axis=1) < depth) & (triangles[:, :, 2].max(axis=1) > depth)
    faces = triangles[selected]
    if not len(faces):
        return np.full(len(_RAYS), np.inf)
    next_ = np.roll(faces, -1, axis=1)
    edge = (faces[:, :, 2] < depth) != (next_[:, :, 2] < depth)
    a, b = faces[edge], next_[edge]
    section = a[:, :2] + (b[:, :2] - a[:, :2]) * ((depth - a[:, 2]) / (b[:, 2] - a[:, 2]))[:, None]
    points = section.reshape(-1, 2, 2)
    return _radial(points)


def _radial(segments):
    a, b = segments[:, 0], segments[:, 1] - segments[:, 0]
    divider = _cross(_RAYS[:, None], b)
    with np.errstate(divide="ignore", invalid="ignore"):
        radius = _cross(a, b) / divider
        edge = _cross(a, _RAYS[:, None]) / divider
    valid = (radius > 0) & (edge >= 0) & (edge <= 1)
    return np.min(np.where(valid, radius, np.inf), axis=1)


def _projection_overlap(leaf, points, left, right, scale):
    # Target-facing coverage comes from source triangles on both sides.
    used = np.unique(leaf.faces[left | right])
    native = np.searchsorted(used, leaf.faces)
    screen = points[used].astype(np.float32)
    screen[:, :2] *= 43 / scale
    screen[:, :2] += 48
    masks = []
    for side in (left, right):
        show, _ = _rasterize(screen, native, np.flatnonzero(side).astype(np.int32), None, viewport=(96, 96))
        masks.append(show >= 0)
    a, b = masks
    return float(np.count_nonzero(a & b) / max(np.count_nonzero(a | b), 1))


def _paired(leaf, domain, parent, orientation):
    if leaf.open_lengths[domain].sum() > 0 or domain.sum() < 24:
        return []
    variance, basis = _triangle_axes(leaf, domain)
    if variance[0] <= 0 or variance[1] < 6.2 * variance[0]:
        return []
    axis, tangent = basis[:, 0], basis[:, 2]
    tangent2 = np.cross(axis, tangent)
    frame = np.c_[tangent, tangent2, axis]
    center = np.average(leaf.center[domain], axis=0, weights=leaf.area[domain])
    local = (leaf.vertices - center) @ frame
    used = np.unique(leaf.faces[domain])
    lo, hi = local[used, 2].min(), local[used, 2].max()
    thickness = hi - lo
    widths = np.ptp(local[used, :2], axis=0)
    if thickness <= 0 or thickness > 0.34 * widths.min():
        return []
    origin_level = (lo + hi) * 0.5
    limit = 0.022 * thickness
    height = local[leaf.edges, 2]
    edge_level = height.mean(axis=1)
    plane_edge = np.abs(height[:, 0] - height[:, 1]) <= limit * 0.48
    plane_edge &= np.abs(edge_level - origin_level) <= 0.045 * thickness
    plane_edge &= domain[leaf.a] & domain[leaf.b]
    eligible = edge_level[plane_edge]
    if not len(eligible):
        return []
    keys = np.rint((eligible - origin_level) / (limit * 0.65)).astype(np.int64)
    levels = np.array([np.median(eligible[keys == key]) for key in np.unique(keys)])
    levels = levels[np.argsort(abs(levels - origin_level), kind="stable")][:_MAX_RIM_LEVELS]
    triangles = local[leaf.faces]
    minimum, maximum = triangles[:, :, 2].min(axis=1), triangles[:, :, 2].max(axis=1)
    axial = orientation * (leaf.normals @ axis)
    mass = leaf.area[domain].sum()
    for level in levels:
        right = domain & (triangles[:, :, 2].mean(axis=1) > level)
        left = domain & ~right
        if min(leaf.area[left].sum(), leaf.area[right].sum()) < 0.35 * mass:
            continue
        if minimum[right].min() < level - limit or maximum[left].max() > level + limit:
            continue
        border = _boundary(leaf, domain, right)
        if border is None:
            continue
        rim, _ = border
        if np.ptp(height[rim]) > limit * 0.92:
            continue
        positive = float(np.average(axial[right], weights=leaf.area[right]))
        negative = float(np.average(-axial[left], weights=leaf.area[left]))
        if min(positive, negative) < 0.61:
            continue
        ring = _radial(local[leaf.edges[rim], :2])
        if not np.isfinite(ring).all():
            continue
        outside = [(_radial_section(triangles[domain], level + j * 0.31 * thickness) / ring) for j in (-1, 1)]
        taper = [float(np.median(x)) for x in outside]
        contraction = [float(np.mean(np.isfinite(x) & (x < 0.92) & (x > 0.42))) for x in outside]
        if min(contraction) < 0.73 or max(taper) > 0.90 or min(taper) < 0.46:
            continue
        _, left_components = _components(
            len(domain), leaf.a[left[leaf.a] & left[leaf.b]], leaf.b[left[leaf.a] & left[leaf.b]]
        )
        _, right_components = _components(
            len(domain), leaf.a[right[leaf.a] & right[leaf.b]], leaf.b[right[leaf.a] & right[leaf.b]]
        )
        if len(np.unique(left_components[left])) != 1 or len(np.unique(right_components[right])) != 1:
            continue
        overlap = _projection_overlap(leaf, local, left, right, widths.max() * 0.52)
        if overlap < 0.88:
            continue
        evidence = {
            "nativeRingEdges": int(rim.sum()),
            "projectedOverlap": overlap,
            "axialNormalAgreement": [negative, positive],
            "thickness": float(thickness),
            "opposedSectionContraction": contraction,
            "opposedSectionRadiusRatios": taper,
            "physicalJoinVerified": False,
        }
        return [
            (left, _facts(leaf, left, parent, "paired_rim_skin", -axis, tangent, border, evidence)),
            (right, _facts(leaf, right, parent, "paired_rim_skin", axis, tangent, border, evidence)),
        ]
    return []


def propose_fascia_candidates(vertices, faces, labels, *, parent=None, named=()):
    """Return optional native face masks for elongated inset fascias and opposing skins."""
    if len(faces) > _MAX_NATIVE_FACES or len(vertices) > _MAX_NATIVE_VERTICES:
        return [], {"status": "native_face_budget", "candidates": 0}
    vertices, faces, labels, parent = _inputs(vertices, faces, labels, parent)
    leaves = _leaf_groups(labels, parent, tuple(named or ()) or None)
    eligible = sorted(
        ((key, ids) for key, ids in leaves if key > 0 and 16 <= len(ids) <= _MAX_PARENT_FACES),
        key=lambda row: (len(row[1]), row[0]),
    )
    groups, scanned = [], 0
    for key, ids in eligible:
        if parent is None and scanned + len(ids) > _MAX_BATCH_FACES:
            break
        scanned += len(ids)
        groups.append((key, ids))
    empty = np.empty(0, dtype=np.intp)
    batch = _batch_edges(faces, labels, [key for key, _ in groups]) if len(groups) > 2 else None
    output = []
    for key, ids in sorted(groups):
        paired = (
            None
            if batch is None
            else tuple(
                3 * np.searchsorted(ids, slots // 3) + slots % 3 for slots in batch.get(key, (empty, empty))
            )
        )
        mesh = _topology(vertices, faces, ids, paired)
        area = np.bincount(mesh.component, weights=mesh.area)
        leaf = []
        for shell in np.argsort(-area, kind="stable")[:6]:
            if area[shell] < 0.09 * mesh.area.sum() or area[shell] <= 0:
                break
            domain = mesh.component == shell
            orientation = _orientation(mesh, domain)
            faces_here = list(_fascia(mesh, domain, key, orientation))
            paired_here = _paired(mesh, domain, key, orientation)
            if paired_here:
                code = blake2s(ids[domain].astype("<u4", copy=False).data, digest_size=8).hexdigest()
                for mask, info in paired_here:
                    info["family"] = f"opposed_skin:{key}:{code}"
                    info["physicalJoinVerified"] = False
                    faces_here.append((mask, info))
            for mask, info in faces_here:
                leaf.append((ids[mask], info))
        leaf.sort(key=lambda row: (row[1]["method"], int(row[0][0])))
        shortlist = leaf[:_MAX_PARENT_CANDIDATES]
        paired_members = {}
        for _, facts in shortlist:
            if facts["method"] == "paired_rim_skin":
                family = facts["family"]
                paired_members[family] = paired_members.get(family, 0) + 1
        shortlist = [
            (native, facts)
            for native, facts in shortlist
            if facts["method"] != "paired_rim_skin" or paired_members[facts["family"]] == 2
        ]
        numbered = [
            (native, dict(facts, id=i, faceCount=len(native)))
            for i, (native, facts) in enumerate(shortlist, 1)
        ]
        pairs = {}
        for native, facts in numbered:
            if facts["method"] == "paired_rim_skin":
                existing = pairs.get(facts["family"])
                if existing is None:
                    pairs[facts["family"]] = facts
                else:
                    facts["oppositeId"] = existing["id"]
                    existing["oppositeId"] = facts["id"]
            output.append((native, facts))
    return output, {
        "status": "batch_face_budget" if len(groups) < len(eligible) else "ok",
        "candidates": len(output),
        "activeFaces": scanned,
        "scannedParents": len(groups),
        "skippedParents": len([key for key, _ in leaves if key > 0]) - len(groups),
    }
