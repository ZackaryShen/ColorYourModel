"""Find finite, parent-scoped tube walls backed by closed native cross-sections."""

import itertools
from dataclasses import dataclass
from hashlib import blake2s

import numpy as np
from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _label
from cym_surface import _face_geometry
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

_MAX_SCENE_FACES = 250_000
_MAX_SCENE_VERTICES = 750_000
_MAX_SHELL_FACES = 24_000
_MAX_SHELLS = 4
_MAX_SEED_FACES = 72
_MAX_SEED_MODELS = 32
_MAX_SEED_SAMPLES = 320
_MAX_CANDIDATES = 12
_MAX_STEPS_PER_END = 28
_MAX_PROBE_VISITS = 1_300_000
_MAX_FIT_VISITS = 480_000
_MAX_TRACE_VISITS = 2_400_000
_MIN_TRACK_DIAMETERS = 1.4


class _BudgetExceeded(ValueError):
    pass


@dataclass
class _Work:
    probes: int = 0
    fit: int = 0
    trace: int = 0
    seed_limit: str = ""

    def probe_faces(self, count):
        if self.probes + count > _MAX_PROBE_VISITS:
            self.seed_limit = "seed_neighbor_budget"
            return False
        self.probes += count
        return True

    def fit_faces(self, count):
        if self.fit + count > _MAX_FIT_VISITS:
            self.seed_limit = "fit_face_budget"
            return False
        self.fit += count
        return True

    def trace_faces(self, count):
        if self.trace + count > _MAX_TRACE_VISITS:
            raise _BudgetExceeded("trace_face_budget")
        self.trace += count


@dataclass(frozen=True)
class _TubeMesh:
    vertices: np.ndarray
    faces: np.ndarray
    centers: np.ndarray
    normals: np.ndarray
    area: np.ndarray
    labels: np.ndarray
    native_ids: np.ndarray
    outward_known: bool
    left: np.ndarray
    right: np.ndarray


@dataclass(frozen=True)
class _Seed:
    center: np.ndarray
    direction: np.ndarray
    radius: float
    residual: float
    seed: int


@dataclass(frozen=True)
class _Ring:
    center: np.ndarray
    axis: np.ndarray
    radius: float
    residual: float
    faces: np.ndarray
    coverage: float
    normal_gap: float


def _components(count, first, second):
    graph = coo_matrix((np.ones(len(first), np.uint8), (first, second)), shape=(count, count)).tocsr()
    return connected_components(graph, directed=False)[1]


def _shells(vertices, faces, labels, owner):
    """Build scene-wide native adjacency before taking a parent-scoped shell."""
    normals, twice_area = _face_geometry(vertices, faces)
    a, b = native_manifold_edges(faces)
    left, right = a // 3, b // 3
    valid = (twice_area[left] > 0) & (twice_area[right] > 0)
    left, right = left[valid], right[valid]
    components = _components(len(faces), left, right)
    belongs = (labels == owner) & (twice_area > 0)
    group_mass = np.bincount(components, weights=twice_area * belongs)
    group_counts = np.bincount(components, weights=belongs)
    candidates = np.flatnonzero(group_counts >= 24)
    size = np.bincount(components)
    affordable = candidates[size[candidates] <= _MAX_SHELL_FACES]
    order = affordable[np.argsort(-group_mass[affordable], kind="stable")]
    skipped = int(len(candidates) - len(affordable))
    overflow = max(0, len(affordable) - _MAX_SHELLS)
    shells = (
        _compact_shell(vertices, faces, labels, normals, twice_area, components, left, right, root)
        for root in order[:_MAX_SHELLS]
    )
    return shells, skipped, overflow


