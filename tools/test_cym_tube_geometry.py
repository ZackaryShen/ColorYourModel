"""Exercise parent-scoped finite tubes and contradictory native shell geometry."""

import json
import unittest
from unittest.mock import patch

import numpy as np
from cym_patch import native_manifold_edges
from cym_tube_geometry import propose_tube_candidates
from scipy.spatial.transform import Rotation


def _tube(radius=0.24, length=3.15, *, bend=0.0, path_count=31, around=22, attach=False):
    arc = np.linspace(0.0, length, path_count)
    if bend:
        extent = length / bend
        heading = arc / extent
        centers = np.column_stack(
            (extent * np.sin(heading), np.zeros_like(arc), extent * (1.0 - np.cos(heading)))
        )
    else:
        heading = np.zeros_like(arc)
        centers = np.column_stack((arc, np.zeros_like(arc), np.zeros_like(arc)))
    span = np.column_stack((-np.sin(heading), np.zeros_like(arc), np.cos(heading)))
    minor = np.arange(around) * 2 * np.pi / around
    vertices = (
        centers[:, None]
        + radius * (np.cos(minor)[None, :, None] * [0, 1.0, 0] + np.sin(minor)[None, :, None] * span[:, None])
    ).reshape(-1, 3)
    ids = np.arange(len(vertices)).reshape(path_count, around)
    a, b = ids[:-1], np.roll(ids[:-1], -1, axis=1)
    c, d = np.roll(ids[1:], -1, axis=1), ids[1:]
    sides = np.stack((a, c, b, a, d, c), axis=-1).reshape(-1, 3)
    end = len(vertices)
    vertices = np.vstack((vertices, centers[-1]))
    cap_right = np.column_stack((np.full(around, end), np.roll(ids[-1], -1), ids[-1]))
    if not attach:
        cap_left = np.column_stack((np.full(around, end + 1), ids[0], np.roll(ids[0], -1)))
        vertices = np.vstack((vertices, centers[0]))
        return vertices, np.vstack((sides, cap_right, cap_left)), len(sides)
    outer = 5 * radius
    scale = outer / np.maximum(abs(np.cos(minor)), abs(np.sin(minor)))
    edge = np.column_stack((np.zeros(around), scale * np.cos(minor), scale * np.sin(minor)))
    top = np.arange(len(vertices), len(vertices) + around)
    bottom = top + around
    center = len(vertices) + 2 * around
    vertices = np.vstack((vertices, edge, edge - [[0.52 * radius, 0.0, 0.0]], [-0.52 * radius, 0.0, 0.0]))
    nxt = lambda row: np.roll(row, -1)
    inner = ids[0]
    plate_top = np.stack((inner, nxt(inner), nxt(top), inner, nxt(top), top), axis=-1).reshape(-1, 3)
    skirt = np.stack((top, nxt(top), nxt(bottom), top, nxt(bottom), bottom), axis=-1).reshape(-1, 3)
    end = np.column_stack((np.full(around, center), bottom, nxt(bottom)))
    return vertices, np.vstack((sides, cap_right, plate_top, skirt, end)), len(sides)


def _subdivide(vertices, faces):
    edges = np.stack((faces, np.roll(faces, -1, axis=1)), axis=-1).reshape(-1, 2)
    pairs, inverse = np.unique(np.sort(edges, axis=1), axis=0, return_inverse=True)
    a, b, c = faces.T
    x, y, z = (len(vertices) + inverse.reshape(-1, 3)).T
    children = np.stack((a, x, z, x, b, y, y, c, z, x, y, z), axis=1).reshape(-1, 3)
    return np.vstack((vertices, vertices[pairs].mean(axis=1))), children, np.repeat(np.arange(len(faces)), 4)


def _iou(vertices, faces, first, second):
    triangles = vertices[faces]
    area = np.linalg.norm(
        np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]), axis=1
    )
    return float(area[np.intersect1d(first, second)].sum() / area[np.union1d(first, second)].sum())


def _annular_wheel(around=30, bands=9):
    h = np.linspace(-0.30, 0.30, bands)
    theta = np.arange(around) * 2 * np.pi / around
    xx = np.broadcast_to(h[:, None], (bands, around))
    radius = 1.05 - 0.10 * (2 * xx) ** 2
    bore = np.full_like(radius, 0.12)
    points = [
        np.stack((xx, r * np.cos(theta), r * np.sin(theta)), axis=-1).reshape(-1, 3) for r in (radius, bore)
    ]
    indexed = np.arange(2 * bands * around).reshape(2, bands, around)
    walls = []
    for i, rows in enumerate(indexed):
        a, b = rows[:-1], np.roll(rows[:-1], -1, axis=1)
        c, d = np.roll(rows[1:], -1, axis=1), rows[1:]
        ribbon = np.stack((a, c, b, a, d, c), axis=-1).reshape(-1, 3)
        walls.append(ribbon if i == 0 else ribbon[:, [0, 2, 1]])
    for end in (0, -1):
        outer, inner = indexed[:, end, :]
        a, b = outer, np.roll(outer, -1)
        c, d = np.roll(inner, -1), inner
        flange = np.stack((a, b, c, a, c, d), axis=-1).reshape(-1, 3)
        walls.append(flange if end == 0 else flange[:, [0, 2, 1]])
    return np.vstack(points), np.vstack(walls)


