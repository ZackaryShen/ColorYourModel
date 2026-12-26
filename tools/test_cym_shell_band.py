"""Exercise a complete planted cap and contradictory geometric controls."""

import json
import unittest

import numpy as np
from cym_shell_band import propose_shell_band


def stepped_footprint():
    rim_vertices = 32
    angles = np.arange(rim_vertices) * 2 * np.pi / rim_vertices
    sections = ((0.0, 1.0), (0.27, 1.0), (0.4, 1.0), (0.47, 0.88), (1.1, 0.74), (1.55, 0.55))
    rings = [
        np.column_stack(
            (3.3 * factor * np.cos(angles), 1.55 * factor * np.sin(angles), np.full(rim_vertices, z))
        )
        for z, factor in sections
    ]
    floor_center = len(rings) * rim_vertices
    vertices = np.vstack([*rings, [0.0, 0.0, 0.0], [0.0, 0.0, sections[-1][0]]]).astype(np.float32)
    faces = [[floor_center, (i + 1) % rim_vertices, i] for i in range(rim_vertices)]
    for layer in range(len(rings) - 1):
        a, b = layer * rim_vertices, (layer + 1) * rim_vertices
        for i in range(rim_vertices):
            j = (i + 1) % rim_vertices
            faces.extend(([a + i, a + j, b + j], [a + i, b + j, b + i]))
    a = (len(rings) - 1) * rim_vertices
    faces.extend([floor_center + 1, a + i, a + (i + 1) % rim_vertices] for i in range(rim_vertices))
    return vertices, np.asarray(faces, dtype=np.uint32), np.arange(rim_vertices, dtype=np.uint32)


def symmetric_prism():
    vertices = np.array(
        [[x, y, z] for z in (-1.0, 1.0) for x, y in ((-4.0, -2.0), (4.0, -2.0), (4.0, 2.0), (-4.0, 2.0))]
    )
    triangles = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7]]
    for i in range(4):
        j = (i + 1) % 4
        triangles.extend(([i, j, j + 4], [i, j + 4, i + 4]))
    return vertices, np.asarray(triangles, dtype=np.uint32)


