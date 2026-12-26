"""Native planar fit surfaces and finite protrusions from a selected region."""

from dataclasses import dataclass
from hashlib import blake2s

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _label
from cym_surface import _block_outside_edges, _face_geometry
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import ConvexHull, QhullError

_MAX_NATIVE_FACES = 2_000_000
_MAX_PARENT_FACES = 240_000
_MAX_CANDIDATE_SEEDS = 20
_MAX_SECTION_FACES = 58_000
_MAX_OPTIONS = 6
_FLAT_STEP = np.cos(np.deg2rad(0.42))
_NORMAL_ROOM = np.cos(np.deg2rad(8))
_RAY_ANGLES = 2 * np.pi * (np.arange(48) + 0.37) / 48
_RAYS = np.c_[np.cos(_RAY_ANGLES), np.sin(_RAY_ANGLES)]


@dataclass
class _Mesh:
    vertices: np.ndarray
    faces: np.ndarray
    triangles: np.ndarray
    centers: np.ndarray
    normals: np.ndarray
    area: np.ndarray
    a: np.ndarray
    b: np.ndarray
    edges: np.ndarray
    lengths: np.ndarray
    folds: np.ndarray
    cosine: np.ndarray
    open_lengths: np.ndarray
    shell: np.ndarray
    shell_area: np.ndarray
    size: float


@dataclass
class _Cap:
    seed: np.ndarray
    center: np.ndarray
    frame: np.ndarray
    hull: ConvexHull
    profile: np.ndarray
    width: float
    area: float
    shell: int


def _components(count, a, b):
    adjacency = coo_matrix((np.ones(len(a), dtype=np.uint8), (a, b)), shape=(count, count)).tocsr()
    return connected_components(adjacency, directed=False)[1]


def _topology(vertices, native_faces, scope):
    faces = native_faces[scope]
    normals, doubled = _face_geometry(vertices, faces)
    a, b = native_manifold_edges(faces)
    i, j = a // 3, b // 3
    edges = np.c_[faces[i, a % 3], faces[i, (a + 1) % 3]]
    cut = vertices[edges[:, 1]] - vertices[edges[:, 0]]
    lengths = np.linalg.norm(cut, axis=1)
    use = (doubled[i] > 0) & (doubled[j] > 0) & (lengths > 0)
    if len(faces) < len(native_faces):
        use &= ~_block_outside_edges(native_faces, scope, native_edge_keys(edges[:, 0], edges[:, 1]))
    i, j, edges, lengths = i[use], j[use], edges[use], lengths[use]
    fold = np.einsum("ij,ij->i", np.cross(normals[i], normals[j]), cut[use]) / lengths
    cosine = np.einsum("ij,ij->i", normals[i], normals[j])
    matched = np.zeros(faces.size, dtype=bool)
    matched[a[use]] = True
    matched[b[use]] = True
    slots = np.flatnonzero(~matched)
    fi, side = slots // 3, slots % 3
    stray = vertices[faces[fi, side]] - vertices[faces[fi, (side + 1) % 3]]
    open_lengths = np.bincount(fi, weights=np.linalg.norm(stray, axis=1), minlength=len(faces))
    shell = _components(len(faces), i, j)
    area = doubled * 0.5
    triangles = vertices[faces]
    mass = np.bincount(shell, weights=area)
    size = float(np.ptp(vertices[np.unique(faces)], axis=0).max())
    return _Mesh(
        vertices,
        faces,
        triangles,
        triangles.mean(axis=1),
        normals,
        area,
        i,
        j,
        edges,
        lengths,
        fold,
        cosine,
        open_lengths,
        shell,
        mass,
        size,
    )


def _basis(normal):
    ref = np.eye(3)[np.argmin(np.abs(normal))]
    tangent = ref - (ref @ normal) * normal
    tangent /= np.linalg.norm(tangent)
    return np.column_stack((tangent, np.cross(normal, tangent), normal))


