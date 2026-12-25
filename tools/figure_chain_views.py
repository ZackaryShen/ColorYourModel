"""Test a selected leg's view associations without changing the posed skeleton."""

import numpy as np

from figure_pose import POSE_ERROR, VIEWS, cameras, fit, measurements


def _held_out(rows, camera, omitted):
    views = ''.join(view for view in VIEWS if view != omitted)
    estimates = [fit(rows, camera, views, joint) for joint in range(4)]
    if not all(estimates):
        return None
    points, residuals = map(np.asarray, zip(*estimates))
    matrix, offset = camera[omitted]
    errors = np.linalg.norm(points @ matrix.T + offset - rows[omitted], axis=1)
    # Apply the original reconstruction bounds to the unused observation
    # as well. In particular, a good hip cannot excuse a swapped ankle.
    for error in (residuals, errors):
        if max(error) > POSE_ERROR or max(error[2:]) > 55:
            return None
    return dict(views=views, points=points.tolist(), heldOut=omitted)


def chain_views(vertices, angles, reply, skeleton):
    """Refit a sole four-view winner for validation only, fixing all row assignments."""
    extra = {}
    for branch in skeleton['branches']:
        if branch['kind'] != 'leg' or len(branch['fits']) != 1:
            continue
        sources = branch['fits'][0].get('sources', {})
        if set(sources) != set(VIEWS):
            continue
        camera = cameras(vertices, angles)
        rows = {}
        for view, index in sources.items():
            limb = reply['limbs'][index]
            row = measurements(limb['views'], camera, 4).get(view)
            if not row or any(point is None for point in row):
                break
            rows[view] = row
        if len(rows) != len(VIEWS):
            continue
        fits = [_held_out(rows, camera, view) for view in VIEWS]
        verified = [row for row in fits if row is not None]
        # Require a majority of held-out views. These fits may check an
        # existing chain, never introduce a candidate, choose a side or cut.
        if len(verified) > len(VIEWS)/2:
            extra[branch['index']] = verified
    return extra


def needs_second_pose(skeleton):
    return {leg['index'] for leg in skeleton['branches']
            if leg['kind'] == 'leg' and len(leg['fits']) == 1
            and set(leg['fits'][0]['views']) == set(VIEWS)
            and not skeleton.get('validationFits', {}).get(leg['index'])}


def match_second_pose(skeleton, alternate):
    """Match independently reconstructed chains by geometry, never by row number."""
    wanted = needs_second_pose(skeleton)
    matches = {}
    for candidate in alternate['branches']:
        if candidate['kind'] != 'leg' or not candidate['fits']:
            continue
        fit = candidate['fits'][0]
        if set(fit['views']) != set(VIEWS):
            continue
        points = np.asarray(fit['points'])
        owners = []
        for leg in skeleton['branches']:
            if leg['kind'] != 'leg':
                continue
            for row in leg['fits']:
                base = np.asarray(row['points'])
                # Use the same inter-fit tolerance as chain_evidence. Require
                # agreement at the toe too, to distinguish a folded foot.
                scale = min(np.linalg.norm(np.diff(p[:3], axis=0), axis=1).min()
                            for p in (points, base))
                if np.linalg.norm(points-base, axis=1).max() <= .4*scale:
                    owners.append(leg['index'])
                    break
        if len(owners) == 1 and owners[0] in wanted:
            matches.setdefault(owners[0], []).append(dict(views='EFGH', points=fit['points']))
    return {index: fits for index, fits in matches.items() if len(fits) == 1}
