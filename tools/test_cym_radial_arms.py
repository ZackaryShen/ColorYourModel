"""Native radial-arm proposals need distinct tips, folded roots, and real seams."""

import unittest
from unittest.mock import patch

import numpy as np
from cym_patch import native_manifold_edges
from cym_radial_arms import RADIAL_ARMS, propose_radial_arms
from scipy.spatial.transform import Rotation


def _brace_fixture(n, *, thickness=0.075, lift=0.125, close=True, missing=False, phase_error=False):
    angle = 2 * np.pi * np.arange(n) / n
    hinge = angle - np.pi / n
    upper = np.c_[0.16 * np.cos(hinge), 0.16 * np.sin(hinge), np.full(n, lift)]
    lower = np.c_[0.24 * np.cos(hinge), 0.24 * np.sin(hinge), np.full(n, lift - thickness)]
    vertices = np.vstack((upper, lower)).tolist()
    faces, owners, arms = [], [], []
    for i, phase in enumerate(angle):
        if missing and i == 1:
            continue
        if phase_error and i == 1:
            phase -= 0.30 * (2 * np.pi / n)
        width = 0.085 * (2 * np.pi / n)
        tip = [(0.86 * np.cos(k), 0.86 * np.sin(k), 0.0) for k in (phase - width, phase + width)]
        t = len(vertices)
        vertices.extend(tip + [(x, y, -thickness) for x, y, _ in tip])
        j = (i + 1) % n
        piece = [
            [i, t, t + 1],
            [i, t + 1, j],
            [i + n, t + 3, t + 2],
            [i + n, j + n, t + 3],
            [i, i + n, t + 2],
            [i, t + 2, t],
            [j, t + 1, t + 3],
            [j, t + 3, j + n],
        ]
        if close:
            piece.extend([[t + 1, t, t + 2], [t + 1, t + 2, t + 3]])
        arms.append(np.arange(len(faces), len(faces) + len(piece)))
        faces.extend(piece)
        owners.extend([7] * len(piece))
    if close:
        cap = len(vertices)
        vertices.extend([[0.0, 0.0, lift], [0.0, 0.0, lift - thickness]])
        for i in range(n):
            j = (i + 1) % n
            faces.extend([[i, j, cap], [j + n, i + n, cap + 1]])
            owners.extend([8, 8])
    return np.array(vertices), np.array(faces, np.uint32), np.array(owners, np.uint32), arms


def _membership(row):
    return {tuple(ids) for ids, _ in row["members"]}


class RadialArmTests(unittest.TestCase):
    def test_seven_eight_and_ten_connected_arms_preserve_original_mesh(self):
        for count, thickness in ((7, 0.075), (8, 0.006), (10, 0.11)):
            with self.subTest(count=count, thickness=thickness):
                v, f, l, arms = _brace_fixture(count, thickness=thickness, lift=0.16)
                links, _ = native_manifold_edges(f)
                self.assertEqual(2 * len(links), 3 * len(f))
                rows, _ = propose_radial_arms(v, f, l, camera_hints=False)
                (row,) = rows
                self.assertEqual(row["arrangement"], RADIAL_ARMS)
                self.assertEqual(row["parent"], 7)
                self.assertEqual(row["radialArmEvidence"]["tipCount"], count)
                self.assertEqual(row["radialArmEvidence"]["proximalFoldEdges"], count)
                self.assertAlmostEqual(row["radialArmEvidence"]["pitchDegrees"], 360 / count)
                self.assertEqual(_membership(row), set(map(tuple, arms)))
                self.assertEqual([facts["rank"] for _, facts in row["members"]], list(range(1, count + 1)))
                self.assertTrue(all(ids.dtype == np.uint32 for ids, _ in row["members"]))
                scoped, _ = propose_radial_arms(v, f, l, parent=7, camera_hints=False)
                self.assertEqual(scoped[0]["rowId"], row["rowId"])

    def test_rotation_extreme_scale_and_permuted_vertices_keep_native_order(self):
        v, f, labels, _ = _brace_fixture(7, lift=0.16)
        (reference,) = propose_radial_arms(v, f, labels, camera_hints=False)[0]
        order = np.random.default_rng(71).permutation(len(v))
        rotation = Rotation.from_rotvec([0.44, -1.05, 0.83])
        for scale in (0.001, 1000.0):
            with self.subTest(scale=scale):
                moved = rotation.apply(v[order] * scale) + [0.8, -0.5, 0.01]
                result, _ = propose_radial_arms(moved, np.argsort(order)[f], labels, camera_hints=False)
                self.assertEqual(result[0]["rowId"], reference["rowId"])
                self.assertEqual(_membership(result[0]), _membership(reference))

    def test_reject_planar_decorative_star_irregular_and_incomplete_arms(self):
        for kwargs in (
            {"lift": 0.0},
            {"missing": True, "close": False},
            {"phase_error": True},
        ):
            with self.subTest(kwargs=kwargs):
                v, f, labels, _ = _brace_fixture(8, **kwargs)
                self.assertEqual(propose_radial_arms(v, f, labels, camera_hints=False)[0], [])

    def test_closed_hub_without_an_existing_parent_boundary_cannot_be_removed(self):
        v, f, labels, _ = _brace_fixture(8)
        self.assertFalse(propose_radial_arms(v, f, np.ones_like(labels), camera_hints=False)[0])

    def test_third_incidence_outside_parent_invalidates_a_local_root_fold(self):
        v, f, l, arms = _brace_fixture(8)
        owners = np.full(len(f), -1)
        for i, ids in enumerate(arms):
            owners[ids] = i
        a, b = native_manifold_edges(f)
        seam = (l[a // 3] == 7) & (l[b // 3] == 7) & (owners[a // 3] != owners[b // 3])
        slot = int(a[seam][0])
        x, y = f.ravel()[slot], f[:, [1, 2, 0]].ravel()[slot]
        verts = np.vstack((v, [0.1, 0.1, 0.55]))
        faces = np.vstack((f, [x, y, len(v)]))
        labels = np.r_[l, 9].astype(np.uint32)
        self.assertFalse(propose_radial_arms(verts, faces, labels, parent=7, camera_hints=False)[0])

    def test_global_large_scene_discovery_is_budgeted_before_geometry(self):
        v, f, labels, _ = _brace_fixture(8)
        with patch("cym_radial_arms._MAX_GLOBAL_FACES", 50):
            self.assertEqual(propose_radial_arms(v, f, labels)[1]["status"], "native_face_budget")
            self.assertEqual(len(propose_radial_arms(v, f, labels, parent=7, camera_hints=False)[0]), 1)


if __name__ == "__main__":
    unittest.main()
