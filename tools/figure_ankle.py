"""Recover independent geometric constraints for a mixed lower leg and shoe."""
from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


@dataclass
class Section:
    center: np.ndarray
    radius: float
    perimeter: float
    parent_length: float
    faces: np.ndarray | None = None


def _components(edges, count):
    graph = coo_matrix((np.ones(len(edges)), edges.T), shape=(count, count))
    return connected_components(graph.tocsr(), directed=False)[1]


def _parent_pairs(f, parent, ids, vertex_count):
    # Match CYM's edge incidence: an outside face can invalidate a parent
    # edge, even though that face does not participate in the surface cut.
    touched = np.zeros(vertex_count, bool)
    touched[f[ids]] = True
    incident = np.flatnonzero(touched[f].sum(1) >= 2)
    edges = f[incident][:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2)
    _, index, count = np.unique(np.sort(edges, axis=1), axis=0, return_inverse=True, return_counts=True)
    shared = np.argsort(index)[np.cumsum(count)[count == 2, None] + [-2, -1]]
    opposite = edges[shared[:, 0], 0] == edges[shared[:, 1], 1]
    pairs = incident[shared[opposite] // 3]
    valid = parent[pairs].all(1)
    pairs = pairs[valid]
    distinct = f[pairs[:, 0]].sum(1) != f[pairs[:, 1]].sum(1)
    return np.searchsorted(ids, pairs[distinct])


def connected(f, mask, vertex_count):
    ids = np.flatnonzero(mask)
    if not len(ids):
        return False
    pairs = _parent_pairs(f, mask, ids, vertex_count)
    return not _components(pairs, len(ids)).any()


def _intersections(xyz, d, edge_ids=None):
    points = np.empty((len(d), 2, 3))
    keys = None if edge_ids is None else np.empty((len(d), 2), dtype=np.int64)
    for i, j in ((0, 1), (1, 2), (2, 0)):
        goes_up = (d[:, i] <= 0) & (d[:, j] > 0)
        goes_down = (d[:, i] > 0) & (d[:, j] <= 0)
        for slot, hit in enumerate((goes_up, goes_down)):
            t = d[hit, i] / (d[hit, i] - d[hit, j])
            points[hit, slot] = xyz[hit, i] + t[:, None] * (xyz[hit, j] - xyz[hit, i])
            if keys is not None:
                keys[hit, slot] = edge_ids[hit, i]
    return points, keys


def _section(tri, edge_ids, coordinates, belongs, height, axis, *, keep_faces=False):
    crosses = (coordinates.min(1) <= height) & (coordinates.max(1) > height)
    if not crosses.any():
        return None
    points, keys = _intersections(tri[crosses], coordinates[crosses] - height, edge_ids[crosses])

    _, indices, counts = np.unique(keys, return_inverse=True, return_counts=True)
    edges = indices.reshape(-1, 2)
    components = _components(edges, len(counts))
    groups = components[edges[:, 0]]
    lengths = np.linalg.norm(points[:, 1] - points[:, 0], axis=1)
    support = np.bincount(groups, weights=lengths * belongs[crosses])
    group = support.argmax()
    # A dominant closed circuit with actual parent triangles on it. The rest
    # of its curve can run through other labels, but cannot be inferred by a chord.
    if support[group] <= 0 or support.sum() > 1.25 * support[group]:
        return None
    if np.any(counts[components == group] != 2):
        return None
    on_loop = groups == group
    loop = points[on_loop]
    weights = lengths[on_loop]
    perimeter = weights.sum()
    if perimeter <= 0:
        return None
    center = np.average(loop.mean(1), axis=0, weights=weights)
    offsets = loop - center
    area = abs(np.cross(offsets[:, 0], offsets[:, 1]).sum(0) @ axis) / 2
    radius = np.sqrt(area / np.pi)
    # Section normals and an area-length comparison reject narrow slits.
    if radius <= 0 or perimeter > 3 * np.pi * radius:
        return None
    faces = np.flatnonzero(crosses)[on_loop] if keep_faces else None
    return Section(center, float(radius), float(perimeter), float(support[group]), faces)


def ankle_constraints(v, f, parent, rows, *, shoe_positive, allow_outlier=False):
    """Return retained observations and geometric face constraints, if supported.

    Call only when the observed roles are shoe and its proximal leg. The original
    rows still apply to held-out checks. Geometric faces carry no camera identity.
    """
    return _fit(v, f, parent, rows, shoe_positive, allow_outlier, guide=False)


def _fit(v, f, parent, rows, shoe_positive, allow_outlier, *, guide):
    shoe = 'positive' if shoe_positive else 'negative'
    leg = 'negative' if shoe_positive else 'positive'
    seed = {side: list({i for row in rows for i in row[side]}) for side in (leg, shoe)}
    ids = np.flatnonzero(parent)
    if (not len(ids) or any(len(seed[side]) < 2 for side in seed)
            or not all(0 <= i < len(parent) and parent[i] for side in seed for i in seed[side])
            or set(seed[shoe]) & set(seed[leg])):
        return rows, {'reason': 'insufficient observations'}

    tri = v[f[ids]].astype(float)
    center = tri.mean(1)
    weights = np.linalg.norm(np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0]), axis=1)
    side_coordinates = {side: center[np.searchsorted(ids, seed[side])] for side in seed}
    if weights.sum() <= 0:
        return rows, {'reason': 'degenerate parent'}

    origin = np.average(center, axis=0, weights=weights)
    x = center - origin
    eigen, basis = np.linalg.eigh(x.T @ (x * weights[:, None]))
    axis = basis[:, -1]
    direction = side_coordinates[leg].mean(0) - side_coordinates[shoe].mean(0)
    if eigen[-1] < 2.3 * eigen[-2] or abs(direction @ axis) < .72 * np.linalg.norm(direction):
        return rows, {'reason': 'no distinct limb axis'}
    if direction @ axis < 0:
        axis = -axis

    projection = (tri - origin) @ axis
    span = np.ptp(projection)
    step = span / 140
    if step <= 0:
        return rows, {'reason': 'degenerate axis'}
    coordinate = {side: (pts - origin) @ axis for side, pts in side_coordinates.items()}
    # First seek an ankle just proximal to the outermost shoe observation.
    # Leg observations deep on the foot do not define the upper search bound.
    lower = max(coordinate[shoe]) - step/2
    high_leg = coordinate[leg][coordinate[leg] > lower + step]
    if len(high_leg) < 2:
        return rows, {'reason': 'overlapping roles'}
    # With a separately supported leg chain, one misplaced shin marker
    # on a shoe tongue need not truncate the search. Keep the span cap,
    # closed-ring test and two-camera checks on both sides unchanged.
    limit = np.partition(high_leg, 1)[1] if allow_outlier else high_leg.min()
    if guide:
        # Only frame the next cameras. Badges close to the foot can lie on
        # its upper. Never use this expanded search to constrain a mesh.
        limit = np.median(high_leg)
    upper = min(limit + step, lower + .25 * span)

    # Restrict the contour calculation to the limb and its immediate neighbors.
    # Full-mesh triangles outside the original label may close the ring, but
    # only parent-supported contour arcs can nominate it or constrain a cut.
    z = (v.astype(float) - origin) @ axis
    vertex_in_band = z[f]
    around = (vertex_in_band.min(1) < upper + .15 * span) & (vertex_in_band.max(1) > lower - .16 * span)
    bounds_min = tri.min((0, 1)) - .08 * span
    bounds_max = tri.max((0, 1)) + .08 * span
    nearby = ((v >= bounds_min) & (v <= bounds_max)).all(1)
    region = around & nearby[f].any(1)
    local = f[region].astype(np.int64)
    local_tri = v[local].astype(float)
    local_coords = z[local]
    ends = np.sort(local[:, [[0, 1], [1, 2], [2, 0]]], axis=2)
    keys = ends[:, :, 0] * len(v) + ends[:, :, 1]
    belongs = parent[region]
    # Reuse the parent's projection grid across camera subsets. Observations
    # restrict admissible heights without shifting the section planes.
    first = np.floor((lower - .13 * span) / step)
    last = np.ceil((upper + .10 * span) / step)
    heights = step * np.arange(first, last + 1)
    sections = [_section(local_tri, keys, local_coords, belongs, h, axis) for h in heights]

    choices = []
    for i, neck in enumerate(sections):
        if neck is None or not lower <= heights[i] <= upper:
            continue
        radius = neck.radius
        back = i - max(2, round(.8 * radius / step))
        ahead = i + max(2, round(.45 * radius / step))
        if not 0 <= back < i < ahead < len(sections):
            continue
        behind, forward = sections[back], sections[ahead]
        if forward is None or neck.parent_length > 1.28 * forward.parent_length:
            continue
        if np.linalg.norm(forward.center - neck.center) > 1.3 * (heights[ahead] - heights[i]):
            continue
        if behind is None:
            # A close shoe witness allows a flared or multi-loop distal side
            # only when the parent actually gains a substantial section there.
            d = projection - heights[back]
            hit = (d.min(1) <= 0) & (d.max(1) > 0)
            if hit.sum() < 2:
                continue
            sample, _ = _intersections(tri[hit], d[hit])
            length = np.linalg.norm(sample[:, 1] - sample[:, 0], axis=1)
            offsets = sample.mean(1) - neck.center
            lateral = offsets - (offsets @ axis)[:, None] * axis
            wide = np.linalg.norm(lateral, axis=1) > 1.65 * radius
            if length[wide].sum() < .15 * length.sum():
                continue
            score = 2 * neck.radius / forward.radius
        else:
            widening = behind.radius / radius
            support = behind.parent_length / neck.parent_length
            # A changing label boundary alone is insufficient. The actual
            # distal loop must also widen in area and perimeter.
            if widening < 1.075 or behind.perimeter < 1.10 * neck.perimeter or support < 1.30:
                continue
            score = widening * min(support, 2)
        choices.append((score, i))

    if not choices:
        return rows, {'reason': 'no supported ankle section'}
    best, i = max(choices)
    section = sections[i]
    h, radius = heights[i], section.radius
    if any(score >= .9 * best and abs(heights[j] - h) > radius for score, j in choices):
        return rows, {'reason': 'ambiguous sections'}

    centroid_coordinate = projection.mean(1)
    if guide:
        zones = _shaft_zones(len(f), ids, centroid_coordinate - h, radius)
        return rows, dict(zones=zones, center=section.center.tolist(), radius=radius, axis=axis.tolist())
    offsets = {side: sign * (centroid_coordinate - h) for side, sign in ((leg, 1), (shoe, -1))}
    retained = [{**row, **{side: [j for j in row[side] if offsets[side][np.searchsorted(ids, j)] > -.20*radius]
                          for side in (leg, shoe)}} for row in rows]
    if any(len({row['view'] for row in retained if row[side]}) < 2
           or len({i for row in retained for i in row[side]}) < 2
           or sum(len(row[side]) for row in retained) < .5 * sum(len(row[side]) for row in rows)
           for side in (leg, shoe)):
        return rows, {'reason': 'section disagrees with observed roles'}

    paired = _parent_pairs(f, parent, ids, len(v))
    paired = paired[(weights[paired] > 0).all(1)]
    components = _components(paired, len(ids))
    anchors = [i for row in retained for side in (leg, shoe) for i in row[side]]
    roots = np.unique(components[np.searchsorted(ids, anchors)])
    if len(roots) != 1 or weights[components == roots[0]].sum() < .99 * weights.sum():
        return rows, {'reason': 'observations span unrelated surfaces'}

    constraints = {}
    for side in (leg, shoe):
        # Check camera support in the corresponding half of the surface. A
        # disconnected island on the same side of the plane cannot use it.
        on_side = offsets[side] > 0
        connected = _components(paired[on_side[paired].all(1)], len(ids))
        witnesses = {}
        for row in retained:
            for j in np.searchsorted(ids, row[side]):
                if on_side[j]:
                    witnesses.setdefault(connected[j], []).append((row['view'], j))
        supported = [root for root, points in witnesses.items()
                     if len({view for view, _ in points}) >= 2 and len({j for _, j in points}) >= 2]
        if len(supported) != 1:
            return rows, {'reason': 'missing same-side connectivity'}
        # Leave the band around the section unclaimed so the graph can still
        # follow the local folds. OpenSCAD grows the original marks separately.
        selected = (offsets[side] > .70 * radius) & (connected == supported[0]) & (weights > 0)
        if weights[selected].sum() < .06 * weights.sum():
            return rows, {'reason': 'too little surface on one side'}
        constraints[side] = ids[selected].tolist()
    return retained, {
        'reason': 'supported ankle section',
        'center': section.center.tolist(),
        'axis': axis.tolist(),
        'radius': radius,
        'perimeter': section.perimeter,
        'parentPerimeter': section.parent_length,
        'margin': .70 * radius,
        'constraints': constraints,
        'withdrawn': {row['view']: {side: sorted(set(row[side]) - set(new[side])) for side in (leg, shoe)}
                      for row, new in zip(rows, retained)},
    }


