"""Find a wrist where the distal hand widens away from the forearm."""

from dataclasses import dataclass

import numpy as np

from figure_ankle import _components, _intersections, _parent_pairs


@dataclass
class Section:
    center: np.ndarray
    radius: float
    breadth: float
    roundness: float
    length: float


def _section(tri, projection, lower, upper, height):
    hit = (lower <= height) & (upper > height)
    if hit.sum() < 5:
        return None
    segments, _ = _intersections(tri[hit], projection[hit] - height)
    lengths = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
    length = lengths.sum()
    if length <= 0:
        return None
    points = segments.mean(1)
    center = np.average(points, axis=0, weights=lengths)
    offsets = points - center
    eigen = np.maximum(0., np.linalg.eigvalsh(offsets.T @ (offsets * lengths[:, None]) / length))
    if eigen[2] <= 0:
        return None
    return Section(center, np.sqrt(eigen[1:].sum()), np.sqrt(2 * eigen[2]),
                   np.sqrt(eigen[1] / eigen[2]), length)


def _neck_candidates(tri, axis, origin, observed):
    projection = (tri - origin) @ axis
    span = np.ptp(projection)
    if span <= 0:
        return []
    step = span / 128
    heights = projection.min() + step * (np.arange(128) + .5)
    lower, upper = projection.min(1), projection.max(1)
    sections = [_section(tri, projection, lower, upper, height) for height in heights]

    choices = []
    for i, section in enumerate(sections):
        height = heights[i]
        if section is None:
            continue
        radius = section.radius
        # Coverage uses only actual intersected parent triangles. A narrow
        # open ring at a braced hand can qualify, but an isolated arc cannot.
        if not (.40 <= section.roundness and 3.8 <= section.length / radius <= 9.0):
            continue
        if observed is not None and any(
                sum(np.max(sign * (points - height)) > -.25 * radius for points in observed[side]) < 2
                for side, sign in (('positive', -1), ('negative', 1))):
            continue
        gap = max(2, round(.85 * radius / step))
        if i - 3 * gap < 0 or i + 2 * gap >= len(sections):
            continue
        distal = sections[i - 3 * gap:i - gap + 1]
        proximal = sections[i + gap:i + 2 * gap + 1]
        if any(sample is None for sample in distal + proximal):
            continue
        wider = np.median([sample.breadth for sample in distal]) / section.breadth
        upstream = np.median([sample.radius for sample in proximal]) / radius
        if wider < 1.16 or upstream < .97:
            continue
        ahead = sections[i + gap]
        if np.linalg.norm(ahead.center - section.center) > 1.6 * gap * step:
            continue
        if np.median([sample.length for sample in distal]) < .90 * section.length:
            continue
        score = wider * min(upstream, 1.30) * section.roundness ** .5
        choices.append((score, height, section))
    return choices


def _section_arcs(tri, projection, edges, hit, height):
    if not hit.any():
        return 0., False
    segments, keys = _intersections(tri[hit], projection[hit] - height, edges[hit])
    _, indices, degree = np.unique(keys, return_inverse=True, return_counts=True)
    links = indices.reshape(-1, 2)
    components = _components(links, len(degree))
    lengths = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
    arc_lengths = np.bincount(components[links[:, 0]], weights=lengths)
    dominant = arc_lengths.argmax()
    nodes = degree[components == dominant]
    open_arc = (nodes == 1).sum() == 2 and (nodes <= 2).all()
    return (arc_lengths[dominant] / lengths.sum() if lengths.sum() > 0 else 0.), open_arc


