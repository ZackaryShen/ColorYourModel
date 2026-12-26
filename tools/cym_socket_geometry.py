"""Find bounded blind recesses from native concavity, walls and opening depth."""

from dataclasses import dataclass
from math import asin, atan2, degrees

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _label
from cym_surface import _block_outside_edges, _face_geometry
from cym_views import _rasterize
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import ConvexHull, QhullError

_MAX_NATIVE_FACES = 2_000_000
_MAX_PARENT_FACES = 170_000
_MAX_SEEDS = 28
_MAX_VISIBILITY = 10
_MAX_DEPTH_SEEDS = 10
_DEPTH_SIZE = 110


@dataclass
class _Mesh:
    faces: np.ndarray
    centers: np.ndarray
    normals: np.ndarray
    area: np.ndarray
    a: np.ndarray
    b: np.ndarray
    edges: np.ndarray
    lengths: np.ndarray
    convexity: np.ndarray
    smoothness: np.ndarray
    outside: np.ndarray


def _topology(vertices, faces, ids):
    own = faces[ids]
    normals, area = _face_geometry(vertices, own)
    centers = vertices[own].mean(axis=1)
    source, target = native_manifold_edges(own)
    a, b = source // 3, target // 3
    edges = np.column_stack((own[a, source % 3], own[a, (source + 1) % 3]))
    delta = vertices[edges[:, 1]] - vertices[edges[:, 0]]
    length = np.linalg.norm(delta, axis=1)
    valid = (area[a] > 0) & (area[b] > 0) & (length > 0)
    if len(ids) < len(faces):
        parent = np.zeros(len(faces), dtype=bool)
        parent[ids] = True
        valid &= ~_block_outside_edges(faces, parent, native_edge_keys(edges[:, 0], edges[:, 1]))
    a, b = a[valid], b[valid]
    cross = np.cross(normals[a], normals[b])
    convexity = np.einsum("ij,ij->i", cross, delta[valid]) / length[valid]
    smoothness = np.einsum("ij,ij->i", normals[a], normals[b])
    unseen = np.ones(3 * len(own), dtype=bool)
    unseen[source[valid]] = False
    unseen[target[valid]] = False
    slots = np.flatnonzero(unseen)
    f, i = slots // 3, slots % 3
    open_length = np.linalg.norm(vertices[own[f, i]] - vertices[own[f, (i + 1) % 3]], axis=1)
    outside = np.bincount(f, weights=open_length, minlength=len(own))
    return _Mesh(
        own, centers, normals, area, a, b, edges[valid], length[valid], convexity, smoothness, outside
    )


def _components(size, a, b):
    adjacency = coo_matrix((np.ones(len(a), np.uint8), (a, b)), shape=(size, size)).tocsr()
    return connected_components(adjacency, directed=False)


def _frame(normal):
    axis = np.eye(3)[np.argmin(np.abs(normal))]
    tangent = axis - (axis @ normal) * normal
    tangent /= np.linalg.norm(tangent)
    return np.column_stack((tangent, np.cross(normal, tangent), normal))


def _percentile(values, weights, quantile):
    order = np.argsort(values)
    return float(np.interp(quantile * weights.sum(), np.cumsum(weights[order]), values[order]))


def _flat_seeds(vertices, mesh):
    total = mesh.area.sum()
    size = np.ptp(vertices[np.unique(mesh.faces)], axis=0).max()
    previous = []
    for degrees_ in (0.12, 0.26):
        smooth = mesh.smoothness >= np.cos(np.deg2rad(degrees_))
        count, component = _components(len(mesh.faces), mesh.a[smooth], mesh.b[smooth])
        area = np.bincount(component, weights=mesh.area, minlength=count)
        transition = component[mesh.a] != component[mesh.b]
        indexes = np.r_[component[mesh.a[transition]], component[mesh.b[transition]]]
        lengths = mesh.lengths[transition]
        perimeter = np.bincount(indexes, weights=np.tile(lengths, 2), minlength=count)
        convexity = mesh.convexity[transition]
        concavity = np.bincount(indexes, weights=np.tile(lengths * (convexity < -0.14), 2), minlength=count)
        choices = np.flatnonzero(
            (area >= 0.00024 * total)
            & (area <= 0.15 * total)
            & (perimeter > 0)
            & (concavity >= 0.17 * perimeter)
        )
        for key in choices:
            ids = np.flatnonzero(component == key)
            if len(ids) < 2:
                continue
            weights = mesh.area[ids]
            normal = np.average(mesh.normals[ids], weights=weights, axis=0)
            if np.linalg.norm(normal) < 0.90:
                continue
            normal /= np.linalg.norm(normal)
            center = np.average(mesh.centers[ids], weights=weights, axis=0)
            points = vertices[np.unique(mesh.faces[ids])] - center
            basis = _frame(normal)
            local = points @ basis
            if np.ptp(local[:, 2]) > 0.11 * np.sqrt(weights.sum() / 2):
                continue
            try:
                hull = ConvexHull(local[:, :2])
            except QhullError:
                continue
            width = float(4.0 * hull.volume / hull.area)
            if width <= 0 or width < 0.014 * size:
                continue
            if weights.sum() < 0.54 * hull.volume:
                continue
            if any(
                np.intersect1d(ids, old[1], assume_unique=True).size >= 0.82 * min(len(ids), len(old[1]))
                for old in previous
            ):
                continue
            rank = float(concavity[key] / perimeter[key])
            previous.append((rank, ids, center, basis, hull, width))
    return sorted(previous, key=lambda row: -(row[0] * mesh.area[row[1]].sum()))[:_MAX_SEEDS]


