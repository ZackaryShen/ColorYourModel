"""Assign two measured surface cores to a multi-view 3D leg chain."""

from itertools import combinations

import numpy as np

from figure_ankle import _components, _section


def _fits(branch):
    for row in branch.get('fits', []):
        try:
            views = frozenset(row['views'])
            points = np.asarray(row['points'], float)
        except (KeyError, TypeError, ValueError):
            continue
        if (len(views) >= 2 and points.shape == (4, 3) and np.isfinite(points).all()
                and np.linalg.norm(np.diff(points, axis=0), axis=1).min() > 0):
            yield views, points


def _sample(v, f, ids):
    ids = np.asarray(ids)
    if (ids.ndim != 1 or ids.dtype.kind not in 'iu' or not len(ids)
            or ids.min() < 0 or ids.max() >= len(f) or len(np.unique(ids)) != len(ids)):
        return None
    tri = v[f[ids]]
    area = np.linalg.norm(np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0]), axis=1)
    if not np.isfinite(area).all() or not area.sum() > 0:
        return None
    return tri.mean(axis=1), area/area.sum(), float(area.sum()/2)


def _segment(x, a, b):
    axis = b - a
    station = (x - a) @ axis / (axis @ axis)
    distance = np.linalg.norm(x - a - np.clip(station, 0, 1)[:, None]*axis, axis=1)
    return station, distance


def _area_span(stations, area):
    order = np.argsort(stations)
    distribution = np.cumsum(area[order])
    lo, hi = np.interp([.1, .9], distribution, stations[order])
    return float(hi-lo)


def _support(center, knee, shin, points, views):
    hip, pivot, ankle, toe = points
    upper, lower = np.linalg.norm(np.diff(points[:3], axis=0), axis=1)
    scale = min(upper, lower)
    offset = np.linalg.norm(center-pivot)/scale
    end_distance = min(np.linalg.norm(center-hip), np.linalg.norm(center-ankle))/scale
    if offset > .73 or end_distance <= offset:
        report = dict(views=sorted(views), strong=False, pivotOffset=float(offset),
                      reason='pivot is outside knee neighborhood')
        if offset > .73 and end_distance + .25 < offset:
            report['contradiction'] = 'pivot matches hip or ankle instead of knee'
        return report, (views, points, scale)
    knee_x, knee_area, _ = knee
    shin_x, shin_area, physical_area = shin
    knee_radius = np.linalg.norm(knee_x-center, axis=1)/scale
    # The measured pivot can refine pose depth. Keep the true ankle and toe
    # as endpoints, including when the foot bends back against the shin.
    station, shaft = _segment(shin_x, center, ankle)
    _, thigh = _segment(shin_x, center, hip)
    _, foot = _segment(shin_x, ankle, toe)
    knee_station, _ = _segment(knee_x, center, ankle)
    compact = float(knee_area @ (knee_radius < .55))
    on_shin = float(shin_area @ ((station > .02) & (station < 1.02) & (shaft < .48*lower)
                                 & (shaft < thigh) & (shaft < foot)))
    progress = float(shin_area @ station - knee_area @ knee_station)
    span = _area_span(station, shin_area)
    # Compare the surface's area center with the shin axis. A narrow patch
    # from an offset shaft can have the right station but the wrong limb.
    residual = shin_x - center - station[:, None]*(ankle-center)
    lateral = float(np.linalg.norm(shin_area @ residual)/lower)
    relative_area = float(physical_area / lower**2)
    strong = (compact >= .90 and on_shin >= .80 and progress >= .13
              and span >= .20 and lateral <= .20 and relative_area >= .05)
    report = dict(views=sorted(views), strong=strong, pivotOffset=float(offset),
                  compactKneeArea=compact, shinArea=on_shin, distalProgress=progress,
                  shinStationSpan=span, shinLateralOffset=lateral, relativeShinArea=relative_area)
    if compact >= .90 and on_shin <= .25:
        if shin_area @ ((thigh + .10*scale < shaft) & (thigh < .35*scale)) >= .75:
            report['contradiction'] = 'shin matches the proximal thigh'
        if shin_area @ ((foot + .10*scale < shaft) & (foot < .35*scale)) >= .75:
            report['contradiction'] = 'shin matches the terminal foot'
    return report, (views, points, scale)


