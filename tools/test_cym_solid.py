"""OpenSCAD convex clipping volumes in CYM model coordinates."""
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_solid import _cached_worker_off, _render_off, _render_off_oneshot, solid_planes, solid_profile
from cym_solid_worker import SolidWorker, SolidWorkerError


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


@unittest.skipUnless(os.name == 'posix' and shutil.which('node') and
                     (Path(__file__).resolve().parents[1] / 'node_modules/openscad-wasm').is_dir(),
                     'Install Node and run npm ci on POSIX to test the OpenSCAD worker')
class SolidWorkerTests(unittest.TestCase):
    def setUp(self):
        self.node = shutil.which('node')
        self.script = Path(__file__).with_name('cym_solid.mjs').resolve()
        self.worker = SolidWorker()
        self.addCleanup(self.worker.close)

    def test_reused_process_returns_identical_native_off(self):
        profile = {'profile': [[0, 0], [1, 0], [.5, .25], [1, 1], [0, 1]], 'height': 2}
        box = self.worker.render(self.node, self.script, 'box', None)
        process = self.worker._process
        self.assertEqual(box, _render_off_oneshot(self.node, self.script, 'box', None))
        first = self.worker.render(self.node, self.script, 'profile', profile)
        second = self.worker.render(self.node, self.script, 'box', None)
        self.assertIs(self.worker._process, process)
        self.assertEqual(first, _render_off_oneshot(self.node, self.script, 'profile',
                                                  '{"profile":[[0,0],[1,0],[0.5,0.25],[1,1],[0,1]],"height":2}'))
        self.assertEqual(second, box)
        self.worker.close()
        self.assertIsNotNone(process.poll())

    def test_timeout_reaps_worker_and_allows_replacement(self):
        self.worker.render(self.node, self.script, 'box', None)
        previous = self.worker._process
        with patch.object(self.worker, '_exchange', side_effect=SolidWorkerError('simulated timeout')):
            with self.assertRaises(SolidWorkerError):
                self.worker.render(self.node, self.script, 'box', None)
        self.assertIsNotNone(previous.poll())
        self.assertIsNone(self.worker._process)
        self.assertTrue(self.worker.render(self.node, self.script, 'box', None).startswith('OFF '))
        self.assertIsNot(self.worker._process, previous)

    def test_transport_deadline_when_worker_never_replies(self):
        with TemporaryDirectory() as folder:
            silent = Path(folder) / 'silent.mjs'
            silent.write_text('setInterval(() => {}, 1000);\n')
            worker = SolidWorker(timeout=.1)
            self.addCleanup(worker.close)
            with self.assertRaises(SolidWorkerError) as error:
                worker.render(self.node, silent, 'box', None)
            self.assertIn('timed out', str(error.exception.__cause__))
            self.assertIsNone(worker._process)

    def test_worker_rejects_source_text_without_returning_previous_off(self):
        self.worker.render(self.node, self.script, 'box', None)
        with self.assertRaises(SolidWorkerError):
            self.worker.render(self.node, self.script, 'profile',
                               {'profile': [[0, 0], [1, 0], ['cube();', 1]], 'height': 1})
        self.assertIsNone(self.worker._process)

    def test_exact_cache_and_legacy_fallback(self):
        _cached_worker_off.cache_clear()
        self.addCleanup(_cached_worker_off.cache_clear)
        profile = {'profile': [[0, 0], [1, 0], [0, 1]], 'height': 1}
        with patch.dict(os.environ, {'CYM_OPENSCAD_ONESHOT': '0'}), \
                patch('cym_solid._SOLID_WORKER.render', side_effect=SolidWorkerError('simulated disconnect')) as worker, \
                patch('cym_solid._render_off_oneshot', return_value='legacy OFF') as fallback:
            self.assertEqual(_render_off('profile', profile), 'legacy OFF')
            self.assertEqual(_render_off('profile', profile), 'legacy OFF')
            worker.assert_called_once()
            fallback.assert_called_once()
            self.assertEqual(_cached_worker_off.cache_info().maxsize, 64)
        with patch.dict(os.environ, {'CYM_OPENSCAD_ONESHOT': '1'}), \
                patch('cym_solid._SOLID_WORKER.render') as worker, \
                patch('cym_solid._render_off_oneshot', return_value='direct OFF') as fallback:
            self.assertEqual(_render_off('profile', profile), 'direct OFF')
            worker.assert_not_called()
            fallback.assert_called_once()

    def test_unit_shapes_keep_the_existing_template_path(self):
        with patch('cym_solid._SOLID_WORKER.render') as worker, \
                patch('cym_solid._render_off_oneshot', return_value='direct OFF') as fallback:
            self.assertEqual(_render_off('box'), 'direct OFF')
            self.assertEqual(_render_off('cylinder'), 'direct OFF')
            worker.assert_not_called()
            self.assertEqual(fallback.call_count, 2)


if __name__ == '__main__':
    unittest.main()
