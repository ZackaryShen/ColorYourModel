"""Explicit native circumferential selections on an assembled hollow wall."""

from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from hashlib import blake2s

import numpy as np
from cym_floor_geometry import _axes, _frame, propose_floor_candidates
from cym_patch import native_manifold_edges
from cym_regions import _label
from cym_solid import solid_profile
from cym_surface import _face_geometry
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

TAU = 2 * np.pi
STATIONS = (0.137, 0.311, 0.503, 0.691, 0.859)
MIN_TURN = np.deg2rad(3.0)
MAX_SIDE_COUNT = 40
# Bound the full indexed adjacency pass, five section stations per axis,
# and the number of possible independent bands tested against the wall.
_MAX_NATIVE_FACES = 150_000
_MAX_NATIVE_VERTICES = 350_000
_MAX_WALL_FACES = 22_000
_MAX_BANDS = 24


@dataclass
class Loop:
    points: np.ndarray
    center: np.ndarray
    radius: float
    angles: np.ndarray
    turns: np.ndarray
    residual: float


@dataclass
class Cylinder:
    frame: np.ndarray
    origin: np.ndarray
    lo: float
    hi: float
    points: np.ndarray
    levels: np.ndarray
    slices: list
    cost: float

    @property
    def height(self):
        return self.hi - self.lo


def _circle(points):
    reference = points.mean(axis=0)
    x = points - reference
    center = (
        np.linalg.lstsq(np.c_[2 * x, np.ones(len(x))], np.sum(x * x, axis=1), rcond=None)[0][:2] + reference
    )
    radii = np.linalg.norm(points - center, axis=1)
    radius = np.median(radii)
    error = np.max(np.abs(radii - radius)) / radius if radius > 0 else np.inf
    return center, radius, error


def _turns(loop):
    edge = np.roll(loop, -1, axis=0) - loop
    incoming = np.roll(edge, 1, axis=0)
    cross = incoming[:, 0] * edge[:, 1] - incoming[:, 1] * edge[:, 0]
    return np.arctan2(cross, np.sum(incoming * edge, axis=1))


def _signed_area(loop):
    return np.sum(loop[:, 0] * np.roll(loop[:, 1], -1) - loop[:, 1] * np.roll(loop[:, 0], -1)) * 0.5


def _section(section, axis_range, level):
    section = section[(section[:, :, 2].min(axis=1) < level) & (section[:, :, 2].max(axis=1) > level)]
    if not len(section):
        return []
    a, b = section, np.roll(section, -1, axis=1)
    mask = (a[:, :, 2] > level) != (b[:, :, 2] > level)
    if not np.all(mask.sum(axis=1) == 2):
        return []
    starts, ends = a[mask], b[mask]
    projected = (
        starts[:, :2]
        + (ends[:, :2] - starts[:, :2]) * ((level - starts[:, 2]) / (ends[:, 2] - starts[:, 2]))[:, None]
    )
    # Stitch section endpoints from shared native segments. Quotient ties are
    # permitted for float precision but the graph must have degree two.
    origin = projected.mean(axis=0)
    keys = np.rint((projected - origin) / (max(axis_range, np.ptp(projected, axis=0).max()) * 2e-6))
    _, inverse = np.unique(keys, axis=0, return_inverse=True)
    totals = np.bincount(inverse)
    corners = np.column_stack([np.bincount(inverse, weights=xy) / totals for xy in projected.T])
    adjacency = defaultdict(set)
    for i, j in inverse.reshape(-1, 2):
        if i != j:
            adjacency[i].add(j)
            adjacency[j].add(i)
    if any(len(value) != 2 for value in adjacency.values()):
        return []
    remaining, output = set(adjacency), []
    while remaining:
        start = min(remaining)
        path = [start]
        current = min(adjacency[start])
        while current != start:
            if current not in remaining:
                return []
            path.append(current)
            remaining.remove(current)
            current = min(adjacency[current] - {path[-2]})
        remaining.remove(start)
        loop = corners[path]
        if _signed_area(loop) < 0:
            loop = loop[::-1]
        keep = np.abs(_turns(loop)) >= MIN_TURN
        loop = loop[keep]
        if len(loop) < 6:
            return []
        center, r, residual = _circle(loop)
        if not np.isfinite(residual):
            return []
        delta = loop - center
        angle = np.arctan2(delta[:, 1], delta[:, 0]) % TAU
        output.append(Loop(loop, center, float(r), angle, _turns(loop), float(residual)))
    return sorted(output, key=lambda item: item.radius)