def _rim(mesh, keep, vertices, center, basis, width):
    cut = keep[mesh.a] != keep[mesh.b]
    rim_edges = mesh.edges[cut]
    lengths = mesh.lengths[cut]
    if len(rim_edges) < 3 or mesh.outside[keep].sum() > 0.028 * lengths.sum():
        return None
    points, inverse, degree = np.unique(rim_edges, return_inverse=True, return_counts=True)
    links = inverse.reshape(-1, 2)
    if np.any(degree != 2):
        return None
    count, circuits = _components(len(points), *links.T)
    perimeter = np.bincount(circuits[links[:, 0]], weights=lengths, minlength=count)
    main = int(perimeter.argmax())
    closure = float(perimeter[main] / perimeter.sum())
    if closure < 0.83:
        return None
    boundary = vertices[rim_edges].mean(axis=1) - center
    depths = boundary @ basis[:, 2]
    on_outer = circuits[links[:, 0]] == main
    lower, depth, upper = [_percentile(depths[on_outer], lengths[on_outer], q) for q in (0.12, 0.50, 0.88)]
    if depth < 0.13 * width or lower < max(0.045 * width, 0.26 * depth) or upper - lower > 0.75 * depth:
        return None
    outer = np.where(keep[mesh.a[cut]], mesh.b[cut], mesh.a[cut])
    normal_z = mesh.normals[outer] @ basis[:, 2]
    convex = mesh.convexity[cut]
    supported = (normal_z > 0.28) | (convex > 0.43)
    lip = float(lengths[supported & on_outer].sum() / perimeter[main])
    if lip < 0.68:
        return None
    outline = (vertices[points[circuits == main]] - center) @ basis[:, :2]
    try:
        hull = ConvexHull(outline)
    except QhullError:
        return None
    if np.max(hull.equations[:, 2]) > -0.034 * width:
        return None
    return {
        "depth": float(depth),
        "lower": float(lower),
        "upper": float(upper),
        "closure": closure,
        "lip": lip,
        "aperture": float(hull.volume),
        "polygon": outline,
    }


def _grow(vertices, mesh, seed, loosen):
    _concavity, floor, center, basis, shape, width = seed
    local = (mesh.centers - center) @ basis
    normal = mesh.normals @ basis
    distance = np.linalg.norm(local[:, :2], axis=1)
    ring = (local[:, 2] > -0.064 * width) & (local[:, 2] < 2.1 * width) & (distance < 2.1 * width)
    inward = np.einsum("ij,ij->i", normal[:, :2], local[:, :2])
    wall = ring & (normal[:, 2] < 0.84 + loosen) & (normal[:, 2] > -0.67) & (inward < -0.025 * width)
    local_ids = np.flatnonzero(wall)
    # An unrestricted curved hull can have the right normal but lies past the mouth footprint.
    for start in range(0, len(local_ids), 512):
        ids = local_ids[start : start + 512]
        outside = local[ids, :2] @ shape.equations[:, :2].T + shape.equations[:, 2]
        wall[ids] &= outside.max(axis=1) <= (0.40 + loosen) * width
    wall[floor] = True
    use = wall[mesh.a] & wall[mesh.b] & (mesh.convexity < 0.49 + loosen) & (mesh.smoothness > -0.65)
    _, groups = _components(len(mesh.faces), mesh.a[use], mesh.b[use])
    keep = groups == groups[floor[0]]
    area = mesh.area[keep].sum()
    floor_area = mesh.area[floor].sum()
    if not 1.20 * floor_area <= area <= min(9.5 * floor_area, 0.235 * mesh.area.sum()):
        return None
    rim = _rim(mesh, keep, vertices, center, basis, width)
    if rim is None or not 0.56 * shape.volume <= rim["aperture"] <= 3.5 * shape.volume:
        return None
    return keep, rim


