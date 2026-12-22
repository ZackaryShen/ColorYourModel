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
