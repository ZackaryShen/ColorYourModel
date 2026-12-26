"""Review native tube continuations and tube-to-host seams without modifying labels."""

from dataclasses import dataclass, replace
from itertools import islice
from typing import NamedTuple

import numpy as np
from cym_patch import native_manifold_edges
from cym_tube_geometry import (
    _MAX_SCENE_FACES,
    _MAX_SCENE_VERTICES,
    _BudgetExceeded,
    _candidate_id,
    _components,
    _inputs,
    _perpendicular,
    _section_loops,
    _shells,
    _Work,
)
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import breadth_first_order, maximum_flow

_MAX_RIMS_PER_SCOPE = 12
_MAX_REVIEW_PER_KIND = 8
_MAX_CUT_FACES = 3500
# Strong crease at the current boundary already explains the label seam.
_MAX_CURRENT_CREASE_FRACTION = 0.28


class _NativeEdges(NamedTuple):
    left: np.ndarray
    right: np.ndarray
    vertices: np.ndarray
    segments: np.ndarray
    lengths: np.ndarray
    angles: np.ndarray


@dataclass(frozen=True)
class _Boundary:
    edges: np.ndarray
    point: np.ndarray
    axis: np.ndarray
    radius: float
    rms: float
    planarity: float
    crease: float
    neighbor: int


@dataclass(frozen=True)
class _Section:
    distance: float
    face_ids: np.ndarray
    extent: float
    radial: float
    morphology: float


def _plane_circle(segments, lengths):
    total = lengths.sum()
    if not total > 0:
        return None
    center = np.average(segments.mean(axis=1), axis=0, weights=lengths)
    # Normalize the line moments and circle fit by the loop circumference.
    scale = total / (2 * np.pi)
    offset = (segments - center) / scale
    span = offset.sum(axis=1)
    moments = (np.einsum("fki,fkj->fij", offset, offset) + np.einsum("fi,fj->fij", span, span)) / 6.0
    values, axes = np.linalg.eigh(np.average(moments, axis=0, weights=lengths))
    axis = axes[:, 0]
    frame = _perpendicular(axis)
    xy = (offset @ frame).reshape(-1, 2)
    weights = np.repeat(lengths / (2 * total), 2)
    design = np.column_stack((2 * xy, np.ones(len(xy))))
    root = np.sqrt(weights)
    parameters = np.linalg.lstsq(design * root[:, None], np.sum(xy**2, axis=1) * root, rcond=None)[0]
    rho = np.linalg.norm(xy - parameters[:2], axis=1)
    r = np.average(rho, weights=weights)
    if not r > 0:
        return None
    error = np.sqrt(np.average((rho - r) ** 2, weights=weights)) / r
    planarity = np.sqrt(max(0.0, values[0])) / r
    return center + scale * (frame @ parameters[:2]), axis, float(scale * r), float(error), float(planarity)


def _native_geometry(mesh):
    a, b = native_manifold_edges(mesh.faces)
    i, j = a // 3, b // 3
    cand = (i.astype(np.uint64) << 32) | j.astype(np.uint64)
    known = (mesh.left.astype(np.uint64) << 32) | mesh.right.astype(np.uint64)
    allowed = np.isin(cand, known)
    i, j, a = i[allowed], j[allowed], a[allowed]
    edges = np.column_stack((mesh.faces[i, a % 3], mesh.faces[i, (a % 3 + 1) % 3]))
    uv = mesh.vertices[edges]
    mass = np.linalg.norm(uv[:, 1] - uv[:, 0], axis=1)
    degree = np.rad2deg(np.arccos(np.einsum("ij,ij->i", mesh.normals[i], mesh.normals[j]).clip(-1, 1)))
    return _NativeEdges(i, j, edges, uv, mass, degree)


def _boundaries(mesh, parent, geom):
    a, b, edges, segments, lengths, angles = geom
    left = mesh.labels[a] == parent
    right = mesh.labels[b] == parent
    across = np.flatnonzero(left != right)
    neighbor_labels = np.where(left, mesh.labels[b], mesh.labels[a])
    ordered = across[np.argsort(neighbor_labels[across], kind="stable")]
    breaks = np.flatnonzero(np.diff(neighbor_labels[ordered])) + 1
    for edges_to_neighbor in np.split(ordered, breaks):
        if len(edges_to_neighbor) < 7:
            continue
        neighbor = neighbor_labels[edges_to_neighbor[0]]
        for candidate in _closed_edge_groups(edges, edges_to_neighbor):
            profile = _plane_circle(segments[candidate], lengths[candidate])
            if profile is None:
                continue
            center, axis, radius, rms, planarity = profile
            total = lengths[candidate].sum()
            crease = float(lengths[candidate][angles[candidate] >= 20.0].sum() / total)
            ratio = total / (2 * np.pi * radius)
            if (
                rms > 0.23
                or planarity > 0.18
                or crease > _MAX_CURRENT_CREASE_FRACTION
                or not 0.79 <= ratio <= 1.26
            ):
                continue
            forward = np.where(left[candidate], b[candidate], a[candidate])
            back = np.where(left[candidate], a[candidate], b[candidate])
            if (
                np.average((mesh.centers[forward] - mesh.centers[back]) @ axis, weights=lengths[candidate])
                < 0
            ):
                axis = -axis
            yield _Boundary(candidate, center, axis, radius, rms, planarity, crease, int(neighbor))


