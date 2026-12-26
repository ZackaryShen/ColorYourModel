import unittest
from unittest.mock import patch

import numpy as np
from scipy.spatial.transform import Rotation

import cym_terraces as terraces


def panel(*, relief=True, width=20.):
    """Closed nested height fields with shared endpoints through their walls."""
    divisions = np.linspace(-width / 2, width / 2, 6)
    vertices = []
    index = {}
    faces = []
    classes = []

    def vertex(x, y, z):
        point = (x, y, z)
        if point not in index:
            index[point] = len(vertices)
            vertices.append(point)
        return index[point]

    def quad(points, role):
        a, b, c, d = [vertex(*point) for point in points]
        faces.extend(((a, b, c), (a, c, d)))
        classes.extend((role, role))

    front = np.full((5, 5), .6)
    if relief:
        front[1:4, 1:4] = .85
        front[2, 2] = 1.2
    for i in range(5):
        lo_x, hi_x = divisions[i:i + 2]
        for j in range(5):
            lo_y, hi_y = divisions[j:j + 2]
            z = front[i, j]
            ring = [(lo_x, lo_y), (hi_x, lo_y), (hi_x, hi_y), (lo_x, hi_y)]
            quad([(x, y, z) for x, y in ring], z)
            quad([(x, y, 0.) for x, y in reversed(ring)], 0.)
            adjacent = [(i, j - 1), (i + 1, j), (i, j + 1), (i - 1, j)]
            for side, (r, c) in enumerate(adjacent):
                low = front[r, c] if 0 <= r < 5 and 0 <= c < 5 else 0.
                if low >= z:
                    continue
                x0, y0 = ring[side]
                x1, y1 = ring[(side + 1) % 4]
                quad([(x0, y0, low), (x1, y1, low), (x1, y1, z), (x0, y0, z)],
                     z if low > 0 else 0.)
    return np.asarray(vertices, dtype=float), np.asarray(faces), np.asarray(classes)


def subdivide(vertices, faces):
    endpoints = np.sort(faces[:, [[0, 1], [1, 2], [2, 0]]], axis=-1)
    edges, inverse = np.unique(endpoints.reshape(-1, 2), axis=0, return_inverse=True)
    extended = np.concatenate((vertices, vertices[edges].mean(axis=1)))
    a, b, c = faces.T
    d, e, f = (inverse.reshape(-1, 3) + len(vertices)).T
    tiles = np.stack([np.column_stack(row) for row in
                      ((a, d, f), (b, e, d), (c, f, e), (d, e, f))], axis=1)
    return extended, tiles.reshape(-1, 3)


