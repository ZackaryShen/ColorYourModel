import unittest

import numpy as np

from cym_patch import patch_faces


class PatchFacesTest(unittest.TestCase):
    def test_transitive_growth_respects_labels_range_and_native_order(self):
        vertices = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 2, 0)]
        faces = [(0, 1, 2), (2, 1, 3), (2, 3, 4)]
        result = patch_faces(vertices, faces, [0, 0, 0], 2, 0, 0, 3)
        self.assertEqual(result.dtype, np.uint32)
        np.testing.assert_array_equal(result, [0, 1, 2])
        np.testing.assert_array_equal(patch_faces(vertices, faces, [0, 0, 0], 2, 0, 1, 3), [1, 2])
        np.testing.assert_array_equal(patch_faces(vertices, faces, [0, 1, 0], 2, 0, 0, 3), [2])

    def test_fold_angle_is_inclusive_and_uses_world_geometry(self):
        radians = np.deg2rad(30)
        vertices = np.array([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -np.cos(radians), np.sin(radians))])
        faces = [(0, 1, 2), (1, 0, 3)]
        np.testing.assert_array_equal(patch_faces(vertices * 2 + [12, -2, -.5], faces, [4, 4], 0, 30, 0, 2), [0, 1])
        np.testing.assert_array_equal(patch_faces(vertices, faces, [4, 4], 0, 29.99, 0, 2), [0])
        vertices[3] = [0, 0, 1]
        np.testing.assert_array_equal(patch_faces(vertices, faces, [4, 4], 0, 90, 0, 2), [0, 1])

    def test_coincident_edges_and_single_shared_vertex_do_not_connect(self):
        vertices = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0),
                    (0, 0, 0), (1, 0, 0), (0, -1, 0)]
        faces = [(0, 1, 2), (0, 3, 4), (6, 5, 7)]
        np.testing.assert_array_equal(patch_faces(vertices, faces, [2, 2, 2], 0, 180, 0, 3), [0])

    def test_nonmanifold_third_face_is_counted_outside_the_range(self):
        vertices = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1)]
        faces = [(0, 1, 2), (1, 0, 3), (0, 1, 4)]
        np.testing.assert_array_equal(patch_faces(vertices, faces, [2, 2, 3], 0, 180, 0, 2), [0])

    def test_inconsistent_winding_and_degenerate_neighbor_are_closed(self):
        vertices = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0), (.5, 0, 0)]
        np.testing.assert_array_equal(patch_faces(vertices, [(0, 1, 2), (0, 1, 3)], [2, 2], 0, 180, 0, 2), [0])
        np.testing.assert_array_equal(patch_faces(vertices, [(0, 1, 2), (1, 0, 4)], [2, 2], 0, 180, 0, 2), [0])
        with self.assertRaisesRegex(ValueError, 'degenerate'):
            patch_faces(vertices, [(0, 1, 2), (1, 0, 4)], [2, 2], 1, 180, 0, 2)

    def test_invalid_input(self):
        vertices = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        faces = [(0, 1, 2)]
        with self.assertRaisesRegex(ValueError, 'integer seed'):
            patch_faces(vertices, faces, [6], False, 8, 0, 1)
        with self.assertRaisesRegex(ValueError, 'face range'):
            patch_faces(vertices, faces, [6], 1, 8, 0, 1)
        with self.assertRaisesRegex(ValueError, 'Fold angle'):
            patch_faces(vertices, faces, [6], 0, float('nan'), 0, 1)
        with self.assertRaisesRegex(ValueError, 'triangle indices'):
            patch_faces(vertices, [(0, 1, 3)], [6], 0, 8, 0, 1)


if __name__ == '__main__':
    unittest.main()