def _section(mesh, boundary, station, receiver, work):
    position = boundary.point + boundary.axis * boundary.radius * station
    expected = 2 * np.pi * boundary.radius
    candidates = []
    for ids, segments, weights in _section_loops(mesh, position, boundary.axis, boundary.radius, work):
        midpoint = segments.mean(axis=1)
        shift = midpoint - position
        distance = np.linalg.norm(shift, axis=1) / boundary.radius
        local = (distance >= 0.56) & (distance <= 1.55) & (mesh.labels[ids] == receiver)
        alignment = abs(np.einsum("ij,ij->i", mesh.normals[ids], shift)) / np.maximum(
            np.linalg.norm(shift, axis=1), 1.0e-12
        )
        curvature = abs(mesh.normals[ids] @ boundary.axis) < 0.60
        radial = local & (alignment > 0.60) & curvature
        if weights[local].sum() < 0.30 * expected:
            continue
        profile = _plane_circle(segments, weights)
        if profile is None:
            continue
        c, _axis, _r, _rms, _level = profile
        norm = float(weights.sum() / expected)
        morphology = float(np.linalg.norm(c - position) / boundary.radius)
        options = _Section(
            float(station), ids[radial], norm, float(weights[radial].sum() / expected), morphology
        )
        candidates.append(options)
    return max(candidates, key=lambda row: row.radial, default=None)


def _termination(mesh, boundary, parent, work):
    backwards = [_section(mesh, boundary, d, parent, work) for d in (-0.50, -0.85, -1.2)]
    own = [
        x for x in backwards if x is not None and x.radial >= 0.69 and x.extent < 1.36 and x.morphology < 0.63
    ]
    if len(own) < 2:
        return None
    distances = np.arange(0.20, 2.61, 0.20)
    sections = [_section(mesh, boundary, d, boundary.neighbor, work) for d in distances]
    last = None
    for index, result in enumerate(sections):
        if result is None:
            continue
        if result.radial >= 0.67 and result.extent < 1.45 and result.morphology < 0.62:
            if index <= 2:
                last = result
            continue
        if last is None or index == 0 or index + 1 >= len(sections):
            continue
        next_section = sections[index + 1]
        # A larger host contour must persist across consecutive sections. A
        # nearby second, equally thin colored tube therefore cannot qualify.
        if (
            result.extent >= 1.52
            and next_section is not None
            and next_section.extent >= 1.52
            and next_section.radial <= 0.92
            and result.morphology >= 0.58
            and result.distance - last.distance <= 0.61
        ):
            return last, result, next_section
    return None