class TerracesDetectionTest(unittest.TestCase):
    def test_closed_plate_yields_two_raised_layers_and_leaves_outer_walls(self):
        vertices, faces, roles = panel()
        labels = np.full(len(faces), 4_294_967_290, dtype=np.uint32)
        original_faces = faces.copy()
        result = terraces.detect_terraces(vertices, faces, labels)
        candidate, = result['candidates']
        self.assertEqual(candidate['parent'], 4_294_967_290)
        self.assertAlmostEqual(candidate['baseThickness'], .6)
        self.assertAlmostEqual(candidate['thickness'], 1.2)
        np.testing.assert_allclose(candidate['normal'], [0., 0., 1.])
        np.testing.assert_allclose(candidate['center'], [0., 0., 0.], atol=1e-12)
        np.testing.assert_allclose([layer['height'] for layer in candidate['layers']], [.85, 1.2])
        for h, layer in zip((.85, 1.2), candidate['layers']):
            self.assertEqual(layer['faces'], np.flatnonzero(roles == h).tolist())
            self.assertGreater(layer['wallArea'], 0.)
        self.assertEqual(candidate['baseFaceCount'], int(np.count_nonzero(roles <= .6)))
        np.testing.assert_array_equal(faces, original_faces)
        np.testing.assert_array_equal(labels, np.full(len(faces), 4_294_967_290, dtype=np.uint32))

    def test_ordinary_box_and_coincident_disconnected_overlays_do_not_create_layers(self):
        vertices, faces, _ = panel(relief=False)
        stacked = np.vstack((vertices, vertices + [0., 0., .6], vertices + [0., 0., 1.2]))
        stacking = np.vstack([faces + i * len(vertices) for i in range(3)])
        for points, triangles in ((vertices, faces), (stacked, stacking)):
            signal = terraces.detect_terraces(points, triangles, np.ones(len(triangles), dtype=int))
            self.assertEqual(signal['candidates'], [])

    def test_divided_parent_and_open_or_wrongly_wound_shell_have_no_candidate(self):
        vertices, faces, roles = panel()
        cases = [
            (faces, np.where(roles == 1.2, 3, 2)),
            (faces[1:], np.full(len(faces) - 1, 2)),
            (np.vstack((faces[:1, ::-1], faces[1:])), np.full(len(faces), 2)),
        ]
        for triangles, parent_ids in cases:
            self.assertEqual(terraces.detect_terraces(vertices, triangles, parent_ids)['candidates'], [])

    def test_sloped_terrace_boundaries_do_not_count_as_upright_risers(self):
        vertices, faces, _ = panel()
        vertices[:, :2] *= (1 - .32 * vertices[:, 2, None])
        signal = terraces.detect_terraces(vertices, faces, np.ones(len(faces), dtype=int))
        self.assertEqual(signal['candidates'], [])

    def test_rotate_scale_reindex_and_reverse_winding_preserve_which_faces_are_selected(self):
        vertices, faces, roles = panel()
        rotation = Rotation.from_euler('xyz', [54., 22., 71.], degrees=True).as_matrix()
        rng = np.random.default_rng(427)
        vertex_order, face_order = rng.permutation(len(vertices)), rng.permutation(len(faces))
        old_to_new = vertex_order.argsort()
        translation = np.array([1.e6, -3.e6, 2.e6])
        for factor in (1e-3, 10000.):
            with self.subTest(factor=factor):
                v = (vertices[vertex_order] @ rotation) * factor + translation
                f = old_to_new[faces[face_order, ::-1]]
                result = terraces.detect_terraces(v, f, np.zeros(len(f), dtype=np.uint32))
                candidate, = result['candidates']
                self.assertEqual(candidate['parent'], 0)
                np.testing.assert_allclose(candidate['normal'], [0., 0., 1.] @ rotation, atol=1e-6)
                np.testing.assert_allclose(candidate['center'], translation, atol=1e-7)
                self.assertAlmostEqual(candidate['thickness'] / factor, 1.2, places=5)
                for h, layer in zip((.85, 1.2), candidate['layers']):
                    self.assertEqual(sorted(face_order[layer['faces']]), np.flatnonzero(roles == h).tolist())
                    self.assertAlmostEqual(layer['height'] / factor, h, places=5)

    def test_regular_triangle_subdivision_keeps_world_areas_and_ownership(self):
        vertices, faces, roles = panel()
        refined_vertices, refined_faces = subdivide(vertices, faces)
        candidate, = terraces.detect_terraces(
            refined_vertices, refined_faces, np.full(len(refined_faces), 1)
        )['candidates']
        for level, expected_area, layer in zip((.85, 1.2), (128., 16.), candidate['layers']):
            self.assertAlmostEqual(layer['topArea'], expected_area)
            self.assertEqual(layer['faces'], np.flatnonzero(np.repeat(roles, 4) == level).tolist())

    def test_one_parent_can_have_separate_relief_components(self):
        vertices, faces, _ = panel()
        extended = np.vstack((vertices, vertices + [25., 0., 0.]))
        combined = np.vstack((faces, faces + len(vertices)))
        labels = np.zeros(len(combined), dtype=np.uint32)
        result = terraces.detect_terraces(extended, combined, labels)
        self.assertEqual(len(result['candidates']), 2)
        self.assertEqual({candidate['parent'] for candidate in result['candidates']}, {0})
        first, second = (set(face for layer in target['layers'] for face in layer['faces'])
                         for target in result['candidates'])
        self.assertTrue(first.isdisjoint(second))
        rejected = terraces.detect_terraces(extended, combined, labels, max_candidates=1)
        self.assertEqual(rejected['status'], 'candidate_budget_exceeded')
        self.assertEqual(rejected['candidates'], [])

    def test_mesh_work_budget_is_checked_before_building_incidence(self):
        vertices, faces, _ = panel()
        with patch.object(terraces, '_MAX_FACES', 5), patch.object(terraces, 'native_manifold_edges') as topology:
            result = terraces.detect_terraces(vertices, faces, np.ones(len(faces), dtype=int))
        self.assertEqual(result['status'], 'mesh_budget_exceeded')
        topology.assert_not_called()


if __name__ == '__main__':
    unittest.main()
