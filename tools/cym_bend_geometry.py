"""Locate both ends of a distributed bend using repeated native cross-sections."""

from dataclasses import dataclass
from itertools import combinations

import numpy as np
from cym_panel_geometry import _area_iou, _closed, _components
from cym_regions import _edge_keys, _edge_vertices
from scipy.ndimage import binary_closing, gaussian_filter1d

BEND_MIN_DEG = 32.0
SAMPLE_COUNT = 180
SLICES = (0.26, 0.50, 0.74)
MIN_PANEL_FRACTION = 0.08
# Search a narrow shoulder neighborhood: one sheet thickness from the middle
# of the turn, with room for an adjacent rung when the surface is triangulated.
SHOULDER_OFFSET = 1.06
SHOULDER_SEARCH = 0.65
RING_SAMPLES = 21


@dataclass(frozen=True)
class Turn:
    point: np.ndarray
    tangent: np.ndarray
    hinge: np.ndarray
    turn_degrees: float
    scale_overlap: float
    locations: tuple


def _snap_plane(heights, fraction):
    low, high = heights.min(), heights.max()
    if high <= low:
        return None
    heights = np.unique(np.round((heights - low) / (high - low), decimals=10))
    index = np.searchsorted(heights, fraction)
    if not 0 < index < len(heights):
        return None
    inset = max(16 * np.finfo(float).eps, 0.04 * (heights[index] - heights[index - 1]))
    station = np.clip(fraction, heights[index - 1] + inset, heights[index] - inset)
    return float(low + station * (high - low))


def _cross_section(v, f, height, plane):
    axial = height[f]
    active = (axial.min(1) < plane) & (axial.max(1) > plane)
    f = f[active]
    crossing = (axial[active] > plane) != np.roll(axial[active] > plane, -1, axis=1)
    pack = _edge_keys(f[crossing], np.roll(f, -1, axis=1)[crossing], len(v)).reshape(-1, 2)
    if not len(pack):
        return None
    adjacent = {}
    for a, b in pack.tolist():
        adjacent.setdefault(a, []).append(b)
        adjacent.setdefault(b, []).append(a)
    # A side trace is open, with two material edges. A full closed shell
    # perimeter mixes the two opposite skins and does not give this witness.
    pending = set(adjacent)
    traces = []
    while pending:
        seed = pending.pop()
        group = [seed]
        pile = [seed]
        while pile:
            for nxt in adjacent[pile.pop()]:
                if nxt in pending:
                    pending.remove(nxt)
                    group.append(nxt)
                    pile.append(nxt)
        ends = [u for u in group if len(adjacent[u]) == 1]
        if len(ends) != 2 or any(len(adjacent[u]) > 2 for u in group):
            continue
        ordered = [min(ends)]
        previous = None
        current = ordered[0]
        while True:
            nxt = next((u for u in adjacent[current] if u != previous), None)
            if nxt is None:
                break
            ordered.append(nxt)
            previous, current = current, nxt
        a, b = _edge_vertices(np.asarray(ordered, np.uint64), len(v))
        ratio = (plane - height[a]) / (height[b] - height[a])
        coords = v[a] + ratio[:, None] * (v[b] - v[a])
        lengths = np.linalg.norm(np.diff(coords, axis=0), axis=1)
        keep = np.r_[True, lengths > 1.0e-10 * lengths.sum()]
        if np.count_nonzero(keep) >= 5:
            traces.append((float(lengths.sum()), coords[keep]))
    if not traces:
        return None
    best = max(traces, key=lambda row: row[0])
    if best[0] < 0.78 * sum(t[0] for t in traces):
        return None
    return best[1]


def _runs(flag):
    return np.flatnonzero(np.diff(np.r_[False, flag, False])).reshape(-1, 2)


