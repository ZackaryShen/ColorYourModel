"""Reobserve the two cores around an open contact, without naming either core."""

from itertools import combinations

import numpy as np

from geometry_views import rasterize
from refine_geometry import frame


def contact_angles(v, f, zones, az, *, cores=2, plane=None):
    """Rank views by the weaker core's visibility, with three distinct directions."""
    # Sample half steps between common front/side views. Both badges must fit
    # on the full-resolution rerender, which supplies the actual face IDs.
    angles = [(az + yaw, pitch) for yaw in range(15, 360, 30) for pitch in (-25, 15, 45)]
    counts = []
    for angle in angles:
        ids = rasterize(frame(v, *angle, 256), f, 256)
        counts.append(np.bincount(zones[ids[ids >= 0]], minlength=cores+1)[1:cores+1])
    counts = np.asarray(counts)
    quality = counts / np.maximum(1, counts.max(axis=0))
    triples = np.array(list(combinations(range(len(angles)), 3)))
    yaw = triples // 3 * 30
    gaps = np.diff(yaw, axis=1, append=yaw[:, :1] + 360)
    # Use distinct yaw bins spanning at least a quarter turn.
    triples = triples[(gaps.min(axis=1) >= 30) & (gaps.max(axis=1) <= 270)]
    scores = quality[triples]
    # Require one broad view of the distal silhouette. A balanced count
    # alone can hide the one projection that distinguishes a thumb from folds.
    clear = scores.min(axis=(1, 2))
    if cores > 2:
        # Occlusion can hide opposite ends in complementary views. Each
        # region still needs two clear cameras and a visible shaft in all.
        clear = np.sort(scores, axis=1)[:, 1, :].min(axis=1)
        clear = np.minimum(clear, scores[:, :, 1].min(axis=1))
    wide = scores[:, :, 0].max(axis=1)
    best = np.lexsort((scores.mean(axis=(1, 2)), clear, wide * clear))[-1]
    if plane is not None and cores == 2:
        best = _profile_views(angles, triples, quality, clear, best, plane)
    return [angles[i] for i in sorted(triples[best], key=lambda i: -quality[i, 0])]


def _profile_views(angles, triples, quality, clear, best, plane):
    # The dot product gives the fraction of the hip-knee-ankle triangle
    # preserved in projection. Two end-on views can hide a bend entirely.
    yaw, pitch = np.deg2rad(angles).T
    camera = np.column_stack((np.sin(yaw)*np.cos(pitch), -np.cos(yaw)*np.cos(pitch), np.sin(pitch)))
    profile = np.abs(camera @ plane)
    pair = np.sort(profile[triples], axis=1)[:, 1]
    if pair[best] >= .8:
        return best
    # Keep two profiles and a distinct oblique view. Never trade away
    # more than half the weaker surface's visibility for a better angle.
    rays = camera[triples]
    separation = np.max(np.sum(rays * np.roll(rays, 1, axis=1), axis=2), axis=1)
    usable = (clear >= .5*clear[best]) & (separation < np.cos(np.pi/4))
    merit = pair * np.sqrt(clear * quality[triples].min(2).mean(1))
    choices = np.flatnonzero(usable & (pair > pair[best]) & (merit > merit[best]))
    if not len(choices):
        return best
    return choices[merit[choices].argmax()]


def contact_probe(args, v, f, parent, proposal, az):
    """Use the same contact plane with or without a reconstructed arm."""
    if (not getattr(args, 'skeleton', False) or not args.reobserve or proposal.alternate
            or (args.branch and args.branch['kind'] != 'arm')
            or not proposal.layers or proposal.layers['body'] != 'hand'
            or {role.split('/')[0] for role in proposal.roles.values()} != {'hand', 'arm'}):
        return None
    from figure_wrist import wrist_constraints
    retained, section = wrist_constraints(v, f, parent, proposal.rows, contact_only=True)
    limits = section.pop('constraints', None)
    if not limits:
        return None
    zones = np.zeros(len(f), dtype=np.int32)
    for i, side in enumerate(('positive', 'negative'), 1):
        zones[limits[side]] = i
    return dict(zones=zones, angles=contact_angles(v, f, zones, az), retained=retained,
                section=section, proposal=proposal)


def compatible(probe, proposal):
    """The second atlas sees only badges. It must independently assign both ends."""
    return (not proposal.alternate and proposal.layers and proposal.layers['body'] == probe['proposal'].layers['body']
            and set(proposal.roles) == {1, 2}
            and proposal.roles[1] == proposal.name and proposal.roles[2].split('/')[0] == 'arm')


def preserves_anchors(rows, mask):
    return all(mask[row['positive']].all() and not mask[row['negative']].any() for row in rows)


def initial_roles(probe, areas, mask):
    """Retire a coarse patch only if all its anchors moved to the opposite core."""
    zones = probe['initialZones']
    retained = {zones[i] for row in probe['retained'] for side in ('positive', 'negative')
                for i in row[side]}
    replaced, uncertain = set(), set()
    for row in probe['section']['withdrawn'].values():
        for side, opposite in [('positive', 2), ('negative', 1)]:
            for i in row[side]:
                (replaced if probe['zones'][i] == opposite else uncertain).add(zones[i])
    retired = replaced - retained - uncertain
    weights = np.where(np.isin(zones, list(retired)), 0., areas)
    return probe['proposal'].check_areas(zones, weights, mask)


def confirm_contact(args, parent, areas, proposal, eligible, record, solve):
    """Challenge the constrained cut with a separate, unconstrained atlas cut."""
    from figure_reasoning import cross_check
    probe = args.contact
    vote = record['vote']
    # A split view can show only one of the two interiors. In that case
    # require two disjoint atlases, never count ABC as a leave-one-out vote.
    if ('ABC' not in eligible or vote['reason'] not in ('insufficient_votes', 'consensus')
            or any(row.get('excluded') not in (None, 'insufficient anchors')
                   for row in record['cuts'].values())
            or any(not row['agrees'] for row in vote['pair_scores'])):
        return None

    def witness(rows, angles, mask, source):
        # Contacts can only propose anatomy. A glove/skin disagreement
        # must not change the joint, and cannot authorize either material.
        cameras = {(az % 360, el) for row, (az, el) in zip(rows, angles)
                   if row['positive'] or row['negative']}
        return dict(key='ABC', cameras=cameras, rows=rows, mask=mask,
                    layers=dict(body=source.layers['body']),
                    link=dict(neighbor='arm', joint='wrist'))

    original = probe['retained']
    _, mask = solve(args, parent, proposal.name, original, 'contact-original')
    if (mask is None or not preserves_anchors(original, mask)
            or not all(x['agrees'] for x in initial_roles(probe, areas, mask).values())):
        return None
    first = witness(original, probe['firstAngles'], mask, probe['proposal'])
    second = witness(proposal.rows, probe['angles'], eligible['ABC'], proposal)
    return cross_check(first, second, areas, eligible['ABC'], full_atlas=True)
