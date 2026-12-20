import unittest
import json
from tempfile import TemporaryDirectory
from pathlib import Path

import numpy as np
from numpy.testing import assert_array_equal
from scipy.spatial.transform import Rotation

from figure_exposure import classify_exposed_faces, paintable_sets


TETRA_VERTICES = np.array([[0., 0., 0.], [3., 0., 0.], [0., 3., 0.], [0., 0., 3.]])
TETRA_FACES = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
INNER = np.array([[.4, .4, .4], [.7, .4, .4], [.4, .7, .4]])
OUTER = INNER + 1.4
CROSSING = np.array([[.4, .4, .4], [.7, .4, .4], [1.5, 1.5, 1.5]])


def mesh(*sheets, shell_faces=TETRA_FACES):
    vertices = np.vstack((TETRA_VERTICES, *sheets))
    sheet_faces = np.arange(4, len(vertices)).reshape(-1, 3)
    return vertices, np.vstack((shell_faces, sheet_faces))


class ExposureTests(unittest.TestCase):
    def test_export_preserves_global_indices_and_withholds_empty_surface(self):
        vertices, faces = mesh(INNER, OUTER, CROSSING)
        candidates = {'a': np.array([4, 5, 6]), 'b': np.array([4])}
        with TemporaryDirectory() as temp:
            output = Path(temp)
            results = paintable_sets(output, vertices, faces, candidates)
            self.assertEqual(json.loads((output/results['a']['faces']).read_text()), [5, 6])
            self.assertEqual(results['a']['enclosed'], 1)
            self.assertIsNone(results['b']['faces'])
            assert_array_equal(candidates['a'], [4, 5, 6])

    def test_enclosed_retained_and_boundary_faces(self):
        vertices, faces = mesh(INNER, OUTER, CROSSING)
        assert_array_equal(classify_exposed_faces(vertices, faces),
                           [True, True, True, True, False, True, True])

    def test_open_recess_in_closed_shell_is_paintable(self):
        dent = [[.8, .8, .8]]
        recess = [[.9, .9, .9], [.95, .9, .9], [.9, .95, .9]]
        vertices = np.vstack((TETRA_VERTICES, dent, recess, INNER))
        faces = np.vstack((TETRA_FACES[:-1],
                           [[1, 2, 4], [2, 3, 4], [3, 1, 4], [5, 6, 7], [8, 9, 10]]))
        assert_array_equal(classify_exposed_faces(vertices, faces),
                           [True] * 7 + [False])

    def test_selected_scope_does_not_remove_occluders(self):
        vertices, faces = mesh(INNER, INNER + .1)
        selection = np.array([False, False, False, False, True, False])
        assert_array_equal(classify_exposed_faces(vertices, faces, selected=selection),
                           [True, True, True, True, False, True])

    def test_open_shell_retains_hidden_sheet(self):
        vertices, faces = mesh(INNER, shell_faces=TETRA_FACES[:-1])
        self.assertTrue(classify_exposed_faces(vertices, faces).all())

    def test_nonmanifold_shell_retains_hidden_sheet(self):
        vertices, faces = mesh(INNER, shell_faces=np.vstack((TETRA_FACES, TETRA_FACES[0])))
        self.assertTrue(classify_exposed_faces(vertices, faces).all())

    def test_exact_coordinate_welding_supports_unindexed_triangle_soup(self):
        vertices, faces = mesh(INNER)
        soup = vertices[faces].reshape(-1, 3)
        soup_faces = np.arange(len(soup)).reshape(-1, 3)
        assert_array_equal(classify_exposed_faces(soup, soup_faces),
                           [True, True, True, True, False])
        soup[0, 0] += 1e-12
        self.assertTrue(classify_exposed_faces(soup, soup_faces).all())

    def test_rotation_translation_and_scale_keep_enclosure(self):
        vertices, faces = mesh(INNER, OUTER, CROSSING)
        rotated = Rotation.from_euler("xyz", [20, 40, -30], degrees=True).apply(vertices)
        moved = rotated * .01 + [7., -12., 1.]
        assert_array_equal(classify_exposed_faces(moved, faces),
                           [True, True, True, True, False, True, True])

    def test_closed_nested_mesh_and_reversed_winding(self):
        inner = TETRA_VERTICES * .1 + .4
        vertices = np.vstack((TETRA_VERTICES, inner))
        faces = np.vstack((TETRA_FACES[:, ::-1], TETRA_FACES + 4))
        assert_array_equal(classify_exposed_faces(vertices, faces),
                           [True] * 4 + [False] * 4)

    def test_degenerate_or_empty_mesh(self):
        vertices, faces = mesh(INNER)
        faces[-1, 1] = faces[-1, 0]
        self.assertTrue(classify_exposed_faces(vertices, faces).all())
        self.assertEqual(len(classify_exposed_faces(vertices, faces[:0])), 0)


if __name__ == "__main__":
    unittest.main()