def _crop_raster(vertices, faces, native, center, basis, extent):
    screen = (vertices - center) @ basis
    screen[:, :2] = screen[:, :2] * (60.0 / extent) + 39.0
    return _rasterize(screen.astype(np.float32), faces, native, None, viewport=(78, 78))[0]


def _visibility(vertices, faces, ids, seed, keep, rim):
    _, floor, center, basis, _, width = seed
    extent = max(np.ptp(rim["polygon"], axis=0).max(), width) * 1.15
    floor_pixels = _crop_raster(vertices, faces, ids[floor].astype(np.int32), center, basis, extent)
    samples = floor_pixels >= 0
    if samples.sum() < 80:
        return 0.0
    full_pixels = _crop_raster(vertices, faces, np.arange(len(faces), dtype=np.int32), center, basis, extent)
    visible = np.isin(full_pixels[samples], ids[keep])
    exposed = np.isin(full_pixels[samples], ids[floor])
    if visible.mean() < 0.88:
        return 0.0
    return float(exposed.mean())


def _basin(depth, seen_floor, width, level):
    enclosed = np.isfinite(depth) & (depth < level * width)
    components, count = ndimage.label(enclosed)
    votes = np.bincount(components[seen_floor], minlength=count + 1)
    votes[0] = 0
    best = int(votes.argmax())
    if votes[best] < 0.65 * np.count_nonzero(seen_floor):
        return None
    basin = components == best
    area = np.count_nonzero(basin)
    if not 65 <= area <= 0.43 * basin.size or area > 5.0 * np.count_nonzero(seen_floor):
        return None
    if basin[0].any() or basin[-1].any() or basin[:, 0].any() or basin[:, -1].any():
        return None
    outside = ndimage.binary_dilation(basin) & ~basin
    border = depth[outside]
    finite = np.isfinite(border)
    if finite.mean() < 0.95:
        return None
    low, high = np.quantile(border[finite], [0.18, 0.83])
    if low < max(0.18, 1.45 * level) * width or high - low > 0.86 * high:
        return None
    return basin, float(low), float(high)


def _basin_faces(mesh, floor, local, axis, basin, pixel_scale, depth, padding):
    distance = ndimage.distance_transform_edt(~basin)
    xy = local[:, :2] * pixel_scale + _DEPTH_SIZE / 2
    visible = ((xy >= 0) & (xy < _DEPTH_SIZE)).all(axis=1)
    y, x = xy[visible, ::-1].astype(np.intp).T
    near = np.zeros(len(mesh.faces), dtype=bool)
    near[visible] = distance[y, x] <= padding
    low, high = depth
    ndot = mesh.normals @ axis
    near &= (local[:, 2] < high) & ((local[:, 2] < 0.78 * low) | (ndot < 0.78))
    near[floor] = True
    edges = near[mesh.a] & near[mesh.b]
    _, membership = _components(len(mesh.faces), mesh.a[edges], mesh.b[edges])
    return membership == membership[floor[0]]


def _approximate_rim(mesh, keep, vertices, center, axis, width, estimate):
    cut = keep[mesh.a] != keep[mesh.b]
    edges = mesh.edges[cut]
    lengths = mesh.lengths[cut]
    if len(edges) < 3 or mesh.outside[keep].sum() > 0.025 * lengths.sum():
        return None
    points, inverse, counts = np.unique(edges, return_inverse=True, return_counts=True)
    joints = inverse.reshape(-1, 2)
    if np.any(counts % 2):
        return None
    _, circuits = _components(len(points), *joints.T)
    masses = np.bincount(circuits[joints[:, 0]], weights=lengths)
    best = int(masses.argmax())
    main = circuits[joints[:, 0]] == best
    regular = (counts[joints] == 2).all(axis=1)
    closure = float(lengths[main & regular].sum() / lengths.sum())
    if closure < 0.86:
        return None
    level = (vertices[edges].mean(axis=1) - center) @ axis
    low = _percentile(level[main], lengths[main], 0.13)
    depth = _percentile(level[main], lengths[main], 0.50)
    if low < max(0.13 * width, 0.32 * estimate) or not 0.55 * estimate <= depth <= 1.5 * estimate:
        return None
    outside = np.where(keep[mesh.a[cut]], mesh.b[cut], mesh.a[cut])
    support = (mesh.normals[outside] @ axis > 0.30) | (mesh.convexity[cut] > 0.32)
    lip = float(lengths[main & support].sum() / masses[best])
    if lip < 0.69:
        return None
    return depth, closure, lip