def _contact_candidates(tri, faces, axis, origin, observed):
    """Find the end of the taper where several arcs merge into one open section."""
    projection = (tri - origin) @ axis
    step = np.ptp(projection) / 128
    if step <= 0:
        return []
    heights = projection.min() + step * (np.arange(128) + .5)
    lower, upper = projection.min(1), projection.max(1)
    endpoints = np.sort(faces[:, [[0, 1], [1, 2], [2, 0]]], axis=2).reshape(-1, 2)
    _, keys = np.unique(endpoints, axis=0, return_inverse=True)
    edges = keys.reshape(-1, 3)
    sections = [_section(tri, projection, lower, upper, h) for h in heights]
    arcs = [_section_arcs(tri, projection, edges, (lower <= h) & (upper > h), h) for h in heights]
    # Ignore minor slivers. Leave a gap between fragmented (at least 15%
    # elsewhere) and joined (at most 10% elsewhere) to reject gradual noise.
    separate = np.array([0 < share <= .85 for share, _ in arcs])
    joined = np.array([share >= .90 and open_arc for share, open_arc in arcs])
    choices = []
    for i in np.flatnonzero(joined & ~np.r_[False, joined[:-1]]):
        height, section = heights[i], sections[i]
        if section is None or not (.40 <= section.roundness and 3.8 <= section.length / section.radius <= 9.):
            continue
        # Compare over roughly half a local radius and require the merged
        # arc to persist for a full radius, independent of mesh units.
        gap = max(2, round(.55 * section.radius / step))
        if i < gap or i + 2 * gap >= len(sections):
            continue
        if separate[i-gap:i].mean() < .75 or not joined[i:i+2*gap].all():
            continue
        distal, proximal = sections[i-gap], sections[i+gap]
        if distal is None or proximal is None:
            continue
        # A converging taper should flatten into the arm, even when a
        # neighbor leaves the open arc visible beyond the wrist.
        approach = (distal.radius - section.radius) / (gap * step)
        departure = (section.radius - proximal.radius) / (gap * step)
        if approach < .15 or departure > .65 * approach or distal.breadth < 1.15 * proximal.breadth:
            continue
        if any(sum(np.max(sign * (points - height)) > -.25 * section.radius for points in observed[side]) < 2
               for side, sign in (('positive', -1), ('negative', 1))):
            continue
        choices.append((approach - departure, height, section))
    return choices


