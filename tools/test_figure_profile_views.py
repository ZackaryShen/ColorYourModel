import unittest

import numpy as np

from figure_contact import _profile_views
from figure_knee_review import _bend_plane


class ProfileViewsTest(unittest.TestCase):
    def test_bend_normal_requires_visible_consistent_noncollinear_pose(self):
        def fit(end, views='ABC'):
            return dict(views=views, points=[[1, 0, 0], [0, 0, 1], end])

        def plane(*fits):
            skeleton = dict(branches=[dict(kind='leg', index=2, fits=fits)])
            return _bend_plane(skeleton, dict(branch=2, center=[0, 0, 0]))

        self.assertIsNone(plane(fit([-1, .1, 0])))
        self.assertIsNone(plane(fit([0, 1, 0], 'AB')))
        self.assertIsNone(plane(fit([0, 1, 0]), fit([0, -1, 0])))
        np.testing.assert_allclose(plane(fit([0, 1, 0]), fit([0, 2, 0])), [0, 0, 1])

    def test_prefer_two_clear_profiles_but_keep_existing_good_pair(self):
        angles = [(0, 0), (90, 0), (180, 0), (270, 0), (80, 0)]
        triples = np.array([[0, 1, 2], [0, 1, 3], [0, 1, 4]])
        quality = np.ones((5, 2))

        def pick(best):
            clear = quality[triples].min(axis=(1, 2))
            return _profile_views(angles, triples, quality, clear, best, np.array([1, 0, 0]))

        self.assertEqual(pick(0), 1)
        self.assertEqual(pick(1), 1)
        # The third triple has nearly coincident cameras. It cannot
        # compensate for the missing surface in the opposite profile.
        quality[3, 1] = 0
        self.assertEqual(pick(0), 0)
