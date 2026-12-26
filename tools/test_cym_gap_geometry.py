"""Residual proposals preserve native ownership and count only real seams."""

import unittest
from unittest.mock import patch

import numpy as np
from cym_gap_geometry import propose_gap_components
from cym_views import _camera
from scipy.spatial.transform import Rotation


def _fixture():
    vertices = np.array([
        [0, 0, 0], [2, 0, 0], [2, 1, 0], [0, 1, 0],
        [1, -1, 0], [1, 2, 0], [2, .5, 1], [-1, .5, 0],
        [5, 0, 0], [6, 0, 0], [5, 1, 0],
        [8, 0, 0], [8.00001, 0, 0], [8, .00001, 0],
        [10, 0, 0], [11, 0, 0], [10, 1, 0],
    ], dtype=float)
    faces = np.array([
        [0, 1, 2], [0, 2, 3],  # Main residual area 2.
        [1, 0, 4], [3, 2, 5],  # Two separated smooth seams to label 6.
        [2, 1, 6],             # One 90-degree seam to label 9.
        [0, 3, 7],             # Label zero never contributes named evidence.
        [8, 9, 10], [11, 12, 13], [14, 15, 16],
    ], dtype=np.uint32)
    labels = np.array([2, 2, 6, 6, 9, 0, 2, 2, 3], dtype=np.uint32)
    return vertices, faces, labels