def _resample(curve, hinge):
    section_basis = np.eye(3)[np.abs(hinge).argmin()]
    section_right = np.cross(hinge, section_basis)
    section_right /= np.linalg.norm(section_right)
    section_up = np.cross(hinge, section_right)
    basis = np.stack((section_right, section_up))
    length = np.linalg.norm(np.diff(curve, axis=0), axis=1)
    positions = np.r_[0.0, length.cumsum()]
    if not positions[-1] > 0:
        return None
    arc = np.linspace(0.0, positions[-1], SAMPLE_COUNT)
    points = np.column_stack([np.interp(arc, positions, coordinate) for coordinate in curve.T])
    return points, basis


def _bend_at_scale(points, basis, sigma):
    planar = points @ basis.T
    smoothed = gaussian_filter1d(planar, sigma=sigma, axis=0, mode="nearest")
    tangent = np.gradient(smoothed, axis=0)
    angles = np.unwrap(np.arctan2(tangent[:, 1], tangent[:, 0]))
    slope = np.gradient(angles) * (len(angles) - 1)
    absolute = np.abs(slope)
    mid = absolute[7:-7]
    noise = np.median(mid)
    mad = np.median(abs(mid - noise))
    # Arc-length parameter puts physics in degrees per normalized span,
    # instead of triangles or millimeters from one particular model.
    prominent = np.maximum(np.deg2rad(75.0), noise + 2.5 * mad)
    active = absolute >= prominent
    active[:9] = False
    active[-9:] = False
    active = binary_closing(active, iterations=2)
    turns = []
    flank = 14
    for a, b in _runs(active):
        if b - a < 2 or b - a > 0.38 * len(angles) or a < flank or len(angles) - b < flank:
            continue
        lo = max(5, a - 4)
        hi = min(len(angles) - 6, b + 4)
        turn = float(np.rad2deg(angles[hi] - angles[lo]))
        bends = np.diff(angles[lo : hi + 1])
        same = float(np.abs(bends.sum()) / max(1.0e-12, np.abs(bends).sum()))
        far_left = angles[max(2, lo - flank) : lo]
        far_right = angles[hi + 1 : min(len(angles) - 2, hi + flank + 1)]
        if (
            len(far_left) < 7
            or len(far_right) < 7
            or abs(turn) < BEND_MIN_DEG
            or same < 0.89
            or np.ptp(np.rad2deg(far_left)) > 12.0
            or np.ptp(np.rad2deg(far_right)) > 12.0
        ):
            continue
        low, high = np.median(far_left), np.median(far_right)
        sweep = abs(high - low)
        if sweep < np.deg2rad(BEND_MIN_DEG):
            continue
        swept = np.abs(angles - low) / sweep
        # 12%, 50%, and 88% completed turn are three physically comparable
        # choices across a fillet, independent of the direction of the arc.
        candidates = []
        for stage in (0.12, 0.50, 0.88):
            indices = np.arange(lo, hi + 1)
            pos = int(indices[np.argmin(np.abs(swept[indices] - stage))])
            orientation = tangent[pos] @ basis
            direction = orientation / np.linalg.norm(orientation)
            candidates.append((points[pos], direction))
        turns.append((turn, candidates, lo, hi))
    return turns


def _scan_section(curve, hinge):
    geometry = _resample(curve, hinge)
    if geometry is None:
        return []
    points, basis = geometry
    first = _bend_at_scale(points, basis, 2.0)
    second = _bend_at_scale(points, basis, 3.4)
    out = []
    for degrees, stages, a, b in first:
        best = max(((min(b, stop) - max(a, start)) / (b - a) for _, _, start, stop in second), default=0.0)
        if best < 0.55:
            continue
        out.append((abs(degrees), stages, best))
    return out


def _hinge_axis(mesh, mask):
    normals = mesh.normals[mask]
    covariance = (normals.T * mesh.area[mask]) @ normals
    eigenvalues, axes = np.linalg.eigh(covariance)
    # A planar skin has no distinguished fold axis. A cylindrical bend has a
    # direction common to every tangent plane, regardless of the world axes.
    if eigenvalues[1] < 0.035 * eigenvalues[2] or eigenvalues[0] > 0.30 * eigenvalues[1]:
        return None
    return axes[:, 0]