def _consistent_support(support):
    # Two-view fits can corroborate each other only when they collectively
    # use more views and agree on the complete chain through the ankle.
    for (first, a, scale), (second, b, other_scale) in combinations(support, 2):
        if first == second or len(first | second) < 3:
            continue
        if np.linalg.norm(a[:3]-b[:3], axis=1).max() <= .40*min(scale, other_scale):
            return True
    return False


def _shaft_sections(v, f, shin_ids, padding):
    selected = np.zeros(len(f), bool)
    selected[shin_ids] = True
    core = v[f[shin_ids]].reshape(-1, 3)
    nearby = ((v >= core.min(axis=0)-padding) & (v <= core.max(axis=0)+padding)).all(axis=1)
    keep = nearby[f].any(axis=1)
    f = f[keep]
    edges = np.sort(f[:, [[0, 1], [1, 2], [2, 0]]].astype(np.int64), axis=2)
    edge_keys = edges[:, :, 0]*len(v) + edges[:, :, 1]
    return v[f], edge_keys, selected[keep]


def _anchor_component(keys, eligible, anchor_faces):
    """Keep the triangles reachable through shared edges inside the traced corridor."""
    ids = np.flatnonzero(eligible)
    unique, inverse = np.unique(keys[ids], return_inverse=True)
    adjacency = inverse.reshape(-1, 3)[:, [[0, 1], [0, 2]]].reshape(-1, 2)
    labels = _components(adjacency, len(unique))
    anchored = labels[np.searchsorted(unique, keys[anchor_faces[0], 0])]
    result = np.zeros(len(keys), bool)
    result[ids] = labels[inverse.reshape(-1, 3)[:, 0]] == anchored
    return result


def _distal_ankle(mesh, center, points):
    """Extend an early visual ankle only to a measured shaft-to-foot transition."""
    _, _, ankle, toe = points
    length = np.linalg.norm(ankle-center)
    if length <= 0:
        return None
    axis = (ankle-center)/length
    tri, keys, belongs = mesh
    heights = (tri-center) @ axis
    start, anchor = .60*length, .80*length
    a = _section(tri, keys, heights, belongs, start, axis)
    if not a or a.parent_length < .5*a.perimeter:
        start, anchor = anchor, length
        a = _section(tri, keys, heights, belongs, start, axis)
    b = _section(tri, keys, heights, belongs, anchor, axis, keep_faces=True)
    if (not a or not b or a.parent_length < .5*a.perimeter or b.parent_length < .5*b.perimeter
            or not .75*a.radius <= b.radius <= 1.10*a.radius):
        return None
    drift = (b.center-a.center)/(anchor-start) - axis
    if np.linalg.norm(drift) > .25 or np.linalg.norm(b.center-center-anchor*axis) > .5*b.radius:
        return None

    # Bound displacement by 40% of the shorter measured bone, not the
    # prematurely truncated shin. Solve h - length <= .40*h for h, with
    # half a sample of rounding room. Look past it only to verify the flare.
    step = .25*b.radius
    upper = np.linalg.norm(points[1]-points[0])
    limit = min(length/(1-.40), length + .40*upper) + step/2
    stop = min(limit + 3*step, (toe-center) @ axis)
    if stop <= length + 2*step:
        return None
    midpoints = tri.mean(axis=1)
    along = (midpoints-center) @ axis
    expected = b.center + (along-anchor)[:, None]*(axis+drift)
    corridor = ((np.linalg.norm(midpoints-expected, axis=1) < 2.5*b.radius)
                & (heights.max(axis=1) > anchor) & (heights.min(axis=1) < stop))
    corridor[b.faces] = True
    corridor = _anchor_component(keys, corridor, b.faces)
    taper = (b.radius-a.radius)/(anchor-start)
    last_shaft = None
    transition = 0
    for height in np.arange(anchor+step, stop, step):
        section = _section(tri, keys, heights, corridor, height, axis)
        if not section or section.parent_length < .75*section.perimeter:
            return None
        expected_center = b.center + (height-anchor)*(axis+drift)
        expected_radius = b.radius + (height-anchor)*taper
        shift = section.center-expected_center
        offset = np.linalg.norm(shift)
        # A narrowing shaft may continue past the supplied landmark. To
        # locate its end, require widening plus a shift toward the foot.
        growth = section.radius-expected_radius
        if offset <= .25*b.radius and abs(growth) <= .12*b.radius:
            if transition:
                return None
            correction = np.linalg.norm(section.center-ankle)
            within = height > length and correction <= .40*min(upper, height) + step/2
            last_shaft = section.center if within else None
        elif (last_shaft is not None and .12*b.radius < offset <= b.radius
              and growth > .12*b.radius and shift @ (toe-expected_center) > 0):
            transition += 1
            if transition == 2:
                return last_shaft
        elif transition or offset > .5*b.radius or abs(growth) > .25*b.radius:
            return None
    return None