def _compact_shell(vertices, faces, labels, normals, twice_area, components, left, right, root):
    rows = np.flatnonzero(components == root)
    active = components[left] == root
    native_vertices, local = np.unique(faces[rows], return_inverse=True)
    points = vertices[native_vertices]
    local = local.reshape(-1, 3)
    outward_known = len(native_manifold_edges(local)[0]) * 2 == 3 * len(local)
    direction = normals[rows]
    if outward_known:
        origin = points.mean(axis=0)
        span = np.linalg.norm(points - origin, axis=1).max()
        triangles = (points[local] - origin) / span
        volume = np.einsum("ij,ij->i", triangles[:, 0], np.cross(triangles[:, 1], triangles[:, 2])).sum()
        outward_known = abs(volume) > 1.0e-10
        if volume < 0:
            direction = -direction
    return _TubeMesh(
        points,
        local,
        points[local].mean(axis=1),
        direction,
        twice_area[rows] * 0.5,
        labels[rows],
        rows,
        outward_known,
        np.searchsorted(rows, left[active]),
        np.searchsorted(rows, right[active]),
    )


def _perpendicular(axis):
    tangent = np.cross(axis, np.eye(3)[np.abs(axis).argmin()])
    tangent /= np.linalg.norm(tangent)
    return np.column_stack((tangent, np.cross(axis, tangent)))


def _fit_seed(mesh, ids, weights, anchor, prior=None):
    weights = weights / weights.sum()
    nr = mesh.normals[ids]
    if prior is None:
        values, axes = np.linalg.eigh((nr.T * weights) @ nr)
        if values[1] < 0.18 * values[2] or values[0] > 0.32 * values[1]:
            return None
        axis = axes[:, 0]
    else:
        axis = prior
    transverse_frame = _perpendicular(axis)
    xy = (mesh.centers[ids] - mesh.centers[anchor]) @ transverse_frame
    projected = nr @ transverse_frame
    support = np.linalg.norm(projected, axis=1)
    annular = support >= 0.72
    if np.count_nonzero(annular) < 16 or weights[annular].sum() < 0.56:
        return None
    projected = projected[annular] / support[annular, None]
    xy, weights = xy[annular], weights[annular]
    weights = weights / weights.sum()
    perpendicular = np.column_stack((-projected[:, 1], projected[:, 0]))
    rhs = np.einsum("ij,ij->i", perpendicular, xy)
    unit_weight = np.sqrt(weights)
    center = np.linalg.lstsq(perpendicular * unit_weight[:, None], rhs * unit_weight, rcond=None)[0]
    rho = np.linalg.norm(xy - center, axis=1)
    radius = np.average(rho, weights=weights)
    if not radius > 0:
        return None
    angular = np.einsum("ij,ij->i", xy - center, projected) / np.maximum(rho, 1.0e-30)
    positive = weights[angular >= 0].sum()
    facing = angular if positive >= 0.5 else -angular
    inliers = (abs(rho - radius) < 0.24 * radius) & (facing > 0.72)
    if weights[inliers].sum() < 0.70:
        return None
    if _normal_gap(projected[inliers], weights[inliers]) > np.deg2rad(80.0):
        return None
    rms = np.sqrt(np.average((rho[inliers] - radius) ** 2, weights=weights[inliers])) / radius
    return _Seed(mesh.centers[anchor] + transverse_frame @ center, axis, float(radius), float(rms), anchor)


def _normal_gap(normals, weights):
    """Measure the widest unsupported azimuth interval, independent of angular origin."""
    mass = 0.015 * weights.sum()
    if not mass > 0:
        return 2 * np.pi
    angles = np.mod(np.arctan2(normals[:, 1], normals[:, 0]), 2 * np.pi)
    order = np.argsort(angles, kind="stable")
    # A single tiny accidental facet should not turn a broad missing
    # quadrant into apparent 360-degree normal support.
    angle, mass_at_angle = angles[order], weights[order]
    sums = np.r_[mass_at_angle, mass_at_angle].cumsum()
    target = sums[: len(angle)] + mass
    stops = np.searchsorted(sums, target)
    expanded = np.r_[angle, angle + 2 * np.pi]
    return float(np.max(expanded[stops] - angle))


