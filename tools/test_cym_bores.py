"""Verify through-hole candidates without model names or saved masks."""

import unittest
from unittest.mock import patch

import numpy as np
from cym_bores import inspect_bore
from scipy.spatial.transform import Rotation


def _sleeve(kind, rotate=False):
    width = 43
    if kind == "slot":
        a = np.linspace(0.52, 2 * np.pi - 0.52, width)
        next_at = [(i, i + 1) for i in range(width - 1)]
    else:
        a = np.linspace(0, 2 * np.pi, width, endpoint=False)
        next_at = [(i, (i + 1) % width) for i in range(width)]
    vertices = []
    faces = []

    def ring(z, outer=False):
        start = len(vertices)
        r = 3.7 if outer else 1.4 + 0.19 * np.cos(3 * a) + 0.13 * np.sin(5 * a)
        ox = 0 if outer else 0.07 * np.sin(z)
        oy = 0 if outer else 0.09 * np.cos(z * 0.8)
        vertices.extend(zip(np.cos(a) * r + ox, np.sin(a) * r * 0.74 + oy, np.full(width, z)))
        return np.arange(start, start + width)

    def quad(a, b, c, d):
        faces.extend(((a, b, c), (a, c, d)))

    def cap(ring_ids, z, upward):
        anchor = len(vertices)
        vertices.append((0.0, 0.0, z))
        for i, j in next_at:
            a, b = ring_ids[i], ring_ids[j]
            faces.append((a, b, anchor) if upward else (b, a, anchor))

    bottom, top = -2.0, 2.0
    outer = ring(bottom, True), ring(top, True)
    inner_levels = (
        [-1.13, -0.84, -0.3, 0.113, 0.115, 0.42, 0.77, 1.39, top]
        if kind == "blind"
        else [bottom, -1.7, -1.23, -0.88, -0.42, -0.012, 0.113, 0.115, 0.44, 0.78, 1.34, top]
    )
    inner = [ring(z) for z in inner_levels]
    for i, j in next_at:
        quad(outer[0][i], outer[0][j], outer[1][j], outer[1][i])
        quad(outer[1][i], outer[1][j], inner[-1][j], inner[-1][i])
        if kind != "blind":
            quad(outer[0][j], outer[0][i], inner[0][i], inner[0][j])
    if kind == "blind":
        cap(outer[0], bottom, False)
        cap(inner[0], inner_levels[0], True)

    wall_start = len(faces)
    for lower, upper in zip(inner, inner[1:]):
        for i, j in next_at:
            quad(lower[j], lower[i], upper[i], upper[j])
    wall_end = len(faces)
    if kind == "slot":
        for i in (0, width - 1):
            polygon = [outer[0][i], outer[1][i]] + [span[i] for span in reversed(inner)]
            for j in range(1, len(polygon) - 1):
                face = (polygon[0], polygon[j], polygon[j + 1])
                faces.append(face[::-1] if i == 0 else face)

    v = np.asarray(vertices)
    f = np.asarray(faces, np.uint32)
    anchor = np.zeros(3)
    axis = np.array((0.0, 0.0, 1.0))
    if rotate:
        r = Rotation.from_euler("xyz", (27.0, 53.0, 11.0), degrees=True)
        anchor = np.array((81.3, -12.4, 19.8))
        v = r.apply(v) + anchor
        axis = r.apply(axis)
    return v, f, np.arange(wall_start, wall_end, dtype=np.uint32), anchor, axis


def _with_pin(v, f, z0, z1, dx=0.0):
    """Add a closed solid pin with a separate native vertex namespace."""
    corners = ((-0.25, -0.28), (0.25, -0.28), (0.25, 0.28), (-0.25, 0.28))
    insert = [(x + dx, y, z) for z in (z0, z1) for x, y in corners]
    caps = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7)]
    sides = []
    for i in range(4):
        j = (i + 1) % 4
        sides.extend(((i, j, i + 4), (j, j + 4, i + 4)))
    return np.vstack((v, insert)), np.vstack((f, np.asarray(caps + sides, np.uint32) + len(v)))


