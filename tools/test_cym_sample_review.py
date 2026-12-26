"""Read-only projected triangle review checks against the native raster."""

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from cym_sample_review import inspect_samples
from cym_scene import Scene
from test_cym_regions import cube


class SampleReviewTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch('cym_views.SIZE', 128).start()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        v, f = cube()
        vertices = np.vstack((v, v + [0., 3., 0.]))
        faces = np.vstack((f, f + len(v)))
        labels = [11] * len(f) + [22] * len(f)
        self.path = Path(folder.name) / 'mesh.json'
        self.path.write_text(json.dumps(dict(vertices=vertices.tolist(), faces=faces.tolist(), labels=labels)))
        self.scene = Scene(self.path)

    def make_view(self, azimuth, **kwargs):
        return self.scene.render(azimuth, 0, **kwargs)[1]['view_id']

    def _frame(self, view):
        return self.scene.views._frames[view]

    def _pixel(self, view, target=None):
        frame = self._frame(view)
        eligible = frame.ids >= 0 if target is None else frame.ids == target
        y, x = np.nonzero(eligible)
        self.assertGreater(len(x), 0)
        idx = len(x) // 2
        return [int(x[idx]), int(y[idx])]

    def test_visibility_off_screen_and_same_camera_projection(self):
        front = self.make_view(0)
        back = self.make_view(180)
        beside = self.make_view(90, focus=[.5, .5, .5], zoom=3.0)
        observations = {front: [self._pixel(front)], back: [self._pixel(back)], beside: [self._pixel(beside)]}
        chosen = {key: int(self._frame(key).ids[pixels[0][1], pixels[0][0]]) for key,pixels in observations.items()}
        self.assertLess(chosen[front], 12)
        self.assertGreaterEqual(chosen[back], 12)
        data, images = inspect_samples(self.scene, observations)
        self.assertTrue(data['can_form_silhouette_pair'])
        json.dumps(data, allow_nan=False)
        lookup = {sample['face']: sample for sample in data['faces']}
        source = lookup[chosen[back]]
        self.assertEqual(source['parentId'], 22)
        self.assertEqual(source['sources'], [dict(view=2, pixel=observations[back][0])])
        self.assertEqual(len(images), 3)
        for info, jpeg in zip(data['views'], images, strict=True):
            with Image.open(BytesIO(jpeg)) as im:
                self.assertEqual(im.size, (info['width'], info['height']))
            by_sample = {entry['sample']: entry for entry in info['samples']}
            frame = self._frame(info['view_id'])
            for face, sample in lookup.items():
                entry = by_sample[sample['sample']]
                self.assertEqual(entry['visible_pixels'], int((frame.ids == face).sum()))
                vertices = self.scene.v[self.scene.f[face]]
                xy = (vertices-frame.origin) @ frame.basis[:2].T * frame.scale + 64
                np.testing.assert_allclose(entry['bounds_px'], np.r_[xy.min(axis=0), xy.max(axis=0)], atol=.001)
                if entry['visible_pixels']:
                    x, y = entry['pickable_px']
                    self.assertEqual(frame.ids[y, x], face)
                    self.assertEqual(entry['state'], 'visible')
        states = [{entry['sample']: entry['state'] for entry in info['samples']}[source['sample']] for info in data['views']]
        self.assertEqual(states, ['no_depth_hit', 'visible', 'off_screen'])

    def test_evicted_cache_frame_can_be_reviewed_without_mutation(self):
        front = self.make_view(0)
        back = self.make_view(180)
        observations = {front: [self._pixel(front)], back: [self._pixel(back)]}
        renderer = self.scene.views
        renderer._frames.pop(front)
        cache = renderer._frames.copy()
        history = renderer._history.copy()
        view_metadata = self.scene.frames.copy()
        labels = self.scene.regions.labels.copy()
        vertices, faces = self.scene.v.copy(), self.scene.f.copy()
        result, _ = inspect_samples(self.scene, observations)
        self.assertFalse(result['can_form_silhouette_pair'])
        np.testing.assert_array_equal(self.scene.v, vertices)
        np.testing.assert_array_equal(self.scene.f, faces)
        np.testing.assert_array_equal(self.scene.regions.labels, labels)
        self.assertEqual(self.scene.revision, 0)
        self.assertEqual(self.scene.steps, [])
        self.assertEqual(self.scene.history, [])
        self.assertEqual(self.scene.frames, view_metadata)
        self.assertEqual(list(cache), list(renderer._frames))
        self.assertEqual(list(history), list(renderer._history))
        for key, original in cache.items():
            self.assertIs(renderer._frames[key], original)
        for key, original in history.items():
            self.assertIs(renderer._history[key], original)

    def test_filtered_view_does_not_claim_occlusion(self):
        rear_only = self.make_view(0, only=[22])
        normal = self.make_view(0)
        side = self.make_view(90)
        data, _ = inspect_samples(self.scene, {rear_only: [self._pixel(rear_only)], normal: [self._pixel(normal)],
                                              side: [self._pixel(side)]})
        face = next(row for row in data['faces'] if row['sources'][0]['view'] == 1)
        self.assertTrue(data['views'][0]['filtered'])
        normal_row = next(row for row in data['views'][1]['samples'] if row['sample'] == face['sample'])
        self.assertEqual(normal_row['state'], 'no_depth_hit')
        self.assertNotIn('occluded', normal_row.values())

    def test_background_out_of_bounds_and_stale_requests_are_rejected(self):
        front, side = self.make_view(0), self.make_view(90)
        with self.assertRaisesRegex(ValueError, 'hit the background'):
            inspect_samples(self.scene, {front: [[0, 0]], side: [self._pixel(side)]})
        with self.assertRaisesRegex(ValueError, 'outside view'):
            inspect_samples(self.scene, {front: [[128, 0]], side: [self._pixel(side)]})
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            inspect_samples(self.scene, {'old': [[0, 0]], side: [self._pixel(side)]})
        with self.assertRaisesRegex(ValueError, 'integer'):
            inspect_samples(self.scene, {front: [[False, 0]], side: [self._pixel(side)]})


if __name__ == '__main__':
    unittest.main()
