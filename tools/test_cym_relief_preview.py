"""Exercise relief extraction from depth-tested mesh faces through the MCP tools."""

import base64
import importlib.util
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from cym_relief_preview import ReliefPreview
from cym_scene import Scene


_BOX = [260, 300, 505, 465]
_FLAT_BOX = [260, 270, 505, 320]


def write_plate(path):
    vertices, faces, labels = [], [], []
    # Front of the plate is -Y. The second patch occludes the third one.
    for x0, x1, z0, z1, y, label in ((-4, 4, -4, 4, 0, 7),
                                      (-1.8, -.8, -.6, .6, -.4, 7),
                                      (-1.8, -.8, -.6, .6, -.2, 7),
                                      (.8, 1.8, -.6, .6, -.4, 9)):
        i = len(vertices)
        vertices.extend([(x0, y, z0), (x1, y, z0), (x1, y, z1), (x0, y, z1)])
        faces.extend([(i, i + 1, i + 2), (i, i + 2, i + 3)])
        labels.extend([label, label])
    path.write_text(json.dumps(dict(vertices=vertices, faces=faces, labels=labels)))


class ReliefPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.plate = Path(tmp.name) / 'plate.json'
        write_plate(self.plate)
        self.scene = self.new_scene()

    def new_scene(self):
        scene = Scene(self.plate)
        scene.names = {7: 'jacket', 9: 'buckle'}
        return scene

    def test_real_depth_fit_excludes_hidden_and_other_parent_faces(self):
        scene = self.scene
        _, frame = scene.render(0, 0, zoom=.5)
        faces, fits = scene.views.relief_faces(frame['view_id'], 7, [_BOX], 'raised')
        self.assertEqual(faces.tolist(), [2, 3])
        self.assertEqual(fits[0]['status'], 'ok')
        self.assertEqual(fits[0]['components'], 1)
        np.testing.assert_array_equal(scene.views.visible_faces(frame['view_id']), [0, 1, 2, 3, 6, 7])
        preview, jpeg = ReliefPreview(scene).preview(frame['view_id'], 7, [_BOX])
        self.assertEqual(preview['selectedFaces'], 2)
        self.assertIsInstance(preview['preview'], str)
        with Image.open(BytesIO(jpeg)) as overlay:
            red, green, blue = overlay.getpixel((325, 383))
            self.assertGreater(min(green, blue) - red, 70)
        np.testing.assert_array_equal(scene.regions.labels, scene.base)
        self.assertEqual(scene.revision, 0)

    def test_visible_pixel_vote_requires_strictly_more_than_half(self):
        views = self.scene.views
        _, frame = self.scene.render(0, 0, zoom=.45)
        ids, _, _ = views.label_raster(frame['view_id'])
        mask = np.zeros_like(ids, dtype=bool)
        for face, extra in ((2, 1), (3, 0)):
            pixels = np.flatnonzero(ids.ravel() == face)
            self.assertEqual(len(pixels) % 2, 0)
            mask.flat[pixels[:len(pixels) // 2 + extra]] = True
        with patch('cym_relief.relief_mask', return_value=(mask, {'status': 'ok'})):
            faces, _ = views.relief_faces(frame['view_id'], 7, [_BOX], 'raised')
        self.assertEqual(faces.tolist(), [2])


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install requirements-cym-mcp.txt')
class ReliefMCPTests(unittest.TestCase):
    def setUp(self):
        from cym_mcp import create_server
        from mcp.server.fastmcp.exceptions import ToolError

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.plate = Path(tmp.name) / 'plate.json'
        write_plate(self.plate)
        self.scene = Scene(self.plate)
        self.scene.names = {7: 'jacket', 9: 'buckle'}
        self.server = create_server(self.scene)
        self.tool_error = ToolError

    def call(self, tool, **args):
        import asyncio
        result = asyncio.run(self.server.call_tool(tool, args))
        blocks = result[0] if isinstance(result, tuple) else result
        return json.loads(blocks[0].text), blocks[1:]

    def view(self, **options):
        frame, _ = self.call('rotate_model', azimuth=0, elevation=0, zoom=.5, **options)
        return frame['view_id']

    def preview(self, view_id, box=_BOX):
        return self.call('preview_relief', view_id=view_id, parent=7, boxes=[box])

    def apply(self, token, name='button'):
        return self.call('apply_relief', preview=token, name=name)[0]

    def test_apply_undo_and_replay_record_only_native_faces(self):
        preview, images = self.preview(self.view())
        self.assertEqual(images[0].mimeType, 'image/jpeg')
        self.assertTrue(base64.b64decode(images[0].data).startswith(b'\xff\xd8'))
        self.assertEqual(self.scene.revision, 0)
        result = self.apply(preview['preview'])
        target = result['label']
        self.assertEqual((result['selectedFaces'], result['changedFaces']), (2, 2))
        expected = [7, 7, target, target, 7, 7, 9, 9]
        np.testing.assert_array_equal(self.scene.regions.labels, expected)
        step, = self.scene.steps
        self.assertEqual(step, dict(operation='outline',
                                    parameters=dict(parents=[7], name='button', faces=[2, 3])))
        replay = Scene(self.plate)
        replay.names = {7: 'jacket', 9: 'buckle'}
        self.assertEqual(replay.modify(step['operation'], **step['parameters']), result)
        np.testing.assert_array_equal(replay.regions.labels, expected)
        self.call('revert_preview', action='undo')
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)
        self.assertEqual(self.scene.names, {7: 'jacket', 9: 'buckle'})
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.apply(preview['preview'])

    def test_empty_and_superseded_previews_cannot_be_applied(self):
        frame = self.view()
        valid, _ = self.preview(frame)
        empty, _ = self.preview(frame, _FLAT_BOX)
        self.assertIsNone(empty['preview'])
        self.assertEqual(empty['selectedFaces'], 0)
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.apply(valid['preview'])
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.apply('missing-token')
        self.assertEqual(self.scene.revision, 0)
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)

    def test_filter_and_revision_guards_block_stale_selection(self):
        for options in ({'only': [7]}, {'hide': []}, {'clip': [1., 0., 0., 10.]}):
            with self.subTest(options=options), self.assertRaisesRegex(self.tool_error, 'unfiltered'):
                self.preview(self.view(**options))
        frame = self.view()
        preview, _ = self.preview(frame)
        self.call('rename_regions', names={'coat': 7})
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.apply(preview['preview'])
        with self.assertRaisesRegex(self.tool_error, 'unfiltered'):
            self.preview(frame)
        self.assertEqual(self.scene.revision, 1)
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)

    def test_conflicting_parent_name_is_atomic(self):
        preview, _ = self.preview(self.view())
        with self.assertRaisesRegex(self.tool_error, 'distinct destination'):
            self.apply(preview['preview'], name='jacket')
        self.assertEqual(self.scene.revision, 0)
        self.assertEqual(self.scene.steps, [])
        self.assertEqual(self.scene.names, {7: 'jacket', 9: 'buckle'})
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)
        result = self.apply(preview['preview'], name='buckle')
        self.assertEqual((result['label'], result['changedFaces']), (9, 2))


if __name__ == '__main__':
    unittest.main()
