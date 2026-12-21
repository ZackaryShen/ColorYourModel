import unittest

import numpy as np

from figure_knee import knee_review
from figure_partial_knee import partial_knee_review
from test_figure_ankle import limb


class PartialKneeReviewTest(unittest.TestCase):
    def setUp(self):
        self.v, self.f, _ = limb(flare=False)
        # The selected region covers just the outer edge of the trouser leg.
        self.selected = self.v[self.f].mean(1)[:, 0] > 1
        self.ankle = dict(axis=[0, 0, 1], center=[0, 0, 0], radius=1.4,
                          terminals={'positive': 10, 'negative': 10})

    def test_closed_neighbor_sections_recover_partition_without_selecting_neighbors(self):
        self.v[:, 0] += .5 * np.maximum(0, self.v[:, 2] - 8)
        self.assertIsNone(knee_review(self.v, self.f, self.selected, self.ankle))
        result = partial_knee_review(self.v, self.f, self.selected, self.ankle)
        self.assertEqual(result['status'], 'review')
        self.assertTrue(all(7 < offset < 9 for offset in result['offsets']))
        groups = ('shin', 'kneeSide', 'transition', 'proximal')
        self.assertTrue(all(result[key] for key in groups))
        self.assertEqual(sorted(i for key in groups for i in result[key]),
                         np.flatnonzero(self.selected).tolist())
        moved = 2 * self.v[:, [2, 0, 1]] + 5
        ankle = dict(self.ankle, axis=[1, 0, 0], center=[5, 5, 5], radius=2.8)
        transformed = partial_knee_review(moved, self.f, self.selected, ankle)
        for key in (*groups, 'additionalKnee', 'additionalShin'):
            self.assertEqual(transformed[key], result[key])

    def test_advisory_faces_close_the_leg_without_reaching_another_tube_or_the_foot(self):
        self.v[:, 2] -= 1
        self.v[:, 0] += .5 * np.maximum(0, self.v[:, 2] - 8)
        # A second tube crosses inside the same spatial search box, without a
        # shared edge on the surface.
        vertices = np.concatenate((self.v, self.v + [1.7, 0, 0]))
        faces = np.concatenate((self.f, self.f + len(self.v)))
        selected = np.r_[self.selected, np.zeros(len(self.f), bool)]
        result = partial_knee_review(vertices, faces, selected, self.ankle)
        knee = np.array(result['additionalKnee'])
        shin = np.array(result['additionalShin'])
        self.assertTrue(len(knee) and len(shin))
        self.assertFalse(np.intersect1d(knee, shin).size)
        self.assertTrue(np.all(np.r_[knee, shin] < len(self.f)))
        self.assertFalse(selected[np.r_[knee, shin]].any())
        self.assertTrue((vertices[faces[shin], 2] >= 0).all())
        self.assertTrue((vertices[faces[result['shin']], 2] >= 0).all())

        # Both parent arcs and supplemental faces are needed around each
        # circumference. The opposite side belongs to the advisory region.
        for original, additional in ((result['kneeSide'], knee), (result['shin'], shin)):
            midpoints = vertices[faces[np.r_[original, additional]]].mean(1)
            x = midpoints[:, 0] - .5 * np.maximum(0, midpoints[:, 2] - 8)
            angles = np.arctan2(midpoints[:, 1], x)
            counts, _ = np.histogram(angles, bins=12, range=(-np.pi, np.pi))
            self.assertTrue(counts.all())

    def test_open_mesh_and_straight_or_gradually_curved_centerline_abstain(self):
        self.assertIsNone(partial_knee_review(self.v, self.f, self.selected, self.ankle))
        curved = self.v.copy()
        curved[:, 0] += .04 * curved[:, 2]**2
        self.assertIsNone(partial_knee_review(curved, self.f, self.selected, self.ankle))
        self.v[:, 0] += .5 * np.maximum(0, self.v[:, 2] - 8)
        self.assertIsNone(partial_knee_review(self.v, self.f[self.selected],
                                             np.ones(self.selected.sum(), bool), self.ankle))
