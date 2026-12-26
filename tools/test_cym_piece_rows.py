"""Ordered native pieces must agree with island review and survive shape controls."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from cym_island_review import _pieces
from cym_piece_rows import _islands, propose_piece_rows
from cym_regions import Regions
from scipy.spatial.transform import Rotation


def _box(center, span):
    corners = np.array(
        [[x, y, z] for z in (-1.0, 1.0) for x, y in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0))]
    )
    sides = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7]]
    for i in range(4):
        other = (i + 1) % 4
        sides.extend(([i, other, other + 4], [i, other + 4, i + 4]))
    return corners * np.asarray(span) * 0.5 + center, np.asarray(sides, dtype=np.uint32)


def _disk(center, radius=0.52, height=0.17):
    count = 20
    angles = np.arange(count) * (2 * np.pi / count)
    points = np.column_stack(
        (radius * np.cos(angles), radius * np.sin(angles), np.full(count, -height * 0.5))
    )
    v = (
        np.vstack((points, points + [0.0, 0.0, height], [0.0, 0.0, -0.5 * height], [0.0, 0.0, 0.5 * height]))
        + center
    )
    f = []
    for i in range(count):
        j = (i + 1) % count
        f.extend(
            (
                [i, j, j + count],
                [i, j + count, i + count],
                [2 * count, j, i],
                [2 * count + 1, i + count, j + count],
            )
        )
    return v, np.asarray(f, dtype=np.uint32)


def _join(parts):
    blocks, triangles, labels = [], [], []
    offset = 0
    for v, f, parent in parts:
        blocks.append(v)
        triangles.append(f + offset)
        labels.append(np.full(len(f), parent, dtype=np.uint32))
        offset += len(v)
    return np.vstack(blocks), np.vstack(triangles), np.concatenate(labels)


class PieceRowTests(unittest.TestCase):
    def _check(self, v, f, l, **kwargs):
        old = [x.copy() for x in (v, f, l)]
        rows, stats = propose_piece_rows(v, f, l, **kwargs)
        for a, b in zip(old, (v, f, l), strict=True):
            np.testing.assert_array_equal(a, b)
        reports = [dict(r, members=[p for _, p in r["members"]]) for r in rows]
        json.dumps([stats, reports], allow_nan=False)
        return rows, stats

    def test_graduated_row_uses_the_island_table_ids_including_degenerate_pieces(self):
        positions = np.cumsum([0.0, 0.83, 0.95, 1.04, 1.2, 1.35, 1.52])
        bars = []
        order = [2, 0, 6, 3, 1, 5, 4]
        # The ignored degenerate piece still reserves island-table ID 1.
        bars.append(
            (np.array([[-1.0, 0.0, 0.0], [-2.0, 0.0, 0.0], [-3.0, 0.0, 0.0]]), np.array([[0, 1, 2]]), 7)
        )
        for i in order:
            bars.append((*_box([positions[i], 0.0, 0.0], [0.16, 2.6 - 0.12 * i, 0.21]), 7))
        v, f, l = _join(bars)
        found, _ = self._check(v, f, l, parent=7)
        self.assertEqual(len(found), 1)
        sequence = found[0]
        self.assertEqual(sequence["spacing"], "graduated")
        self.assertEqual(len(sequence["members"]), 7)
        self.assertNotIn(1, [m["pieceId"] for _, m in sequence["members"]])
        scene = SimpleNamespace(f=f, names={7: "Current part"}, regions=Regions(v, f, l))
        overlay, _, _, _ = _pieces(scene, 7)
        for ids, member in sequence["members"]:
            np.testing.assert_array_equal(ids, np.flatnonzero(overlay == member["pieceId"]))
        x = np.array([row["centerWorld"][0] for _, row in sequence["members"]])
        self.assertTrue(np.all(np.diff(x) > 0) or np.all(np.diff(x) < 0))
        rotated = Rotation.from_rotvec([0.78, -0.35, 0.22]).apply(v) * 0.14 + [36.0, -14.0, 21.0]
        transformed, _ = self._check(rotated, f, l, parent=7)
        self.assertEqual(transformed[0]["rowId"], sequence["rowId"])

    def test_long_members_use_common_cross_sections_instead_of_center_drift(self):
        parts = []
        for i, along in enumerate((-0.9, 0.79, -0.6, 0.46, -0.82, 0.73)):
            points, faces = _box([0.0, 0.0, 0.0], [0.08, 8.0 + 0.15 * i, 0.11])
            angle = np.deg2rad(0.24 * (i - 2.5))
            points = Rotation.from_rotvec([0.0, 0.0, angle]).apply(points) + [0.32 * i, along, 0.0]
            parts.append((points, faces, 23))
        v, f, l = _join(parts)
        result, _ = self._check(v, f, l)
        self.assertEqual(len(result), 1)
        row = result[0]
        self.assertEqual(len(row["members"]), 6)
        self.assertEqual(row["evidence"], "shared_sections")
        self.assertGreater(abs(np.asarray(row["axisWorld"]) @ [1.0, 0.0, 0.0]), 0.99)
        self.assertEqual(len(row["cameraHints"]), 2)
        self.assertEqual(row["cameraEvidence"]["membersSeenTwice"], 6)

    def test_parallel_arrays_can_represent_two_short_rows(self):
        v, f, l = _join(
            [(*_box([x, y, 0.0], [0.70, 0.67, 0.82]), 1) for y in (-1.55, 1.55) for x in (0.0, 1.9, 3.8)]
        )
        rows, _ = self._check(v, f, l)
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["arrangement"] for r in rows], ["parallel_array"] * 2)
        self.assertEqual([len(r["members"]) for r in rows], [3, 3])
        self.assertEqual(len({r["arrayId"] for r in rows}), 1)
        self.assertGreater(abs(np.asarray(rows[0]["axisWorld"]) @ rows[1]["axisWorld"]), 0.999)

    def test_thin_coaxial_layers_and_circular_fasteners_are_rejected(self):
        parts = [(*_disk([2.0 * x, 0.0, z]), part) for x in range(4) for z, part in ((0.0, 5), (0.19, 6))]
        v, f, l = _join(parts)
        rows, stats = self._check(v, f, l)
        self.assertFalse(rows)
        self.assertEqual(stats["excludedLayers"], 8)
        for count in (7, 12):
            t = np.arange(count) * (2 * np.pi / count)
            v, f, l = _join([(*_disk([3.0 * np.cos(q), 3.0 * np.sin(q), 0.0]), 9) for q in t])
            self.assertFalse(self._check(v, f, l)[0])

    def test_scattered_similar_parts_do_not_make_a_row(self):
        positions = (
            (0.0, 0.0, 0.0),
            (1.0, 1.0, 0.0),
            (2.0, 2.0, 0.0),
            (0.0, 2.1, 0.8),
            (3.0, 0.2, -0.7),
            (0.3, 3.0, 1.4),
            (3.2, 2.0, -0.3),
        )
        vertices, faces, labels = _join([(*_box(p, [0.22, 0.22, 0.32]), 1) for p in positions])
        self.assertFalse(self._check(vertices, faces, labels)[0])

    def test_all_parents_share_one_native_connectivity_pass(self):
        side = [
            (*_box([float(i), 0.0, 0.0], [0.22, 1.1, 0.24]), parent) for parent in (2, 8) for i in range(5)
        ]
        v, f, l = _join(side)
        with patch("cym_piece_rows._islands", wraps=_islands) as counted:
            all_rows, status = self._check(v, f, l)
        counted.assert_called_once()
        self.assertEqual(status["analyzedFaces"], len(f))
        selected, _ = self._check(v, f, l, parent=8)
        self.assertEqual([r["rowId"] for r in selected], [r["rowId"] for r in all_rows if r["parent"] == 8])

    def test_occluded_pieces_keep_geometry_but_have_no_visibility_claim(self):
        items = [(*_box([float(i), 0.0, 0.0], [0.22, 1.1, 0.24]), 7) for i in range(5)]
        # A closed surrounding mesh hides the entire arrangement.
        items.append((*_box([2.0, 0.0, 0.0], [9.0, 8.0, 7.0]), 11))
        v, f, l = _join(items)
        rows, _ = self._check(v, f, l)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["cameraEvidence"]["status"], "insufficient_views")

    def test_nonmanifold_native_edges_match_the_existing_island_table(self):
        v, f, l = _join([(*_box([float(i), 0.0, 0.0], [0.22, 1.1, 0.24]), 7) for i in range(5)])
        # A third edge incidence from a foreign label is a topology barrier.
        edge = f[0, :2]
        v = np.vstack((v, np.mean(v[edge], axis=0) + [0.04, 0.0, 0.12]))
        f = np.vstack((f, [edge[1], edge[0], len(v) - 1]))
        l = np.r_[l, np.uint32(9)]
        rows, _ = self._check(v, f, l, parent=7)
        scene = SimpleNamespace(f=f, names={7: "Part"}, regions=Regions(v, f, l))
        overlay, _, _, _ = _pieces(scene, 7)
        self.assertEqual(len(rows), 1)
        for indices, evidence in rows[0]["members"]:
            self.assertNotIn(len(f) - 1, indices)
            np.testing.assert_array_equal(indices, np.flatnonzero(overlay == evidence["pieceId"]))

    def test_alignment_budget_abstains_on_unverified_rows(self):
        v, f, l = _join([(*_box([float(i), 0.0, 0.0], [0.2, 0.8, 0.2]), 4) for i in range(10)])
        with patch("cym_piece_rows._MAX_ALIGNMENT_VISITS", 5):
            selected, diagnostics = self._check(v, f, l)
        self.assertEqual(selected, [])
        self.assertEqual(diagnostics["status"], "alignment_budget")
        self.assertLessEqual(diagnostics["alignmentVisits"], 5)


if __name__ == "__main__":
    unittest.main()