def _match_sections(v, f, axis, diameter):
    origin = v[f[0, 0]]
    h = (v - origin) @ axis
    heights = h[np.unique(f)]
    directionless = []
    for q in SLICES:
        plane = _snap_plane(heights, q)
        curve = _cross_section(v, f, h, plane) if plane is not None else None
        directionless.append(_scan_section(curve, axis) if curve is not None else [])
    groups = []
    for index, section in enumerate(directionless):
        for delta, stages, agreement in section:
            point = stages[1][0]
            in_plane = (point - origin) - axis * float((point - origin) @ axis)
            matches = []
            for j, other in enumerate(directionless):
                if j == index:
                    matches.append((delta, stages, agreement))
                    continue
                tests = []
                for degrees, options, stable in other:
                    center = options[1][0]
                    shifted = (center - origin) - axis * float((center - origin) @ axis)
                    distance = np.linalg.norm(shifted - in_plane)
                    parallel = abs(float(stages[1][1] @ options[1][1]))
                    if distance <= 0.064 * diameter and parallel >= 0.89 and abs(delta - degrees) <= 20:
                        tests.append((distance, (degrees, options, stable)))
                if tests:
                    matches.append(min(tests, key=lambda item: item[0])[1])
            if len(matches) < 2:
                continue
            if any(np.linalg.norm(in_plane - old[0]) < 0.06 * diameter for old in groups):
                continue
            groups.append((in_plane, matches))
    turns = []
    for _, matches in groups:
        # Open polylines may be traversed in either direction. Align both the
        # middle tangent and the ordering of their 12% and 88% stations.
        ref = matches[0][1][1][1]
        locations = []
        for degree, stages, confidence in matches:
            if ref @ stages[1][1] < 0:
                stages = [(p, -t) for p, t in stages[::-1]]
            locations.append(stages)
        results = []
        for pos in range(3):
            cloud = np.asarray([row[pos][0] for row in locations])
            relative = cloud - cloud.mean(axis=0)
            projected = relative - (relative @ axis)[:, None] * axis
            if np.linalg.norm(projected - projected.mean(0), axis=1).max() > 0.055 * diameter:
                break
            tangent = np.asarray([row[pos][1] for row in locations]).mean(0)
            norm = np.linalg.norm(tangent)
            if norm < 0.85:
                break
            results.append((cloud.mean(0), tangent / norm))
        if len(results) == 3:
            turns.append(
                Turn(
                    results[1][0],
                    results[1][1],
                    axis,
                    float(np.median([m[0] for m in matches])),
                    float(min(m[2] for m in matches)),
                    tuple(results),
                )
            )
    return sorted(turns, key=lambda row: (-row.turn_degrees, -row.scale_overlap))


def _gates(mesh, turn, point, direction, diameter, shift=0.0):
    v = mesh.center - point
    side = v @ direction - shift
    edge_center = mesh.vertices[mesh.edge].mean(axis=1) - point
    across = edge_center - (edge_center @ turn.hinge)[:, None] * turn.hinge
    # Extend a witnessed cross-section across the extrusion axis. Do not cut
    # a remote leg merely because its triangles cross the infinite plane.
    window = np.linalg.norm(across, axis=1) <= 0.128 * diameter
    return window & ((side[mesh.a] > 0) != (side[mesh.b] > 0))


def _partition(mesh, domain, removed):
    _, components = _components(len(mesh.faces), mesh.a[~removed], mesh.b[~removed])
    return components, np.bincount(components, weights=mesh.area * domain)