def wrist_constraints(v, f, parent, rows, *, contact_only=False):
    """Return camera observations and mesh constraints for positive hand and negative arm."""
    ids = np.flatnonzero(parent)
    sides = ('positive', 'negative')
    seeds = {side: {i for row in rows for i in row[side]} for side in sides}
    if (not len(ids) or seeds['positive'] & seeds['negative']
            or any(len(seeds[side]) < 2 or len({row['view'] for row in rows if row[side]}) < 2
                   for side in sides)
            or not all(0 <= i < len(parent) and parent[i] for side in sides for i in seeds[side])):
        return rows, {'reason': 'insufficient observations'}

    tri = v[f[ids]].astype(float)
    positions = tri.mean(1)
    areas = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    if not areas.sum():
        return rows, {'reason': 'degenerate parent'}
    origin = np.average(positions, axis=0, weights=areas)
    centered = positions - origin
    weights, axes = np.linalg.eigh(centered.T @ (centered * areas[:, None]))
    axis = axes[:, -1]
    points = {side: [centered[np.searchsorted(ids, row[side])] for row in rows if row[side]]
              for side in sides}
    role_center = {side: np.median([np.median(sample, axis=0) for sample in points[side]], axis=0)
                   for side in sides}
    direction = role_center['negative'] - role_center['positive']
    if weights[-1] < 1.6 * weights[-2] or abs(direction @ axis) < .65 * np.linalg.norm(direction):
        return rows, {'reason': 'no distinct limb axis'}
    if direction @ axis < 0:
        axis = -axis
    observed = {side: [sample @ axis for sample in points[side]] for side in sides}
    choices = (_contact_candidates(tri, f[ids], axis, origin, observed) if contact_only else
               _neck_candidates(tri, axis, origin, observed))
    if not choices:
        if contact_only:
            return rows, {'reason': 'no supported wrist contact transition', 'contact': False}
        return rows, {'reason': 'no supported wrist section'}
    if contact_only and len(choices) > 1:
        return rows, {'reason': 'ambiguous wrist contact transitions', 'contact': False}
    best, height, section = max(choices, key=lambda item: item[0])
    radius = section.radius
    if any(score >= .93 * best and abs(other - height) > 1.25 * radius for score, other, _ in choices):
        return rows, {'reason': 'ambiguous wrist sections'}

    distance = centered @ axis - height
    offset = {'positive': -distance, 'negative': distance}
    retained = [{**row, **{side: [i for i in row[side] if offset[side][np.searchsorted(ids, i)] > 0]
                          for side in sides}} for row in rows]
    pairs = _parent_pairs(f, parent, ids, len(v))
    pairs = pairs[(areas[pairs] > 0).all(1)]
    constraints = {}
    # Leave a free band so the mesh solver can follow the local wrist fold.
    margin = .65 * radius
    for side in sides:
        on_side = offset[side] > 0
        connected = _components(pairs[on_side[pairs].all(1)], len(ids))
        witnesses = {}
        for row in retained:
            for i in np.searchsorted(ids, row[side]):
                witnesses.setdefault(connected[i], []).append((row['view'], i))
        supported = [root for root, points in witnesses.items()
                     if len({view for view, _ in points}) >= 2 and len({i for _, i in points}) >= 2]
        if len(supported) != 1 or sum(len(row[side]) for row in retained) < .5 * sum(len(row[side]) for row in rows):
            return rows, {'reason': 'section disagrees with observed roles'}
        in_component = (connected == supported[0]) & (areas > 0)
        if areas[in_component].sum() < .95 * areas[on_side].sum():
            return rows, {'reason': 'wrist crosses unrelated surfaces'}
        selected = in_component & (offset[side] > margin)
        if areas[selected].sum() < .06 * areas.sum():
            return rows, {'reason': 'too little surface on one side'}
        constraints[side] = ids[selected].tolist()

    return retained, {
        'reason': 'supported wrist section',
        'center': section.center.tolist(),
        'axis': axis.tolist(),
        'radius': float(radius),
        'parentPerimeter': float(section.length),
        'margin': float(margin),
        'constraints': constraints,
        'withdrawn': {row['view']: {side: sorted(set(row[side]) - set(new[side])) for side in sides}
                      for row, new in zip(rows, retained)},
        **({'contact': True} if contact_only else {}),
    }


def wrist_interiors(v, f, parent, branch):
    """Provide unlabeled cores for a second look, never cut from a pose alone."""
    if branch['kind'] != 'arm':
        return None
    tri = v[f[parent]].astype(float)
    positions = tri.mean(1)
    weights = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    if not weights.sum():
        return None
    origin = np.average(positions, axis=0, weights=weights)
    centered = positions - origin
    values, axes = np.linalg.eigh(centered.T @ (centered * weights[:, None]))
    axis = axes[:, -1]
    _, elbow, wrist, tip = np.asarray(branch['points'])
    direction = elbow - tip
    if values[-1] < 1.6 * values[-2] or not np.linalg.norm(direction):
        return None
    if direction @ axis < 0:
        axis = -axis
    choices = _neck_candidates(tri, axis, origin, None)
    if not choices:
        return None
    best, height, section = max(choices, key=lambda row: row[0])
    # A bent wrist need not follow the forearm axis. Require its endpoints
    # to straddle the measured fold and the fitted joint to lie within one diameter.
    if ((elbow - section.center) @ axis <= 0 or (tip - section.center) @ axis >= 0
            or np.linalg.norm(section.center - wrist) > 2 * section.radius or
            any(score >= .93 * best and abs(h - height) > 1.25 * section.radius
                for score, h, _ in choices)):
        return None
    offsets = centered @ axis - height
    zones = np.zeros(len(f), np.int32)
    zones[parent] = np.where(offsets < -.65 * section.radius, 1,
                             np.where(offsets > .65 * section.radius, 2, 0))
    return zones
