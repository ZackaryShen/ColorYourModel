"""Adversarial evidence for geodesic crops on an oversized painted parent."""

import unittest
from unittest.mock import patch

import numpy as np
from cym_color_cuts import color_candidates
from cym_patch import native_manifold_edges
from cym_photo_evidence import Observations
from cym_photo_patch import neighborhood, scaled_area
from test_cym_color_cuts import PALETTE, observation
from test_cym_terraces import panel, subdivide


class LocalSurfaceCutTest(unittest.TestCase):
    def setUp(self):
        v, f, roles = panel()
        for _ in range(2):
            v, f = subdivide(v, f)
            roles = roles.repeat(4)
        self.v, self.f, self.roles = v, f, roles
        self.labels = np.full(len(f), 17, np.uint32)
        self.target = roles == 0.85
        self.obs = observation(roles > 0, self.target)

    def propose(self, obs, *, budget=None, order=None, scale=1, palette=PALETTE):
        order = slice(None) if order is None else order
        with patch("cym_color_cuts._MAX_GRAPH", budget or len(self.f) - 1):
            return color_candidates(
                self.v * scale,
                self.f[order],
                self.labels[order],
                {17: "Housing"},
                Observations(obs.colors[order], obs.samples[order]),
                palette,
                3.0 / scale,
            )

    def test_bounded_cut_reaches_the_real_geometric_rim_in_native_order(self):
        for scale, order in [
            (1, np.arange(len(self.f))),
            (27, np.random.default_rng(11).permutation(len(self.f))),
        ]:
            (row,) = self.propose(self.obs, order=order, scale=scale)["candidates"]
            self.assertEqual(row["method"], "local_surface_cut")
            self.assertLess(row["graphFaces"], len(self.f))
            np.testing.assert_array_equal(np.sort(order[row["faces"]]), np.flatnonzero(self.target))
            areas = scaled_area(self.v, self.f, 1)
            self.assertAlmostEqual(row["areaFraction"], areas[self.target].sum() / areas.sum(), places=5)

    def test_neutral_inlay_on_chromatic_body_requires_a_real_chromatic_contrast(self):
        inverse = observation(self.roles > 0, ~self.target)
        (row,) = self.propose(inverse)["candidates"]
        self.assertEqual(row["colorIds"], [2])
        np.testing.assert_array_equal(row["faces"], np.flatnonzero(self.target))
        gray = [dict(PALETTE[0], kind="neutral", rgb=[18, 18, 18]), PALETTE[1]]
        self.assertEqual(self.propose(inverse, palette=gray)["candidates"], [])

    def test_overflow_and_missing_counterevidence_do_not_create_a_crop_boundary(self):
        incomplete = self.propose(self.obs, budget=int(self.target.sum()) + 1)
        self.assertEqual(incomplete["skippedBudget"], [17])
        self.assertEqual(incomplete["candidates"], [])
        far = np.flatnonzero(self.roles == 0)
        other = observation(self.target | np.isin(np.arange(len(self.f)), far), self.target)
        # No observations on either side of the visible slope.
        self.v[:, 2] *= 100
        self.assertFalse(self.propose(other)["candidates"])

    def test_touching_duplicate_and_nonmanifold_edge_are_not_traversable(self):
        v = np.array([[0.0, 0, 0], [1.0, 0, 0], [0.0, 1, 0], [1.0, 1, 0], [0.0, 0, 1]])
        f = np.array([[0, 1, 2], [1, 3, 2], [1, 2, 4]], dtype=np.uint32)
        v = np.vstack([v, v])
        f = np.vstack([f, f[:2] + 5])
        sel = np.ones(len(f), bool)
        for seed, expected in [(0, [0]), (3, [3, 4])]:
            in_crop, border = neighborhood(
                v,
                f,
                native_manifold_edges(f),
                sel,
                np.arange(len(f)) == seed,
                1,
                scaled_area(v, f, 1),
                len(f),
            )
            np.testing.assert_array_equal(np.flatnonzero(in_crop), expected)
            self.assertFalse(border.any())