def _skin_pairs(mesh, domain, sheet, hypotheses):
    """Require broad disjoint skins with mutually crossing first ray hits."""
    total = mesh.area[domain].sum()
    selected = []
    for mask, _ in hypotheses:
        ratio = mesh.area[mask].sum() / total
        if not 0.21 <= ratio <= 0.59 or any(_area_iou(mesh, mask, old) > 0.94 for old in selected):
            continue
        selected.append(mask)
        if len(selected) >= 8:
            break
    for a, b in combinations(selected, 2):
        if _area_iou(mesh, a, b) > 0.025:
            continue
        overlaps = []
        for own, other in ((a, b), (b, a)):
            ray_origins = np.flatnonzero(own & (sheet.opposite >= 0))
            hit = ray_origins[other[sheet.opposite[ray_origins]]]
            overlaps.append(mesh.area[hit].sum() / mesh.area[own].sum())
        if min(overlaps) >= 0.65:
            yield a, b, float(min(overlaps))


def _two_sided_turns(mesh, first, second, sheet, diameter):
    axis = _hinge_axis(mesh, first)
    other_axis = _hinge_axis(mesh, second)
    if axis is None or other_axis is None or abs(axis @ other_axis) < 0.91:
        return []
    if axis @ other_axis < 0:
        other_axis = -other_axis
    axis = (axis + other_axis) / np.linalg.norm(axis + other_axis)
    for skin in (first, second):
        footprint = mesh.vertices[np.unique(mesh.faces[skin])] @ axis
        if np.ptp(footprint) < max(4.0 * sheet.thickness, 0.09 * diameter):
            return []
    a, b = (_match_sections(mesh.vertices, mesh.faces[mask], axis, diameter) for mask in (first, second))
    paired = []
    used = set()
    for source in a:
        compatible = []
        for index, target in enumerate(b):
            if index in used or abs(source.turn_degrees - target.turn_degrees) > 22.0:
                continue
            delta = source.point - target.point
            distance = np.linalg.norm(delta - (delta @ axis) * axis)
            if (
                distance <= max(2.1 * sheet.thickness, 0.045 * diameter)
                and abs(source.tangent @ target.tangent) >= 0.83
            ):
                compatible.append((distance, index, target))
        if not compatible:
            continue
        _, index, target = min(compatible, key=lambda row: row[0])
        used.add(index)
        if source.tangent @ target.tangent < 0:
            stations = [(p, -d) for p, d in target.locations[::-1]]
        else:
            stations = target.locations
        # Keep the most consistent station from the two offset surface traces;
        # their average plane intersects both skins with the same material turn.
        positions = []
        for (p, u), (q, v) in zip(source.locations, stations):
            direction = (u + v) / np.linalg.norm(u + v)
            positions.append(((p + q) * 0.5, direction))
        point, direction = positions[1]
        paired.append(
            Turn(
                point,
                direction,
                axis,
                min(source.turn_degrees, target.turn_degrees),
                min(source.scale_overlap, target.scale_overlap),
                tuple(positions),
            )
        )
    return paired


@dataclass(frozen=True)
class _CrossCut:
    turn: Turn
    point: np.ndarray
    direction: np.ndarray
    edges: np.ndarray
    ring: dict


def _native_ring(edges, mesh):
    ends = mesh.edge[edges]
    if len(ends) < 3:
        return False
    vertices, inverse, degree = np.unique(ends, return_inverse=True, return_counts=True)
    if np.any(degree != 2):
        return False
    first, second = inverse.reshape(-1, 2).T
    count, _ = _components(len(vertices), first, second)
    return count == 1