def _farthest(points, limit):
    chosen = []
    dist = np.full(len(points), np.inf)
    squared = np.sum((points - points.mean(axis=0)) ** 2, axis=1)
    scale = max(float(squared.max()), np.finfo(float).tiny)
    seed = int(np.argmin(np.round(squared / scale, 12)))
    for _ in range(min(limit, len(points))):
        chosen.append(int(seed))
        dist = np.minimum(dist, np.sum((points - points[seed]) ** 2, axis=1))
        seed = int(np.argmax(np.round(dist / scale, 12)))
        if not dist[seed] > 0:
            break
    return chosen


def _weighted_seed_sample(mesh, ids):
    weights = mesh.area[ids]
    if len(ids) <= _MAX_SEED_SAMPLES:
        return ids, weights
    # This deterministic area quadrature preserves dense and coarse parts
    # of a tube wall without letting a refinement multiply seed fit work.
    cumulative = np.cumsum(weights)
    samples = (np.arange(_MAX_SEED_SAMPLES) + 0.5) * cumulative[-1] / _MAX_SEED_SAMPLES
    representatives, counts = np.unique(np.searchsorted(cumulative, samples), return_counts=True)
    return ids[representatives], counts.astype(float)


def _seeds(mesh, own, work):
    fits, requests = [], []
    pool = np.flatnonzero(own)
    if len(pool) < 24:
        return fits
    positions = mesh.centers[pool]
    tree = cKDTree(positions)
    origin = np.average(positions, axis=0, weights=mesh.area[pool])
    diameter = float(2 * np.linalg.norm(positions - origin, axis=1).max())
    if not diameter > 0:
        return fits
    for local in _farthest(positions, _MAX_SEED_FACES):
        if work.seed_limit:
            break
        distances, _ = tree.query(positions[local], k=min(len(pool), 100))
        density = distances[np.minimum([28, 55, 88], len(distances) - 1)] * 1.03
        # Fixed relative scales complement neighbor counts on irregular meshes.
        span = np.unique(np.r_[density, diameter * np.asarray([0.07, 0.095, 0.13, 0.175, 0.23])])
        anchor = int(pool[local])
        for size in span:
            count = int(tree.query_ball_point(positions[local], size, return_length=True))
            if not work.probe_faces(count):
                break
            if count < 24:
                continue
            nearby = tree.query_ball_point(positions[local], size)
            ids, weights = _weighted_seed_sample(mesh, pool[np.sort(nearby)])
            if not work.fit_faces(len(ids)):
                break
            requests.append((ids, weights, anchor))
            fit = _fit_seed(mesh, ids, weights, anchor)
            if fit is not None:
                fits.append(fit)
    priors = []
    for fit in sorted(fits, key=lambda row: (round(row.residual, 9), row.seed)):
        if all(abs(fit.direction @ axis) < 0.93 for axis in priors):
            priors.append(fit.direction)
        if len(priors) >= 2:
            break
    for ids, weights, anchor in requests:
        if work.seed_limit:
            break
        for axis in priors:
            if not work.fit_faces(len(ids)):
                break
            fit = _fit_seed(mesh, ids, weights, anchor, prior=axis)
            if fit is not None:
                fits.append(fit)
    distinct = []
    for fit in sorted(fits, key=lambda row: (round(row.residual, 9), row.seed)):
        if any(
            abs(fit.direction @ old.direction) >= 0.93
            and np.linalg.norm(fit.center - old.center) < 0.95 * fit.radius
            and 0.72 <= fit.radius / old.radius <= 1.38
            for old in distinct
        ):
            continue
        distinct.append(fit)
        if len(distinct) >= _MAX_SEED_MODELS:
            break
    return distinct


