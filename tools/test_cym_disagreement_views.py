import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_disagreement_views import _observe, suggest_views
from cym_peer import Inspection, Peer
from cym_scene import Scene
from cym_views import _camera


_CAMERA_KEYS = ('azimuth', 'elevation', 'zoom', 'focus')
_BOX_VERTICES = [[-2, -2, -2], [2, -2, -2], [2, 2, -2], [-2, 2, -2],
                 [-2, -2, 2], [2, -2, 2], [2, 2, 2], [-2, 2, 2]]
_BOX_FACES = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
              [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
              [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]]


class DisagreementViewsTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def scene(self, vertices, faces, current, peer_labels):
        path = self.folder / 'mesh.json'
        path.write_text(json.dumps(dict(vertices=vertices, faces=faces, labels=current)))
        scene = Scene(path)
        scene.names = {label: f'Current {label}' for label in set(current) if label}
        peer = self.folder / 'peer.json'
        peer.write_text(json.dumps(dict(meshSha256=scene.fingerprint, labels=peer_labels,
                                        names={label: f'Peer {label}' for label in set(peer_labels) if label})))
        scene.peer = Peer(scene, peer)
        return scene

    def test_largest_patch_cameras_render_visible_without_recording_suggestions(self):
        vertices = [[0, 0, 0], [3, 0, 0], [3, 2, 0], [0, 2, 0],
                    [0, 3, 0], [1, 3, 0], [0, 4, 0],
                    [40, 0, 0], [41, 0, 0], [40, 1, 0]]
        scene = self.scene(vertices, [[0, 1, 2], [0, 2, 3], [4, 5, 6], [7, 8, 9]],
                           [1, 1, 1, 1], [7, 7, 8, 7])
        review = Inspection(scene)
        scene.render(0, 90, hide=[1])
        _, existing = scene.render(0, 90)
        old_keys = tuple(scene.__dict__)
        frame_keys = tuple(scene.views._frames)
        history_keys = tuple(scene.views._history)
        before = scene.regions.labels.copy()

        views = suggest_views(scene, 1, 7)
        self.assertEqual(len(views), 2)
        json.dumps(views, allow_nan=False)
        dirs = [_camera(view['azimuth'], view['elevation'])[2] for view in views]
        angle = np.rad2deg(np.arccos(np.clip(dirs[0] @ dirs[1], -1, 1)))
        self.assertLessEqual(35, angle)
        self.assertLessEqual(angle, 70)
        self.assertEqual(tuple(scene.__dict__), old_keys)
        self.assertEqual(tuple(scene.frames), (existing['view_id'],))
        self.assertEqual(tuple(scene.views._frames), frame_keys)
        self.assertEqual(tuple(scene.views._history), history_keys)
        self.assertIsNone(scene.regions._face_geometry)
        self.assertIsNone(scene.regions._edge_incidence)
        self.assertEqual(scene.revision, 0)
        self.assertEqual(review._evidence, {})
        np.testing.assert_array_equal(scene.regions.labels, before)
        with self.assertRaisesRegex(ValueError, 'two current angles'):
            review.apply([1], [7], 'Uninspected')

        for view in views:
            self.assertEqual(view['focus'], [1.5, 1.0, 0.0])
            self.assertGreater(view['zoom'], 1)
            self.assertGreater(view['visibleArea'], 5.9)
            self.assertLessEqual(view['visibleArea'], 6)
            _, meta = scene.render(**{key: view[key] for key in _CAMERA_KEYS})
            self.assertFalse(meta['filtered'])
            info, _ = review.inspect(meta['view_id'], [1], [7])
            self.assertEqual(info['visibleFaces'], view['visibleFaces'])
        self.assertTrue(info['ready'])

    def test_single_face_with_full_parent_overlap_uses_its_own_scale(self):
        vertices = [[0, 0, 0], [.5, 0, 0], [0, .5, 0],
                    [40, 0, 0], [44, 0, 0], [40, 4, 0]]
        scene = self.scene(vertices, [[0, 1, 2], [3, 4, 5]], [1, 2], [7, 7])
        with self.assertRaisesRegex(ValueError, 'must retain faces'):
            scene.peer.selection(scene.regions, scene.names, [1], [7])
        views = suggest_views(scene, np.uint32(1), 7)
        self.assertEqual(len(views), 2)
        self.assertTrue(all(30 < view['zoom'] <= 50 and view['visibleFaces'] == 1 for view in views))
        for view in views:
            self.assertAlmostEqual(view['visibleArea'], .125, places=3)

    def test_hidden_face_and_duplicate_behind_native_tie_return_no_suggestions(self):
        hidden = self.scene(_BOX_VERTICES + [[-1, -1, 0], [1, -1, 0], [0, 1, 0]],
                            _BOX_FACES + [[8, 9, 10]], [1] * 13, [8] * 12 + [7])
        self.assertEqual(suggest_views(hidden, 1, 7), [])
        duplicate = self.scene([[0, 0, 0], [2, 0, 0], [0, 2, 0]],
                               [[0, 1, 2], [0, 1, 2]], [1, 1], [8, 7])
        self.assertEqual(suggest_views(duplicate, 1, 7), [])

    def test_repeated_faces_do_not_inflate_observed_coverage(self):
        scene = self.scene([[0, 0, 0], [2, 0, 0], [0, 2, 0], [2, 2, 0]],
                           [[0, 1, 2], [0, 1, 2], [1, 3, 2]], [1, 1, 1], [7, 7, 8])
        views = suggest_views(scene, 1, 7)
        self.assertEqual(len(views), 2)
        self.assertTrue(all(view['visibleFaces'] == 1 and view['visibleArea'] <= 2 for view in views))

    def test_hidden_largest_patch_falls_back_to_exposed_patch(self):
        vertices = _BOX_VERTICES + [[-1, -1, 0], [1, -1, 0], [0, 1, 0],
                                    [5, 0, 0], [6, 0, 0], [5, 1, 0]]
        scene = self.scene(vertices, _BOX_FACES + [[8, 9, 10], [11, 12, 13]],
                           [1] * 14, [8] * 12 + [7, 7])
        views = suggest_views(scene, 1, 7)
        self.assertEqual(len(views), 2)
        self.assertTrue(all(view['focus'] == [5.5, .5, 0] for view in views))

    def test_open_triangle_backface_is_rejected_even_when_rasterizer_hits_it(self):
        scene = self.scene([[0, 0, 0], [2, 0, 0], [0, 2, 0]], [[0, 1, 2]], [1], [7])
        camera = dict(azimuth=0, elevation=-90, zoom=1, focus=[1, 1, 0])
        _, meta = scene.render(**camera)
        np.testing.assert_array_equal(scene.views.visible_faces(meta['view_id']), [0])
        self.assertIsNone(_observe(scene.views, camera, np.array([0]), np.array([[0, 0, 1]]),
                                   np.array([2]), np.array([True])))

    def test_missing_peer_labels_and_no_intersection_report_the_problem(self):
        vertices = [[0, 0, 0], [2, 0, 0], [0, 2, 0], [2, 2, 0]]
        scene = self.scene(vertices, [[0, 1, 2], [1, 3, 2]], [1, 2], [7, 8])
        for parent, peer, error in [(0, 7, 'Parent label 0'), (9, 7, 'Parent label 9'),
                                    (1, 9, 'Peer label 9'), (1, 8, 'no faces in the intersection')]:
            with self.subTest(parent=parent, peer=peer), self.assertRaisesRegex(ValueError, error):
                suggest_views(scene, parent, peer)
        scene.peer = None
        with self.assertRaisesRegex(ValueError, 'No peer preview'):
            suggest_views(scene, 1, 7)

    def test_expensive_close_up_retries_at_lower_zoom(self):
        scene = self.scene([[0, 0, 0], [2, 0, 0], [0, 2, 0], [40, 0, 0]],
                           [[0, 1, 2]], [1], [7])
        camera = dict(azimuth=0, elevation=90, zoom=5, focus=[1, 1, 0])
        with patch('cym_disagreement_views._MAX_PIXEL_TESTS', 10_000):
            observed = _observe(scene.views, camera, np.array([0]), np.array([[0, 0, 1]]),
                                np.array([2]), np.array([True]))
        self.assertEqual(observed[0]['zoom'], 2)
        self.assertEqual(observed[0]['visibleFaces'], 1)

    def test_raster_budget_and_candidate_count_are_bounded(self):
        scene = self.scene([[0, 0, 0], [2, 0, 0], [0, 2, 0]], [[0, 1, 2]], [1], [7])
        with patch('cym_disagreement_views._MAX_PIXEL_TESTS', 10), \
                patch('cym_disagreement_views._rasterize') as raster, \
                patch.object(scene.views, '_project', wraps=scene.views._project) as project:
            self.assertEqual(suggest_views(scene, 1, 7), [])
        raster.assert_not_called()
        self.assertEqual(project.call_count, 7)


if __name__ == '__main__':
    unittest.main()