def _ambiguous_sections(mesh, center, points):
    _, knee, ankle, _ = points
    length = np.linalg.norm(ankle-center)
    axis = (ankle-center)/length
    raw = ankle-knee
    axial = raw @ axis
    if axial <= 0:
        return 0
    tri, keys, belongs = mesh
    midpoints = tri.mean(axis=1)
    heights = (tri-center) @ axis
    ambiguous = 0
    for fraction in (.4, .5, .6, .7, .8):
        height = fraction*length
        section = _section(tri, keys, heights, belongs, height, axis, keep_faces=True)
        if not section or section.parent_length < .5*section.perimeter:
            continue
        position = ankle + ((height-length)/axial)*raw
        # Pose error can move an axis outside a ring. Count a conflict only
        # when the same slice offers an independent, comparably close ring.
        distance = np.linalg.norm(position-section.center)
        if not .65*section.radius <= distance <= 2*section.radius:
            continue
        nearby = np.linalg.norm(midpoints-position, axis=1) <= 3*section.radius
        nearby[section.faces] = False
        rival = _section(tri, keys, heights, nearby, height, axis)
        if (rival and rival.parent_length >= .75*rival.perimeter
                and np.linalg.norm(rival.center-section.center) >= max(rival.radius, section.radius)
                and abs(np.linalg.norm(position-rival.center)-distance) <= .35*section.radius):
            ambiguous += 1
    return ambiguous


def _competing_fit(center, knee, shin, target, rival):
    hip, pivot, ankle, _ = target
    scale = min(np.linalg.norm(hip-pivot), np.linalg.norm(pivot-ankle))
    # The competing arm or leg only needs to explain a material part of the
    # cores to withhold semantics, without having to explain both colors.
    for (x, areas, _), own in ((knee, np.linalg.norm(knee[0]-center, axis=1)),
                            (shin, _segment(shin[0], center, ankle)[1])):
        distances = np.min([_segment(x, a, b)[1] for a, b in zip(rival, rival[1:])], axis=0)
        if areas @ ((distances < .35*scale) & (distances < own + .05*scale)) > .35:
            return True
    return False


