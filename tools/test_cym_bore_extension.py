"""Test optional continuation after a verified native bore."""

import unittest
from unittest.mock import patch

import numpy as np
from cym_bore_extension import extend_bore
from cym_bores import inspect_bore
from test_cym_bores import _sleeve, _with_pin


def _partial_wall(vertices, faces, point, axis):
    """Withhold the ends of a true wall to exercise continuation independently."""
    leaf = np.arange(len(faces), dtype=np.uint32)
    result = inspect_bore(vertices, faces, leaf, point_world=point, direction_world=axis)
    assert result.report["status"] == "verified", result.report
    axial = (vertices[faces[result.face_ids]].mean(axis=1) - point) @ axis
    original = result.face_ids[(axial > -1.3) & (axial < 1.05)]
    proof = result.report | {
        "mouthWorld": [(point - 1.3 * axis).tolist(), (point + 1.05 * axis).tolist()],
        "axialDepth": 2.35,
    }
    return leaf, original, proof


class BoreExtensionTests(unittest.TestCase):
    def test_irregular_bore_recovers_same_faces_under_rotation(self):
        comparisons = []
        for rotated in (False, True):
            with self.subTest(rotated=rotated):
                vertices, faces, true_wall, point, axis = _sleeve("through", rotate=rotated)
                leaf, known, proof = _partial_wall(vertices, faces, point, axis)
                for data in (vertices, faces, leaf, known):
                    data.setflags(write=False)
                result, metadata = extend_bore(vertices, faces, leaf, known, proof)
                self.assertEqual(metadata["status"], "extended")
                self.assertEqual(metadata["assemblyRay"]["status"], "clear")
                self.assertGreaterEqual(metadata["added"], 285)
                self.assertEqual(len(np.setdiff1d(known, result)), 0)
                self.assertEqual(len(np.setdiff1d(result, true_wall)), 0)
                self.assertEqual(result.dtype, np.uint32)
                comparisons.append(result)
        self.assertEqual(len(comparisons), 2)
        np.testing.assert_array_equal(*comparisons)

    def test_a_complete_wall_and_flat_exterior_caps_are_preserved(self):
        vertices, faces, true_wall, point, axis = _sleeve("through")
        leaf = np.arange(len(faces))
        verified = inspect_bore(vertices, faces, leaf, point_world=point, direction_world=axis)
        result, metadata = extend_bore(vertices, faces, leaf, verified.face_ids, verified.report)
        np.testing.assert_array_equal(result, true_wall)
        self.assertEqual(metadata["status"], "no_supported_continuation")

    def test_insert_beyond_old_confirmed_axis_blocks_the_prolongation(self):
        vertices, faces, _, point, axis = _sleeve("through")
        leaf, known, proof = _partial_wall(vertices, faces, point, axis)
        # The original proof ends at 1.05. The insert begins past it.
        vertices, faces = _with_pin(vertices, faces, 1.40, 1.67)
        result, metadata = extend_bore(vertices, faces, leaf, known, proof)
        np.testing.assert_array_equal(result, known)
        self.assertEqual(metadata["status"], "continuation_occluded")
        self.assertEqual(metadata["assemblyRay"]["status"], "occluded_in_assembly")
        self.assertGreater(metadata["assemblyRay"]["interiorHitFaces"], 0)

    def test_steep_mouth_transition_does_not_color_the_shoulders(self):
        vertices, faces, true_wall, point, axis = _sleeve("through")
        inner = np.unique(faces[true_wall])
        lip = inner[vertices[inner, 2] > 1.9]
        vertices[lip, :2] *= 1.6
        shoulders = true_wall[np.isin(faces[true_wall], lip).any(axis=1)]
        leaf, known, proof = _partial_wall(vertices, faces, point, axis)
        result, metadata = extend_bore(vertices, faces, leaf, known, proof)
        self.assertEqual(metadata["status"], "extended")
        self.assertGreater(metadata["added"], 0)
        self.assertEqual(len(np.intersect1d(result, shoulders)), 0)

    def test_open_slots_and_blind_holes_have_no_seed_for_extension(self):
        for kind in ("slot", "blind"):
            with self.subTest(kind=kind):
                vertices, faces, _, point, axis = _sleeve(kind)
                leaf = np.arange(len(faces))
                verified = inspect_bore(vertices, faces, leaf, point_world=point, direction_world=axis)
                result, metadata = extend_bore(vertices, faces, leaf, verified.face_ids, verified.report)
                self.assertEqual(metadata["status"], "no_verified_inner_wall")
                self.assertEqual(len(result), 0)

    def test_bad_proof_blocked_axis_and_budgets_preserve_the_original(self):
        vertices, faces, _, point, axis = _sleeve("through")
        leaf, known, proof = _partial_wall(vertices, faces, point, axis)
        changed = (
            (proof | {"axisWorld": [1, 0, 0]}, "invalid_axis_proof"),
            (proof | {"assemblyRay": {"status": "occluded_in_assembly"}}, "no_clear_assembly_axis"),
        )
        for invalid, reason in changed:
            result, metadata = extend_bore(vertices, faces, leaf, known, invalid)
            self.assertEqual(metadata["status"], reason)
            np.testing.assert_array_equal(result, known)
        for limit in ("_MAX_SCOPE_FACES", "_MAX_GROWTH_TESTS", "_MAX_RADIAL_FACE_VISITS"):
            with self.subTest(limit=limit), patch(f"cym_bore_extension.{limit}", 1):
                result, metadata = extend_bore(vertices, faces, leaf, known, proof)
                self.assertEqual(
                    metadata["status"], "scope_budget" if limit == "_MAX_SCOPE_FACES" else "growth_budget"
                )
                np.testing.assert_array_equal(result, known)

    def test_disconnected_supplied_walls_do_not_share_an_extension_axis(self):
        vertices, faces, _, point, axis = _sleeve("through")
        leaf, known, proof = _partial_wall(vertices, faces, point, axis)
        vertex_count, face_count = len(vertices), len(faces)
        vertices = np.vstack((vertices, vertices + [10, 0, 0]))
        faces = np.vstack((faces, faces + vertex_count))
        leaf = np.arange(len(faces))
        known = np.r_[known, known + face_count]
        result, metadata = extend_bore(vertices, faces, leaf, known, proof)
        self.assertEqual(metadata["status"], "disconnected_original_wall")
        np.testing.assert_array_equal(result, known)

    def test_an_outside_incidence_blocks_growth_across_the_shared_native_edge(self):
        vertices, faces, _, point, axis = _sleeve("through")
        leaf, known, proof = _partial_wall(vertices, faces, point, axis)
        result, _ = extend_bore(vertices, faces, leaf, known, proof)
        chosen = np.setdiff1d(result, known)[0]
        a, b = faces[chosen, :2]
        external_point = (vertices[a] + vertices[b]) / 2 + [0.01, 0.02, 0.03]
        external_face = np.array([a, b, len(vertices)], dtype=np.uint32)
        vertices, faces = np.vstack((vertices, external_point)), np.vstack((faces, external_face))
        result, _ = extend_bore(vertices, faces, leaf, known, proof)
        self.assertNotIn(chosen, result)
        self.assertEqual(len(np.setdiff1d(known, result)), 0)
