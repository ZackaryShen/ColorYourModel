import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from cym_enclosed_preview import EnclosedPreview
from cym_scene import Scene
from test_cym_enclosed import _NAMES, grid


class EnclosedPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mesh = Path(tmp.name) / 'plate.json'
        front_v, front_f, front_labels = grid()
        back_v, back_f, back_labels = grid(reserve=False)
        front_labels[200] = 7
        back_labels = [11] * len(back_labels)
        back_labels[200] = 7
        self.front_face = 200
        self.back_face = len(front_f) + 200
        off = len(front_v)
        vertices = front_v + [(x, y, z - 1) for x, y, z in back_v]
        faces = front_f + [tuple(i + off for i in face) for face in back_f]
        self.mesh.write_text(json.dumps(dict(vertices=vertices, faces=faces,
                                            labels=front_labels + back_labels)))
        self.scene = self.new_scene()
        self.editor = EnclosedPreview(self.scene)

    def new_scene(self):
        scene = Scene(self.mesh)
        scene.names = dict(_NAMES)
        scene.colors = {7: '#d8c09e', 9: '#4a4240', 11: '#4a4240'}
        return scene

    def view(self, elevation=90, **options):
        return self.scene.render(0, elevation, **options)[1]['view_id']

    def test_preview_distinguishes_visible_faces_from_model_wide_scope(self):
        frame = self.view()
        meta, jpeg = self.editor.preview(frame, 7, [9, 11])
        self.assertEqual((meta['selectedFaces'], meta['visibleFaces'], meta['hiddenFaces']), (2, 1, 1))
        self.assertEqual(meta['changeScope'], 'allSelectedFaces')
        self.assertEqual(meta['byTarget'][9]['visibleFaces'], 1)
        self.assertEqual(meta['byTarget'][11]['visibleFaces'], 0)
        self.assertIsInstance(meta['preview'], str)
        json.dumps(meta, allow_nan=False)
        labels = self.scene.regions.labels.copy()
        raster, _, _ = self.scene.views.label_raster(frame)
        with Image.open(BytesIO(jpeg)) as overlay:
            pixels = np.asarray(overlay, dtype=np.int16)
            r, g, b = np.median(pixels[raster == self.front_face], axis=0)
            self.assertGreater(min(r, g) - b, 70)
            r, g, b = np.median(pixels[raster == self.front_face + 1], axis=0)
            self.assertGreater(b - r, 35)
        np.testing.assert_array_equal(self.scene.regions.labels, labels)
        self.assertEqual(self.scene.history, [])

    def test_nonempty_but_hidden_and_empty_previews_never_get_a_token(self):
        frame = self.view()
        front, _ = self.editor.preview(frame, 7, [9])
        hidden, _ = self.editor.preview(frame, 7, [11])
        self.assertEqual((hidden['selectedFaces'], hidden['visibleFaces']), (1, 0))
        self.assertIsNone(hidden['preview'])
        with self.assertRaisesRegex(ValueError, 'fresh enclosed'):
            self.editor.apply(front['preview'])
        with self.assertRaisesRegex(ValueError, 'fresh enclosed'):
            self.editor.apply(hidden['preview'])
        reverse, _ = self.editor.preview(self.view(-90), 7, [11])
        self.assertEqual(reverse['visibleFaces'], 1)
        self.assertIsInstance(reverse['preview'], str)
        empty, _ = self.editor.preview(frame, 9, [7])
        self.assertEqual(empty['selectedFaces'], 0)
        self.assertIsNone(empty['preview'])
        self.assertEqual(self.scene.revision, 0)

    def test_filter_and_revision_guards_reject_render_and_apply(self):
        for options in ({'only': [7, 9]}, {'hide': []}, {'clip': [0, 0, 1, 1]}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, 'unfiltered'):
                self.editor.preview(self.view(**options), 7, [9])
        frame = self.view()
        older, _ = self.editor.preview(frame, 7, [9])
        latest, _ = self.editor.preview(frame, 7, [9])
        with self.assertRaisesRegex(ValueError, 'fresh enclosed'):
            self.editor.apply(older['preview'])
        self.scene.modify('rename', names={'face': 7})
        with self.assertRaisesRegex(ValueError, 'fresh enclosed'):
            self.editor.apply(latest['preview'])
        with self.assertRaisesRegex(ValueError, 'unfiltered'):
            self.editor.preview(frame, 7, [9])
        self.assertEqual(self.scene.revision, 1)
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)

    def test_approved_scope_is_frozen_and_can_be_undone_and_replayed(self):
        colors = self.scene.colors.copy()
        targets = [9, 11]
        meta, _ = self.editor.preview(self.view(), 7, targets, max_faces=1)
        targets[:] = [9]
        meta['targets'].clear()
        result = self.editor.apply(meta['preview'])
        self.assertEqual((result['changedFaces'], result['revision']), (2, 1))
        expected = self.scene.base.copy()
        expected[self.front_face], expected[self.back_face] = 9, 11
        np.testing.assert_array_equal(self.scene.regions.labels, expected)
        self.assertEqual(self.scene.colors, colors)
        step, = self.scene.steps
        self.assertEqual(step, dict(operation='enclosed', parameters=dict(donor=7, targets=[9, 11], max_faces=1)))
        replay = self.new_scene()
        self.assertEqual(replay.modify(step['operation'], **step['parameters']), result)
        np.testing.assert_array_equal(replay.regions.labels, expected)
        self.scene.modify('undo')
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)
        self.assertEqual(self.scene.colors, colors)
        with self.assertRaisesRegex(ValueError, 'fresh enclosed'):
            self.editor.apply(meta['preview'])

    def test_empty_direct_replay_is_atomic(self):
        with self.assertRaisesRegex(ValueError, 'No enclosed islands'):
            self.scene.modify('enclosed', donor=9, targets=[7])
        self.assertEqual((self.scene.revision, self.scene.history, self.scene.steps), (0, [], []))
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)


if __name__ == '__main__':
    unittest.main()