def _cap(mesh, component, seed, total, cap_area):
    shell = mesh.shell[seed[0]]
    outward = np.average(mesh.normals[seed], weights=mesh.area[seed], axis=0)
    size = np.linalg.norm(outward)
    if size < 0.98:
        return None
    outward /= size
    center = np.average(mesh.centers[seed], weights=mesh.area[seed], axis=0)
    frame = _basis(outward)
    xyz = (mesh.vertices[np.unique(mesh.faces[seed])] - center) @ frame
    try:
        hull = ConvexHull(xyz[:, :2])
    except QhullError:
        return None
    width = float(4 * hull.volume / hull.area)
    if (
        width < 0.032 * mesh.size
        or np.ptp(xyz[:, 2]) > 0.035 * width
        or cap_area < 0.54 * hull.volume
        or hull.volume / width**2 > 1.55
    ):
        return None
    on_border = (component[mesh.a] == component[seed[0]]) != (component[mesh.b] == component[seed[0]])
    perimeter = mesh.lengths[on_border].sum()
    if not perimeter:
        return None
    convex = mesh.lengths[on_border & (mesh.folds > 0.24)].sum() / perimeter
    concave = mesh.lengths[on_border & (mesh.folds < -0.18)].sum() / perimeter
    if cap_area < 0.024 * mesh.shell_area[shell] and convex < 0.38:
        return None
    if cap_area > 0.33 * total or concave > 0.75:
        return None
    return _Cap(seed, center, frame, hull, xyz[hull.vertices, :2], width, cap_area, int(shell))


def _seed_caps(mesh):
    smooth = mesh.cosine >= _FLAT_STEP
    component = _components(len(mesh.faces), mesh.a[smooth], mesh.b[smooth])
    area = np.bincount(component, weights=mesh.area)
    count = np.bincount(component)
    total = float(area.sum())
    candidates = np.flatnonzero((area >= 0.0013 * total) & (count >= 2))
    order = np.argsort(-area[candidates], kind="stable")[:_MAX_CANDIDATE_SEEDS]
    membership = np.argsort(component, kind="stable")
    limits = np.r_[0, count.cumsum()]
    caps = []
    for key in candidates[order]:
        seed = membership[limits[key] : limits[key + 1]]
        cap = _cap(mesh, component, seed, total, area[key])
        if cap is not None:
            caps.append(cap)
    return caps


def _connected(mesh, selected, seed):
    if not selected[seed]:
        return np.zeros(len(selected), dtype=bool)
    edges = selected[mesh.a] & selected[mesh.b]
    ids = np.flatnonzero(selected)
    a, b = np.searchsorted(ids, mesh.a[edges]), np.searchsorted(ids, mesh.b[edges])
    components = _components(len(ids), a, b)
    selected[ids] = components == components[np.searchsorted(ids, seed)]
    return selected


def _cross(a, b):
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def _ray_distances(a, edge):
    determinant = _cross(_RAYS[:, None], edge)
    with np.errstate(divide="ignore", invalid="ignore"):
        distance = _cross(a, edge) / determinant
        position = _cross(a, _RAYS[:, None]) / determinant
    valid = (distance > 0) & (position >= 0) & (position <= 1)
    return np.min(np.where(valid, distance, np.inf), axis=1)


def _section(tri, depth):
    chosen = (tri[:, :, 2].min(axis=1) < depth) & (tri[:, :, 2].max(axis=1) > depth)
    sliced = tri[chosen]
    if not len(sliced):
        return np.full(len(_RAYS), np.inf)
    adjacent = np.roll(sliced, -1, axis=1)
    crossed = (sliced[:, :, 2] < depth) != (adjacent[:, :, 2] < depth)
    a, b = sliced[crossed], adjacent[crossed]
    section = a[:, :2] + (b[:, :2] - a[:, :2]) * ((depth - a[:, 2]) / (b[:, 2] - a[:, 2]))[:, None]
    segments = section.reshape(-1, 2, 2)
    return _ray_distances(segments[:, 0], segments[:, 1] - segments[:, 0])