def _section_loops(mesh, point, axis, radius, work):
    # Move by a negligible physical distance to avoid a plane lying on a
    # native edge. Segment identity remains the unmodified indexed mesh edge.
    work.trace_faces(len(mesh.faces) + len(mesh.vertices))
    origin = point + axis * (radius * 1.0e-7)
    height = (mesh.vertices - origin) @ axis
    faces = mesh.faces
    signs = height[faces] > 0
    active = signs.any(axis=1) & ~signs.all(axis=1)
    rows = np.flatnonzero(active)
    faces, signs = faces[active], signs[active]
    if not len(rows):
        return []
    crossing = signs != np.roll(signs, -1, axis=1)
    source = faces[crossing]
    target = np.roll(faces, -1, axis=1)[crossing]
    keys = native_edge_keys(source, target).reshape(-1, 2)
    unique, edges = np.unique(keys, return_inverse=True)
    edge_a, edge_b = edges.reshape(-1, 2).T
    degree = np.bincount(np.r_[edge_a, edge_b], minlength=len(unique))
    cc = _components(len(unique), edge_a, edge_b)
    x, y = unique >> 32, unique & 0xFFFFFFFF
    fraction = height[x] / (height[x] - height[y])
    points = mesh.vertices[x] + fraction[:, None] * (mesh.vertices[y] - mesh.vertices[x])
    counts = np.bincount(cc)
    invalid = np.bincount(cc[degree != 2], minlength=len(counts))
    usable = (counts >= 7) & (invalid == 0)
    owners = cc[edge_a]
    active = np.flatnonzero(usable[owners])
    order = active[np.argsort(owners[active], kind="stable")]
    starts = np.flatnonzero(np.diff(owners[order])) + 1
    result = []
    for group in np.split(order, starts):
        if not len(group):
            continue
        segments = np.stack((points[edge_a[group]], points[edge_b[group]]), axis=1)
        lengths = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
        if lengths.sum() > 0:
            result.append((rows[group], segments, lengths))
    return result


def _read_ring(mesh, rows, segments, lengths, point, axis, radius):
    frame = _perpendicular(axis)
    xy = ((segments - point) @ frame).reshape(-1, 2) / radius
    w = np.repeat(lengths / (2 * lengths.sum()), 2)
    design = np.column_stack((2 * xy, np.ones(len(xy))))
    weighted = np.sqrt(w)
    fit = np.linalg.lstsq(design * weighted[:, None], np.sum(xy**2, axis=1) * weighted, rcond=None)[0]
    center = fit[:2]
    rho = np.linalg.norm(xy - center, axis=1)
    r = float(np.average(rho, weights=w))
    if not 0.66 <= r <= 1.45 or np.linalg.norm(center) > 0.76:
        return None
    residual = float(np.sqrt(np.average((rho - r) ** 2, weights=w)) / r)
    coverage = float(w[abs(rho - r) <= 0.18 * r].sum())
    if residual > 0.165 or coverage < 0.83:
        return None
    values, vectors = np.linalg.eigh((mesh.normals[rows].T * lengths) @ mesh.normals[rows] / lengths.sum())
    axis_candidate = vectors[:, 0]
    if axis_candidate @ axis < 0:
        axis_candidate = -axis_candidate
    if axis_candidate @ axis < 0.85 or values[1] < 0.22 * values[2] or values[0] > 0.32 * values[1]:
        return None
    center_world = point + frame @ (radius * center)
    outward = mesh.centers[rows] - center_world
    outward -= (outward @ axis_candidate)[:, None] * axis_candidate
    direction = np.einsum("ij,ij->i", outward, mesh.normals[rows]) / np.maximum(
        np.linalg.norm(outward, axis=1), 1.0e-30
    )
    alignment = float(np.average(direction, weights=lengths))
    if (alignment if mesh.outward_known else abs(alignment)) < 0.55:
        return None
    gap = _normal_gap(mesh.normals[rows] @ _perpendicular(axis_candidate), lengths)
    # A square prism may fit circle points approximately, but its side
    # normals leave 90-degree gaps. Circular sections cover the azimuth.
    if gap > np.deg2rad(78.0):
        return None
    return _Ring(center_world, axis_candidate, r * radius, residual, rows, coverage, gap)


def _ring(mesh, point, axis, radius, work):
    possible = []
    for rows, segments, lengths in _section_loops(mesh, point, axis, radius, work):
        result = _read_ring(mesh, rows, segments, lengths, point, axis, radius)
        if result is None:
            continue
        offset = np.linalg.norm(result.center - point) / radius
        scale = abs(np.log(result.radius / radius))
        possible.append((offset + scale + result.residual, result))
    possible.sort(key=lambda row: row[0])
    # Two similarly supported contours cannot establish one continuation.
    if not possible or len(possible) > 1 and possible[1][0] - possible[0][0] < 0.10:
        return None
    return possible[0][1]


