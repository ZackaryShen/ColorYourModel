"""Tests for conservative cleanup of surface competition boundaries."""
import unittest

import numpy as np

from cym_regions import Regions
from cym_seam import smooth_assignment
from cym_surface import _face_geometry, _surface_graph, compete


class SeamCleanup(unittest.TestCase):
    def setUp(self):
        width = 7
        self.vertices = np.asarray([(x, y, 0.) for y in range(width) for x in range(width)])
        faces = []
        for y in range(width - 1):
            for x in range(width - 1):
                v = y * width + x
                faces.extend(((v, v + 1, v + width + 1), (v, v + width + 1, v + width)))
        self.faces = np.asarray(faces, dtype=np.uint32)
        self.tooth = 2 * (2 * (width - 1) + 3) + 1
        self.adjacent = self.tooth - 1
        self.labels = np.full(len(self.faces), 4, dtype=np.uint32)
        self.owners = np.where(self.vertices[self.faces][:, :, 1].mean(axis=1) < 3, 2, 1)
        self.owners[self.tooth] = 1

    def clean(self, selected_parents=(4,), seed_faces=(), abstain=0):
        mask = np.isin(self.labels, selected_parents)
        faces = self.faces[mask]
        normals, area2 = _face_geometry(self.vertices, faces)
        _, a, b = _surface_graph(self.vertices, self.faces, faces, mask, normals, area2, 8.)
        return smooth_assignment(
            self.vertices, self.faces, faces, self.labels[mask], a, b, normals,
            self.owners[mask], seed_faces, abstain,
        )

    def assert_keeps_tooth(self, **kwargs):
        owners, _ = self.clean(**kwargs)
        self.assertEqual(owners[self.tooth], 1)

    def test_smooths_one_boundary_tooth(self):
        owners, changed = self.clean()
        self.assertEqual(changed, 1)
        np.testing.assert_array_equal(np.flatnonzero(owners != self.owners), [self.tooth])
        self.assertEqual(owners[self.tooth], 2)
        self.assertEqual(self.owners[self.tooth], 1)

    def test_positive_seed_is_fixed(self):
        self.assert_keeps_tooth(seed_faces=[self.tooth])

    def test_abstention_and_unreached_faces_are_barriers(self):
        for code in (0, 3):
            with self.subTest(code=code):
                self.owners[self.adjacent] = code
                self.assert_keeps_tooth(abstain=3)

    def test_edge_between_two_selected_parents_is_a_barrier(self):
        self.labels[self.adjacent] = 9
        self.assert_keeps_tooth(selected_parents=(4, 9))

    def test_coincident_but_separate_edge_is_a_barrier(self):
        self.vertices = np.vstack((self.vertices, self.vertices[self.faces[self.adjacent]]))
        self.faces[self.adjacent] = np.arange(len(self.vertices) - 3, len(self.vertices))
        self.assert_keeps_tooth()

    def test_fold_is_a_barrier(self):
        across = np.setdiff1d(self.faces[self.adjacent], self.faces[self.tooth])[0]
        self.vertices[across, 2] = 2.
        self.assert_keeps_tooth()

    def test_nonmanifold_edge_blocks_cleanup(self):
        self.faces = np.vstack((self.faces, self.faces[self.adjacent]))
        self.labels = np.r_[self.labels, np.uint32(9)]
        self.owners = np.r_[self.owners, 2]
        self.assert_keeps_tooth()

    def test_exterior_point_contact_does_not_complete_a_fan(self):
        tip = self.faces[self.tooth, 0]
        last_vertex = len(self.vertices)
        self.vertices = np.vstack((self.vertices, [[20., -1., 0.], [20., 1., 0.]]))
        self.faces = np.vstack((self.faces, np.asarray([tip, last_vertex, last_vertex + 1], np.uint32)))
        self.labels = np.r_[self.labels, np.uint32(9)]
        self.owners = np.r_[self.owners, 2]
        self.assert_keeps_tooth()

    def test_three_way_junction_is_preserved(self):
        tooth = self.faces[self.tooth]
        tip = tooth[0]
        for i, face in enumerate(self.faces):
            if tip in face and not np.isin(face, tooth[1:]).any():
                self.owners[i] = 3
                break
        self.assert_keeps_tooth()

    def test_does_not_erase_a_disconnected_component(self):
        self.owners[:] = 2
        self.owners[self.tooth] = 1
        self.assert_keeps_tooth()

    def test_compete_opt_in_trims_and_reports_a_tooth(self):
        regions = Regions(self.vertices, self.faces, self.labels)
        seeds = {'neck': [0], 'shirt': [20]}
        old, baseline = compete(regions, [4], seeds)
        new, enabled = compete(regions, [4], seeds, smooth=True)
        self.assertNotIn('smoothedFaces', baseline)
        self.assertEqual(enabled['smoothedFaces'], 1)
        np.testing.assert_array_equal(np.flatnonzero(old != new), [16])
        np.testing.assert_array_equal(new[[0, 20]], [1, 2])

    def test_compete_opt_in_keeps_both_seed_codes(self):
        regions = Regions(self.vertices, self.faces, self.labels)
        seeds = {'shirt': [0], '?': [len(self.faces) - 1]}
        old, baseline = compete(regions, [4], seeds)
        new, enabled = compete(regions, [4], seeds, smooth=True)
        self.assertNotIn('smoothedFaces', baseline)
        self.assertEqual(enabled['smoothedFaces'], 0)
        np.testing.assert_array_equal(new, old)
        np.testing.assert_array_equal(new[[0, len(self.faces) - 1]], [1, 2])


if __name__ == '__main__':
    unittest.main()
