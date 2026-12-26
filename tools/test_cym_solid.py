"""OpenSCAD convex clipping volumes in CYM model coordinates."""
from pathlib import Path
import shutil
import unittest

import numpy as np

from cym_solid import solid_planes, solid_profile


@unittest.skipUnless(shutil.which('node') and
                     (Path(__file__).resolve().parents[1] / 'node_modules/openscad-wasm').is_dir(),
                     'Install Node and run npm ci to test OpenSCAD solids')
class SolidGeometryTests(unittest.TestCase):
    def assert_inside(self, planes, points, inside):
        margins = np.asarray(points) @ planes[:, :3].T - planes[:, 3]
        np.testing.assert_array_equal((margins <= 1e-12).all(axis=1), inside)

    def test_off_axis_cylinder_with_translated_cap_centres(self):
        start = np.array([12., -20., 31.])
        end = np.array([6., -17., 29.])
        radius = 3.
        axis = (end - start) / np.linalg.norm(end - start)
        radial = np.cross(axis, [0, 0, 1])
        radial /= np.linalg.norm(radial)
        middle = (start + end) / 2
        planes = solid_planes('cylinder', start, end, radius)
        self.assertEqual(planes.shape, (66, 4))
        np.testing.assert_allclose(np.linalg.norm(planes[:, :3], axis=1), 1, atol=1e-13)
        cap_orientation = planes[:, :3] @ axis
        np.testing.assert_allclose(np.sort(cap_orientation), [-1, *([0] * 64), 1], atol=1e-13)
        self.assert_inside(planes, [start, end, middle, middle + 0.998 * radius * radial,
                                    start - 0.01 * axis, end + 0.01 * axis,
                                    middle + 1.001 * radius * radial],
                           [True, True, True, True, False, False, False])

    def test_box_with_opposite_corners_in_mixed_order(self):
        planes = solid_planes('box', [5, -7, 8], [1, -1, 4], None)
        self.assertEqual(planes.shape, (6, 4))
        np.testing.assert_allclose(np.linalg.norm(planes[:, :3], axis=1), 1, atol=1e-13)
        self.assert_inside(planes, [[5, -7, 8], [1, -1, 4], [3, -4, 6], [0.9, -4, 6],
                                    [3, -0.9, 6], [3, -4, 8.1]],
                           [True, True, True, False, False, False])

    def test_cap_and_box_endpoint_offsets_remain_exact_after_large_translation(self):
        start = [-1e16, 0, 0]
        cylinder = solid_planes('cylinder', start, [1, 0, 0], 0.5)
        box = solid_planes('box', start, [1, 1, 1], 0)
        for planes in (cylinder, box):
            upper_x = planes[np.argmax(planes[:, 0])]
            np.testing.assert_array_equal(upper_x, [1, 0, 0, 1])


    def test_concave_extrusion_returns_the_bottom_boundary_in_order(self):
        profile = np.array([[22, 30], [31, 30], [32, 31], [32, 38], [31, 39],
                            [28, 39], [28, 34], [26, 34], [26, 39], [23, 39],
                            [22, 38]])
        ring = solid_profile(profile, -5, 2)
        self.assertEqual(ring.shape, profile.shape)
        distances = np.linalg.norm(ring[:, None] - profile[None, :], axis=2)
        np.testing.assert_allclose(distances.min(axis=1), 0, atol=1e-5)
        order = np.argmin(distances, axis=1)
        self.assertEqual(len(set(order)), len(profile))
        steps = (np.roll(order, -1) - order) % len(profile)
        self.assertTrue(np.all(steps == 1) or np.all(steps == len(profile) - 1))


class SolidInputTests(unittest.TestCase):
    def test_rejects_invalid_shapes_and_geometry_before_render(self):
        start, end = (0, 0, 0), (1, 1, 1)
        for args in [
            ('sphere', start, end, 1),
            ('cylinder; cube();', start, end, 1),
            ('box', b'abc', end, 0),
            ('box', {0: 0, 1: 0, 2: 0}, end, 0),
            ('box', (0, 0), end, 0),
            ('box', (0, 0, '0'), end, 0),
            ('box', (0, 0, True), end, 0),
            ('box', (0, 0, float('nan')), end, 0),
            ('box', start, (0, 1, 1), 1),
            ('cylinder', start, start, 1),
            ('cylinder', start, end, True),
            ('cylinder', start, end, 0),
            ('cylinder', start, end, -1),
            ('cylinder', start, end, float('inf')),
            ('cylinder', (-1e308, 0, 0), (1e308, 0, 0), 1),
        ]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                solid_planes(*args)

    def test_rejects_invalid_polygon_and_extrusion(self):
        triangle = [(0, 0), (1, 0), (0, 1)]
        for profile, lo, hi in [
            (triangle, 2, 1),
            (triangle, 1, 1),
            (triangle, 0, float('inf')),
            (triangle[:2], 0, 1),
            (triangle * 11, 0, 1),
            (triangle + [triangle[0]], 0, 1),
            ([(0, 0), (1, 0), (2, 0)], 0, 1),
            ([(0, 0), (1, 2), (2, 0), (3, 2), (1, 1)], 0, 1),
            ([(0, 0), (4, 0), (4, 2), (3, 0), (1, 2)], 0, 1),
            ([(0, 0), (1, 0), (2, float('nan'))], 0, 1),
            ([(0, 0), (1, 0), (2, '2')], 0, 1),
        ]:
            with self.subTest(profile=profile, lo=lo, hi=hi), self.assertRaises(ValueError):
                solid_profile(profile, lo, hi)


if __name__ == '__main__':
    unittest.main()