def _linked_ring(mesh, left, right, work):
    # Compare two consecutive rings only inside their swept cylinder. In a
    # connected shell, a remote route around the part is not radial support.
    work.trace_faces(len(mesh.faces) + len(mesh.left))
    delta = right.center - left.center
    length = np.linalg.norm(delta)
    direction = delta / length
    radius = max(left.radius, right.radius)
    p = mesh.centers - left.center
    axial = p @ direction
    radial = p - direction * axial[:, None]
    band = (
        (axial >= -0.65 * radius)
        & (axial <= length + 0.65 * radius)
        & (np.linalg.norm(radial, axis=1) <= 1.65 * radius)
    )
    band[np.r_[left.faces, right.faces]] = True
    edge = band[mesh.left] & band[mesh.right]
    owners = _components(len(mesh.faces), mesh.left[edge], mesh.right[edge])
    return bool(np.intersect1d(owners[left.faces], owners[right.faces]).size)


def _track(mesh, starting, sign, work):
    options = []
    current = starting
    direction = starting.axis * sign
    radii = [starting.radius]
    for _ in range(_MAX_STEPS_PER_END):
        expected = float(np.median(radii[-4:]))
        next_ring = None
        for fraction in (0.58, 0.33):
            point = current.center + direction * (fraction * expected)
            candidate = _ring(mesh, point, direction, expected, work)
            if candidate is None or not 0.59 <= candidate.radius / starting.radius <= 1.70:
                continue
            advance = candidate.center - current.center
            travel = float(advance @ direction)
            # Permit a continuous taper with no radius jump at an attachment.
            # The extra radius margin accounts for faceted circular profiles.
            if abs(candidate.radius - current.radius) > 0.34 * travel + 0.035 * expected:
                continue
            if travel < 0.16 * expected or not _linked_ring(mesh, current, candidate, work):
                continue
            next_ring = candidate
            break
        if next_ring is None:
            break
        radii.append(next_ring.radius)
        options.append(next_ring)
        direction = next_ring.axis if next_ring.axis @ direction > 0 else -next_ring.axis
        current = next_ring
    return options


def _wall_mask(mesh, rings, work):
    picked = np.zeros(len(mesh.faces), dtype=bool)
    closest = np.full(len(mesh.faces), np.inf)
    for i, (before, after) in enumerate(itertools.pairwise(rings)):
        work.trace_faces(len(mesh.faces))
        delta = after.center - before.center
        extent = np.linalg.norm(delta)
        direction = delta / extent
        offset = mesh.centers - before.center
        projected = offset @ direction
        allowed = (projected >= (-0.60 * before.radius if i == 0 else 0.0)) & (
            projected <= extent + (0.60 * after.radius if i == len(rings) - 2 else 0.0)
        )
        local = np.flatnonzero(allowed)
        x = projected[local] / extent
        radius = np.interp(x, (0.0, 1.0), (before.radius, after.radius))
        radial = offset[local] - projected[local, None] * direction
        distance = np.linalg.norm(radial, axis=1)
        match = abs(distance - radius) / radius
        normal = abs(np.einsum("ij,ij->i", radial, mesh.normals[local])) / np.maximum(distance, 1.0e-30)
        best = (match < closest[local]) & (match <= 0.25) & (normal >= 0.66)
        closest[local[best]] = match[best]
    picked[np.isfinite(closest)] = True
    # Use native connected continuation from the section walls so a nearby
    # sheet or a second coaxial shell cannot become a silent extension.
    tracked = np.unique(np.concatenate([r.faces for r in rings]))
    work.trace_faces(len(mesh.faces) + len(mesh.left))
    active = picked[mesh.left] & picked[mesh.right]
    owners = _components(len(mesh.faces), mesh.left[active], mesh.right[active])
    seeds = tracked[picked[tracked]]
    if not len(seeds):
        return np.empty(0, dtype=np.uint32)
    connected = np.bincount(owners[seeds], weights=mesh.area[seeds])
    return np.flatnonzero(picked & (owners == connected.argmax())).astype(np.uint32)