def _fit_axis(v, f, normals, area):
    used, local_faces = np.unique(f, return_inverse=True)
    points = v[used]
    local_faces = local_faces.reshape(f.shape)
    centers = points[local_faces].mean(axis=1)
    origin, axes = _axes(centers, normals, area)
    choices = []
    for axis in axes:
        first = _measure_axis(points, local_faces, origin, axis)
        if first is None:
            continue
        midpoint = np.array([(a.center + b.center) * 0.5 for a, b in first.slices])
        slope, offset = np.linalg.lstsq(
            np.c_[first.levels, np.ones(len(first.levels))], midpoint, rcond=None
        )[0]
        refined = first.frame @ np.r_[slope, 1.0]
        angle = np.arctan(np.linalg.norm(slope))
        if angle > np.deg2rad(22):
            continue
        refined /= np.linalg.norm(refined)
        shifted = origin + first.frame @ np.r_[offset, 0.0]
        final = _measure_axis(points, local_faces, shifted, refined)
        if final is not None:
            choices.append(final)
    best = min(choices, key=lambda item: item.cost, default=None)
    if best is not None:
        best.points = (v - best.origin) @ best.frame
    return best


def _measure_axis(v, f, origin, axis):
    frame = _frame(axis)
    referenced = np.unique(f)
    points = (v - origin) @ frame
    lo, hi = points[referenced, 2].min(), points[referenced, 2].max()
    height = hi - lo
    if height <= 0:
        return None
    levels = lo + np.asarray(STATIONS) * height
    slices = [_section(points[f], height, z) for z in levels]
    if any(len(loops) != 2 for loops in slices):
        return None
    inner = np.array([a.radius for a, b in slices])
    outer = np.array([b.radius for a, b in slices])
    displacements = np.array([np.linalg.norm(b.center - a.center) for a, b in slices]) / outer
    thickness = (outer - inner) / outer
    if thickness.min() < 0.008 or thickness.max() > 0.34 or displacements.max() > 0.065:
        return None
    residual = max(loop.residual for pair in slices for loop in pair)
    if residual > 0.18:
        return None
    matrix = np.c_[levels, np.ones(len(levels))]
    linear = np.linalg.lstsq(matrix, np.c_[inner, outer], rcond=None)[0]
    taper = np.max(np.abs(np.c_[inner, outer] - matrix @ linear)) / outer.mean()
    if taper > 0.12:
        return None
    cost = float(residual + taper + displacements.max())
    return Cylinder(frame, origin, float(lo), float(hi), points, levels, slices, cost)


def _lattice(cylinder):
    # Every station must agree on period and phase. The exterior boundary
    # can follow convex facet junctions or physical valleys in the mesh.
    failures = []
    for turn_sign in (1, -1):
        profiles = [
            np.sort(loop.angles[loop.turns * sign > MIN_TURN])
            for a, b in cylinder.slices
            for loop, sign in ((a, 1), (b, turn_sign))
        ]
        n = len(profiles[0])
        if not 6 <= n <= MAX_SIDE_COUNT or any(len(profile) != n for profile in profiles):
            failures.append("different_wall_corner_counts")
            continue
        pitch = TAU / n
        errors = [
            np.max(np.abs(np.diff(np.r_[profile, profile[0] + TAU]) / pitch - 1)) for profile in profiles
        ]
        harmonics = np.exp(1j * n * np.concatenate(profiles))
        phase = float(np.angle(harmonics.mean()) / n) % pitch
        alignment = np.abs((np.concatenate(profiles) - phase + pitch / 2) % pitch - pitch / 2) / pitch
        if max(errors) > 0.115 or np.max(alignment) > 0.105:
            failures.append("unregistered_wall_corners")
            continue
        return {
            "count": n,
            "pitch": pitch,
            "phase": phase,
            "pitchError": float(max(errors)),
            "axisPhaseError": float(np.max(alignment)),
            "outerValleyStations": len(cylinder.slices) if turn_sign < 0 else 0,
        }, "ok"
    reason = "unregistered_wall_corners" if "unregistered_wall_corners" in failures else failures[0]
    return None, reason


