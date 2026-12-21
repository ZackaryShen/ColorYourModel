"""Regression coverage for the exterior route preview."""
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from figure_corridor import _endpoint, _surface_strip, render_corridor


class FigureCorridorTests(unittest.TestCase):
    def setUp(self):
        self.vertices = np.array([
            [0, 0, 0], [0, 0, 1], [0, 0, 2], [1, 0, 1], [-1, 0, .5],
            [0, .005, 0], [0, .005, 1], [1, .005, 1],
        ], dtype=float)
        self.faces = np.array([[0, 1, 3], [1, 2, 3], [0, 4, 1], [5, 6, 7]])
        self.tip = np.array([False, False, True, False])
        self.path = np.array([0, 1, 2])

    def test_route_keeps_tip_and_nearby_detached_surface_out_of_strip(self):
        strip, adjacent = _surface_strip(self.vertices, self.faces, self.tip, self.path)
        np.testing.assert_array_equal(strip, [True, True, False, False])
        np.testing.assert_array_equal(adjacent[0], [0, 2])
        np.testing.assert_array_equal(adjacent[-1], [1])

    def test_ambiguous_contact_edge_does_not_seed_other_surfaces(self):
        vertices = np.vstack((self.vertices, [[0, .001, .7], [0, -.001, .7]]))
        faces = np.vstack((self.faces, [[0, 1, 8], [0, 1, 9]]))
        tip = np.concatenate((self.tip, [False, False]))
        strip, first_edges = _surface_strip(vertices, faces, tip, self.path)
        np.testing.assert_array_equal(strip, [False, True, False, False, False, False])
        self.assertEqual(first_edges[0].size, 0)

    def test_badge_needs_a_visible_incident_pixel_near_the_endpoint(self):
        ids = np.full((20, 20), 9)
        point = np.array([5.5, 6.5, 0.])
        ids[12, 12] = 3
        self.assertIsNone(_endpoint(ids, point, [3], 3))
        ids[6, 7] = 3
        self.assertEqual(_endpoint(ids, point, [3], 3), (7, 6))

    def test_contiguous_edges_required(self):
        with self.assertRaisesRegex(ValueError, 'share a mesh edge'):
            _surface_strip(self.vertices, self.faces, self.tip, np.array([0, 2]))

    def test_writes_three_paired_jpegs(self):
        with tempfile.TemporaryDirectory() as output:
            paths = render_corridor(self.vertices, self.faces, self.tip, self.path, output)
            self.assertEqual(paths, [Path(output)/f'corridor-{label}.jpg' for label in 'ABC'])
            for path in paths:
                with Image.open(path) as image:
                    self.assertEqual(image.format, 'JPEG')
                    self.assertEqual(image.size, (1440, 748))


if __name__ == '__main__':
    unittest.main()