class ShellBandTest(unittest.TestCase):
    def test_secondary_region_must_continue_the_same_native_surface(self):
        v, f, expected = stepped_footprint()
        # Artificial label boundary across a planar cap, unrelated to the actual step.
        secondary = v[f].mean(axis=1)[:, 0] > 1.5
        a, b = np.flatnonzero(~secondary), np.flatnonzero(secondary)
        seed, outward = [-0.3, -0.3, 0], [0, 0, -1]
        selected, report = propose_shell_band(v, f, a, seed, outward, neighbor_ids=b)
        np.testing.assert_array_equal(selected, expected)
        self.assertEqual(report["continuation"]["crossedFaces"], 8)
        # The same silhouette without a shared native edge is a separate solid.
        unrelated = f.copy()
        unrelated[b] += len(v)
        hit, report = propose_shell_band(np.vstack([v, v]), unrelated, a, seed, outward, neighbor_ids=b)
        self.assertEqual(len(hit), 0)
        self.assertEqual(report["reason"], "neighbor_not_on_picked_shell")
        with self.assertRaises(ValueError):
            propose_shell_band(v, f, a, seed, outward, neighbor_ids=np.r_[b, a[0]])

    def test_cap_cannot_consume_a_whole_separate_named_inlay(self):
        v, f, expected = stepped_footprint()
        inlay = expected[:6]
        parent = np.setdiff1d(np.arange(len(f)), inlay)
        hit, _ = propose_shell_band(v, f, parent, [-0.3, -0.3, 0], [0, 0, -1], neighbor_ids=inlay)
        self.assertEqual(len(hit), 0)

    def test_complete_cap_matches_known_triangles_and_inputs_are_read_only(self):
        v, f, expected = stepped_footprint()
        old_v, old_f = v.copy(), f.copy()
        direction = np.array([0.0, 0.0, -8.0])
        ids = np.arange(len(f))[::-1]
        hit, evidence = propose_shell_band(v, f, ids, [0.0, 0.0, 0.0], direction)
        np.testing.assert_array_equal(hit, expected)
        np.testing.assert_array_equal(v, old_v)
        np.testing.assert_array_equal(f, old_f)
        np.testing.assert_array_equal(direction, [0.0, 0.0, -8.0])
        self.assertEqual(hit.dtype, np.uint32)
        self.assertEqual(evidence["status"], "candidate")
        self.assertEqual(evidence["selected"]["projected_exterior_coverage"], 1.0)
        json.dumps(evidence, allow_nan=False)

    def test_seed_component_prevents_copying_band_to_identical_neighbor(self):
        v, f, expected = stepped_footprint()
        all_v = np.vstack((v, v + [0.0, 0.0, -0.18]))
        all_f = np.vstack((f, f + len(v)))
        hit, evidence = propose_shell_band(
            all_v, all_f, np.arange(len(all_f)), [0.0, 0.0, 0.0], [0.0, 0.0, -1.0]
        )
        self.assertEqual(evidence["component_faces"], len(f))
        np.testing.assert_array_equal(hit, expected)
        protected, _ = propose_shell_band(all_v, all_f, np.arange(len(f)), [0.0, 0.0, 0.0], [0.0, 0.0, -1.0])
        np.testing.assert_array_equal(protected, expected)

    def test_equivariance_to_rigid_transform_scale_and_native_reindexing(self):
        v, f, expected = stepped_footprint()
        rng = np.random.default_rng(2026)
        rotation, _ = np.linalg.qr(rng.normal(size=(3, 3)))
        if np.linalg.det(rotation) < 0:
            rotation[:, 0] *= -1
        offset = np.array([55.0, -32.0, 91.0])
        vertex_order, face_order = rng.permutation(len(v)), rng.permutation(len(f))
        transformed = (v[vertex_order] @ rotation * 21.7 + offset).astype(np.float32)
        remapped = np.argsort(vertex_order)[f[face_order]]
        result, evidence = propose_shell_band(
            transformed, remapped, np.arange(len(f)), offset, np.array([0.0, 0.0, -1.0]) @ rotation
        )
        self.assertEqual(evidence["status"], "candidate")
        np.testing.assert_array_equal(np.sort(face_order[result]), expected)

    def test_symmetric_prism_has_no_unique_exterior_band(self):
        v, f = symmetric_prism()
        result, evidence = propose_shell_band(v, f, np.arange(len(f)), [0.0, 0.0, -1.0], [0.0, 0.0, -1.0])
        self.assertFalse(len(result))
        self.assertEqual(evidence["reason"], "no_unique_substantial_exterior_plane")

    def test_empty_leaf_abstains(self):
        vertices, faces, _ = stepped_footprint()
        mask, evidence = propose_shell_band(vertices, faces, [], [0.0, 0.0, 0.0], [0.0, 0.0, -1.0])
        self.assertFalse(len(mask))
        self.assertEqual(evidence["reason"], "too_few_nondegenerate_faces")

    def test_wrong_direction_and_off_surface_seed_abstain(self):
        v, f, _ = stepped_footprint()
        ids = np.arange(len(f))
        result, evidence = propose_shell_band(v, f, ids, [0.0, 0.0, 0.0], [0.0, 0.0, 1.0])
        self.assertFalse(len(result))
        self.assertEqual(evidence["reason"], "outward_hint_disagrees_with_exterior_support")
        result, evidence = propose_shell_band(v, f, ids, [0.0, 0.0, -10.0], [0.0, 0.0, -1.0])
        self.assertFalse(len(result))
        self.assertEqual(evidence["reason"], "point_is_off_the_selected_surface")
        result, evidence = propose_shell_band(v, f, ids, [0.0, 0.0, 1.55], [0.0, 0.0, -1.0])
        self.assertFalse(len(result))
        self.assertEqual(evidence["reason"], "seed_is_outside_the_proposed_band")


if __name__ == "__main__":
    unittest.main()
