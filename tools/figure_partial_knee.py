"""Review a bend when a trouser label covers only part of each section."""

import numpy as np

from figure_ankle import _components, _parent_pairs, _section
from figure_knee import fit_bend


def _trace(tri, keys, heights, belongs, center, axis, radius, pitch, *, keep_faces=False):
    start = radius * .625
    end = min(heights[belongs].max(), start + 120*pitch)
    stations, sections = [], []
    for station in np.arange(start, end, pitch):
        section = _section(tri, keys, heights, belongs, station, axis, keep_faces=keep_faces)
        # Anchor to the measured ankle and require a continuous closed loop
        # with parent support. A neighboring branch cannot restart the trace.
        if (section is None or section.parent_length < section.perimeter / 8
                or not .55*radius <= section.radius <= 1.85*radius):
            break
        if sections:
            previous = sections[-1]
            if (np.linalg.norm(section.center - previous.center) > 1.8*pitch
                    or abs(section.radius - previous.radius) > .65*pitch):
                break
        elif np.linalg.norm(section.center - center - station*axis) > .55*radius:
            break
        stations.append(station)
        sections.append(section)
    return np.asarray(stations), sections


def _unit(vector):
    return vector / np.linalg.norm(vector)


def _zones(tri, hinges, width):
    shin = np.ones(len(tri), bool)
    knee = shin.copy()
    proximal = shin.copy()
    for center, incoming, outgoing in hinges:
        # The bend's bisector keeps the two core boundaries aligned with the
        # turn even when the ankle axis is oblique. Bias each boundary toward
        # its own shaft so the review follows the local surface on both sides.
        bisector = _unit(incoming + outgoing)
        distal = (tri - center) @ _unit(incoming + bisector)
        nearer = (tri - center) @ _unit(outgoing + bisector)
        # Reserve a quarter of the local radius around the joint boundary.
        central = np.abs((tri - center) @ bisector).max(1)
        shin &= distal.max(1) < -width
        knee &= (central < .75*width) & (distal.min(1) > -width) & (nearer.max(1) < width)
        proximal &= nearer.min(1) > width
    return shin & ~proximal, knee, proximal & ~shin


def _connected_extras(f, local_ids, tri, parent, extra, vertex_count):
    ids = np.flatnonzero(parent | extra)
    if not parent.any() or not extra.any():
        return []
    mask = np.zeros(len(f), bool)
    mask[local_ids[ids]] = True
    pairs = _parent_pairs(f, mask, local_ids[ids], vertex_count)
    components = _components(pairs, len(ids))
    triangles = tri[ids]
    areas = np.linalg.norm(np.cross(triangles[:, 1] - triangles[:, 0],
                                    triangles[:, 2] - triangles[:, 0]), axis=1)
    supported = np.bincount(components, weights=areas*parent[ids])
    return local_ids[ids[extra[ids] & (components == supported.argmax())]].tolist()


def _additional_regions(f, local_ids, tri, keys, heights, belongs, center, axis, radius, hinges, width, vertex_count):
    pitch = radius/8
    stations, sections = _trace(tri, keys, heights, belongs, center, axis, radius, pitch, keep_faces=True)
    if len(stations) < 2 or stations[-1] < max((point - center) @ axis for point, _, _ in hinges) + width:
        return [], []
    witnessed = np.zeros(len(tri), bool)
    for section in sections:
        witnessed[section.faces] = True

    # Restrict interpolation to the connected shell traversed by actual
    # sections. The shaft and knee are checked for connectivity separately.
    centroid = tri.mean(1)
    z = heights.mean(1)
    centers = np.array([section.center for section in sections])
    sampled_center = np.column_stack([np.interp(z, stations, coordinate) for coordinate in centers.T])
    sampled_width = np.interp(z, stations, [section.radius for section in sections])
    deviation = centroid - sampled_center
    radial = np.linalg.norm(deviation - (deviation @ axis)[:, None]*axis, axis=1)
    shaft, knee, _ = _zones(tri, hinges, width)
    nearby = (heights.min(1) > stations[0] - 2*pitch) & (heights.max(1) < stations[-1] + pitch)
    band = nearby & (shaft | knee)
    in_tube = (radial > .65*sampled_width) & (radial < 1.35*sampled_width)
    eligible = witnessed | (nearby & in_tube)
    candidates = np.flatnonzero(eligible)
    subset = np.zeros(len(f), bool)
    subset[local_ids[candidates]] = True
    adjacency = _parent_pairs(f, subset, local_ids[candidates], vertex_count)
    components = _components(adjacency, len(candidates))
    supported = witnessed[candidates]
    if len(np.unique(components[supported])) != 1:
        return [], []
    # Sampling only faces hit by a plane leaves pinholes on dense meshes.
    # Fill interior gaps between the first and last planes, never extrapolate.
    between = (heights.min(1) >= stations[0]) & (heights.max(1) <= stations[-1])
    supported_component = components[supported][0]
    inside = candidates[components == supported_component]
    witnessed[inside] |= between[inside]
    # Neighboring faces are advisory only and cannot alter the paintable set.
    extra = witnessed & band & in_tube & ~belongs
    original_shin = belongs & shaft & (heights.min(1) >= 0)
    return (_connected_extras(f, local_ids, tri, belongs & knee, extra & knee, vertex_count),
            _connected_extras(f, local_ids, tri, original_shin, extra & shaft, vertex_count))


