import unittest
from unittest.mock import patch

import numpy as np

from figure_bootchain import boot_regions
from test_figure_flexion import circular_tube


class FigureBootChainTest(unittest.TestCase):
    def setUp(self):
        self.lower = np.array([0., 0., -1.])
        self.upper = np.array([-np.sqrt(7)/4, 0., .75])
        self.radius = 1.7
        self.stop = 8.
        self.v, self.f = circular_tube(
            [10*self.upper, np.zeros(3), 10*self.lower], self.radius,
        )
        self.depth = self.v[self.f].mean(1) @ self.lower
        self.parent = self.depth > 1.
        self.labels = np.where(self.parent, 110, 130)

    def candidate(self, *, v=None, f=None, labels=None, hinges=None, stop=None):
        if hinges is None:
            hinge = np.zeros(3), self.lower, self.upper, self.radius, self.radius
            hinges = [hinge, hinge]
        limit = self.stop if stop is None else stop
        return boot_regions(
            self.v if v is None else v, self.f if f is None else f,
            np.flatnonzero(self.parent), np.arange(len(self.f)), hinges, [limit, limit],
            self.labels if labels is None else labels,
        )

    def test_review_uses_one_cuff_neighbor_and_leaves_distal_faces_out(self):
        labels = self.labels.copy()
        result = self.candidate(labels=labels)
        self.assertIsNotNone(result)
        self.assertEqual(result['status'], 'review')
        knee, extra, shin = (result[key] for key in ('kneeSide', 'additionalKnee', 'shin'))
        self.assertTrue(knee and extra and shin)
        self.assertLessEqual(set(knee + shin), set(np.flatnonzero(self.parent)))
        self.assertLessEqual(set(extra), set(np.flatnonzero(~self.parent)))
        self.assertFalse(set(knee) & set(shin))
        self.assertLess((self.v[self.f[shin]] @ self.lower).max(), self.stop)
        np.testing.assert_array_equal(labels, self.labels)

    def test_nearby_knee_without_shared_edges_is_ambiguous(self):
        # The triangles meet at identical positions but have separate vertices.
        separated = self.f.copy()
        separated[~self.parent] += len(self.v)
        self.assertIsNone(self.candidate(v=np.vstack([self.v, self.v]), f=separated))

    def test_third_label_inside_knee_is_ambiguous(self):
        extra = self.candidate()['additionalKnee']
        labels = self.labels.copy()
        labels[extra[len(extra)//2]] = 170
        self.assertIsNone(self.candidate(labels=labels))

    def test_knee_neighbor_must_continue_up_the_fitted_axis(self):
        labels = self.labels.copy()
        up = self.v[self.f].mean(1) @ self.upper
        labels[(up > self.radius) & ~self.parent] = 170
        self.assertIsNone(self.candidate(labels=labels))

    def test_seam_can_join_a_fragment_but_not_two_viable_caps(self):
        # Half-unit triangles. Two faces reach the minimum cap area pi/4.
        v = np.array([[x, y, 0.] for x in range(14) for y in (0, 1)])
        f = np.array([t for a in range(0, 26, 2) for t in
                      [(a, a+2, a+1), (a+1, a+2, a+3)]])
        index = np.arange(len(f))
        upper = np.array([-1., 0., 0.])
        hinge = np.array([1.5, .5, 0.]), -upper, upper, 1., 1.

        def cap(n, gap=None):
            labels = np.where((index == 2) | (index == 3), 130, 110)
            knee = (index < n) & (index != gap) if gap is not None else index < n
            with patch('figure_bootchain._cuff_masks', return_value=(130, knee, index >= 8, index >= n)):
                return boot_regions(v, f, index[labels == 110], index, [hinge]*2, [9.]*2, labels)

        accepted = cap(5)
        self.assertEqual(accepted['kneeSide'], [0, 1, 4])
        self.assertEqual(accepted['additionalKnee'], [2, 3])
        self.assertIsNone(cap(6))
        self.assertIsNone(cap(5, gap=3))

    def test_similarity_transform_preserves_mask(self):
        original = self.candidate()
        rotation = np.array([[.36, -.8, .48], [.48, .6, .64], [-.8, 0., .6]])
        origin = np.array([4., 1., -3.])
        scale = 2.5
        radius = scale*self.radius
        hinge = origin, rotation @ self.lower, rotation @ self.upper, radius, radius
        moved = self.candidate(
            v=scale*(self.v @ rotation.T)+origin, hinges=[hinge, hinge], stop=scale*self.stop,
        )
        self.assertIsNotNone(moved)
        for key in ('kneeSide', 'additionalKnee', 'shin'):
            self.assertEqual(original[key], moved[key])


if __name__ == '__main__':
    unittest.main()