class TubeGeometryTests(unittest.TestCase):
    def _candidates(self, vertices, faces, labels=None, parent=7):
        if labels is None:
            labels = np.full(len(faces), parent, dtype=np.uint32)
        v_before, f_before, l_before = [arr.copy() for arr in (vertices, faces, labels)]
        selected, report = propose_tube_candidates(vertices, faces, labels, parent=parent)
        np.testing.assert_array_equal(vertices, v_before)
        np.testing.assert_array_equal(faces, f_before)
        np.testing.assert_array_equal(labels, l_before)
        json.dumps([report, *[facts for _, facts in selected]], allow_nan=False)
        for ids, facts in selected:
            self.assertEqual(ids.dtype, np.uint32)
            self.assertTrue(np.all(np.diff(ids) > 0))
            self.assertTrue(np.all(labels[ids] == parent))
            self.assertIn(facts["representativeFace"], ids)
            point = vertices[faces[facts["representativeFace"]]].mean(axis=0)
            np.testing.assert_allclose(facts["centerWorld"], point)
            self.assertAlmostEqual(np.linalg.norm(facts["normalWorld"]), 1.0)
            self.assertGreaterEqual(facts["profileCoverage"], 0.83)
            self.assertGreaterEqual(len(facts["stations"]), 6)
        return selected, report

    def test_finite_circular_wall_and_id_survive_pose_and_winding(self):
        v, f, wall = _tube()
        rotate = Rotation.from_rotvec([0.79, -0.23, 0.47])
        choices = ((v, f), (rotate.apply(v) * 1.49 + [3.0, -4.0, 8.0], f), (v, f[:, [0, 2, 1]]))
        signature = []
        for vertices, faces in choices:
            proposals, _ = self._candidates(vertices, faces)
            self.assertEqual(len(proposals), 1)
            ids, facts = proposals[0]
            self.assertEqual(facts["method"], "tube_wall")
            np.testing.assert_array_equal(ids, np.arange(wall))
            signature.append(facts["candidateId"])
            width = np.median([t["radius"] for t in facts["stations"]])
            self.assertAlmostEqual(width / (1.49 if vertices is choices[1][0] else 1.0), 0.24, delta=0.012)
            pose_axis = (
                rotate.apply([1.0, 0.0, 0.0]) if vertices is choices[1][0] else np.array([1.0, 0.0, 0.0])
            )
            self.assertGreater(abs(pose_axis @ facts["axisWorld"]), 0.999)
        self.assertEqual(len(set(signature)), 1)

    def test_bending_wall_survives_rotation_and_local_refinement(self):
        v, f, wall = _tube(bend=np.deg2rad(80.0))
        vv, ff, native = _subdivide(v, f)
        rigid = Rotation.from_rotvec([0.55, 0.13, -0.79]).apply(v) * 0.13 + [0.7, -8.0, 4.0]
        outcomes = []
        for vertices, faces, target in (
            (v, f, np.arange(wall)),
            (rigid, f, np.arange(wall)),
            (vv, ff, np.flatnonzero(native < wall)),
        ):
            proposals, _ = self._candidates(vertices, faces)
            ids, facts = max(proposals, key=lambda pair: _iou(vertices, faces, pair[0], target))
            self.assertEqual(facts["method"], "curved_tube_wall")
            self.assertGreater(_iou(vertices, faces, ids, target), 0.88)
            self.assertGreater(facts["pathTurnDegrees"], 60.0)
            outcomes.append(facts["candidateId"])
        self.assertEqual(outcomes[0], outcomes[1])

    def test_almost_coaxial_shells_and_vertex_weld_stay_separate(self):
        v, f, wall = _tube()
        for attached, shift in ((False, [3.18, 0.074, 0.0]), (True, [3.15, 0.48, 0.0])):
            q = v + shift
            second = f.copy() + len(v)
            if attached:
                # Both tubes share one native vertex and no native edge.
                second[second == len(v) + 11] = (31 - 1) * 22
                np.testing.assert_allclose(q[11], v[(31 - 1) * 22], atol=1.0e-10)
            combined = np.vstack((v, q))
            joined = np.vstack((f, second))
            proposals, _ = self._candidates(combined, joined)
            targets = (np.arange(wall), len(f) + np.arange(wall))
            self.assertEqual(len(proposals), 2)
            for target in targets:
                self.assertGreater(max(_iou(combined, joined, ids, target) for ids, _ in proposals), 0.95)
            self.assertTrue(all((ids < len(f)).all() or (ids >= len(f)).all() for ids, _ in proposals))

    def test_parent_boundary_restricts_masks_and_reports_native_attachments(self):
        v, f, wall = _tube(attach=True)
        labels = np.full(len(f), 7, dtype=np.uint32)
        labels[v[f].mean(axis=1)[:, 0] < 0.7] = 11
        planned = np.flatnonzero((np.arange(len(f)) < wall) & (labels == 7))
        proposed, _ = self._candidates(v, f, labels)
        ids, facts = next((ids, r) for ids, r in proposed if r["neighborEvidence"])
        self.assertGreater(_iou(v, f, ids, planned), 0.95)
        neighbor = facts["neighborEvidence"][0]
        self.assertEqual(neighbor["parent"], 11)
        self.assertLess(neighbor["representativeFace"], wall)
        self.assertGreater(neighbor["ringsTouchingParent"], 1)
        self.assertGreater(neighbor["faces"], 1)

    def test_third_incidence_cannot_fuse_an_adjacent_surface(self):
        v, f, wall = _tube()
        edge = f[len(f) // 2, :2]
        vertex = 0.5 * (v[edge[0]] + v[edge[1]]) + [0.0, 0.8, -0.3]
        vertices = np.vstack((v, vertex))
        faces = np.vstack((f, [edge[1], edge[0], len(v)]))
        found, _ = self._candidates(vertices, faces)
        self.assertGreater(max(_iou(vertices, faces, ids, np.arange(wall)) for ids, _ in found), 0.95)
        self.assertTrue(all(len(f) not in ids for ids, _ in found))

    def test_wheel_with_bore_and_square_prism_do_not_supply_a_tube(self):
        wheel, faces = _annular_wheel()
        self.assertEqual(2 * len(native_manifold_edges(faces)[0]), 3 * len(faces))
        self.assertFalse(self._candidates(wheel, faces)[0])
        # Give the long, narrow bore its own label; its wall faces the hole,
        # so it must still fail the exterior tube criterion.
        labels = np.zeros(len(faces), dtype=np.uint32)
        wall_count = 2 * (9 - 1) * 30
        labels[wall_count : 2 * wall_count] = 7
        self.assertFalse(self._candidates(wheel, faces, labels)[0])
        square, indices, _ = _tube(around=4, path_count=42)
        self.assertFalse(self._candidates(square, indices)[0])

    def test_budget_and_large_unrelated_part_preserve_small_parent(self):
        v, f, wall = _tube(path_count=16)
        filler = np.broadcast_to([len(v), len(v) + 1, len(v) + 2], (150_007, 3))
        vertices = np.vstack((v, [[9.0, 0.0, 0.0], [8.0, 1.0, 0.0], [8.0, 0.0, 1.0]]))
        faces = np.vstack((f, filler))
        labels = np.r_[np.full(len(f), 7, dtype=np.uint32), np.full(len(filler), 91, dtype=np.uint32)]
        proposed, report = self._candidates(vertices, faces, labels)
        self.assertEqual(report["status"], "ok")
        self.assertGreater(_iou(vertices, faces, proposed[0][0], np.arange(wall)), 0.95)
        self.assertLess(report["traceFaceVisits"], 200_000)
        with patch("cym_tube_geometry._MAX_TRACE_VISITS", 10_000):
            result, limits = self._candidates(v, f)
        self.assertFalse(result)
        self.assertEqual(limits["status"], "trace_face_budget")
        self.assertLessEqual(limits["traceFaceVisits"], 10_000)

    def test_oversized_same_parent_shells_do_not_hide_a_finite_tube(self):
        v, f, wall = _tube(path_count=16)
        x, y = np.meshgrid(np.linspace(0.0, 6.0, 112), np.linspace(0.0, 6.0, 112))
        sheet = np.column_stack((x.ravel(), y.ravel(), np.zeros(x.size)))
        nodes = np.arange(len(sheet)).reshape(x.shape)
        a, b, c, d = nodes[:-1, :-1], nodes[:-1, 1:], nodes[1:, 1:], nodes[1:, :-1]
        triangle = np.stack((a, b, c, a, c, d), axis=-1).reshape(-1, 3)
        vertices, faces = [v], [f]
        for i in range(4):
            faces.append(triangle + len(v) + i * len(sheet))
            vertices.append(sheet + [0.0, 0.0, float(i + 2)])
        vertices, faces = np.vstack(vertices), np.vstack(faces)
        proposed, diag = self._candidates(vertices, faces)
        self.assertEqual(diag["skippedLargeShells"], 4)
        self.assertGreater(_iou(vertices, faces, proposed[0][0], np.arange(wall)), 0.95)

    def test_input_validation_and_absent_parent(self):
        v, f, _ = _tube()
        labels = np.zeros(len(f), dtype=np.uint32)
        with self.assertRaises(ValueError):
            propose_tube_candidates(v, f, labels[:-1], parent=0)
        with self.assertRaises(ValueError):
            propose_tube_candidates(v, f, labels, parent=True)
        self.assertEqual(propose_tube_candidates(v, f, labels, parent=4)[1]["status"], "parent_empty")


if __name__ == "__main__":
    unittest.main()