def _cross_sections(points, cap):
    width = cap.width
    # Work around the cap; remote intersected shells cannot certify a seat.
    box = (points[:, :, :2].min(axis=1) < 2.2 * width).all(axis=1)
    box &= (points[:, :, :2].max(axis=1) > -2.2 * width).all(axis=1)
    box &= points[:, :, 2].min(axis=1) < 1.48 * width
    box &= points[:, :, 2].max(axis=1) > -0.15 * width
    section_points = points[box]
    lo = section_points[:, :, 2].min(axis=1)
    hi = section_points[:, :, 2].max(axis=1)
    profile = _ray_distances(cap.profile, np.roll(cap.profile, -1, axis=0) - cap.profile)
    if not np.isfinite(profile).all():
        return None
    stages = []
    for position in (-0.137, 0.097, 0.161, 0.299, 0.427, 0.611, 0.791, 1.079):
        depth = position * width
        crossing = section_points[(lo < depth) & (hi > depth)]
        if len(crossing) > _MAX_SECTION_FACES:
            return None
        stages.append(_section(crossing, depth) / profile)
    return np.asarray(stages)


def _outer_boundary(mesh, keep):
    ix = keep[mesh.a] != keep[mesh.b]
    if np.count_nonzero(ix) < 3:
        return None
    lengths = mesh.lengths[ix]
    total = lengths.sum()
    if mesh.open_lengths[keep].sum() > 0.025 * total:
        return None
    _, links, degree = np.unique(mesh.edges[ix], return_inverse=True, return_counts=True)
    links = links.reshape(-1, 2)
    # A small touching corner can join two cycles at one vertex. Open or
    # extensive branched boundaries provide no usable closed perimeter.
    bifurcating = (degree[links] > 2).any(axis=1)
    branch_fraction = float(lengths[bifurcating].sum() / total)
    if np.any(degree % 2) or branch_fraction > 0.035:
        return None
    loops = _components(len(degree), *links.T)
    around = np.bincount(loops[links[:, 0]], weights=lengths)
    closure = float(around.max() / total)
    if closure < 0.86:
        return None
    return ix, lengths, closure, branch_fraction


def _planar_fit(mesh, cap, axis_depth, normal_fit, sections):
    if cap.area < 0.025 * mesh.shell_area[cap.shell]:
        return None
    # A trimmed plane still approximates its neighboring section. A
    # polygonal facet on a rounded surface flares immediately outside it.
    near = (sections[1] > 0.75) & (sections[1] < 1.28)
    if near.mean() < 0.79 or np.mean(sections[0] < 1.42) > 0.13:
        return None
    interior = sections[3:7]
    change = (
        near & np.isfinite(interior) & ((interior > 1.16 * sections[1]) | (interior < 0.84 * sections[1]))
    )
    amount = float(change.mean(axis=1).max())
    if amount < 0.42:
        return None
    slab = (axis_depth >= -0.025 * cap.width).all(axis=1) & (axis_depth <= 0.031 * cap.width).all(axis=1)
    ready = slab & (normal_fit >= _NORMAL_ROOM) & (mesh.shell == cap.shell)
    ready[cap.seed] = True
    keep = _connected(mesh, ready, cap.seed[0])
    boundary = _outer_boundary(mesh, keep)
    if boundary is None:
        return None
    ix, lengths, closed, branch = boundary
    steep = float(lengths[mesh.cosine[ix] < np.cos(np.deg2rad(45))].sum() / lengths.sum())
    if steep < 0.45:
        return None
    return keep, {
        "steepRimLengthFraction": steep,
        "nearSectionCoverage": float(near.mean()),
        "crossSectionChangeFraction": amount,
        "closedRimFraction": closed,
        "branchedRimLengthFraction": branch,
    }


