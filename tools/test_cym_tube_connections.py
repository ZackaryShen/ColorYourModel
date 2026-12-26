"""Verify reversible native tube additions and within-parent attachment seams."""

import json
import unittest
from unittest.mock import patch

import numpy as np
from cym_tube_connections import propose_tube_connections
from scipy.spatial.transform import Rotation
from test_cym_tube_geometry import _tube


class TubeConnectionTests(unittest.TestCase):
    def _review(self, vertices, faces, labels, parent=7):
        snapshots = tuple(array.copy() for array in (vertices, faces, labels))
        result, diagnostics = propose_tube_connections(vertices, faces, labels, parent=parent)
        self.assertEqual(set(result), {"extensions", "seams"})
        for old, live in zip(snapshots, (vertices, faces, labels), strict=True):
            np.testing.assert_array_equal(old, live)
        json.dumps(
            [diagnostics, *[row for entries in result.values() for _, row in entries]], allow_nan=False
        )
        for ids, facts in result["extensions"]:
            self.assertEqual(ids.dtype, np.uint32)
            self.assertEqual(facts["targetParent"], parent)
            self.assertNotEqual(facts["sourceParent"], parent)
            self.assertTrue(np.all(np.diff(ids) > 0))
            self.assertTrue(np.all(labels[ids] == facts["sourceParent"]))
            self.assertIn(facts["representativeFace"], ids)
        for ids, facts in result["seams"]:
            self.assertTrue(np.all(labels[ids] == parent))
            self.assertEqual(facts["parent"], parent)
            self.assertIn(facts["representativeFace"], ids)
        return result, diagnostics

    def test_restores_an_interrupted_tube_against_its_native_host_rim(self):
        vertices, faces, wall = _tube(attach=True)
        labels = np.where(vertices[faces].mean(axis=1)[:, 0] < 0.21, 11, 7).astype(np.uint32)
        expected = np.flatnonzero((labels == 11) & (np.arange(len(faces)) < wall))
        rigid = Rotation.from_rotvec([0.46, -0.91, 0.25]).apply(vertices) * 0.37 + [2.0, -3.0, 7.0]
        keys = []
        for coordinates in (vertices, rigid):
            result, _ = self._review(coordinates, faces, labels)
            self.assertEqual(len(result["extensions"]), 1)
            addition, facts = result["extensions"][0]
            np.testing.assert_array_equal(addition, expected)
            self.assertEqual(facts["sourceParent"], 11)
            self.assertTrue(facts["exactNativeRim"])
            self.assertGreater(facts["profileCoverage"], 0.95)
            self.assertLess(facts["originalStrongCreaseFraction"], 0.1)
            keys.append(facts["candidateId"])
        self.assertEqual(keys[0], keys[1])

    def test_soft_eccentric_junction_is_bounded_before_the_host(self):
        v, f, _ = _tube(radius=0.24, length=2.4, path_count=81, around=28)
        # Broaden one half of the circular section into an eccentric host
        # without creating a sharp circular flange at the attachment.
        widening = np.clip((0.42 - v[:, 0]) / 0.33, 0.0, 1.0) ** 1.3
        v[:, 1] += 1.8 * widening * np.clip(v[:, 1] / 0.24, 0.0, 1.0) ** 1.55
        labels = np.where(v[f].mean(axis=1)[:, 0] < 0.54, 11, 7).astype(np.uint32)
        rotated = Rotation.from_rotvec([0.3, 0.7, -0.12]).apply(v) * 0.19 + [4.0, -2.0, 7.0]
        candidates = []
        for coordinates in (v, rotated):
            result, _ = self._review(coordinates, f, labels)
            self.assertEqual(len(result["extensions"]), 1)
            ids, proof = result["extensions"][0]
            self.assertFalse(proof["exactNativeRim"])
            self.assertGreater(proof["stability"], 0.88)
            self.assertGreater(proof["junctionProfileExpansion"], 1.50)
            self.assertGreater(len(ids), 200)
            self.assertGreater(v[f[ids], 0].min(), 0.27)
            candidates.append(ids)
        np.testing.assert_array_equal(*candidates)

    def test_complete_tube_label_and_intentional_color_break_are_preserved(self):
        v, f, wall = _tube(attach=True)
        label_at_joint = np.where(np.arange(len(f)) < wall + 22, 7, 11).astype(np.uint32)
        correct, _ = self._review(v, f, label_at_joint)
        self.assertEqual(correct, {"extensions": [], "seams": []})
        v, f, _ = _tube()
        two_colors = np.where(v[f].mean(axis=1)[:, 0] < 1.57, 11, 7).astype(np.uint32)
        for parent in (7, 11):
            unchanged, _ = self._review(v, f, two_colors, parent)
            self.assertEqual(unchanged, {"extensions": [], "seams": []})

    def test_named_support_seam_requires_broad_host_and_independent_rim(self):
        v, f, wall = _tube(length=2.5, attach=True)
        all_in_parent = np.full(len(f), 7, np.uint32)
        result, _ = self._review(v, f, all_in_parent)
        self.assertFalse(result["extensions"])
        self.assertEqual(len(result["seams"]), 1)
        support, proof = result["seams"][0]
        np.testing.assert_array_equal(support, np.arange(wall + 22))
        self.assertEqual(proof["method"], "tube_support_seam")
        self.assertGreater(proof["profileCoverage"], 0.95)
        v, f, _ = _tube(bend=np.deg2rad(85.0))
        no_weld, _ = self._review(v, f, np.full(len(f), 7, np.uint32))
        self.assertFalse(no_weld["seams"])

    def test_near_coaxial_parts_with_only_a_shared_vertex_do_not_extend(self):
        v, f, _ = _tube()
        second = f + len(v)
        second[second == len(v) + 11] = 30 * 22
        parts = np.vstack((v, v + [3.15, 0.48, 0.0]))
        triangles = np.vstack((f, second))
        labels = np.r_[np.full(len(f), 7, np.uint32), np.full(len(f), 11, np.uint32)]
        result, _ = self._review(parts, triangles, labels)
        self.assertEqual(result, {"extensions": [], "seams": []})

    def test_bounded_search_returns_no_incomplete_extension(self):
        v, f, _ = _tube(attach=True)
        labels = np.where(v[f].mean(axis=1)[:, 0] < 0.21, 11, 7).astype(np.uint32)
        with patch("cym_tube_geometry._MAX_TRACE_VISITS", 6_000):
            results, diagnostic = self._review(v, f, labels)
        self.assertEqual(results, {"extensions": [], "seams": []})
        self.assertEqual(diagnostic["status"], "trace_face_budget")
        self.assertLessEqual(diagnostic["traceFaceVisits"], 6_000)


if __name__ == "__main__":
    unittest.main()
