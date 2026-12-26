"""Native threading and unfiltered visual proof for advisory ring pairs."""

import unittest
from unittest.mock import patch

import numpy as np
from cym_interlock import propose_interlock_evidence
from scipy.spatial.transform import Rotation
from test_cym_staggered_pieces import _controls


def _torus(center=(0.0, 0.0, 0.0), *, angle=0.0, radius=1.0, tube=0.17, remove=False, samples=24):
    cross_samples = 6
    t = np.arange(samples) * (2.0 * np.pi / samples)
    r = np.arange(cross_samples) * (2.0 * np.pi / cross_samples)
    d = radius + tube * np.cos(r)
    vertices = np.stack(
        np.broadcast_arrays(
            np.cos(t)[:, None] * d,
            np.sin(t)[:, None] * d,
            tube * np.sin(r),
        ),
        axis=2,
    ).reshape(-1, 3)
    vertices = Rotation.from_rotvec([angle, 0, 0]).apply(vertices) + center
    faces = []
    for i in range(samples):
        for j in range(cross_samples):
            a = i * cross_samples + j
            b = ((i + 1) % samples) * cross_samples + j
            c = ((i + 1) % samples) * cross_samples + (j + 1) % cross_samples
            d = i * cross_samples + (j + 1) % cross_samples
            faces.extend(((a, b, c), (a, c, d)))
    faces = np.asarray(faces, dtype=np.uint32)
    return vertices, faces[1:] if remove else faces


def _join(parts):
    points, triangles, labels = [], [], []
    offset = 0
    for vertices, faces, label in parts:
        points.append(vertices)
        triangles.append(faces + offset)
        labels.append(np.full(len(faces), label, dtype=np.uint32))
        offset += len(vertices)
    return np.vstack(points), np.vstack(triangles), np.concatenate(labels)


class InterlockTests(unittest.TestCase):
    def test_mutual_threading_uses_native_pieces_and_two_visible_directions(self):
        v, f, l = _join([(*_torus(), 7), (*_torus((0.97, 0, 0), angle=np.pi / 2), 7)])
        rows, stats = propose_interlock_evidence(v, f, l)
        self.assertEqual(stats["closedRings"], 2)
        self.assertEqual(stats["linkedPairs"], 1)
        (row,) = rows
        self.assertEqual(row["pieceIds"], [1, 2])
        self.assertEqual(row["faceCounts"], [288, 288])
        self.assertEqual([p["receiverPieceId"] for p in row["cameraEvidence"]], [1, 2])
        self.assertEqual([p["passingPieceId"] for p in row["cameraEvidence"]], [2, 1])
        self.assertTrue(
            all(p["crossingPixels"] >= 8 and p["rimQuadrants"] >= 3 for p in row["cameraEvidence"])
        )
        self.assertGreater(min(row["holeClearanceInTubeRadii"]), 1.0)
        rot = Rotation.from_rotvec([1.17, -0.22, 0.63])
        transformed, _ = propose_interlock_evidence(rot.apply(v) * 0.41 + [3.2, -6, 0.23], f, l, parent=7)
        self.assertEqual([r["pairId"] for r in transformed], [row["pairId"]])
        np.testing.assert_allclose(
            transformed[0]["crossingsWorld"],
            rot.apply(row["crossingsWorld"]) * 0.41 + [3.2, -6, 0.23],
            atol=0.013,
        )

    def test_overlapping_projections_open_loops_and_cross_parent_abstain(self):
        first = (*_torus(), 7)
        cases = [
            (*_torus((0.3, 0.0, 0.6)), 7),
            (*_torus((1.95, 0, 0), angle=np.pi / 2), 7),
            (*_torus((0.97, 0, 0), angle=np.pi / 2, remove=True), 7),
            (*_torus((0.97, 0, 0), angle=np.pi / 2), 8),
        ]
        for second in cases:
            with self.subTest(second=second[0].mean(axis=0), parent=second[-1]):
                rows, stats = propose_interlock_evidence(*_join([first, second]))
                self.assertFalse(rows)
                self.assertEqual(stats["linkedPairs"], 0)

    def test_true_threading_hidden_by_another_parent_does_not_emit_advice(self):
        first = (*_torus(), 7)
        second = (*_torus((0.97, 0.0, 0), angle=np.pi / 2), 7)
        v, f, _ = _controls([[0.5, 0.0, 0.0]], (10, 10, 10))
        rows, stats = propose_interlock_evidence(*_join([first, second, (v, f, 8)]), parent=7)
        self.assertEqual(stats["linkedPairs"], 1)
        self.assertEqual(stats["checkedVisualPairs"], 1)
        self.assertFalse(rows)

    def test_visual_budget_does_not_turn_geometry_into_advice(self):
        mesh = _join([(*_torus(), 7), (*_torus((0.97, 0, 0), angle=np.pi / 2), 7)])
        with patch("cym_interlock._MAX_VISUAL_FACE_VISITS", len(mesh[1])):
            rows, stats = propose_interlock_evidence(*mesh)
        self.assertEqual(stats["linkedPairs"], 1)
        self.assertEqual(stats["visualStatus"], "raster_budget")
        self.assertEqual(stats["visualFaceVisits"], len(mesh[1]))
        self.assertFalse(rows)

    def test_linear_controls_rods_and_third_unlinked_ring_offer_only_local_hint(self):
        rods = _controls([[x, y, 0] for x in range(6) for y in (0, 3)], (0.22, 0.35, 3.2))
        rows, stats = propose_interlock_evidence(*rods)
        self.assertFalse(rows)
        self.assertEqual(stats["closedRings"], 0)
        parts = [
            (*_torus(), 7),
            (*_torus((0.95, 0, 0), angle=np.pi / 2), 7),
            (*_torus((4.5, 0, 0)), 7),
        ]
        rows, stats = propose_interlock_evidence(*_join(parts), parent=7)
        self.assertEqual(stats["closedRings"], 3)
        self.assertEqual([r["pieceIds"] for r in rows], [[1, 2]])