def _depth_screen(vertices, center, basis, pixel_scale):
    screen = (vertices - center) @ basis
    screen[:, :2] = screen[:, :2] * pixel_scale + _DEPTH_SIZE / 2
    return screen.astype(np.float32)


def _depth_candidate(vertices, faces, ids, mesh, seed, compact):
    concavity, floor, center, basis, _, width = seed
    local_vertices, local_faces = compact
    pixel_scale = _DEPTH_SIZE / (4.5 * width)
    screen = _depth_screen(local_vertices, center, basis, pixel_scale)
    viewport = (_DEPTH_SIZE, _DEPTH_SIZE)
    local_ids = np.arange(len(local_faces), dtype=np.int32)
    front, depth = _rasterize(screen, local_faces, local_ids, None, viewport=viewport)
    seen_floor = np.isin(front, floor)
    if np.count_nonzero(seen_floor) < 60:
        return None
    initial = _basin(depth, seen_floor, width, 0.12)
    higher = _basin(depth, seen_floor, width, 0.22)
    if initial is None or higher is None:
        return None
    mask, low, high = initial
    other, _, _ = higher
    mask_stability = np.count_nonzero(mask & other) / np.count_nonzero(mask | other)
    if mask_stability < 0.91:
        return None
    local = (mesh.centers - center) @ basis
    axis = basis[:, 2]
    first = _basin_faces(mesh, floor, local, axis, mask, pixel_scale, (low, high), 1.15)
    wider = _basin_faces(mesh, floor, local, axis, mask, pixel_scale, (low, high * 1.04), 2.05)
    area = mesh.area[first].sum()
    stability = float(mesh.area[first & wider].sum() / mesh.area[first | wider].sum())
    if stability < 0.88 or not 1.24 * mesh.area[floor].sum() <= area <= 0.18 * mesh.area.sum():
        return None
    face_ids = ids[first]
    covered = np.isin(front[mask], np.flatnonzero(first))
    if covered.mean() < 0.96:
        return None
    rim = _approximate_rim(mesh, first, vertices, center, axis, width, low)
    if rim is None:
        return None
    below = mask & np.isfinite(depth) & (depth < 0.16 * width)
    if np.count_nonzero(below) < 0.57 * np.count_nonzero(mask):
        return None
    screen = _depth_screen(vertices, center, basis, pixel_scale)
    full, _ = _rasterize(screen, faces, np.arange(len(faces), dtype=np.int32), None, viewport=viewport)
    exposure = float(np.mean(np.isin(full[mask], face_ids)))
    floor_exposure = float(np.mean(np.isin(full[below], face_ids)))
    if min(exposure, floor_exposure) < 0.90:
        return None
    axial = mesh.normals @ axis
    floor_area = mesh.area[first & (axial > 0.87) & (local[:, 2] < 0.21 * low)].sum()
    wall_fraction = float(1.0 - floor_area / area)
    if wall_fraction < 0.19 or wall_fraction > 0.92:
        return None
    depth_world, closure, lip = rim
    row, column = np.nonzero(mask)
    offset = (np.array((column.mean(), row.mean())) + 0.5 - _DEPTH_SIZE / 2) / pixel_scale
    focus = center + basis[:, :2] @ offset
    directions = (axis, axis + 0.31 * basis[:, 0], axis - 0.31 * basis[:, 0])
    cameras = [_camera_hint(direction) for direction in directions]
    evidence = {
        "floorFaces": int(np.count_nonzero(first & (axial > 0.87) & (local[:, 2] < 0.21 * low))),
        "rimClosedFraction": closure,
        "rimSupportFraction": lip,
        "floorConcavityFraction": concavity,
        "visibleFloorFraction": floor_exposure,
        "visibleOpeningFraction": exposure,
        "depthWorld": depth_world,
        "apertureAreaWorld": float(np.count_nonzero(mask) / pixel_scale**2),
        "apertureWidthWorld": float(min(np.ptp(row), np.ptp(column)) / pixel_scale),
        "wallAreaFraction": wall_fraction,
        "depthMaskStability": float(mask_stability),
        "openingPixels": int(np.count_nonzero(mask)),
    }
    return first, {
        "normalWorld": axis.tolist(),
        "centerWorld": focus.tolist(),
        "evidence": evidence,
        "stability": stability,
        "cameras": cameras,
    }


def _camera_hint(direction):
    direction = direction / np.linalg.norm(direction)
    return {
        "azimuth": degrees(atan2(direction[0], -direction[1])),
        "elevation": degrees(asin(np.clip(direction[2], -1.0, 1.0))),
    }