def _snap_shoulder(mesh, domain, turn, neighboring_turn, diameter, thickness):
    point, direction = turn.point, turn.tangent
    distance_from_midpoint = 0.0
    if neighboring_turn is not None:
        outward = turn.tangent @ (turn.point - neighboring_turn.point)
        far_point, far_tangent = turn.locations[-1 if outward > 0 else 0]
        displacement = far_point - turn.point
        travel = np.linalg.norm(displacement)
        # The adjacent broad span provides an outward direction, while the
        # measured turn interval caps how far the target can move onto it.
        distance_from_midpoint = min(SHOULDER_OFFSET * thickness, 0.48 * travel)
        fraction = distance_from_midpoint / travel if travel else 0.0
        point = point + displacement * fraction
        direction = direction + (far_tangent - direction) * fraction
        direction /= np.linalg.norm(direction)
    search = max(0.006 * diameter, min(SHOULDER_SEARCH * thickness, 0.04 * diameter))
    offsets = np.linspace(-search, search, RING_SAMPLES)
    offsets = offsets[np.argsort(abs(offsets), kind="stable")]
    relative = mesh.center - point
    middles = mesh.vertices[mesh.edge].mean(axis=1) - point
    lateral = middles - (middles @ turn.hinge)[:, None] * turn.hinge
    window = np.linalg.norm(lateral, axis=1) <= 0.128 * diameter
    left, right = mesh.a[window], mesh.b[window]
    candidates = []
    # Matching independent offset skins leaves a small uncertainty in the
    # plane normal. Permit a bounded rotation around the measured hinge.
    tilt = np.deg2rad(min(15.0, 0.22 * turn.turn_degrees))
    sideways = np.cross(turn.hinge, direction)
    for angle in (0.0, -tilt, tilt):
        view = np.cos(angle) * direction + np.sin(angle) * sideways
        position = relative @ view
        considered = set()
        for shift in offsets:
            crossing = (position[left] > shift) != (position[right] > shift)
            signature = np.packbits(crossing).tobytes()
            if signature in considered:
                continue
            considered.add(signature)
            gates = window.copy()
            gates[window] = crossing
            if not _native_ring(gates, mesh):
                continue
            segments = mesh.vertices[mesh.edge[gates]]
            length = mesh.length[gates].sum()
            axial = np.abs((segments[:, 1] - segments[:, 0]) @ turn.hinge)
            across = axial.sum()
            width = np.ptp(segments @ turn.hinge)
            alignment = across / length
            # A usable ring traverses the width of each skin. Long near-axial
            # connections on just one face or a short local ring cannot qualify.
            if across < 1.75 * width or alignment < 0.80:
                continue
            projection = (segments - point) @ view
            planarity = float(np.ptp(projection) / thickness)
            if planarity > 1.0:
                continue
            # A mildly curved native rung remains a feature after planar
            # subdivision, which may otherwise create an equally short rival.
            transverse_turn = np.average(mesh.angle[gates], weights=axial)
            curvature = np.average(np.minimum(mesh.angle[gates] / 20.0, 1.0), weights=axial)
            score = (
                alignment
                - 0.065 * planarity
                - 0.10 * abs(shift) / search
                + 0.095 * curvature
                - 0.012 * abs(angle) / tilt
            )
            ring = {
                "edgeCount": int(gates.sum()),
                "length": float(length),
                "hingeAlignedFraction": float(alignment),
                "planeSpread": float(planarity * thickness),
                "transverseTurnDegrees": float(transverse_turn),
                "shoulderOffset": float(distance_from_midpoint),
                "snapOffset": float(shift),
                "snapTiltDegrees": float(np.rad2deg(angle)),
            }
            candidates.append((score, _CrossCut(turn, point + view * shift, view, gates, ring)))
    for _, candidate in sorted(candidates, key=lambda row: -row[0]):
        labels, mass = _partition(mesh, domain, candidate.edges)
        parts = np.flatnonzero(mass >= MIN_PANEL_FRACTION * mass.sum())
        if len(parts) != 2:
            continue
        mask = domain & (labels == parts[0])
        if np.array_equal(mask[mesh.a] != mask[mesh.b], candidate.edges):
            return candidate
    return None