def _stable_end_rim(mesh, cap, depth, alignment, keep):
    """Finish a slightly warped contact face at a closed, crease-stable perimeter."""
    # A component grown across folds below 30 degrees, bordered everywhere
    # by at least 60 degrees, is identical over that entire crease interval.
    passable = mesh.cosine > np.cos(np.deg2rad(30))
    labels = _components(len(mesh.faces), mesh.a[passable], mesh.b[passable])
    full = labels == labels[cap.seed[0]]
    extra = full & ~keep
    if not extra.any() or not full[keep].all() or mesh.open_lengths[full].any():
        return None
    if mesh.area[extra].sum() > 0.15 * mesh.area[full].sum():
        return None
    boundary = _outer_boundary(mesh, full)
    if boundary is None:
        return None
    rim, _, closed, branch = boundary
    if branch or closed < 1 - 1e-8 or (mesh.cosine[rim] > np.cos(np.deg2rad(60))).any():
        return None
    # A chamfer can also end at a sharp border. Only cross a predominantly
    # smooth continuation and keep the recovered skin shallow and front-facing.
    crossing = (keep[mesh.a] != keep[mesh.b]) & full[mesh.a] & full[mesh.b]
    span = mesh.lengths[crossing].sum()
    if not span:
        return None
    smooth = mesh.lengths[crossing & (mesh.cosine >= _NORMAL_ROOM)].sum() / span
    if smooth < 0.75 or np.abs(depth[extra]).max() > 0.05 * cap.width:
        return None
    if (alignment[extra] < np.cos(np.deg2rad(35))).any():
        return None
    # Most of the extension must remain within twice the seed's normal
    # tolerance. A few narrow triangles can carry noisy normals at the rim.
    steep_area = mesh.area[extra & (alignment < np.cos(np.deg2rad(16)))].sum()
    if steep_area > 0.05 * mesh.area[extra].sum():
        return None
    return full, {
        "rimExtensionFaces": int(extra.sum()),
        "smoothCrossingFraction": float(smooth),
        "steepRimLengthFraction": 1.0,
        "closedRimFraction": float(min(1, closed)),
        "branchedRimLengthFraction": float(branch),
    }


def _distance_summary(points, halfplanes, width):
    # Only walls near this profile are projected against all hull facets.
    d = np.full((len(points), 3), np.inf)
    edge_index = np.zeros(len(points), dtype=np.intp)
    within = np.max(np.abs(points[:, :, :2]), axis=(1, 2)) < 1.3 * width
    within &= points[:, :, 2].min(axis=1) >= -0.055 * width
    within &= points[:, :, 2].max(axis=1) <= 1.55 * width
    own = np.flatnonzero(within)
    if len(own) * len(halfplanes) > 1_400_000:
        return d, edge_index
    for group in np.array_split(own, max(1, int(np.ceil(len(own) / 2048)))):
        dist = points[group, :, :2] @ halfplanes[:, :2].T + halfplanes[:, 2]
        d[group] = dist.max(axis=2)
        edge_index[group] = dist.mean(axis=1).argmax(axis=1)
    return d, edge_index


def _wall_slope(mesh, cap):
    """Estimate the common inward tangent to the walls at a cap's perimeter."""
    seed = np.zeros(len(mesh.faces), dtype=bool)
    seed[cap.seed] = True
    rim = seed[mesh.a] != seed[mesh.b]
    outside = np.where(seed[mesh.a[rim]], mesh.b[rim], mesh.a[rim])
    length = mesh.lengths[rim]
    normals = mesh.normals[outside] @ cap.frame
    # Admit tilts up to 45 degrees. An inward vector (u,v,-1) is
    # orthogonal to each wall normal, even when side triangles are narrow.
    good = np.abs(normals[:, 2]) <= np.sqrt(0.5)
    for _ in range(2):
        if good.sum() < 3 or length[good].sum() < 0.72 * length.sum():
            return None
        weighted = normals[good] * np.sqrt(length[good, None])
        slope, _, _, spread = np.linalg.lstsq(weighted[:, :2], weighted[:, 2], rcond=None)
        if spread[1] < 0.25 * spread[0]:
            return None
        residual = normals[:, :2] @ slope - normals[:, 2]
        good &= np.abs(residual) < np.sin(np.deg2rad(5))
    tilt = np.linalg.norm(slope)
    if not np.tan(np.deg2rad(8)) < tilt <= 1 or length[good].sum() < 0.72 * length.sum():
        return None
    return slope, float(length[good].sum() / length.sum())