def propose_socket_candidates(vertices, faces, labels, *, parent):
    """Find recess floor and wall faces inside one named leaf in native face order."""
    parent = _label(parent)
    vertices, faces, labels = np.asarray(vertices), np.asarray(faces), np.asarray(labels)
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or vertices.dtype.kind not in "fiu"
        or faces.ndim != 2
        or faces.shape[1] != 3
        or faces.dtype.kind not in "iu"
        or labels.shape != (len(faces),)
        or labels.dtype.kind not in "iu"
    ):
        raise ValueError("Expected native vertices, triangle indices and integer face labels")
    ids = np.flatnonzero(labels == parent)
    diagnostics = {
        "parent": parent,
        "parentFaces": len(ids),
        "seeds": 0,
        "visibilityTrials": 0,
        "depthTrials": 0,
        "proposed": 0,
    }
    if len(faces) > _MAX_NATIVE_FACES or len(ids) > _MAX_PARENT_FACES:
        return [], dict(diagnostics, reason="geometry_budget")
    if len(ids) < 6:
        return [], diagnostics
    if (
        faces.min() < 0
        or faces.max() >= len(vertices)
        or not np.isfinite(vertices).all()
        or len(vertices) > np.iinfo(np.uint32).max
    ):
        raise ValueError("Native mesh contains invalid vertices or triangle indices")
    vertices = vertices.astype(float)
    mesh = _topology(vertices, faces, ids)
    if mesh.area.sum() <= 0:
        return [], diagnostics
    seeds = _flat_seeds(vertices, mesh)
    diagnostics["seeds"] = len(seeds)
    trials = []
    for seed in seeds:
        first = _grow(vertices, mesh, seed, 0.0)
        second = _grow(vertices, mesh, seed, 0.10)
        if first is None or second is None:
            continue
        keep, rim = first
        wider, _ = second
        stability = float(mesh.area[keep & wider].sum() / mesh.area[keep | wider].sum())
        if stability >= 0.88:
            trials.append((keep, rim, seed, stability))
    chosen = []
    used = np.zeros(len(ids), dtype=bool)
    trials.sort(key=lambda row: -(row[1]["lip"] * row[3] * np.sqrt(mesh.area[row[0]].sum())))
    for keep, rim, seed, stability in trials:
        if np.any(used & keep) or diagnostics["visibilityTrials"] >= _MAX_VISIBILITY:
            continue
        diagnostics["visibilityTrials"] += 1
        exposed = _visibility(vertices, faces, ids, seed, keep, rim)
        if exposed < 0.36:
            continue
        concavity, floor, center, basis, shape, width = seed
        normal = basis[:, 2]
        area = mesh.area[keep].sum()
        camera = _camera_hint(normal)
        facts = {
            "parent": parent,
            "method": "native_blind_socket",
            "family": "socket",
            "normalWorld": normal.tolist(),
            "centerWorld": center.tolist(),
            "areaFraction": float(area / mesh.area.sum()),
            "stability": stability,
            "evidence": {
                "floorFaces": len(floor),
                "rimClosedFraction": rim["closure"],
                "rimSupportFraction": rim["lip"],
                "floorConcavityFraction": concavity,
                "visibleFloorFraction": exposed,
                "depthWorld": rim["depth"],
                "apertureWidthWorld": width,
                "openingAreaRatio": rim["aperture"] / shape.volume,
                "wallAreaFraction": float(1.0 - mesh.area[floor].sum() / area),
            },
            "cameras": [camera],
        }
        chosen.append((ids[keep].astype(np.uint32), facts))
        used |= keep
    compact = None
    for seed in seeds:
        if diagnostics["depthTrials"] >= _MAX_DEPTH_SEEDS:
            break
        if np.any(used[seed[1]]):
            continue
        if compact is None:
            referred, inverse = np.unique(mesh.faces, return_inverse=True)
            compact = vertices[referred], inverse.reshape(-1, 3)
        diagnostics["depthTrials"] += 1
        candidate = _depth_candidate(vertices, faces, ids, mesh, seed, compact)
        if candidate is None:
            continue
        keep, facts = candidate
        if np.any(used & keep):
            continue
        facts.update(
            parent=parent,
            method="native_depth_basin_socket",
            family="socket",
            areaFraction=float(mesh.area[keep].sum() / mesh.area.sum()),
        )
        chosen.append((ids[keep].astype(np.uint32), facts))
        used |= keep
    diagnostics["proposed"] = len(chosen)
    return chosen, diagnostics