def _partition(mesh, parent, geom, boundary, last, end, work, offset=0.0):
    work.trace_faces(len(mesh.faces) + len(geom.left))
    a, b, _edges, uv, mass, degree = geom
    r = boundary.radius
    center = boundary.point
    direction = boundary.axis
    target = end.distance + offset
    positions = mesh.centers - center
    t = positions @ direction / r
    vector = positions - (t * r)[:, None] * direction
    rho = np.linalg.norm(vector, axis=1) / r
    radial = abs(np.einsum("ij,ij->i", vector, mesh.normals)) / np.maximum(rho * r, np.finfo(float).tiny)
    donor = mesh.labels == boundary.neighbor
    region = donor & (t >= -0.45) & (t <= target + 0.70) & (rho <= 1.72)
    first = np.where(mesh.labels[a[boundary.edges]] == parent, b[boundary.edges], a[boundary.edges])
    region[first] = True
    ids = np.flatnonzero(region)
    if not 8 <= len(ids) <= _MAX_CUT_FACES:
        return None
    local = np.full(len(mesh.faces), -1, dtype=np.intp)
    local[ids] = np.arange(len(ids))
    both = region[a] & region[b]
    t_edge = ((uv.mean(axis=1) - center) @ direction) / r
    # Length is the baseline smoothness. Real dihedral and proximity to the
    # observed widening lower the price of a physically witnessed cut.
    weight = (
        (mass / r) * (1.0 - 0.58 * np.clip(degree / 32.0, 0.0, 1.0)) * (1.0 + 0.20 * np.abs(t_edge - target))
    )
    source_cost = (1.0 * np.clip((1.27 - rho[ids]) / 0.6, 0.0, 1.0) + 0.72 * radial[ids]) * np.clip(
        (target + 0.12 - t[ids]) / 0.52, 0.0, 1.0
    )
    source_cost *= mesh.area[ids] / (r * r)
    reject_cost = (
        (
            1.1 * np.clip((rho[ids] - 1.10) / 0.54, 0.0, 1.0)
            + 0.72 * (1.0 - radial[ids])
            + 2.1 * np.clip((t[ids] - (target + 0.09)) / 0.45, 0.0, 1.0)
        )
        * mesh.area[ids]
        / (r * r)
    )
    exterior = region[a] != region[b]
    one = np.where(region[a[exterior]], a[exterior], b[exterior])
    other = np.where(region[a[exterior]], b[exterior], a[exterior])
    not_source = mesh.labels[other] != parent
    np.add.at(reject_cost, local[one[not_source]], weight[exterior][not_source])
    source_cost[local[first]] += 50.0
    seeds = last.face_ids[region[last.face_ids]]
    source_cost[local[seeds]] += 1.1
    incoming = np.r_[local[a[both]], local[b[both]], np.repeat(len(ids), len(ids)), np.arange(len(ids))]
    outgoing = np.r_[local[b[both]], local[a[both]], np.arange(len(ids)), np.repeat(len(ids) + 1, len(ids))]
    values = np.r_[weight[both], weight[both], source_cost, reject_cost]
    capacities = np.maximum(np.rint(values * 50_000).astype(np.int64), 1)
    graph = coo_matrix((capacities, (incoming, outgoing)), shape=(len(ids) + 2, len(ids) + 2)).tocsr()
    result = maximum_flow(graph, len(ids), len(ids) + 1)
    remainder = graph - result.flow
    remainder.data[remainder.data <= 0] = 0
    remainder.eliminate_zeros()
    ready = breadth_first_order(remainder, len(ids), return_predecessors=False)
    selected = np.sort(ids[ready[ready < len(ids)]])
    keep = np.zeros(len(mesh.faces), bool)
    keep[selected] = True
    components = _components(len(mesh.faces), a[keep[a] & keep[b]], b[keep[a] & keep[b]])
    unique = np.unique(components[first])
    if len(unique) != 1:
        return None
    return selected[components[selected] == unique[0]]


def _valid_ring(mesh, parent, geom, boundary, pick):
    a, b, edges, _uv, _length, _degree = geom
    source = mesh.labels == parent
    source[pick] = True
    frontier = source[a] != source[b]
    work = (mesh.labels[a[frontier]] == boundary.neighbor) | (mesh.labels[b[frontier]] == boundary.neighbor)
    final = edges[frontier][work]
    if len(final) < 6:
        return False
    _, _inverse, counts = np.unique(final, return_inverse=True, return_counts=True)
    return not np.any(counts != 2)


def _closed_edge_groups(edges, ids):
    if len(ids) < 7:
        return
    points, inverse, degree = np.unique(edges[ids], return_inverse=True, return_counts=True)
    slots = inverse.reshape(-1, 2)
    owners = _components(len(points), *slots.T)
    mass = np.bincount(owners)
    failed = np.bincount(owners[degree != 2], minlength=len(mass))
    by_edge = owners[slots[:, 0]]
    live = np.flatnonzero((mass[by_edge] >= 7) & (failed[by_edge] == 0))
    order = live[np.argsort(by_edge[live], kind="stable")]
    for group in np.split(order, np.flatnonzero(np.diff(by_edge[order])) + 1):
        if len(group):
            yield ids[group]


def _crease_rims(mesh, geom, parent):
    a, b, edges, uv, mass, turn = geom
    strong = np.flatnonzero((mesh.labels[a] == parent) & (mesh.labels[b] == parent) & (turn >= 24.0))
    for group in _closed_edge_groups(edges, strong):
        profile = _plane_circle(uv[group], mass[group])
        if profile is None:
            continue
        point, axis, r, rms, plane = profile
        ratio = mass[group].sum() / (2 * np.pi * r)
        if rms <= 0.19 and plane <= 0.13 and 0.80 <= ratio <= 1.25:
            yield _Boundary(group, point, axis, r, rms, plane, 1.0, parent)