def chain_evidence(v, f, skeleton, regions):
    """Return JSON-safe 3D support for an existing knee and shin proposal."""
    if not skeleton or not regions or 'branch' not in regions or 'center' not in regions:
        return dict(strong=False, reason='missing measured joint or leg branch')
    try:
        trunk = np.asarray(skeleton.get('trunk'), float)
        center = np.asarray(regions['center'], float)
    except (TypeError, ValueError):
        return dict(strong=False, reason='invalid joint or trunk')
    if (trunk.shape != (2, 3) or not np.isfinite(trunk).all()
            or not np.linalg.norm(trunk[1]-trunk[0]) > 0):
        return dict(strong=False, reason='missing valid trunk')
    if center.shape != (3,) or not np.isfinite(center).all():
        return dict(strong=False, reason='invalid measured joint')
    branches = skeleton.get('branches', [])
    target = [b for b in branches if b.get('index') == regions['branch']]
    if len(target) != 1 or target[0].get('kind') != 'leg':
        return dict(strong=False, reason='missing unique leg branch')
    knee_ids = list(regions.get('kneeSide', [])) + list(regions.get('additionalKnee', []))
    shin_ids = list(regions.get('shin', [])) + list(regions.get('additionalShin', []))
    knee, shin = _sample(v, f, knee_ids), _sample(v, f, shin_ids)
    if knee is None or shin is None or not set(knee_ids).isdisjoint(shin_ids):
        return dict(strong=False, reason='missing or overlapping surface cores')

    reports, checks, contradictions = [], [], {}
    mesh = None
    trunk_length = np.linalg.norm(trunk[1]-trunk[0])
    for views, points in _fits(target[0]):
        if np.linalg.norm(points[0]-trunk[1]) > 1.5*trunk_length:
            reports.append(dict(views=sorted(views), strong=False, reason='hip is outside pelvis neighborhood'))
            continue
        report, accepted = _support(center, knee, shin, points, views)
        reports.append(report)
        if report['strong']:
            checks.append((report, accepted, points))
        else:
            flipped, _ = _support(center, shin, knee, points, views)
            conflict = 'surface roles are reversed' if flipped['strong'] else report.get('contradiction')
            if conflict:
                contradictions.setdefault(conflict, []).append(accepted)
            elif (report.get('compactKneeArea', 0) >= .90
                  and report['shinArea'] < .80 and report['shinLateralOffset'] <= .20):
                if mesh is None:
                    padding = max(np.linalg.norm(row[2]-center) for _, row in _fits(target[0]))
                    mesh = _shaft_sections(v, f, shin_ids, padding)
                ankle = _distal_ankle(mesh, center, points)
                if ankle is None:
                    continue
                refined = points.copy()
                refined[2] = ankle
                updated, corrected = _support(center, knee, shin, refined, views)
                if updated['strong']:
                    report.update(updated, refinedAnkle=ankle.tolist(), rawShinArea=report['shinArea'])
                    checks.append((report, corrected, points))
    result = dict(strong=False, branch=regions['branch'], fits=reports)
    for reason, contradicted in contradictions.items():
        if _consistent_support(contradicted):
            return dict(result, conflict=True, reason=reason)
    support = [match for _, match, _ in checks]
    if not _consistent_support(support):
        return dict(result, reason='insufficient consistent multi-view chain support')

    if mesh is None:
        padding = max(np.linalg.norm(points[2]-center) for _, points, _ in support)
        mesh = _shaft_sections(v, f, shin_ids, padding)
    ambiguous, aligned = [], []
    for report, match, raw in checks:
        count = _ambiguous_sections(mesh, center, match[1])
        if raw is not match[1]:
            count = max(count, _ambiguous_sections(mesh, center, raw))
        report['ambiguousShinSections'] = count
        (ambiguous if count >= 2 else aligned).append(match)
    if _consistent_support(ambiguous):
        return dict(result, conflict=True, reason='unrefined shin axis overlaps two shaft corridors')
    if ambiguous and not _consistent_support(aligned):
        return dict(result, reason='shin axis matching depends on the measured pivot')

    for branch in branches:
        if branch is target[0] or branch.get('kind') not in ('arm', 'leg'):
            continue
        rivals = [(views, points, min(np.linalg.norm(np.diff(points[:3], axis=0), axis=1)))
                  for views, points in _fits(branch)
                  if any(_competing_fit(center, knee, shin, match, points) for _, match, _ in support)]
        if any(len(views) >= 3 for views, _, _ in rivals) or _consistent_support(rivals):
            return dict(result, conflict=True, reason='competing limb near the surface cores',
                        competingBranch=branch['index'])
    return dict(result, strong=True, reason='consistent hip-knee-ankle order and shin surface')