class BoreInspectionTests(unittest.TestCase):
    def test_irregular_wall_and_thin_triangle_band_keep_exact_native_ids(self):
        v, f, expected, center, axis = _sleeve("through")
        before = f.copy()
        result = inspect_bore(v, f, np.arange(len(f))[::-1], point_world=center, direction_world=axis)
        self.assertEqual(result.report["status"], "verified")
        self.assertEqual(result.report["rayHits"], 0)
        self.assertGreater(result.report["refinedWallFaces"], 0)
        self.assertAlmostEqual(result.report["axialDepth"], 4.0, places=3)
        self.assertEqual(result.face_ids.dtype, np.uint32)
        np.testing.assert_array_equal(result.face_ids, expected)
        np.testing.assert_array_equal(f, before)

    def test_assembly_pin_blocks_the_axis_but_preserves_the_wall(self):
        v, f, expected, center, axis = _sleeve("through")
        leaf = np.arange(len(f))
        vertices, faces = _with_pin(v, f, -0.4, 0.6)
        report = inspect_bore(vertices, faces, leaf, point_world=center, direction_world=axis)
        self.assertEqual(report.report["status"], "verified")
        np.testing.assert_array_equal(report.face_ids, expected)
        assembly = report.report["assemblyRay"]
        self.assertEqual(assembly["status"], "occluded_in_assembly")
        self.assertGreater(assembly["interiorHitFaces"], 0)
        self.assertEqual(assembly["nearMouthHitFaces"], 0)
        self.assertTrue(all(i >= len(leaf) for i in assembly["blockingFaceIds"]))
        # A rim seed scopes the same leaf to its original connected component.
        seeded = inspect_bore(
            vertices, faces, np.arange(len(faces)), seed_face_id=0, point_world=center, direction_world=axis
        )
        self.assertEqual(seeded.report["assemblyRay"], assembly)
        np.testing.assert_array_equal(seeded.face_ids, expected)

    def test_assembly_scan_distinguishes_mouth_uncertainty_and_outside_hits(self):
        v, f, expected, center, axis = _sleeve("through")
        leaf = np.arange(len(f))
        for name, z0, dx, expected_status in (
            ("at_mouth", 2.0, 0.0, "occluded_in_assembly"),
            ("beyond_segment", 2.08, 0.0, "clear"),
            ("off_axis", -0.4, 2.7, "clear"),
        ):
            with self.subTest(name=name):
                vertices, faces = _with_pin(v, f, z0, z0 + 0.5, dx)
                result = inspect_bore(vertices, faces, leaf, point_world=center, direction_world=axis)
                np.testing.assert_array_equal(result.face_ids, expected)
                report = result.report["assemblyRay"]
                self.assertEqual(report["status"], expected_status)
                self.assertEqual(report["interiorHitFaces"], 0)
                if name == "at_mouth":
                    self.assertGreater(report["nearMouthHitFaces"], 0)
                    self.assertGreater(report["firstHitDistance"], report["confirmedAxialRange"][1])
                else:
                    self.assertEqual(report["nearMouthHitFaces"], 0)
                    self.assertIsNone(report["firstHitDistance"])

    def test_assembly_coplanar_face_overlap_is_reported(self):
        v, f, expected, center, axis = _sleeve("through")
        leaf = np.arange(len(f))
        vertices = np.vstack((v, [[-0.5, 0, -0.7], [0.5, 0, -0.7], [0, 0, 0.7]]))
        faces = np.vstack((f, np.arange(len(v), len(v) + 3, dtype=np.uint32)))
        result = inspect_bore(vertices, faces, leaf, point_world=center, direction_world=axis)
        np.testing.assert_array_equal(result.face_ids, expected)
        self.assertEqual(result.report["assemblyRay"]["status"], "occluded_in_assembly")
        self.assertEqual(result.report["assemblyRay"]["blockingFaceIds"], [len(leaf)])

    def test_automatic_search_recovers_rotated_irregular_wall(self):
        v, f, expected, _, _ = _sleeve("through", rotate=True)
        # Native printers can import the same closed shell with reverse winding.
        f = f[:, (0, 2, 1)]
        result = inspect_bore(v, f, np.arange(len(f)), search=True)
        self.assertEqual(result.report["status"], "verified")
        np.testing.assert_array_equal(result.face_ids, expected)
        self.assertGreater(result.report["exteriorCorroborationSections"], 0)
        self.assertEqual(result.report["adjacentRay"]["status"], "corroborated")
        self.assertGreaterEqual(result.report["adjacentRay"]["faceJaccard"], 0.9)

    def test_blind_hole_and_side_slot_fail_different_proofs(self):
        for kind, expected_reason in (("blind", "blocked_ray"), ("slot", "no_persistent_double_contour")):
            for rotation in (False, True):
                with self.subTest(kind=kind, rotation=rotation):
                    v, f, _, center, axis = _sleeve(kind, rotate=rotation)
                    directed = inspect_bore(v, f, np.arange(len(f)), point_world=center, direction_world=axis)
                    self.assertEqual(directed.report["status"], expected_reason)
                    self.assertEqual(len(directed.face_ids), 0)
                    self.assertNotIn("assemblyRay", directed.report)
                    automatic = inspect_bore(v, f, np.arange(len(f)), search=True)
                    self.assertEqual(len(automatic.face_ids), 0)

    def test_an_indexed_defect_outside_the_leaf_blocks_the_affected_wall(self):
        v, f, wall, center, axis = _sleeve("through")
        a, b = f[wall[0], :2]
        extra = (v[a] + v[b]) * 0.5 + np.array([0.01, 0.02, 0.03])
        v = np.vstack((v, extra))
        leaf = np.arange(len(f))
        f = np.vstack((f, np.array([a, b, len(v) - 1], np.uint32)))
        result = inspect_bore(v, f, leaf, point_world=center, direction_world=axis)
        self.assertEqual(result.report["status"], "wall_external_indexed_defect")
        self.assertEqual(len(result.face_ids), 0)

    def test_missing_native_inner_triangle_never_returns_a_partial_wall(self):
        v, f, expected, center, axis = _sleeve("through")
        ids = np.delete(np.arange(len(f)), expected[len(expected) // 2])
        result = inspect_bore(v, f, ids, point_world=center, direction_world=axis)
        self.assertEqual(len(result.face_ids), 0, result.report)

    def test_rim_seed_disambiguates_repeated_shells_and_excludes_other_shell(self):
        v, f, expected, center, axis = _sleeve("through")
        v, f = np.vstack((v, v + [15, 0, 0])), np.vstack((f, f + len(v)))
        all_ids = np.arange(len(f))
        result = inspect_bore(v, f, all_ids, point_world=center, direction_world=axis)
        self.assertEqual(result.report["status"], "ambiguous_leaf_shell")
        seeded = inspect_bore(v, f, all_ids, point_world=center, direction_world=axis, seed_face_id=0)
        self.assertEqual(seeded.report["status"], "verified")
        np.testing.assert_array_equal(seeded.face_ids, expected)

    def test_hard_leaf_and_section_budgets_fail_without_a_candidate(self):
        v, f, _, center, axis = _sleeve("through")
        options = dict(point_world=center, direction_world=axis)
        with patch("cym_bores._MAX_SCOPE_FACES", 150):
            scope = inspect_bore(v, f, np.arange(len(f)), **options)
        self.assertEqual(scope.report["status"], "scope_budget")
        self.assertEqual(len(scope.face_ids), 0)
        with patch("cym_bores._MAX_MESH_FACES", 100):
            mesh = inspect_bore(v, f, np.arange(len(f)), **options)
        self.assertEqual(mesh.report["status"], "mesh_budget")
        self.assertEqual(len(mesh.face_ids), 0)
        with patch("cym_bores._MAX_SECTION_QUERIES", 1):
            section = inspect_bore(v, f, np.arange(len(f)), **options)
        self.assertEqual(section.report["status"], "section_budget")
        self.assertEqual(len(section.face_ids), 0)

    def test_incomplete_rays_and_invalid_rim_are_rejected(self):
        v, f, _, center, axis = _sleeve("through")
        ids = np.arange(len(f))
        with self.assertRaisesRegex(ValueError, "ray"):
            inspect_bore(v, f, ids, point_world=center)
        with self.assertRaisesRegex(ValueError, "direction"):
            inspect_bore(v, f, ids, point_world=center, direction_world=[0, 0, 0])
        with self.assertRaisesRegex(ValueError, "rim seed"):
            inspect_bore(v, f, ids, point_world=center, direction_world=axis, seed_face_id=len(f))