def _split_at_rim(mesh, geom, rim, parent, *, work):
    a, b, _edges, _uv, _length, _turn = geom
    own = mesh.labels == parent
    live = own[a] & own[b]
    live[rim.edges] = False
    work.trace_faces(len(mesh.faces) + len(a))
    owners = _components(len(mesh.faces), a[live], b[live])
    border = np.unique(np.r_[owners[a[rim.edges]], owners[b[rim.edges]]])
    if len(border) != 2:
        return None
    groups = [np.flatnonzero((owners == p) & own) for p in border]
    return sorted(groups, key=lambda ids: float(mesh.area[ids].sum()))


def _sharp_end(mesh, geom, old, parent, rims, work):
    a, b, _, _, _, _ = geom
    for rim in rims:
        relative = (rim.point - old.point) / old.radius
        depth = float(relative @ old.axis)
        shift = np.linalg.norm(relative - depth * old.axis)
        if (
            not 0.38 <= depth <= 2.20
            or shift > 0.46
            or abs(rim.axis @ old.axis) < 0.86
            or not 0.72 <= rim.radius / old.radius <= 1.40
        ):
            continue
        partition = _split_at_rim(mesh, geom, rim, old.neighbor, work=work)
        if partition is None:
            continue
        sleeve, host = partition
        near = np.where(mesh.labels[a[old.edges]] == parent, b[old.edges], a[old.edges])
        if not np.all(np.isin(near, sleeve)):
            continue
        local = (mesh.centers[sleeve] - old.point) / old.radius
        axial = local @ old.axis
        radial = np.linalg.norm(local - axial[:, None] * old.axis, axis=1)
        if np.any((axial < -0.42) | (axial > depth + 0.43) | (radial > 1.68)):
            continue
        positions = mesh.centers[host] - rim.point
        z = positions @ old.axis
        radial = np.linalg.norm(positions - z[:, None] * old.axis, axis=1)
        area = mesh.area[host]
        platform = (abs(z) <= 1.5 * rim.radius) & (radial >= 1.65 * rim.radius)
        if area[platform].sum() < 2.0 * rim.radius**2:
            continue
        return sleeve, rim, depth
    return None


def _support_seams(mesh, geom, parent, rims, work):
    for rim in rims:
        pair = _split_at_rim(mesh, geom, rim, parent, work=work)
        if pair is None:
            continue
        tube, host = pair
        mass = float(mesh.area[tube].sum())
        if len(tube) < 24 or mass > 0.45 * mesh.area[host].sum():
            continue
        center = np.average(mesh.centers[tube], axis=0, weights=mesh.area[tube])
        if (center - rim.point) @ rim.axis < 0:
            rim = replace(rim, axis=-rim.axis)
        flanks = [_section(mesh, rim, t, parent, work) for t in (0.5, 1.0)]
        if any(s is None or s.radial < 0.70 or s.extent > 1.35 for s in flanks):
            continue
        pos = mesh.centers[host] - rim.point
        t = pos @ rim.axis
        off = np.linalg.norm(pos - t[:, None] * rim.axis, axis=1)
        platform = (abs(t) <= 1.5 * rim.radius) & (off >= 1.65 * rim.radius)
        if mesh.area[host[platform]].sum() < 2.0 * rim.radius**2:
            continue
        metadata = {
            "method": "tube_support_seam",
            "radius": rim.radius,
            "area": mass,
            "axisWorld": rim.axis.tolist(),
            "seamCenterWorld": rim.point.tolist(),
            "profileCoverage": min(1.0, *(s.radial for s in flanks)),
            "seamEdges": len(rim.edges),
        }
        yield _review(mesh, tube, parent, metadata)


def _review(mesh, mask, parent, evidence):
    native = mesh.native_ids[mask].astype(np.uint32)
    target = np.asarray(evidence["seamCenterWorld"])
    anchor = mask[np.argmin(np.linalg.norm(mesh.centers[mask] - target, axis=1))]
    point = mesh.centers[anchor].tolist()
    normal = mesh.normals[anchor].tolist()
    evidence.update(
        parent=parent,
        candidateId=evidence["method"] + "-" + _candidate_id(parent, native).removeprefix("tube-"),
        faces=len(native),
        representativeFace=int(mesh.native_ids[anchor]),
        centerWorld=point,
        normalWorld=normal,
        cameraHint={"targetWorld": point, "viewDirectionWorld": normal},
    )
    return native, evidence


