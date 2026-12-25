"""Fit paired shafts to a strongly flexed leg without assuming an ankle seam."""

import numpy as np

from figure_ankle import _components, _parent_pairs, _section, connected


def _line(centers, width, axis):
    # An oblique section near the bend can include the other shaft.
    # Find the dominant line, allowing a tenth of a radius of drift.
    i, j = np.triu_indices(len(centers), k=2)
    lines = centers[j] - centers[i]
    lengths = np.linalg.norm(lines, axis=1)
    lines /= np.maximum(lengths[:, None], np.finfo(float).tiny)
    distances = np.linalg.norm(np.cross(centers[None] - centers[i, None], lines[:, None]), axis=2)
    support = (distances < .1*width) & (lengths[:, None] > 0)
    keep = support[support.sum(1).argmax()]
    if keep.sum() < max(4, .65*len(centers)):
        return None
    core = centers[keep]
    origin = core.mean(0)
    _, _, basis = np.linalg.svd(core-origin, full_matrices=False)
    direction = basis[0] * np.sign(basis[0] @ axis)
    if direction @ axis < .8 or np.ptp(core @ direction) < width:
        return None
    return origin, direction


def _shaft(tri, keys, knee, end, phase, *, dense=False, corridor=.6):
    delta = end - knee
    length = np.linalg.norm(delta)
    if length <= 0:
        return None
    axis = delta / length
    origin = knee
    midpoints = tri.mean(1)
    # The dense grid reaches 90% of the proposed bone to sample the span
    # between the bend and shoe when only a short contour run stays closed.
    if dense:
        heights = np.arange(.2+phase/2, .91, .025)
    else:
        heights = np.arange(.2+phase, .86, .05)
    # The generous first-pass corridor allows pose drift. The closed
    # contour and straightness checks reject adjacent or merged surfaces.
    for _ in range(2):
        z = (tri - origin) @ axis
        mid = midpoints - origin
        near = np.linalg.norm(mid - (mid @ axis)[:, None]*axis, axis=1) < corridor*length
        rings = []
        for t in heights:
            ring = _section(tri, keys, z, near, t*length, axis)
            if (ring is not None and ring.parent_length > .85*ring.perimeter
                    and .06*length < ring.radius < .48*length
                    and ring.perimeter < 2.25*np.pi*ring.radius
                    and np.linalg.norm(ring.center - origin - axis*t*length) < .45*length):
                rings.append(ring)
        if len(rings) < 4:
            return None
        centers = np.array([r.center for r in rings])
        width = float(np.median([r.radius for r in rings]))
        line = _line(centers, width, axis)
        if line is None:
            return None
        center, axis = line
        origin = center - axis * ((center - knee) @ axis)
    return center, axis, width


def _hinge(tri, keys, points, phase, *, dense_lower=False, isolate_upper=False):
    hip, knee, ankle = points[:3]
    lower = _shaft(tri, keys, knee, ankle, phase, dense=dense_lower)
    upper = _shaft(tri, keys, knee, hip, phase, corridor=.45 if isolate_upper else .6)
    if not lower or not upper:
        return None
    a, u, r = lower
    b, w, s = upper
    # Nearly parallel axes have no well-localized intersection.
    if not -.9 < u @ w < .5 or not .5 < r/s < 1.5:
        return None
    i, j = np.linalg.lstsq(np.column_stack((u, -w)), b-a, rcond=None)[0]
    center = (a + i*u + b + j*w)/2
    if (i > -r or j > -s or np.linalg.norm(a+i*u-b-j*w) > .5*min(r, s)
            or np.linalg.norm(center-knee) > 1.5*max(r, s)):
        return None
    return center, u, w, r, s


def _stable_hinges(hinges):
    if any(hinge is None for hinge in hinges):
        return False
    center, u, w, r, s = hinges[0]
    other, u2, w2, _, _ = hinges[1]
    return np.linalg.norm(center-other) <= .25*min(r, s) and min(u @ u2, w @ w2) >= .98