def _candidate_id(parent, ids):
    digest = blake2s(digest_size=10)
    digest.update(parent.to_bytes(4, "little"))
    digest.update(ids.astype("<u4", copy=False).tobytes())
    return f"tube-{digest.hexdigest()}"


def _neighbor_evidence(mesh, mask, rings, parent):
    rows = []
    for label in np.unique(mesh.labels[mask]):
        key = int(label)
        if key == parent:
            continue
        group = mask[mesh.labels[mask] == label]
        anchor = group[mesh.area[group].argmax()]
        rows.append(
            {
                "parent": key,
                "faces": len(group),
                "area": float(mesh.area[group].sum()),
                "representativeFace": int(mesh.native_ids[anchor]),
                "ringsTouchingParent": sum(bool(np.any(mesh.labels[ring.faces] == label)) for ring in rings),
            }
        )
    return rows


def _describe(mesh, selection, full, rings, parent, seed, length):
    if mesh.native_ids[rings[0].faces].min() > mesh.native_ids[rings[-1].faces].min():
        rings = rings[::-1]
    path = np.asarray([ring.center for ring in rings])
    traversal = np.diff(path, axis=0)
    traversal /= np.linalg.norm(traversal, axis=1)[:, None]
    angles = np.rad2deg(np.arccos(np.einsum("ij,ij->i", traversal[:-1], traversal[1:]).clip(-1.0, 1.0)))
    turn = float(angles.sum())
    camera = selection[np.argmin(np.linalg.norm(mesh.centers[selection] - mesh.centers[seed.seed], axis=1))]
    position = mesh.centers[camera]
    nearest = min(rings, key=lambda ring: np.linalg.norm(ring.center - position))
    delta = position - nearest.center
    radial = delta - nearest.axis * float(delta @ nearest.axis)
    normal = mesh.normals[camera] * (-1 if mesh.normals[camera] @ radial < 0 else 1)
    axis = path[-1] - path[0]
    norm = np.linalg.norm(axis)
    axis = axis / norm if norm > 0 else traversal[0]
    native = mesh.native_ids[selection].astype(np.uint32)
    stations = []
    for i, ring in enumerate(rings):
        direction = traversal[min(i, len(traversal) - 1)]
        signed = ring.axis if ring.axis @ direction >= 0 else -ring.axis
        stations.append(
            {
                "centerWorld": ring.center.tolist(),
                "axisWorld": signed.tolist(),
                "radius": ring.radius,
                "profileCoverage": ring.coverage,
                "relativeRms": ring.residual,
                "largestNormalGapDegrees": float(np.rad2deg(ring.normal_gap)),
            }
        )
    coverage = min(ring.coverage for ring in rings)
    own_area = float(mesh.area[selection].sum())
    evidence = {
        "candidateId": _candidate_id(parent, native),
        "method": "curved_tube_wall" if turn >= 25.0 else "tube_wall",
        "parent": parent,
        "faces": len(native),
        "area": own_area,
        "axisWorld": axis.tolist(),
        "radius": float(np.median([ring.radius for ring in rings])),
        "length": float(length),
        "profileCoverage": coverage,
        "pathTurnDegrees": turn,
        "retainedWallAreaFraction": own_area / float(mesh.area[full].sum()),
        "representativeFace": int(mesh.native_ids[camera]),
        "centerWorld": position.tolist(),
        "normalWorld": normal.tolist(),
        "cameraHint": {"targetWorld": position.tolist(), "viewDirectionWorld": normal.tolist()},
        "stations": stations,
        "neighborEvidence": _neighbor_evidence(mesh, full, rings, parent),
    }
    return native, evidence