class GapGeometryTests(unittest.TestCase):
    def test_global_area_order_retains_multiple_islands_of_the_same_parent(self):
        v, f, labels = _fixture()
        labels_before = labels.copy()
        rows, stats = propose_gap_components(v, f, labels, named={6: "flat", 9: "folded"})
        self.assertEqual([ids.tolist() for ids, _ in rows], [[0, 1], [6], [8]])
        self.assertEqual([facts["parent"] for _, facts in rows], [2, 2, 3])
        self.assertEqual([facts["area"] for _, facts in rows], [2., .5, .5])
        self.assertTrue(all(ids.dtype == np.uint32 for ids, _ in rows))
        self.assertEqual(stats["dustComponents"], 1)
        self.assertEqual(stats["positiveComponents"], 4)
        np.testing.assert_array_equal(labels, labels_before)
        limited, _ = propose_gap_components(v, f, labels, named=[6, 9, 0], limit=2)
        self.assertEqual([ids.tolist() for ids, _ in limited], [[0, 1], [6]])

    def test_geometry_reports_competing_contacts_without_assigning_the_gap(self):
        v, f, labels = _fixture()
        facts = propose_gap_components(v, f, labels, named=[6, 9])[0][0][1]
        self.assertEqual(set(facts["neighbors"]), {6, 9})
        smooth, folded = (facts["neighbors"][label] for label in (6, 9))
        self.assertEqual(smooth["sharedEdges"], 2)
        self.assertEqual(smooth["candidateFaces"], 2)
        self.assertEqual(smooth["neighborFaces"], 2)
        self.assertEqual(smooth["lengthWorld"], 4)
        self.assertEqual(smooth["contactRuns"], 2)
        self.assertEqual(smooth["dominantRunFraction"], .5)
        self.assertEqual(smooth["foldAngleHistogram"]["edgeCounts"], [2, 0, 0, 0, 0, 0])
        self.assertEqual(folded["sharedEdges"], 1)
        self.assertEqual(folded["contactRuns"], 1)
        self.assertEqual(folded["foldAngleHistogram"]["edgeCounts"], [0, 0, 0, 0, 1, 0])
        np.testing.assert_allclose(facts["centerWorld"], [1., .5, 0.])
        views = facts["suggestedViews"]
        self.assertTrue(2 <= len(views) <= 4)
        directions = np.array([_camera(row["azimuth"], row["elevation"])[2] for row in views])
        self.assertLess(directions[1] @ directions[2], .6)
        self.assertTrue(np.all(directions[:, 2] > .7))
        self.assertFalse(facts["cameraEvidence"]["occlusionTested"])
        self.assertTrue(all(0 < row["zoom"] <= 6 for row in views))

    def test_true_continuous_seam_preserves_unique_face_counts(self):
        v = np.array([[0., 0, 0], [2, 0, 0], [0, 1, 0], [1, -1, 0], [-1, 0, .5]])
        f = np.array([[0, 1, 2], [1, 0, 3], [0, 2, 4]])
        labels = np.array([2, 6, 6])
        evidence = propose_gap_components(v, f, labels, named={6})[0][0][1]["neighbors"][6]
        self.assertEqual(evidence["sharedEdges"], 2)
        self.assertEqual(evidence["candidateFaces"], 1)
        self.assertEqual(evidence["neighborFaces"], 2)
        self.assertEqual(evidence["contactRuns"], 1)
        self.assertAlmostEqual(evidence["dominantRunFraction"], 1.)

    def test_outside_third_incidence_blocks_internal_join_and_named_contact(self):
        v, f, labels = _fixture()
        v = np.vstack((v, [3, 2, .5], [0, 1, .5]))
        # Zero label must still block 0--2. The third face at 0--1 has no area
        # but must still invalidate an otherwise valid named contact.
        f = np.vstack((f, [0, 2, 17], [0, 1, 0], [2, 3, 18]))
        labels = np.r_[labels, 0, 9, 7]
        with patch("cym_gap_geometry._FACE_BLOCK_SIZE", 2):
            rows, _ = propose_gap_components(v, f, labels, named={6, 7, 9})
        self.assertEqual([ids.tolist() for ids, _ in rows], [[0], [1], [6], [8]])
        self.assertEqual(set(rows[0][1]["neighbors"]), {9})
        self.assertEqual(rows[1][1]["neighbors"], {})

    def test_same_winding_degenerate_and_coincident_index_seams_do_not_link(self):
        v = np.array([
            [0., 0, 0], [2, 0, 0], [0, 2, 0], [0, -1, 0], [0, 1, 0],
            [0, 0, 0], [2, 0, 0], [1, -1, 0],
        ])
        f = np.array([[0, 1, 2], [0, 1, 3], [4, 2, 0], [4, 0, 3], [5, 6, 7]])
        labels = np.array([2, 2, 2, 2, 6])
        rows, _ = propose_gap_components(v, f, labels, named={6})
        self.assertEqual([ids.tolist() for ids, _ in rows], [[0], [1]])
        self.assertTrue(all(not facts["neighbors"] for _, facts in rows))

    def test_face_and_vertex_reordering_rotation_and_scale_preserve_membership(self):
        v, f, labels = _fixture()
        baseline = propose_gap_components(v, f, labels, named={6, 9})[0]
        expected = {tuple(ids): facts for ids, facts in baseline}
        rng = np.random.default_rng(17)
        vertices, faces = rng.permutation(len(v)), rng.permutation(len(f))
        rotation = Rotation.from_rotvec([.8, -.2, .5])
        for scale in (.001, 1000.):
            with self.subTest(scale=scale):
                moved = rotation.apply(v[vertices] * scale) + [.1, -.3, .6]
                rows, _ = propose_gap_components(
                    moved, np.argsort(vertices)[f[faces]], labels[faces], named={6, 9}
                )
                self.assertEqual({tuple(sorted(faces[ids])) for ids, _ in rows}, set(expected))
                for ids, facts in rows:
                    original = expected[tuple(sorted(faces[ids]))]
                    self.assertAlmostEqual(facts["area"] / scale**2, original["area"])
                    np.testing.assert_allclose(
                        facts["centerWorld"],
                        rotation.apply(np.array(original["centerWorld"]) * scale) + [.1, -.3, .6],
                    )
                    for label, contact in facts["neighbors"].items():
                        before = original["neighbors"][label]
                        self.assertEqual(contact["sharedEdges"], before["sharedEdges"])
                        self.assertEqual(contact["foldAngleHistogram"]["edgeCounts"],
                                         before["foldAngleHistogram"]["edgeCounts"])

    def test_no_residual_or_native_budget_yields_no_candidate(self):
        v, f, labels = _fixture()
        rows, stats = propose_gap_components(v, f, labels, named={2, 3, 6, 9})
        self.assertFalse(rows)
        self.assertEqual(stats["residualFaces"], 0)
        with patch("cym_gap_geometry._MAX_FACES", 2):
            rows, stats = propose_gap_components(v, f, labels, named={6, 9})
        self.assertFalse(rows)
        self.assertEqual(stats["status"], "native_face_budget")


if __name__ == "__main__":
    unittest.main()