def _extension(mesh, geom, parent, boundary, rim_cache, work):
    witness = _termination(mesh, boundary, parent, work)
    if witness is None:
        # An abrupt junction can lose the next near-axis loop completely.
        # Require a separately witnessed strong rim on a broader host.
        before = _section(mesh, boundary, -0.60, parent, work)
        after = _section(mesh, boundary, 0.22, boundary.neighbor, work)
        if before is None or after is None or min(before.radial, after.radial) < 0.67:
            return None
        if boundary.neighbor not in rim_cache:
            rim_cache[boundary.neighbor] = list(
                islice(_crease_rims(mesh, geom, boundary.neighbor), _MAX_RIMS_PER_SCOPE)
            )
        sharp = _sharp_end(mesh, geom, boundary, parent, rim_cache[boundary.neighbor], work)
        if sharp is None:
            return None
        mask, rim, depth = sharp
        agreement = 1.0
        exact = True
        center = rim.point
        expansion = None
        coverage = after.radial
    else:
        before, end, _ = witness
        options = [
            _partition(mesh, parent, geom, boundary, before, end, work, offset=delta)
            for delta in (0.0, -0.14, 0.14)
        ]
        if any(option is None or len(option) < 6 for option in options):
            return None
        mask = options[0]
        agreement = min(
            mesh.area[np.intersect1d(mask, other)].sum() / mesh.area[np.union1d(mask, other)].sum()
            for other in options[1:]
        )
        if agreement < 0.79 or not _valid_ring(mesh, parent, geom, boundary, mask):
            return None
        exact = False
        center = boundary.point + boundary.axis * (boundary.radius * end.distance)
        depth, expansion, coverage = end.distance, end.extent, before.radial
    gain = float(mesh.area[mask].sum())
    donor_area = float(mesh.area[mesh.labels == boundary.neighbor].sum())
    if not 0.20 * boundary.radius**2 <= gain <= 0.25 * donor_area:
        return None
    evidence = {
        "method": "tube_end_extension",
        "sourceParent": boundary.neighbor,
        "targetParent": parent,
        "area": gain,
        "radius": boundary.radius,
        "originalSeamCenterWorld": boundary.point.tolist(),
        "seamCenterWorld": center.tolist(),
        "axisWorld": boundary.axis.tolist(),
        "originalStrongCreaseFraction": boundary.crease,
        "profileCoverage": min(1.0, coverage),
        "junctionDistanceInRadii": depth,
        "exactNativeRim": exact,
        "stability": float(agreement),
    }
    if expansion is not None:
        evidence["junctionProfileExpansion"] = expansion
    return _review(mesh, mask, parent, evidence)


def propose_tube_connections(vertices, faces, labels, *, parent):
    """Return separately typed read-only additions and same-parent seam selections.

    extensions contains (added native donor-face IDs, evidence) pairs. Each
    pair records sourceParent and targetParent and leaves the existing parent
    selection intact. seams contains (native IDs inside parent, evidence).
    """
    vertices, faces, labels, parent = _inputs(vertices, faces, labels, parent)
    output = {"extensions": [], "seams": []}
    if len(faces) > _MAX_SCENE_FACES or len(vertices) > _MAX_SCENE_VERTICES:
        return output, {"status": "native_face_budget", "extensions": 0, "seams": 0}
    if not np.isfinite(vertices).all():
        raise ValueError("Expected finite world-space XYZ vertices")
    if not np.any(labels == parent):
        return output, {"status": "parent_empty", "extensions": 0, "seams": 0}
    shells, skipped, overflow = _shells(vertices.astype(float, copy=False), faces, labels, parent)
    work = _Work()
    status = "ok"
    try:
        for mesh in shells:
            geom = _native_geometry(mesh)
            rim_cache = {}
            for boundary in islice(_boundaries(mesh, parent, geom), _MAX_RIMS_PER_SCOPE):
                candidate = _extension(mesh, geom, parent, boundary, rim_cache, work)
                if candidate is not None:
                    output["extensions"].append(candidate)
            rims = islice(_crease_rims(mesh, geom, parent), _MAX_RIMS_PER_SCOPE)
            output["seams"].extend(_support_seams(mesh, geom, parent, rims, work))
    except _BudgetExceeded as error:
        status = str(error)
    for kind, rows in output.items():
        rows.sort(
            key=lambda row: (-row[1].get("stability", 1.0), -row[1]["profileCoverage"], row[1]["candidateId"])
        )
        unique = {}
        for row in rows:
            unique.setdefault(row[1]["candidateId"], row)
        output[kind] = list(islice(unique.values(), _MAX_REVIEW_PER_KIND))
    return output, {
        "status": status,
        "extensions": len(output["extensions"]),
        "seams": len(output["seams"]),
        "traceFaceVisits": work.trace,
        "skippedLargeShells": skipped,
        "skippedOtherShells": overflow,
    }