def _shaft_zones(count, ids, distance, radius):
    # Use the distal flare, shaft and proximal end as separate observation
    # regions. The top third is a question for the observer, not a knee cut.
    length = distance.max()
    if length < 4 * radius:
        return None
    zones = np.zeros(count, dtype=np.int32)
    zones[ids[distance < -radius]] = 1
    zones[ids[(distance > radius) & (distance < 2 * length / 3 - radius / 2)]] = 2
    zones[ids[distance > 2 * length / 3 + radius / 2]] = 3
    return zones if all(np.any(zones == i) for i in (1, 2, 3)) else None


def shin_guide(v, f, parent, proposal):
    if (proposal.alternate or not proposal.layers or proposal.layers['body'] != 'leg'
            or {role.split('/')[0] for role in proposal.roles.values()} != {'leg', 'foot'}
            or any(not role.startswith('leg/') for role in proposal.target)):
        return None
    _, guide = _fit(v, f, parent, proposal.rows, False, False, guide=True)
    if guide.get('zones') is None:
        return None
    for side, sign in (('positive', 1), ('negative', -1)):
        ids = sorted({i for row in proposal.rows for i in row[side]})
        d = (v[f[ids]].mean(1) - guide['center']) @ guide['axis']
        strong = abs(d) > guide['radius']
        if (sign * d[strong] <= 0).any() or not (sign * d > 0).any():
            return None
        # A shallow witness can suggest which end to inspect. Keep every
        # correctly oriented mark as a veto, even inside the transition.
        guide[side] = np.array(ids)[sign * d > 0].tolist()
    return guide


def supports_shaft(guide, section, selected):
    # The independent fit must land inside the guide's unlabelled ankle
    # band. Original witnesses outside that band cannot switch sides.
    return bool(np.linalg.norm(np.subtract(guide['center'], section['center'])) < guide['radius']
                and selected[guide['positive']].all() and not selected[guide['negative']].any())