def _shaft_end(tri, keys, center, axis, radius, ankle):
    # Stop at the first flare, broken ring or lateral departure. A shoe
    # folded back against the shin can look like a continuation of its axis.
    z = (tri - center) @ axis
    mid = tri.mean(1) - center
    near = np.linalg.norm(mid - (mid @ axis)[:, None]*axis, axis=1) < 1.7*radius
    limit = min(10*radius, (ankle-center) @ axis + radius)
    start = last = None
    smallest = float('inf')
    for h in np.arange(radius, limit, radius/10):
        ring = _section(tri, keys, z, near, h, axis)
        if (not ring or ring.parent_length < .9*ring.perimeter
                or np.linalg.norm(ring.center - center - h*axis) > .25*radius
                or not .6*radius < ring.radius < min(1.3*radius, 1.07*smallest)):
            if last is None and h < 2*radius:
                continue
            break
        if start is None:
            start = h
        last = h
        smallest = min(smallest, ring.radius)
    if last is None or last-start < 1.25*radius:
        return None
    # Leave a full radius at an open tip without geometry beyond the trace.
    return last - (radius if z.max()-last < radius else .25*radius)


def _cores(tri, center, u, w, r, s, stop):
    # A compact joint should reach around the bend. A flat strip along
    # the bisector can exclude the exposed outer rim or swallow a thigh.
    offset = tri - center
    bisector = (u-w)/np.linalg.norm(u-w)
    depth = offset @ u
    joint = offset @ bisector
    width = (r+s)/2
    cap = np.linalg.norm(offset, axis=2).max(1)
    knee = ((cap < 1.5*width) & (depth.max(1) < 1.2*width)
            & ((offset @ w).max(1) < 1.2*width))
    lateral = np.linalg.norm(offset - depth[:, :, None]*u, axis=2)
    # Stay inside the traced shaft. This path never infers a foot cut.
    shin = ((depth.min(1) > 1.25*width) & (joint.min(1) > width)
            & (lateral.max(1) < 1.45*r) & (depth.max(1) < stop))
    return knee, shin


def _core_ids(f, ids, tri, selected, vertex_count, minimum_area, *, joined_at_cuff=False):
    # Triangles straddling a boundary are excluded. A tiny isolated sliver
    # may remain after that erosion, but never choose between rival islands.
    scope = np.zeros(len(f), bool)
    scope[ids[selected]] = True
    pairs = _parent_pairs(f, scope, ids[selected], vertex_count)
    groups = _components(pairs, int(selected.sum()))
    a, b, c = tri[selected].transpose(1, 0, 2)
    areas = np.bincount(groups, weights=np.linalg.norm(np.cross(b-a, c-a), axis=1)/2)
    # At a cuff the second label can join pieces of one continuous cap.
    # Require exactly one viable core, even if all fragments are pooled.
    # The caller must verify connectivity of the complete two-label cap.
    if (joined_at_cuff and areas.max() >= minimum_area
            and areas.max() < .95*areas.sum() and areas.sum()-areas.max() < minimum_area):
        return ids[selected].tolist()
    if areas.max() < max(minimum_area, .95*areas.sum()):
        return []
    return ids[selected][groups == areas.argmax()].tolist()


def _spans_bend(core, center, lower, upper):
    # A cuff can sit entirely below a knee. Require at least a fifth
    # of the actual surface area on each side of the joint bisector.
    side = (core.mean(1) - center) @ (lower-upper)
    a, b, c = core.transpose(1, 0, 2)
    area = np.linalg.norm(np.cross(b-a, c-a), axis=1)
    return min(area[side < 0].sum(), area[side > 0].sum()) >= .2*area.sum()