def _tenon(mesh, cap, local, normal_fit, sections):
    initial = (sections[1] > 0.82) & (sections[1] < 1.18)
    shoulders = np.isfinite(sections[3:]) & (sections[3:] > 1.18)
    reach = float(shoulders.mean(axis=1).max())
    if initial.mean() < 0.72 or reach < 0.42 or np.mean(sections[0] < 1.38) > 0.13:
        return None
    planes = cap.hull.equations
    d, sides = _distance_summary(local, planes, cap.width)
    outward = mesh.normals @ cap.frame[:, :2]
    agreement = np.einsum("ij,ij->i", outward, planes[sides, :2])
    w = cap.width
    walls = (
        (d.max(axis=1) < 0.095 * w)
        & (d.mean(axis=1) > -0.11 * w)
        & (agreement > 0.76)
        & (np.abs(normal_fit) < 0.52)
        & (mesh.shell == cap.shell)
    )
    # Small cap-side fillets can keep the end joined to the extrusion wall.
    junction = (
        (d.max(axis=1) < 0.04 * w)
        & (normal_fit > 0.38)
        & (local[:, :, 2].max(axis=1) < 0.055 * w)
        & (mesh.shell == cap.shell)
    )
    own = walls | junction
    own[cap.seed] = True
    keep = _connected(mesh, own, cap.seed[0])
    wall = keep & walls
    wall_area = mesh.area[wall].sum()
    if wall_area < 0.27 * cap.area:
        return None
    accurate = wall & (np.abs(normal_fit) < 0.21) & (np.abs(d).max(axis=1) < 0.04 * w)
    prismatic = float(mesh.area[accurate].sum() / wall_area)
    boundary = _outer_boundary(mesh, keep)
    if boundary is None:
        return None
    ix, lengths, closure, branch = boundary
    depth = -(mesh.vertices[mesh.edges[ix]].mean(axis=1) - cap.center) @ cap.frame[:, 2] / w
    near_base = depth >= 0.075
    shallow_fold = float(lengths[(mesh.folds[ix] < -0.035) & near_base].sum() / lengths.sum())
    sharp_fold = float(lengths[(mesh.folds[ix] < -0.13) & near_base].sum() / lengths.sum())
    has_shoulder = sharp_fold >= 0.25 or (shallow_fold >= 0.065 and reach >= 0.52 and prismatic >= 0.40)
    if (
        np.median(depth) < 0.13
        or np.quantile(depth, 0.9) > 1.30
        or lengths[near_base].sum() < 0.83 * lengths.sum()
        or not has_shoulder
    ):
        return None
    return keep, {
        "nearSectionCoverage": float(initial.mean()),
        "shoulderExpansionFraction": reach,
        "concaveShoulderFraction": shallow_fold,
        "sharpConcaveShoulderFraction": sharp_fold,
        "prismaticWallAreaFraction": prismatic,
        "closedRimFraction": closure,
        "branchedRimLengthFraction": branch,
        "depthRangeInWidths": np.quantile(depth, [0.10, 0.50, 0.90]).tolist(),
    }


def _profile_solid(points, width):
    azimuth = 2 * np.pi * np.arange(20) / 20
    side = np.c_[np.cos(azimuth), np.sin(azimuth)]
    distance = np.max(points[:, :2] @ side.T, axis=0) + 0.017 * width
    right = np.roll(side, -1, axis=0)
    corners = np.linalg.solve(
        np.stack((side, right), axis=1), np.c_[distance, np.roll(distance, -1)][:, :, None]
    )[:, :, 0]
    return corners.tolist()


def _camera(direction, zoom, center):
    x, y, z = direction / np.linalg.norm(direction)
    return [
        float(np.degrees(np.arctan2(x, -y)) % 360),
        float(np.degrees(np.arcsin(np.clip(z, -1, 1))) % 360),
        zoom,
        center.tolist(),
    ]


def _native_digest(ids, faces):
    digest = blake2s(np.ascontiguousarray(ids, dtype="<u4").data, digest_size=16)
    digest.update(np.ascontiguousarray(faces, dtype="<u4").data)
    return digest.hexdigest()


