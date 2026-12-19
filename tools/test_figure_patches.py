import unittest

import numpy as np

from figure_patches import _surface_graph, patches


class FigurePatchesTest(unittest.TestCase):
    def test_multiple_connected_patches_with_stable_global_ids(self):
        vertices, faces = [], []
        width, height = 10, 5
        for y in range(height):
            for x in range(width):
                vertices.append((x, y, 0))
                if x and y:
                    corner = y * width + x
                    faces.extend([(corner - width - 1, corner - width, corner),
                                  (corner - width - 1, corner, corner - 1)])
        f = np.array(faces, dtype=np.uint32)
        v = np.array(vertices, dtype=np.float32)
        parent = np.ones(len(f), dtype=bool)
        parent[0] = False
        assigned = patches(v, f, parent, limit=4)
        self.assertEqual(assigned.dtype, np.int32)
        np.testing.assert_array_equal(assigned, patches(v, f, parent, limit=4))
        self.assertEqual(set(assigned), set(range(5)))
        self.assertEqual(assigned[0], 0)
        self.assertTrue(np.all(assigned[parent] > 0))

        edge_owners = {}
        neighbors = [[] for _ in f]
        for face_id in np.flatnonzero(parent):
            face = f[face_id]
            for i, a in enumerate(face):
                edge = tuple(sorted((a, face[(i + 1) % 3])))
                if edge in edge_owners:
                    other = edge_owners[edge]
                    neighbors[face_id].append(other)
                    neighbors[other].append(face_id)
                edge_owners[edge] = face_id
        for patch in range(1, 5):
            expected = set(np.flatnonzero(assigned == patch))
            pending = [min(expected)]
            seen = set(pending)
            for face in pending:
                for other in neighbors[face]:
                    if other in expected and other not in seen:
                        seen.add(other)
                        pending.append(other)
            self.assertEqual(seen, expected)

    def test_coplanar_faces_join_only_at_opposite_manifold_half_edges(self):
        v = np.array([(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, -1, 0), (1, 0, 1),
                      (-1, 0, 0), (0, -1, 0)])
        parent = np.array([True, True, False])
        cases = [
            ([(0, 1, 2), (1, 0, 3), (0, 5, 6)], [1, 1, 0]),
            ([(0, 1, 2), (0, 1, 3), (0, 5, 6)], [1, 0, 0]),
            ([(0, 1, 2), (1, 0, 3), (0, 1, 4)], [1, 0, 0]),
            ([(0, 1, 2), (0, 5, 6), (0, 1, 4)], [1, 0, 0]),
        ]
        for faces, expected in cases:
            with self.subTest(faces=faces):
                np.testing.assert_array_equal(
                    patches(v, np.array(faces), parent, limit=1), expected)

    def test_ignores_tiny_islands_but_preserves_substantial_ones(self):
        v = np.array([(0, 0, 0), (2, 0, 0), (0, 2, 0), (0, -2, 0),
                      (0, 0, .001), (2, 0, .001), (0, 2, .001),
                      (0, 0, 10), (.02, 0, 10), (0, .02, 10)])
        f = np.array([(0, 1, 2), (1, 0, 3), (4, 5, 6), (7, 8, 9)])
        np.testing.assert_array_equal(patches(v, f, np.ones(len(f), bool), limit=2),
                                      [1, 1, 2, 0])
        np.testing.assert_array_equal(patches(v, f, np.zeros(len(f), bool), limit=2),
                                      [0, 0, 0, 0])
        np.testing.assert_array_equal(patches(v, f, np.ones(len(f), bool), limit=0),
                                      [0, 0, 0, 0])

    def test_concave_crossing_is_more_expensive_than_convex_or_flat(self):
        f = np.array([(0, 1, 2), (1, 0, 3)])
        costs = {}
        for name, opposite in [('flat', (0, -1, 0)), ('concave', (0, 0, 1)),
                               ('convex', (0, 0, -1))]:
            v = np.array([(0, 0, 0), (1, 0, 0), (0, 1, 0), opposite])
            graph, _, _ = _surface_graph(v, f, np.arange(2), np.ones(2, bool))
            costs[name] = graph[0, 1]
        self.assertGreater(costs['convex'], costs['flat'])
        self.assertGreater(costs['concave'], costs['convex'])