def _track_models(mesh, parent, work):
    own = (mesh.labels == parent) & (mesh.area > 0)
    fits = _seeds(mesh, own, work)
    known = []
    for fit in fits:
        if any(
            np.linalg.norm(fit.center - ring.center) <= ring.radius and abs(fit.direction @ ring.axis) >= 0.9
            for rings in known
            for ring in rings
        ):
            continue
        starting = _ring(mesh, fit.center, fit.direction, fit.radius, work)
        if starting is None or not np.any(own[starting.faces]):
            continue
        left = _track(mesh, starting, -1, work)
        right = _track(mesh, starting, 1, work)
        # A track that ran out of steps has no verified finite endpoint.
        if max(len(left), len(right)) >= _MAX_STEPS_PER_END:
            continue
        rings = [*left[::-1], starting, *right]
        if len(rings) < 6:
            continue
        length = sum(np.linalg.norm(a.center - b.center) for a, b in itertools.pairwise(rings))
        if length < 2 * _MIN_TRACK_DIAMETERS * starting.radius:
            continue
        full = _wall_mask(mesh, rings, work)
        own_selection = full[own[full]]
        if len(own_selection) < 12:
            continue
        # Keep the connected patch containing the seed; a return to the same
        # label beyond a foreign stripe is evidence, not a new selection.
        picked = np.zeros(len(mesh.faces), dtype=bool)
        picked[own_selection] = True
        edges = picked[mesh.left] & picked[mesh.right]
        work.trace_faces(len(mesh.faces) + len(mesh.left))
        components = _components(len(mesh.faces), mesh.left[edges], mesh.right[edges])
        near = own_selection[
            np.argmin(np.linalg.norm(mesh.centers[own_selection] - mesh.centers[fit.seed], axis=1))
        ]
        selection = own_selection[components[own_selection] == components[near]]
        if len(selection) < 12:
            continue
        known.append(rings)
        yield _describe(mesh, selection, full, rings, parent, fit, length)


def _inputs(vertices, faces, labels, parent):
    vertices, faces, labels = map(np.asarray, (vertices, faces, labels))
    limit = np.iinfo(np.uint32).max
    if vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.dtype.kind not in "fiu":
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
        and (labels.min() < 0 or labels.max() > limit)
    ):
        raise ValueError("Expected one uint32 material label per native face")
    return vertices, faces, labels, _label(parent)


def propose_tube_candidates(vertices, faces, labels, *, parent):
    """Return native tube wall masks inside parent and section-review evidence.

    Candidate IDs depend only on the parent and sorted native IDs. The section
    track can cross material labels on its native shell for evidence only.
    No input arrays are changed. Camera direction points outward from target.
    """
    vertices, faces, labels, parent = _inputs(vertices, faces, labels, parent)
    if len(faces) > _MAX_SCENE_FACES or len(vertices) > _MAX_SCENE_VERTICES:
        return [], {"status": "native_face_budget", "candidates": 0}
    if not np.isfinite(vertices).all():
        raise ValueError("Expected finite world-space XYZ vertices")
    if not np.any(labels == parent):
        return [], {"status": "parent_empty", "candidates": 0}
    vertices = vertices.astype(float, copy=False)
    work = _Work()
    options = []
    meshes, skipped, overflow = _shells(vertices, faces, labels, parent)
    status = "ok"
    for mesh in meshes:
        if work.seed_limit:
            break
        try:
            for ids, facts in _track_models(mesh, parent, work):
                if any(
                    len(np.intersect1d(ids, old)) >= 0.84 * len(np.union1d(ids, old)) for old, _ in options
                ):
                    continue
                options.append((ids, facts))
        except _BudgetExceeded as error:
            status = str(error)
            break
    options.sort(
        key=lambda pair: (-round(pair[1]["profileCoverage"], 8), -pair[1]["faces"], pair[1]["candidateId"])
    )
    result = options[:_MAX_CANDIDATES]
    if status == "ok" and work.seed_limit:
        status = work.seed_limit
    return result, {
        "status": status,
        "candidates": len(result),
        "candidatesBeforeCap": len(options),
        "skippedLargeShells": skipped,
        "skippedOtherShells": overflow,
        "seedNeighborVisits": work.probes,
        "fitFaceVisits": work.fit,
        "traceFaceVisits": work.trace,
    }