def _fit_parent(xyz, f, parent, ids, tri, points, labels=None, allow_fold=False):
    # Fit through the adjacent thigh on the same shell even if the CYM
    # boundary cuts through it. Only parent faces can enter either core.
    ankle = points[2]
    length = np.linalg.norm(points[1]-ankle)
    near = np.linalg.norm(xyz - points[1], axis=1) < 2*length
    scope = near[f].all(1)
    subset = np.flatnonzero(scope)
    if not (scope & parent).any():
        return None
    pairs = _parent_pairs(f, scope, subset, len(xyz))
    groups = _components(pairs, len(subset))
    roots = np.unique(groups[parent[subset]])
    if len(roots) != 1:
        return None
    region_ids = subset[groups == roots[0]]
    region = f[region_ids].astype(np.int64)
    e = np.sort(region[:, [[0, 1], [1, 2], [2, 0]]], axis=2)
    keys = e[:, :, 0] * len(xyz) + e[:, :, 1]
    nearby = xyz[region]

    def folded():
        if allow_fold:
            from figure_foldfoot import fold_regions
            return fold_regions(xyz, f, ids, tri, nearby, keys, points, hinges)

    # Shift the sample lattice by half a step. Both fits must agree to
    # within a quarter radius, and within about eleven degrees per axis.
    hinges = [_hinge(nearby, keys, points, phase) for phase in (0, .025)]
    if allow_fold and not any(hinges):
        # A forearm or torso near a crouched thigh can dominate the broad
        # slice. Retry inside the existing center-distance bound only when
        # neither original phase found a hinge. Keep the shin unchanged.
        hinges = [_hinge(nearby, keys, points, phase, isolate_upper=True) for phase in (0, .025)]
    if not _stable_hinges(hinges):
        if not allow_fold:
            return None
        hinges = [_hinge(nearby, keys, points, phase, dense_lower=True) for phase in (0, .025)]
        return folded() if _stable_hinges(hinges) else None
    center, u, w, r, s = hinges[0]

    stops = [_shaft_end(nearby, keys, h[0], h[1], h[3], ankle) for h in hinges]
    if None in stops:
        return folded()

    def across_seam():
        if labels is not None:
            from figure_bootchain import boot_regions
            return boot_regions(xyz, f, ids, region_ids, hinges, stops, labels)

    knee, shin = np.logical_and.reduce([_cores(tri, *h, end) for h, end in zip(hinges, stops)])
    if not knee.any():
        return across_seam()
    knee_ids = _core_ids(f, ids, tri, knee, len(xyz), np.pi*r*r/2)
    if not knee_ids or not _spans_bend(xyz[f[knee_ids]], center, u, w):
        return across_seam()
    # Require a shaft with at least a radius of cylindrical area.
    if not shin.any():
        return folded()
    shin_ids = _core_ids(f, ids, tri, shin, len(xyz), 2*np.pi*r*r)
    if not shin_ids:
        return folded()
    return dict(center=center.tolist(), kneeSide=knee_ids, shin=shin_ids, status='review')


def flexion_regions(v, f, parent, skeleton, *, labels=None, allow_fold=False):
    """Require a unique leg with closed rings on both sides of its proposed knee."""
    if not skeleton.get('trunk') or not any(b['kind'] == 'arm' for b in skeleton['branches']):
        return None
    ids = np.flatnonzero(parent)
    if not len(ids):
        return None
    local = f[ids].astype(np.int64)
    tri = v[local].astype(float)
    xyz = v.astype(float, copy=False)
    midpoints = tri.mean(1)
    found = None
    for branch in skeleton['branches']:
        if branch['kind'] != 'leg':
            continue
        for fit in branch['fits']:
            if len(fit['views']) < 3:
                continue
            points = np.asarray(fit['points'], float)
            ankle = points[2]
            length = np.linalg.norm(points[1]-ankle)
            if np.linalg.norm(midpoints-ankle, axis=1).min() > .6*length:
                continue
            if np.linalg.norm(midpoints-points[1], axis=1).min() > .5*length:
                continue
            proposal = _fit_parent(xyz, f, parent, ids, tri, points, labels, allow_fold)
            if not proposal:
                continue
            if found is not None:
                return None
            found = dict(proposal, branch=branch['index'])
            break
    if found and connected(f, parent, len(v)):
        return found
    return None