def partial_knee_review(v, f, selected, ankle):
    """Recover a local knee review using neighboring faces as section evidence."""
    ids = np.flatnonzero(selected)
    if not len(ids) or not ankle.get('terminals'):
        return None
    center, axis, radius = np.asarray(ankle['center']), np.asarray(ankle['axis']), ankle['radius']
    if not np.isfinite(radius) or radius <= 0:
        return None
    xyz = np.asarray(v, dtype=float)
    z = (xyz - center) @ axis
    selected_heights = z[f[ids]]
    if selected_heights.min() < -2*radius or selected_heights.max() < 5*radius:
        return None
    bounds = xyz[f[ids]]
    inside = ((xyz >= bounds.min((0, 1)) - 2*radius)
              & (xyz <= bounds.max((0, 1)) + 2*radius)).all(1)
    region = inside[f].any(1)
    local = f[region].astype(np.int64)
    endpoints = np.sort(local[:, [[0, 1], [1, 2], [2, 0]]], axis=2)
    keys = endpoints[:, :, 0] * len(v) + endpoints[:, :, 1]
    tri, heights, belongs = xyz[local], z[local], selected[region]

    # Repeat with two section pitches and trim each trace to check that small
    # changes at the ends of the evidence do not move the inferred hinge.
    offsets, widths, hinges = [], [], []
    for pitch in (radius/2, radius/4):
        stations, sections = _trace(tri, keys, heights, belongs, center, axis, radius, pitch)
        if len(stations) < 8 or selected_heights.max() - stations[-1] > radius + pitch:
            return None
        centers = np.array([section.center for section in sections])
        for subset in (slice(None), slice(1, -2)):
            fit = fit_bend(stations[subset], centers[subset], radius, minimum_degrees=18)
            if fit is None:
                return None
            offset, incoming, outgoing = fit
            hinge = np.array([np.interp(offset, stations, coordinate) for coordinate in centers.T])
            hinges.append((hinge, _unit(incoming), _unit(outgoing)))
            offsets.append(offset)
            widths.append(sections[np.abs(stations - offset).argmin()].radius)
    width = float(np.median(widths))
    if np.ptp(offsets) > .5*width:
        return None

    # Only triangles wholly inside a group receive that group's designation.
    # The remaining triangles span a boundary or lie in its uncertainty band.
    shin, knee, proximal = _zones(xyz[f[ids]], hinges, width)
    shin &= selected_heights.min(1) >= 0
    transition = ~(shin | knee | proximal)
    if not all(group.any() for group in (shin, knee, proximal, transition)):
        return None
    additional_knee, additional_shin = _additional_regions(
        f, np.flatnonzero(region), tri, keys, heights, belongs, center, axis, radius, hinges, width, len(v))
    return dict(status='review', offsets=list(map(float, offsets)), radius=width,
                shin=ids[shin].tolist(), kneeSide=ids[knee].tolist(),
                transition=ids[transition].tolist(), proximal=ids[proximal].tolist(),
                additionalKnee=additional_knee, additionalShin=additional_shin)
