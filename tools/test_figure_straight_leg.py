import copy
import unittest

import numpy as np

from figure_straight_leg import straight_regions


def specimen(shape):
    """Build closed transverse rings on a synthetic leg with an open torso seam."""
    depth = np.linspace(0., 85., 128)
    angle = np.arange(48)*2*np.pi/48
    hinge = 38.
    turn = np.logaddexp(0, (depth-hinge)*2)/2
    transition = 1/(1 + np.exp(-(depth-hinge)))
    taper = 9. - .025*depth
    center = np.zeros_like(depth)
    if shape == 'joint':
        center -= .15*turn
        radius = taper - .025*turn - .70*transition
    elif shape == 'cuff':
        radius = taper - .70*transition
    elif shape == 'fold':
        ridge = np.exp(-((depth-hinge)/1.7)**2)
        center += .55*ridge
        radius = taper + .75*ridge
    elif shape == 'plain_taper':
        radius = taper
    else:
        radius = np.full_like(depth, 8.)
    x = center[:, None] + radius[:, None]*np.cos(angle)
    y = radius[:, None]*np.sin(angle)
    z = np.broadcast_to(depth[:, None], x.shape)
    v = np.stack((x, y, z), axis=2).reshape(-1, 3)
    inner = np.arange(len(v) - len(angle))
    outer = inner - inner%len(angle) + (inner+1)%len(angle)
    f = np.stack((np.column_stack((inner, outer, inner+len(angle))),
                  np.column_stack((outer, outer+len(angle), inner+len(angle)))),
                 axis=1).reshape(-1, 3)
    fits = [dict(views=views, points=[[1., 0., 0.], [-1., 0., knee], [-5., 0., 79.], [2., 0., 83.]])
            for views, knee in (('ABCD', 37.), ('ABC', 36.), ('BCD', 38.))]
    skeleton = {'trunk': [[0., 0., -20.], [0., 0., 0.]],
                'branches': [{'kind': 'leg', 'index': 7, 'fits': fits}]}
    return v, f, np.ones(len(f), dtype=bool), skeleton


class StraightLegTest(unittest.TestCase):
    def test_foreshortened_toe_requires_a_consistent_terminal_direction(self):
        from figure_straight_leg import _prior

        v, f, _, sk = specimen('joint')
        leg = sk['branches'][0]
        for fit in leg['fits']:
            fit['points'][3] = [-4., 0., 83.]
        midpoints = v[f].mean(1)
        self.assertIsNone(_prior(leg, midpoints))
        for point in ([-14, 0, 83], [4, 0, 73], [35, 0, 83]):
            self.assertIsNone(_prior(leg, midpoints, np.array(point)))
        self.assertIsNotNone(_prior(leg, midpoints, np.array([4., 0., 83.])))

    def test_measured_turn_and_taper_produce_disjoint_review_cores(self):
        v, f, selected, skeleton = specimen('joint')
        result = straight_regions(v, f, selected, skeleton)
        self.assertIsNotNone(result)
        self.assertEqual((result['status'], result['branch']), ('review', 7))
        self.assertLess(abs(result['center'][2] - 38.), 1.)
        self.assertFalse(set(result['kneeSide']) & set(result['shin']))
        self.assertLess(v[f[result['kneeSide']], 2].max(), v[f[result['shin']], 2].min())

        # Mesh size and the world up direction cannot set the knee location.
        transform = np.array([[0., 0., 1.], [0., 1., 0.], [-1., 0., 0.]])*1.7
        shift = np.array([-37., 81., 219.])
        moved = copy.deepcopy(skeleton)
        for branch in moved['branches']:
            for fit in branch['fits']:
                fit['points'] = (np.array(fit['points']) @ transform + shift).tolist()
        shifted = straight_regions(v @ transform + shift, f, selected, moved)
        self.assertIsNotNone(shifted)
        np.testing.assert_allclose(shifted['center'], result['center'] @ transform + shift)
        self.assertEqual(shifted['kneeSide'], result['kneeSide'])
        self.assertEqual(shifted['shin'], result['shin'])

    def test_ankle_depth_jitter_beyond_open_end_keeps_the_same_cores(self):
        v, f, selected, skeleton = specimen('joint')
        reference = straight_regions(v, f, selected, skeleton)
        for row in skeleton['branches'][0]['fits']:
            row['points'][2][2] += 3.
        moved = straight_regions(v, f, selected, skeleton)
        for role in ('kneeSide', 'shin'):
            self.assertEqual(reference[role], moved[role])

    def test_outlying_bend_needs_a_full_view_winner_and_distinct_majority(self):
        v, f, selected, skeleton = specimen('joint')
        fits = skeleton['branches'][0]['fits']
        outlier = copy.deepcopy(fits[1])
        outlier['views'] = 'ACD'
        outlier['points'][1][0] = 4.
        fits.append(outlier)
        self.assertIsNotNone(straight_regions(v, f, selected, skeleton))
        fits[0]['views'] = 'ABD'
        self.assertIsNone(straight_regions(v, f, selected, skeleton))

    def test_cylinder_and_smooth_taper_do_not_supply_a_joint(self):
        for shape in ('cylinder', 'plain_taper'):
            with self.subTest(shape=shape):
                self.assertIsNone(straight_regions(*specimen(shape)))

    def test_clothing_cuff_and_local_fold_do_not_supply_a_joint(self):
        for shape in ('cuff', 'fold'):
            with self.subTest(shape=shape):
                self.assertIsNone(straight_regions(*specimen(shape)))

    def test_disagreeing_views_or_an_open_ring_withdraw_the_candidate(self):
        v, f, selected, skeleton = specimen('joint')
        inconsistent = copy.deepcopy(skeleton)
        inconsistent['branches'][0]['fits'][1]['points'][1][2] += 16
        self.assertIsNone(straight_regions(v, f, selected, inconsistent))
        selected[::2*48] = False
        selected[1::2*48] = False
        self.assertIsNone(straight_regions(v, f, selected, skeleton))

    def test_invalid_pose_ends_and_competing_limb_withdraw_the_candidate(self):
        v, f, selected, skeleton = specimen('joint')
        for change in ('missing toe', 'reversed lower shaft', 'collapsed upper shaft'):
            with self.subTest(change=change):
                modified = copy.deepcopy(skeleton)
                for fit in modified['branches'][0]['fits']:
                    p = fit['points']
                    if change == 'missing toe':
                        p.pop()
                    elif change == 'reversed lower shaft':
                        p[2][2] = -3.
                    else:
                        p[0] = p[1]
                self.assertIsNone(straight_regions(v, f, selected, modified))
        competing = copy.deepcopy(skeleton)
        arm = copy.deepcopy(competing['branches'][0])
        arm.update(index=3, kind='arm')
        competing['branches'].append(arm)
        self.assertIsNone(straight_regions(v, f, selected, competing))


if __name__ == '__main__':
    unittest.main()