def propose_fit_candidates(vertices, faces, labels, *, parent, complete=False, refine=False):
    """Return disjoint optional native masks and replayable three-dimensional geometry evidence."""
    parent = _label(parent)
    if not parent:
        raise ValueError("Choose a positive fit parent")
    v, f, labels = map(np.asarray, (vertices, faces, labels))
    if len(f) > _MAX_NATIVE_FACES or len(v) > 3_000_000:
        return [], {"status": "native_face_budget"}
    if (
        v.ndim != 2
        or v.shape[1:] != (3,)
        or v.dtype.kind not in "fiu"
        or f.ndim != 2
        or f.shape[1:] != (3,)
        or f.dtype.kind not in "iu"
        or labels.shape != (len(f),)
        or labels.dtype.kind not in "iu"
        or (len(f) and (f.min() < 0 or f.max() >= len(v)))
    ):
        raise ValueError("Invalid native fit mesh or labels")
    scope = labels == parent
    count = int(scope.sum())
    if not 12 <= count <= _MAX_PARENT_FACES:
        return [], {"status": "parent_face_budget_or_empty", "faces": count}
    if not np.isfinite(v).all():
        raise ValueError("Fit vertices must be finite")
    mesh = _topology(v.astype(float, copy=False), f, scope)
    native = np.flatnonzero(scope)
    caps = _seed_caps(mesh)
    choices = []
    for cap in caps:
        local = (mesh.triangles - cap.center) @ cap.frame
        local[:, :, 2] *= -1
        normal_fit = mesh.normals @ cap.frame[:, 2]
        projection = _wall_slope(mesh, cap)
        sampled = local
        wall_fit = normal_fit
        if projection is not None:
            slope, support = projection
            sampled = local.copy()
            sampled[:, :, :2] -= sampled[:, :, 2:] * slope
            wall_fit = normal_fit - mesh.normals @ (cap.frame[:, :2] @ slope)
        sections = _cross_sections(sampled[mesh.shell == cap.shell], cap)
        if sections is None:
            continue
        during = _tenon(mesh, cap, sampled, wall_fit, sections)
        method = "protruding_tenon"
        if during is None:
            if projection is not None:
                sampled = local
                projection = None
                sections = _cross_sections(local[mesh.shell == cap.shell], cap)
                if sections is None:
                    continue
            during = _planar_fit(mesh, cap, local[:, :, 2], normal_fit, sections)
            method = "planar_fit"
        if during is None:
            continue
        keep, evidence = during
        ids = native[keep].astype(np.uint32)
        if complete and method == "planar_fit":
            from cym_detail_holes import enclosed_detail_faces

            additions = enclosed_detail_faces(v, f, labels, parent, ids, flat=True)
            if len(additions):
                updated = keep.copy()
                updated[np.searchsorted(native, additions)] = True
                boundary = _outer_boundary(mesh, updated)
                if boundary is not None:
                    ix, lengths, closed, branch = boundary
                    steep = float(lengths[mesh.cosine[ix] < np.cos(np.deg2rad(45))].sum() / lengths.sum())
                    if steep >= 0.45:
                        keep = updated
                        ids = native[keep].astype(np.uint32)
                        evidence.update(
                            steepRimLengthFraction=steep, closedRimFraction=closed,
                            branchedRimLengthFraction=branch, enclosedFaces=len(additions),
                        )
        if refine and method == "planar_fit" and evidence["steepRimLengthFraction"] < 1:
            extended = _stable_end_rim(mesh, cap, local[:, :, 2], normal_fit, keep)
            if extended is not None:
                keep, proof = extended
                ids = native[keep].astype(np.uint32)
                evidence.update(proof)
        if any(
            np.intersect1d(ids, old, assume_unique=True).size > 0.70 * min(len(ids), len(old))
            for old, _ in choices
        ):
            continue
        world_normal = cap.frame[:, 2]
        detail_zoom = float(np.clip(0.94 * mesh.size / cap.width, 0.68, 2.8))
        zoom = min(1.05, detail_zoom)
        local_points = sampled[keep].reshape(-1, 3)
        low, high = -float(local_points[:, 2].max()), -float(local_points[:, 2].min())
        constraint = {
            "kind": "profile_extrusion",
            "originWorld": cap.center.tolist(),
            "basisWorld": cap.frame.tolist(),
            "profile": _profile_solid(local_points, cap.width),
            "bounds": [low - 0.025 * cap.width, high + 0.025 * cap.width],
        }
        if projection is not None:
            constraint["inwardSlope"] = slope.tolist()
            evidence["wallSupportLengthFraction"] = support
            evidence["inwardVectorWorld"] = (cap.frame @ [*slope, -1]).tolist()
        top = _camera(world_normal, zoom, cap.center)
        oblique = _camera(world_normal + 0.90 * cap.frame[:, 0], zoom, cap.center)
        rim = keep[mesh.a] != keep[mesh.b]
        outside = np.unique(np.where(keep[mesh.a[rim]], mesh.b[rim], mesh.a[rim]))
        facts = {
            "method": method,
            "parent": parent,
            "nativeDigest": _native_digest(ids, f[ids]),
            "centerWorld": cap.center.tolist(),
            "normalWorld": world_normal.tolist(),
            "camera": [top[0], (top[1] + 180.0) % 360.0 - 180.0],
            "cameras": [top, oblique],
            "detailZoom": detail_zoom,
            "adjacentGeometry": {
                "nativeSharedEdges": int(rim.sum()),
                "neighborFaces": len(outside),
                "rimLength": float(mesh.lengths[rim].sum()),
            },
            "faceCount": len(ids),
            "capFaceCount": len(cap.seed),
            "area": float(mesh.area[keep].sum()),
            "areaFraction": float(mesh.area[keep].sum() / mesh.area.sum()),
            "width": cap.width,
            "evidence": evidence,
            "constraint": constraint,
        }
        choices.append((ids, facts))
        if len(choices) >= _MAX_OPTIONS:
            break
    return choices, {"status": "ok", "faces": count, "seeds": len(caps), "candidates": len(choices)}


