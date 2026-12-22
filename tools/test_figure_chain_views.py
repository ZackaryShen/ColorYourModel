import copy
import unittest

import numpy as np

from figure_chain_views import chain_views
from figure_pose import cameras


class HeldOutChainTest(unittest.TestCase):
    def setUp(self):
        self.v = np.array([[-10., -10., -10.], [10., 10., 10.]])
        self.angles = [(0, 0), (65, 20), (145, 5), (255, -16)]
        self.xyz = np.array([[1., 0., 6.], [0., 2., 1.], [1., 2., -3.], [1., 3., -4.]])
        camera = cameras(self.v, self.angles)
        limbs = [dict(views={}), dict(views={})]
        sources = dict(A=0, B=0, C=1, D=1)
        for view, (matrix, offset) in camera.items():
            limbs[sources[view]]['views'][view] = (self.xyz @ matrix.T + offset).tolist()
        self.skeleton = dict(branches=[dict(kind='leg', index=2, fits=[dict(sources=sources)])])
        self.reply = dict(limbs=limbs)

    def validate(self):
        return chain_views(self.v, self.angles, self.reply, self.skeleton)

    def test_reprojects_the_selected_associations_without_editing_pose(self):
        original = copy.deepcopy(self.skeleton)
        fits = self.validate()[2]
        self.assertEqual({row['heldOut'] for row in fits}, set('ABCD'))
        for row in fits:
            self.assertNotIn(row['heldOut'], row['views'])
            np.testing.assert_allclose(row['points'], self.xyz, atol=1e-8)
        self.assertEqual(self.skeleton, original)

    def test_swapped_endpoint_or_missing_observation_cannot_validate(self):
        self.reply['limbs'][1]['views']['D'][2] = [1., 1.]
        self.assertFalse(self.validate())
        self.reply['limbs'][1]['views']['D'][2] = None
        self.assertFalse(self.validate())

    def test_existing_alternatives_are_not_counted_again(self):
        self.skeleton['branches'][0]['fits'].append(dict(sources=dict(A=0, B=0, C=1)))
        self.assertFalse(self.validate())
