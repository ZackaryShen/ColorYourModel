import unittest
from itertools import combinations

import numpy as np

from score_geometry_union import best_union, select_by_contour


class GeometryUnionTest(unittest.TestCase):
    def test_budget_matches_exhaustive_unions(self):
        rng = np.random.default_rng(42)
        for _ in range(24):
            y = rng.integers(0, 6, 40)
            truth = rng.random(len(y)) < 0.4
            for k in (1, 2, 3, None):
                choices = (np.isin(y, subset) for n in range(1, (k or 6) + 1)
                           for subset in combinations(range(6), n))
                optimum = max((s & truth).sum() / (s | truth).sum() for s in choices)
                chosen, score = best_union(y, truth, k)
                self.assertAlmostEqual(score, optimum)
                self.assertLessEqual(len(chosen), k or 6)

    def test_mixed_parent_and_unseen_sibling(self):
        levels = [np.array([4, 4, 4, 4]), np.array([0, 0, 2, 3])]
        actual = select_by_contour(levels, np.zeros(4, 'u4'), np.array([0, 2]),
                                   np.array([True, False]))
        # Same patch may extend around a corner, unseen siblings stay out.
        np.testing.assert_array_equal(actual, [True, True, False, False])

    def test_split_raw_ids_only_inside_their_leaf(self):
        levels = [np.array([0, 0, 2, 2, 4])]
        raw = np.array([5, 6, 5, 6, 5], 'u4')
        truth = np.array([True, False, False, True, False])
        actual = select_by_contour(levels, raw, np.arange(5), truth)
        np.testing.assert_array_equal(actual, truth)

    def test_no_overlap(self):
        actual = select_by_contour([np.array([0, 0])], np.array([0, 0]),
                                   np.array([0]), np.array([False]))
        self.assertFalse(actual.any())

    def test_invalid_face_order_size(self):
        with self.assertRaises(ValueError):
            select_by_contour([np.array([0])], np.array([0, 1]),
                              np.arange(2), np.array([True, True]))


if __name__ == "__main__":
    unittest.main()