def validate_fit_constraint(vertices, faces, ids, facts):
    """Re-render the bounded OpenSCAD profile and validate the submitted native faces."""
    from cym_solid import solid_profile

    v, f, ids = map(np.asarray, (vertices, faces, ids))
    if (
        ids.ndim != 1
        or ids.dtype.kind not in "iu"
        or not len(ids)
        or ids.min() < 0
        or ids.max() >= len(f)
        or np.any(ids[1:] <= ids[:-1])
        or _native_digest(ids, f[ids]) != facts.get("nativeDigest")
    ):
        raise ValueError("Native fit selection changed")
    try:
        shape = facts["constraint"]
        origin = np.asarray(shape["originWorld"], dtype=float)
        frame = np.asarray(shape["basisWorld"], dtype=float)
        near, far = map(float, shape["bounds"])
        if (
            shape["kind"] != "profile_extrusion"
            or origin.shape != (3,)
            or frame.shape != (3, 3)
            or not np.isfinite(origin).all()
            or not np.isfinite(frame).all()
            or not np.allclose(frame.T @ frame, np.eye(3), atol=1e-7)
            or np.linalg.det(frame) < 0.999999
            or not np.allclose(origin, facts["centerWorld"], atol=1e-8, rtol=0)
            or not np.allclose(frame[:, 2], facts["normalWorld"], atol=1e-8, rtol=0)
            or near >= far
        ):
            raise ValueError("Invalid OpenSCAD constraint")
        section = (v[np.unique(f[ids])] - origin) @ frame
        if "inwardSlope" in shape or "inwardVectorWorld" in facts["evidence"]:
            slope = np.asarray(shape["inwardSlope"], dtype=float)
            inward = np.asarray(facts["evidence"]["inwardVectorWorld"], dtype=float)
            if (
                facts["method"] != "protruding_tenon"
                or slope.shape != (2,)
                or inward.shape != (3,)
                or not np.isfinite(slope).all()
                or np.linalg.norm(slope) > 1
                or not np.allclose(inward, frame @ [*slope, -1], atol=1e-8, rtol=0)
            ):
                raise ValueError("Invalid extrusion slope")
            # Local z is outward, whereas discovery measures depth inward.
            section[:, :2] += section[:, 2:] * slope
        rim = solid_profile(shape["profile"], near, far)
        cutoff = 0.0004 * float(facts["width"])
        if not np.isfinite(cutoff) or cutoff <= 0:
            raise ValueError("Invalid native fit width")
        hull = ConvexHull(rim)
        polygon_area = abs(float(rim[:, 0] @ np.roll(rim[:, 1], -1) - rim[:, 1] @ np.roll(rim[:, 0], -1))) / 2
        halfspaces = hull.equations
        if (
            abs(polygon_area - hull.volume) > 1e-7 * hull.volume
            or np.ptp(rim, axis=0).min() <= 0
            or not np.isfinite(section).all()
            or np.any(section[:, 2] < near - cutoff)
            or np.any(section[:, 2] > far + cutoff)
            or (section[:, :2] @ halfspaces[:, :2].T + halfspaces[:, 2]).max() > cutoff
        ):
            raise ValueError("Native fit faces lie outside the certified profile")
    except (KeyError, TypeError, RuntimeError, QhullError) as error:
        raise ValueError("Unable to replay the bounded OpenSCAD fit") from error
    return True