def _shell_labels(faces):
    a, b = native_manifold_edges(faces)
    return connected_components(
        coo_matrix(
            (np.ones(len(a), dtype=np.uint8), (a // 3, b // 3)), shape=(len(faces), len(faces))
        ).tocsr(),
        directed=False,
    )[1]


def _ray_radius(loop, origin, angles):
    direction = np.c_[np.cos(angles), np.sin(angles)]
    u = loop - origin
    side = np.roll(u, -1, axis=0) - u

    def cross(a, b):
        return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]

    denom = cross(direction[:, None], side)
    with np.errstate(divide="ignore", invalid="ignore"):
        radius = cross(u, side) / denom
        t = cross(u, direction[:, None]) / denom
    good = (radius > 0) & (t >= 0) & (t <= 1)
    return np.max(np.where(good, radius, 0), axis=1)


def _bands(cylinder, faces, wall, native_component, all_components, area):
    possible = []
    area_by_component = np.bincount(all_components, weights=area)
    nearby = np.c_[cylinder.levels, np.ones(len(cylinder.levels))]
    radii = np.array([b.radius for a, b in cylinder.slices])
    center = np.array([b.center for a, b in cylinder.slices])
    radial = np.linalg.lstsq(nearby, radii, rcond=None)[0]
    axial_center = np.linalg.lstsq(nearby, center, rcond=None)[0]
    mass = 0.035 * np.pi * radii.mean() * cylinder.height
    candidates = np.flatnonzero(area_by_component >= mass)
    candidates = candidates[candidates != native_component]
    if len(candidates) > _MAX_BANDS:
        # Exclude large unrelated shells before applying the exact-section cap.
        chosen = np.isin(all_components, candidates)
        owners = all_components[chosen]
        depth = cylinder.points[faces[chosen], 2]
        low = np.full(len(area_by_component), np.inf)
        high = np.full(len(area_by_component), -np.inf)
        np.minimum.at(low, owners, depth.min(axis=1))
        np.maximum.at(high, owners, depth.max(axis=1))
        spans = (high[candidates] - low[candidates]) / cylinder.height
        middle = 0.5 * (high[candidates] + low[candidates])
        within = (spans >= 0.02) & (spans <= 0.39)
        within &= (middle >= cylinder.lo) & (middle <= cylinder.hi)
        candidates = candidates[within]
        if len(candidates) > _MAX_BANDS:
            return []
    grouping = np.argsort(all_components, kind="stable")
    grouped = np.r_[0, np.bincount(all_components).cumsum()]
    for part in candidates:
        ids = grouping[grouped[part] : grouped[part + 1]]
        points = cylinder.points[np.unique(faces[ids])]
        lo, hi = np.quantile(points[:, 2], [0.01, 0.99])
        frac = (hi - lo) / cylinder.height
        z = (lo + hi) * 0.5
        if not 0.022 < frac < 0.31 or not cylinder.lo <= z <= cylinder.hi:
            continue
        radius = np.array([z, 1.0]) @ radial
        center_here = np.array([z, 1.0]) @ axial_center
        measure_level = z + 0.031 * (hi - lo)
        band = _section(cylinder.points[faces[ids]], cylinder.height, measure_level)
        if len(band) != 2:
            continue
        inner, outer = band
        if (
            max(np.linalg.norm(item.center - center_here) for item in band) > 0.045 * radius
            or not 0.89 < inner.radius / radius <= 1.08
            or not 1.015 <= outer.radius / radius < 1.25
            or not 0.010 < (outer.radius - inner.radius) / radius < 0.23
        ):
            continue
        shell = _section(cylinder.points[faces[wall]], cylinder.height, measure_level)
        if not shell:
            continue
        rays = TAU * (np.arange(144) + 0.29) / 144
        body_radius = _ray_radius(shell[-1].points, center_here, rays)
        contact_radius = _ray_radius(inner.points, center_here, rays)
        band_radius = _ray_radius(outer.points, center_here, rays)
        contact = np.mean(np.abs(body_radius - contact_radius) <= 0.026 * radius)
        surrounds = np.mean(band_radius - body_radius >= 0.008 * radius)
        if contact < 0.70 or surrounds < 0.85:
            continue
        possible.append(
            (
                ids,
                (lo, hi),
                {
                    "contactFraction": float(contact),
                    "surroundFraction": float(surrounds),
                    "axisFraction": float((z - cylinder.lo) / cylinder.height),
                    "spanFraction": float(frac),
                    "innerRadiusRatio": float(inner.radius / radius),
                    "outerRadiusRatio": float(outer.radius / radius),
                },
            )
        )
    return sorted(possible, key=lambda item: item[1][0])


def _paired_bands(bands, cylinder):
    for i, (_, bottom, _) in enumerate(bands):
        for _, top, _ in bands[i + 1 :]:
            if top[0] - bottom[1] >= 0.16 * cylinder.height:
                return True
    return False


@cache
def _canonical_wedge(n):
    pitch = TAU / n
    radius = 2.0 / np.cos(pitch * 0.5)
    y = radius * np.sin(pitch / 2)
    x = radius * np.cos(pitch / 2)
    profile = solid_profile([[0, 0], [x, -y], [x, y]], 0, 1)
    if _signed_area(profile) < 0:
        profile = profile[::-1]
    edge = np.roll(profile, -1, axis=0) - profile
    return profile, edge / np.linalg.norm(edge, axis=1)[:, None]


def _native_sectors(cylinder, faces, ids, lattice):
    n, pitch, phase = lattice["count"], lattice["pitch"], lattice["phase"]
    points = cylinder.points[faces[ids]]
    origin = np.array([(a.center + b.center) * 0.5 for a, b in cylinder.slices]).mean(axis=0)
    scale = np.max(np.linalg.norm(points[:, :, :2] - origin, axis=2))
    delta = (points[:, :, :2] - origin) / scale
    centers = delta.mean(axis=1)
    chosen = np.floor((np.arctan2(centers[:, 1], centers[:, 0]) - phase) % TAU / pitch).astype(int)
    witness = np.zeros(len(ids), dtype=bool)
    covered = []
    polygon, edges = _canonical_wedge(n)
    margin = min(0.015, 0.050 * pitch)
    for i in range(n):
        assigned = chosen == i
        indices = np.flatnonzero(assigned)
        az = phase + (i + 0.5) * pitch
        c, s = np.cos(az), np.sin(az)
        rotated = delta[assigned] @ [[c, -s], [s, c]]
        q = rotated[:, :, None] - polygon
        signed = edges[:, 0] * q[:, :, :, 1] - edges[:, 1] * q[:, :, :, 0]
        accepted = np.all(signed >= -margin, axis=(1, 2))
        witness[indices] = accepted
        covered.append(np.sort(ids[indices[accepted]]))
    return covered, ids[~witness]


def _ordered(selections):
    # Native face order fixes the start and direction when the fitted basis
    # rotates or mirrors. Neither choice designates a physical beginning.
    first = min(range(len(selections)), key=lambda i: selections[i][0])
    step = 1 if selections[(first + 1) % len(selections)][0] < selections[first - 1][0] else -1
    return [selections[(first + step * i) % len(selections)] for i in range(len(selections))]


def _camera_hints(cylinder, cap):
    above = -np.asarray(cap["normalWorld"])
    start, lateral = cylinder.frame[:, :2].T
    focus = (cylinder.origin + cylinder.frame[:, 2] * (cylinder.lo + cylinder.hi) / 2).tolist()
    options = []
    # The side orbit covers every azimuth twice from substantially separated
    # directions. Two lower obliques can also cover a retained floor.
    positions = [(step * TAU / 6, 0.40) for step in range(6)] + [(TAU / 8, -0.80), (5 * TAU / 8, -0.80)]
    for azimuth, slope in positions:
        direction = np.cos(azimuth) * start + np.sin(azimuth) * lateral + slope * above
        x, y, z = direction / np.linalg.norm(direction)
        options.append(
            {
                "azimuth": float(np.degrees(np.arctan2(x, -y)) % 360),
                "elevation": float(np.degrees(np.arcsin(np.clip(z, -1, 1)))),
                "zoom": 0.80,
                "focus": focus,
            }
        )
    return options


def propose_circumferential_sections(vertices, faces, labels, *, parent, camera_hints=True):
    """Return one optional array and diagnostics for an explicitly selected native parent."""
    v, f, labels = map(np.asarray, (vertices, faces, labels))
    parent = _label(parent)
    if not parent:
        raise ValueError("Choose a positive wall parent")
    if len(f) > _MAX_NATIVE_FACES or len(v) > _MAX_NATIVE_VERTICES:
        return [], {"status": "native_face_budget"}
    ids = np.flatnonzero(labels == parent)
    if not 24 <= len(ids) <= _MAX_WALL_FACES:
        return [], {"status": "wall_face_budget_or_empty"}
    v = v.astype(float, copy=False)
    normals, doubled = _face_geometry(v, f)
    area = doubled * 0.5
    source = _shell_labels(f[ids])
    own_area = np.bincount(source, weights=area[ids])
    best = int(np.argmax(own_area))
    main = ids[source == best]
    if own_area[best] <= 0 or own_area[best] < 0.93 * own_area.sum():
        return [], {"status": "multiple_native_shells"}

    cylinder = _fit_axis(v, f[main], normals[main], area[main])
    if cylinder is None:
        return [], {"status": "no_two_coaxial_wall_sections"}
    lattice, reason = _lattice(cylinder)
    if lattice is None:
        return [], {"status": reason}
    global_components = _shell_labels(f)
    comp = global_components[main[0]]
    if not np.all(global_components[main] == comp):
        return [], {"status": "wall_is_not_one_native_shell"}
    detached = _bands(cylinder, f, main, comp, global_components, area)
    paired_bands = _paired_bands(detached, cylinder)
    has_valleys = lattice["outerValleyStations"] >= 4
    if not paired_bands and not has_valleys:
        return [], {"status": "bare_faceting"}

    cap_options, _ = propose_floor_candidates(v, f, (global_components == comp).astype(np.uint32), parent=1)
    if len(cap_options) != 1:
        return [], {"status": "no_unique_paired_floor"}
    floor_ids, cap = cap_options[0]
    axis = cylinder.frame[:, 2]
    floor_point = (np.asarray(cap["centerWorld"]) - cylinder.origin) @ axis
    if (
        abs(np.asarray(cap["normalWorld"]) @ axis) < 0.98
        or min(abs(floor_point - cylinder.lo), abs(floor_point - cylinder.hi)) > 0.18 * cylinder.height
    ):
        return [], {"status": "paired_floor_off_axis"}
    wall = np.setdiff1d(main, floor_ids, assume_unique=True)
    if not len(wall):
        return [], {"status": "no_lateral_wall"}
    try:
        selections, crossed = _native_sectors(cylinder, f, wall, lattice)
    except RuntimeError:
        return [], {"status": "solid_template_unavailable"}
    covered = np.concatenate(selections)
    coverage = float(np.clip(area[covered].sum() / area[wall].sum(), 0, 1))
    sizes = np.array([area[members].sum() for members in selections])
    if coverage < 0.96 or sizes.min() <= 0 or sizes.min() < 0.40 * np.median(sizes):
        return [], {"status": "native_faces_cross_lattice", "coverage": coverage}

    token = blake2s(digest_size=10)
    token.update(parent.to_bytes(4, "little"))
    members = []
    for rank, part in enumerate(_ordered(selections), 1):
        native = part.astype("<u4", copy=False)
        token.update(len(native).to_bytes(4, "little"))
        token.update(native.data)
        members.append((native, {"pieceId": rank, "rank": rank}))
    facts = {
        "axisWorld": axis.tolist(),
        "axisPointWorld": cylinder.origin.tolist(),
        "axisFitCost": cylinder.cost,
        "solidTemplate": "angularProfileExtrusion",
        "pitchDegrees": float(np.degrees(lattice["pitch"])),
        "pitchResidualInPeriods": lattice["pitchError"],
        "phaseResidualInPeriods": lattice["axisPhaseError"],
        "pairedFloorFaces": len(floor_ids),
        "geometricBands": [record for _, _, record in detached],
        "wallCoverage": coverage,
        "crossedFaces": len(crossed),
        "evidence": "surfaceGrooves" if has_valleys else "registeredWallFacetsAndHoops",
        "physicalJoinsVerified": False,
    }
    row = {
        "parent": parent,
        "rowId": "ring-" + token.hexdigest(),
        "arrangement": "circumferential",
        "spacing": "regular",
        "members": members,
        "geometryEvidence": facts,
    }
    if camera_hints:
        row["cameraHints"] = _camera_hints(cylinder, cap)
    return [row], {"status": "optional_angular_array"}