def _geometry_regions(mesh, domain, diameter, thickness, turns):
    total = mesh.area[domain].sum()
    snapped = [
        _snap_shoulder(mesh, domain, turn, turns[1 - index] if len(turns) == 2 else None, diameter, thickness)
        for index, turn in enumerate(turns)
    ]
    if any(cut is None for cut in snapped):
        return []
    gated = np.logical_or.reduce([cut.edges for cut in snapped])
    owners, hist = _partition(mesh, domain, gated)
    groups = np.flatnonzero(hist >= MIN_PANEL_FRACTION * total)
    if len(groups) != len(turns) + 1:
        return []
    perturbed = [
        _partition(
            mesh,
            domain,
            np.logical_or.reduce(
                [
                    _gates(mesh, cut.turn, cut.point, cut.direction, diameter, shift=side * 0.007 * diameter)
                    for cut in snapped
                ]
            ),
        )[0]
        for side in (-1, 1)
    ]
    panel = []
    for component in groups:
        mask = domain & (owners == component)
        crossing = mask[mesh.a] != mask[mesh.b]
        witnesses = [bool(np.any(cut.edges & crossing)) for cut in snapped]
        if not any(witnesses) or not _closed(mask, mesh):
            return []
        stability = min(
            _area_iou(mesh, mask, variant == np.bincount(variant[mask], weights=mesh.area[mask]).argmax())
            for variant in perturbed
        )
        if stability < 0.78:
            return []
        facts = []
        for cut, active in zip(snapped, witnesses):
            if active:
                turn = cut.turn
                facts.append(
                    {
                        "point": cut.point.tolist(),
                        "tangent": cut.direction.tolist(),
                        "hinge": turn.hinge.tolist(),
                        "turnDegrees": turn.turn_degrees,
                        "crossSectionScaleAgreement": turn.scale_overlap,
                        "nativeRing": cut.ring,
                    }
                )
        length = mesh.length[crossing].sum()
        crease = float(mesh.length[crossing & (mesh.angle >= 20.0)].sum() / length)
        method = "bend_middle" if len(facts) == 2 else "bend_end"
        panel.append(
            (
                mask,
                {
                    "method": method,
                    "family": "bend",
                    "stability": stability,
                    "areaFraction": float(hist[component] / total),
                    "creaseFraction": crease,
                    "geometryScore": float(0.87 * stability),
                    "cuts": facts,
                    "skinThickness": thickness,
                },
            )
        )
    if sum(row["method"] == "bend_end" for _, row in panel) != 2:
        return []
    if len(turns) == 2:
        ends = [row["cuts"][0]["point"] for _, row in panel if row["method"] == "bend_end"]
        if np.linalg.norm(np.asarray(ends[0]) - ends[1]) < 0.12 * diameter:
            return []
    return panel


def bend_regions(mesh, domain, sheet, hypotheses):
    """Return complete native regions supported on opposite sides of the shell."""
    points = mesh.vertices[np.unique(mesh.faces[domain])]
    centroid = np.average(mesh.center[domain], axis=0, weights=mesh.area[domain])
    diameter = float(2 * np.linalg.norm(points - centroid, axis=1).max())
    pairs = sorted(_skin_pairs(mesh, domain, sheet, hypotheses), key=lambda row: -row[2])
    fallback = []
    for first, second, coverage in pairs[:4]:
        turns = _two_sided_turns(mesh, first, second, sheet, diameter)
        for a, b in combinations(turns[:4], 2):
            if np.linalg.norm(a.point - b.point) < 0.19 * diameter:
                continue
            panel = _geometry_regions(mesh, domain, diameter, sheet.thickness, (a, b))
            if panel:
                for _, facts in panel:
                    facts["oppositeCoverage"] = coverage
                return panel
        if len(turns) == 1 and not fallback:
            fallback = _geometry_regions(mesh, domain, diameter, sheet.thickness, turns)
            for _, facts in fallback:
                facts["oppositeCoverage"] = coverage
    return fallback
