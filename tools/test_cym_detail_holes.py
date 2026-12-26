import unittest

import numpy as np
from cym_detail_holes import enclosed_detail_faces

# One triangular face with a strip of support on each side.
VERTICES = np.array(
    [
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.5, 0.8, 0.0],
        [0.5, -0.65, 0.0],
        [1.5, 0.65, 0.0],
        [-0.5, 0.65, 0.0],
    ]
)
FACES = np.array([[0, 1, 2], [1, 0, 3], [2, 1, 4], [0, 2, 5]], dtype=np.uint32)
LABELS = np.full(4, 7, dtype=np.uint32)
RING = np.array([3, 1, 2], dtype=np.uint32)


class EnclosedDetailFacesTests(unittest.TestCase):
    def test_recovers_a_single_near_planar_native_face_from_its_three_neighbors(self):
        selected = enclosed_detail_faces(VERTICES, FACES, LABELS, 7, RING, flat=True)
        np.testing.assert_array_equal(selected, [0])
        self.assertEqual(selected.dtype, np.uint32)

    def test_real_open_hole_and_missing_selected_neighbor_are_unchanged(self):
        empty = enclosed_detail_faces(VERTICES, FACES[1:], LABELS[1:], 7, [0, 1, 2])
        self.assertEqual(empty.size, 0)
        extra = np.vstack([FACES, [3, 4, 5]])
        result = enclosed_detail_faces(VERTICES, extra, [7] * 5, 7, [1, 2, 4])
        self.assertEqual(result.size, 0)

    def test_cross_parent_center_remains_unselected(self):
        labels = LABELS.copy()
        labels[0] = 8
        self.assertEqual(enclosed_detail_faces(VERTICES, FACES, labels, 7, RING).size, 0)

    def test_excludes_reversed_winding_nonmanifold_edge_and_duplicate_face(self):
        verts = np.vstack([VERTICES, [0.5, -1.0, 1.0]])
        reversed_center = FACES.copy()
        reversed_center[0] = FACES[0, ::-1]
        cases = [
            reversed_center,
            np.vstack([FACES, [1, 0, 6]]),
            np.vstack([FACES, [1, 2, 0]]),
            np.vstack([FACES, [0, 2, 1]]),
        ]
        for faces in cases:
            with self.subTest(faces=faces):
                self.assertEqual(enclosed_detail_faces(verts, faces, [7] * len(faces), 7, RING).size, 0)

    def test_mild_curvature_is_allowed_only_in_curved_mode(self):
        verts = VERTICES.copy()
        verts[3, 2] = 0.16
        np.testing.assert_array_equal(enclosed_detail_faces(verts, FACES, LABELS, 7, RING), [0])
        self.assertEqual(enclosed_detail_faces(verts, FACES, LABELS, 7, RING, flat=True).size, 0)

    def test_rejects_sharp_fold_even_in_curved_mode(self):
        for rise in (0.65, 3.0):
            with self.subTest(rise=rise):
                verts = VERTICES.copy()
                verts[3, 2] = rise
                self.assertEqual(enclosed_detail_faces(verts, FACES, LABELS, 7, RING).size, 0)

    def test_excludes_degeneracy_and_extreme_slivers(self):
        for small in (0.0, 0.015):
            with self.subTest(height=small):
                verts = VERTICES.copy()
                verts[2, 1] = small
                self.assertEqual(enclosed_detail_faces(verts, FACES, LABELS, 7, RING).size, 0)
        verts = VERTICES.copy()
        verts[3] = [0.5, 0.0, 0.0]
        self.assertEqual(enclosed_detail_faces(verts, FACES, LABELS, 7, RING).size, 0)

    def test_rejects_a_large_gap_with_three_small_coplanar_neighbors(self):
        verts = VERTICES.copy()
        verts[3] = [0.5, -0.015, 0]
        verts[4] = [0.755, 0.41, 0]
        verts[5] = [0.245, 0.41, 0]
        self.assertEqual(enclosed_detail_faces(verts, FACES, LABELS, 7, RING).size, 0)

    def test_vertex_only_join_to_a_second_surface_blocks_the_repair(self):
        verts = np.vstack([VERTICES, [[-1.0, -1.0, 1.0], [0.0, -1.0, 1.0]]])
        faces = np.vstack([FACES, [0, 6, 7]])
        self.assertEqual(enclosed_detail_faces(verts, faces, [7] * 5, 7, RING).size, 0)

    def test_matching_triangles_with_distinct_vertex_ids_block_the_repair(self):
        verts = np.vstack([VERTICES, VERTICES[FACES[0]]])
        faces = np.vstack([FACES, [6, 7, 8]])
        self.assertEqual(enclosed_detail_faces(verts, faces, [7] * 5, 7, RING).size, 0)

    def test_order_output_and_input_immutability(self):
        verts = np.vstack([VERTICES, VERTICES + [4.0, 0.0, 0.0]])
        faces = np.vstack([FACES, FACES + len(VERTICES)])
        labels = np.tile(LABELS, 2)
        ids = np.r_[RING + len(FACES), RING, RING[0]]
        snapshots = [array.copy() for array in (verts, faces, labels, ids)]
        for array in (verts, faces, labels, ids):
            array.flags.writeable = False
        np.testing.assert_array_equal(enclosed_detail_faces(verts, faces, labels, 7, ids), [0, 4])
        for array, reference in zip((verts, faces, labels, ids), snapshots, strict=True):
            np.testing.assert_array_equal(array, reference)


if __name__ == "__main__":
    unittest.main()
