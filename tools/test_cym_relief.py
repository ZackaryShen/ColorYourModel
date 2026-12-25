"""Synthetic regressions for depth-only local relief selection."""

import json
import unittest

import numpy as np

from cym_relief import relief_mask


class ReliefMaskTests(unittest.TestCase):
    def setUp(self):
        self.y, self.x = np.indices((64, 76))
        self.valid = np.ones_like(self.x, dtype=bool)
        self.depth = np.full(self.x.shape, 30.)
        self.box = [10, 8, 65, 55]
        self.disk = (self.x - 36)**2 + (self.y - 31)**2 <= 63

    def assert_selection(self, expected, polarity="raised"):
        mask, stats = relief_mask(self.depth, self.valid, self.box, polarity)
        np.testing.assert_array_equal(mask, expected)
        self.assertEqual(mask.dtype, bool)
        self.assertEqual(stats["selectedPixels"], int(expected.sum()))
        self.assertEqual(stats["status"], "ok" if expected.any() else "empty")
        json.dumps(stats, allow_nan=False)
        return stats

    def assert_empty(self, polarity="raised"):
        return self.assert_selection(np.zeros_like(self.valid), polarity)

    def test_flat_surface(self):
        self.assertEqual(self.assert_empty()["reason"], "no_relief")

    def test_tilted_surface(self):
        self.depth += 0.61 * self.x - 0.23 * self.y
        self.assert_empty()

    def test_curved_surface(self):
        self.depth += 0.012 * self.x**2 - 0.016 * self.x * self.y + 0.019 * self.y**2
        self.assert_empty()

    def test_raised_detail_on_curved_surface(self):
        self.depth += 0.009 * self.x**2 + 0.01 * self.x * self.y
        self.depth[self.disk] += 0.8
        self.assert_selection(self.disk)

    def test_recessed_detail(self):
        self.depth[self.disk] -= 0.8
        self.assert_selection(self.disk, "recessed")
        self.assert_empty()

    def test_ring_preserves_its_open_center(self):
        hole = (self.x - 36)**2 + (self.y - 31)**2 <= 22
        ring = self.disk & ~hole
        self.depth[ring] += 2
        self.assert_selection(ring)

    def test_invalid_interior_stays_excluded(self):
        self.valid[30:33, 35:38] = False
        self.depth[31, 36] = np.nan
        self.depth[self.disk] += 0.9
        self.assert_selection(self.disk & self.valid)

    def test_disconnected_thin_strands(self):
        bars = (self.y >= 18) & (self.y <= 40)
        strands = bars & ((self.x == 25) | (self.x == 35) | (self.x == 47))
        self.depth[strands] += 0.8
        self.assertEqual(self.assert_selection(strands)["components"], 3)

    def test_contour_threshold_preserves_connection_to_core(self):
        self.depth[22:41, 36] += 0.16
        self.depth[28:34, 36] += 0.30
        expected = (self.y >= 22) & (self.y <= 40) & (self.x == 36)
        self.assert_selection(expected)

    def test_isolated_spikes_and_ring_outliers(self):
        rng = np.random.default_rng(12)
        self.depth += rng.normal(scale=0.035, size=self.depth.shape)
        self.depth[9:13, 24:30] += 11.
        self.depth[20, 49] += 6.
        self.depth[30, 24] += 5.
        self.depth[self.disk] += 0.8
        stats = self.assert_selection(self.disk)
        self.assertLess(stats["backgroundInliers"], stats["backgroundSamples"])
        self.assertLess(stats["fitRMSE"], 0.06)

    def test_uniform_noise(self):
        self.depth += np.random.default_rng(9).normal(scale=0.2, size=self.depth.shape)
        self.assert_empty()

    def test_truncated_feature(self):
        self.depth[8:28, 28:31] += 0.8
        self.assert_empty()

    def test_truncated_feature_does_not_discard_enclosed_one(self):
        self.depth[8:19, 23:26] += 3.
        self.depth[self.disk] += 0.9
        self.assert_selection(self.disk)

    def test_depth_step_crossing_box(self):
        self.depth[:, 53:] += 12.
        self.assert_empty()
        self.assert_empty("recessed")

    def test_oblique_crossing_step_does_not_become_an_enclosed_feature(self):
        self.y, self.x = np.indices((81, 81))
        self.valid = np.ones_like(self.x, dtype=bool)
        self.box = [10, 10, 70, 70]
        angle = np.deg2rad(24)
        edge = np.cos(angle) * (self.x - 40) + np.sin(angle) * (self.y - 40)
        for height in (0.7, 12.0):
            with self.subTest(height=height):
                self.depth = 30. + 0.25 * self.x - 0.1 * self.y + height * (edge > -8)
                self.assert_empty()
                self.assert_empty("recessed")

    def test_adjacent_to_exterior_invalid_region(self):
        self.valid[:, :30] = False
        self.depth[:, :30] = -np.inf
        self.depth[self.disk & self.valid] += 1.
        self.assert_empty()

    def test_parent_with_only_one_supported_side(self):
        self.valid[:, 22:] = False
        self.assertTrue(self.assert_empty()["reason"])

    def test_square_feature_with_loose_bound(self):
        selected = (self.x >= 20) & (self.x < 54) & (self.y >= 17) & (self.y < 45)
        self.depth[selected] += 0.4
        self.assert_selection(selected)

    def test_no_pixels_are_selected_outside_box(self):
        self.depth[1:7, 10:65] += 4.
        self.depth[self.disk] += 0.8
        self.assert_selection(self.disk)

    def test_clips_box_to_image_without_wrapping(self):
        self.box = [-5, -3, 74, 62]
        self.depth[self.disk] += 0.8
        self.assertEqual(self.assert_selection(self.disk)["bbox"], [0, 0, 74, 62])

    def test_small_box_abstains(self):
        self.box = [35, 30, 38, 34]
        self.assertEqual(self.assert_empty()["reason"], "box_too_small")

    def local_fixture(self):
        y, x = np.indices((126, 156))
        surface = 40 + .4 * x - .2 * y + .002 * (x - 70)**2
        surface += 9 * np.sin(x / 21) * np.sin(y / 23) + 4 * np.sin(y / 38)
        middle = (abs(x - 75) < 3) & (y > 32) & (y < 87)
        arms = (y >= 50) & (y < 82)
        left = arms & (abs(x - 75 + (y - 50) * .7) < 3)
        right = arms & (abs(x - 75 - (y - 50) * .7) < 3)
        return surface, middle | left | right, [19, 17, 130, 106]

    def test_local_recovers_branched_relief_on_a_nonquadratic_support(self):
        surface, relief, box = self.local_fixture()
        valid = np.ones_like(relief)
        for polarity, sign in (("raised", 1.), ("recessed", -1.)):
            with self.subTest(polarity=polarity):
                depth = surface + sign * 8 * relief
                mask, stats = relief_mask(depth, valid, box, polarity, method="local")
                self.assertEqual(stats["status"], "ok")
                self.assertGreater((mask & relief).sum(), .97 * relief.sum())
                self.assertLess((mask & ~relief).sum(), .08 * relief.sum())
                perturbed = [box[0] - 4, box[1] + 3, box[2] - 4, box[3] + 3]
                shifted, _ = relief_mask(depth, valid, perturbed, polarity, method="local")
                self.assertGreater((mask & shifted).sum() / (mask | shifted).sum(), .99)

    def test_local_abstains_on_curvature_and_opposite_polarity_halos(self):
        surface, relief, box = self.local_fixture()
        for height in (0., 8., 24.):
            for polarity, sign in (("raised", -1.), ("recessed", 1.)):
                with self.subTest(height=height, polarity=polarity):
                    depth = surface + sign * height * relief
                    mask, _ = relief_mask(depth, np.ones_like(relief), box,
                                          polarity, method="local")
                    self.assertFalse(mask.any())

    def test_local_abstains_on_oblique_depth_step(self):
        y, x = np.indices((81, 81))
        edge = .91 * (x - 40) + .41 * (y - 40) > -8
        depth = 30. + .25 * x - .1 * y + 12 * edge
        for polarity in ("raised", "recessed"):
            mask, _ = relief_mask(depth, np.ones_like(edge), [10, 10, 70, 70],
                                  polarity, method="local")
            self.assertFalse(mask.any())

    def test_local_requires_a_box_large_enough_for_its_smallest_scale(self):
        mask, stats = relief_mask(self.depth, self.valid, [10, 10, 31, 33], method="local")
        self.assertFalse(mask.any())
        self.assertEqual(stats["reason"], "box_too_small")

    def test_rejects_unknown_polarity_and_unmatched_shapes(self):
        with self.assertRaises(ValueError):
            relief_mask(self.depth, self.valid, self.box, "unknown")
        with self.assertRaises(ValueError):
            relief_mask(self.depth, self.valid[:, :-1], self.box)
        with self.assertRaises(ValueError):
            relief_mask(self.depth, self.valid, self.box, method="unknown")


if __name__ == "__main__":
    unittest.main()
