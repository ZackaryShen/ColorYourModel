"""Native row context is optional, budgeted, and independent of label names."""

import json
import unittest
from unittest.mock import patch

import numpy as np
from cym_piece_rows import propose_piece_rows
from cym_row_context import row_context
from scipy.spatial.transform import Rotation
from test_cym_piece_rows import _box, _join


def _welded_sections():
    levels = [0.0]
    for i in range(4):
        levels.append(i + 0.97)
        if i < 3:
            levels.append(i + 1.03)
    corners = ((-0.06, -0.34), (0.06, -0.34), (0.06, 0.34), (-0.06, 0.34))
    vertices = np.asarray([(x, y, z) for z in levels for x, y in corners])
    faces, labels = [], []
    for band in range(len(levels) - 1):
        for i in range(4):
            a, b = band * 4 + i, band * 4 + (i + 1) % 4
            faces.extend(((a, b, b + 4), (a, b + 4, a + 4)))
            labels.extend([7 if band % 2 == 0 else 8] * 2)
    last = (len(levels) - 1) * 4
    faces.extend(((0, 2, 1), (0, 3, 2), (last, last + 1, last + 2), (last, last + 2, last + 3)))
    labels.extend([8] * 4)
    return vertices, np.asarray(faces, np.uint32), np.asarray(labels, np.uint32)


def _slats(full_backing):
    sample = [(*_box([x, 0.0, 0.0], [0.48, 4.0, 0.16]), 7) for x in np.arange(8) - 3.5]
    if full_backing:
        sample.append((*_box([0.0, 0.0, -0.24], [8.2, 4.2, 0.33]), 8))
    else:
        for sign in (-1, 1):
            sample.append((*_box([0.0, sign * 1.93, -0.19], [8.2, 0.35, 0.24]), 8))
    return _join(sample)


def _keys():
    return _join([(*_box([i, 0.0, 0.0], [0.63, 0.56, 0.27]), 9) for i in range(7)])


class RowContextTests(unittest.TestCase):
    def _evaluate(self, mesh, label):
        rows, _ = propose_piece_rows(*mesh, parent=label, camera_hints=False)
        self.assertEqual(len(rows), 1)
        result = row_context(*mesh, rows)
        self.assertEqual(list(result), [rows[0]["rowId"]])
        report = result[rows[0]["rowId"]]
        json.dumps(report, allow_nan=False)
        return report

    def test_indexed_end_joints_preserve_a_segmented_axial_structure(self):
        mesh = _welded_sections()
        report = self._evaluate(mesh, 7)
        self.assertEqual(report["assessment"], "structural_continuation")
        self.assertEqual(report["evidence"]["wholeIndexedIslands"], 0)
        self.assertEqual(report["evidence"]["exactTwoEndJoinFraction"], 1.0)
        self.assertGreater(report["evidence"]["medianRowOccupancy"], 0.90)

    def test_shared_backing_and_two_end_support_are_different_evidence(self):
        panel = self._evaluate(_slats(full_backing=True), 7)
        rail = self._evaluate(_slats(full_backing=False), 7)
        self.assertEqual(panel["assessment"], "common_support")
        self.assertEqual(panel["evidence"]["commonSupportFraction"], 1.0)
        self.assertGreaterEqual(panel["evidence"]["supportedLength"], 0.875)
        self.assertEqual(rail["assessment"], "undetermined")
        self.assertLess(rail["evidence"]["supportedLength"], 0.50)

    def test_compact_selections_and_graduated_series_stay_individually_available(self):
        keys = self._evaluate(_keys(), 9)
        self.assertEqual(keys["assessment"], "independent_candidates")
        self.assertEqual(keys["reason"], "compact_spaced_members_without_end_attachment")
        positions = np.cumsum([0.0, 0.72, 0.80, 0.91, 1.05, 1.20, 1.37])
        frets = _join(
            [(*_box([x, 0.0, 0.0], [0.16, 2.60 - i * 0.12, 0.20]), 10) for i, x in enumerate(positions)]
        )
        profile = self._evaluate(frets, 10)
        self.assertEqual(profile["assessment"], "independent_candidates")
        self.assertEqual(profile["evidence"]["wholeIndexedIslands"], len(positions))
        self.assertEqual(profile["reason"], "progressively_spaced_transverse_members")

    def test_advice_is_invariant_to_pose_scale_and_label_number_and_keeps_inputs(self):
        v, f, labels = _slats(full_backing=True)
        original = tuple(array.copy() for array in (v, f, labels))
        initial = self._evaluate((v, f, labels), 7)
        changed = Rotation.from_rotvec([0.30, -0.28, 0.13]).apply(v) * 2.35 + [0.1, 0.3, -0.8]
        second = self._evaluate((changed, f, labels + 80), 87)
        self.assertEqual(initial["assessment"], "common_support")
        self.assertEqual(second["assessment"], initial["assessment"])
        for old, live in zip(original, (v, f, labels), strict=True):
            np.testing.assert_array_equal(old, live)

    def test_contact_budget_abstains_and_does_not_mask_exact_structure(self):
        with patch("cym_row_context._MAX_DISTANCE_PAIRS", 1):
            report = self._evaluate(_slats(full_backing=True), 7)
            self.assertEqual(report["assessment"], "undetermined")
            self.assertEqual(report["reason"], "contact_budget_or_incomplete_support")
            self.assertEqual(self._evaluate(_welded_sections(), 7)["assessment"], "structural_continuation")
        with patch("cym_row_context._MAX_ROW_FACE_VISITS", 1):
            self.assertEqual(self._evaluate(_welded_sections(), 7)["reason"], "row_geometry_budget")

    def test_stale_member_parent_abstains(self):
        mesh = _keys()
        rows, _ = propose_piece_rows(*mesh, parent=9, camera_hints=False)
        labels = mesh[2].copy()
        labels[rows[0]["members"][0][0]] = 8
        result = row_context(mesh[0], mesh[1], labels, rows)[rows[0]["rowId"]]
        self.assertEqual(result["reason"], "invalid_or_stale_row")


if __name__ == "__main__":
    unittest.main()
