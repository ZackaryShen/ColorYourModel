import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cym_scene import Scene
from cym_views import SIZE
from test_cym_regions import cube


_FULL = [[0, 0], [SIZE - 1, 0], [SIZE - 1, SIZE - 1], [0, SIZE - 1]]
_LOWER_RIGHT = [620, 620]


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install requirements-cym-mcp.txt')
class TouchupTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from cym_mcp import create_server
        from mcp.server.fastmcp.exceptions import ToolError

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mesh = Path(tmp.name) / 'cube.json'
        vertices, faces = cube()
        self.labels = [9, 9, 9, 9, 2, 0, 7, 7, 2, 3, 7, 7]
        mesh.write_text(json.dumps(dict(vertices=vertices.tolist(), faces=faces.tolist(),
                                       labels=self.labels)))
        self.scene = Scene(mesh)
        self.scene.names = {7: 'lace', 9: 'sole'}
        self.scene.colors = {7: '#b89f61', 9: '#505050'}
        self.server = create_server(self.scene)
        self.tool_error = ToolError

    async def call(self, tool, **arguments):
        result = await self.server.call_tool(tool, arguments)
        blocks = result[0] if isinstance(result, tuple) else result
        return json.loads(blocks[0].text)

    async def view(self, mode='gaps', azimuth=0, **options):
        return await self.call('rotate_model', azimuth=azimuth, elevation=0, mode=mode, **options)

    async def absorb(self, frame, polygon=_FULL):
        return await self.call('absorb_gaps', view_id=frame['view_id'], target=7, polygon=polygon)

    def state(self):
        scene = self.scene
        return (scene.regions.labels.tolist(), scene.names.copy(), scene.colors.copy(),
                scene.revision, list(scene.steps), len(scene.history), list(scene.frames))

    async def test_unfiltered_gaps_absorbs_only_visible_positive_unnamed_faces(self):
        frame = await self.view()
        self.assertEqual((frame['mode'], frame['filtered'], frame['revision']), ('gaps', False, 0))
        edit = await self.absorb(frame)
        self.assertEqual(edit, dict(selectedFaces=1, sourceLabels=1, revision=1, changedFaces=1))
        expected = self.labels.copy()
        expected[4] = 7
        self.assertEqual(self.scene.regions.labels.tolist(), expected)
        self.assertEqual(self.scene.steps[-1]['parameters'], dict(faces=[4], target=7))
        back = await self.view(azimuth=180)
        self.assertEqual((await self.absorb(back))['selectedFaces'], 2)
        expected[8] = expected[9] = 7
        self.assertEqual(self.scene.regions.labels.tolist(), expected)

    async def test_mode_filters_and_stale_frames_cannot_edit(self):
        for mode, options in (('solid', {}), ('named', {}), ('gaps', {'only': [2]}),
                              ('gaps', {'hide': []}), ('gaps', {'clip': [1., 0., 0., 2.]})):
            with self.subTest(mode=mode, options=options):
                frame = await self.view(mode, **options)
                self.assertEqual(frame['filtered'], bool(options))
                before = self.state()
                with self.assertRaisesRegex(self.tool_error, 'current gaps view'):
                    await self.absorb(frame)
                self.assertEqual(self.state(), before)
        frame = await self.view()
        await self.call('rename_regions', names={'shoelace': 7})
        before = self.state()
        with self.assertRaisesRegex(self.tool_error, 'current gaps view'):
            await self.absorb(frame)
        self.assertEqual(self.state(), before)

    async def test_background_outline_cannot_absorb_occluded_faces(self):
        frame = await self.view()
        before = self.state()
        with self.assertRaisesRegex(self.tool_error, 'native face range'):
            await self.absorb(frame, [[0, 0], [10, 0], [10, 10], [0, 10]])
        self.assertEqual(self.state(), before)

    async def test_rename_changes_only_names_and_can_be_undone(self):
        labels, names, colors, *_ = self.state()
        result = await self.call('rename_regions', names={'shoelace': '7'})
        self.assertEqual(result, dict(names={'7': 'shoelace', '9': 'sole'},
                                      revision=1, changedFaces=0))
        self.assertEqual(self.scene.regions.labels.tolist(), labels)
        self.assertEqual(self.scene.colors, colors)
        await self.call('revert_preview', action='undo')
        self.assertEqual(self.scene.names, names)
        self.assertEqual(self.scene.colors, colors)

    async def test_swap_names_is_atomic(self):
        result = await self.call('rename_regions', names={'sole': 7, 'lace': 9})
        self.assertEqual(result['names'], {'7': 'sole', '9': 'lace'})
        self.assertEqual((result['revision'], result['changedFaces']), (1, 0))
        self.assertEqual(self.scene.regions.labels.tolist(), self.labels)
        self.assertEqual(len(self.scene.history), 1)

    async def test_rename_conflicts_and_invalid_names_are_rolled_back(self):
        await self.view()
        before = self.state()
        for names in ({'SOLE': 7}, {'lace': 7, 'insole': 2}, {'toe': 7, 'heel': 7},
                      {'toe': 7, ' reserved ': 9}, {'?': 7}, {'lace': 7}, {}):
            with self.subTest(names=names), self.assertRaises(self.tool_error):
                await self.call('rename_regions', names=names)
            self.assertEqual(self.state(), before)

    async def pick(self, frame, pixel):
        result = await self.call('pick_surface', view_id=frame['view_id'], pixels=[pixel])
        return result['hits'][0]['face']

    async def test_surface_records_same_class_face_once_across_cameras(self):
        first = await self.pick(await self.view(), _LOWER_RIGHT)
        second = await self.pick(await self.view(azimuth=1), _LOWER_RIGHT)
        back = await self.pick(await self.view(azimuth=180), _LOWER_RIGHT)
        self.assertEqual((first, second, back), (4, 4, 8))
        result = await self.call('partition_surface', parents=[2],
                                 seeds={'front lace': [first, second], 'back lace': [back]})
        self.assertEqual((result['revision'], result['changedFaces']), (1, 2))
        step = self.scene.steps[-1]['parameters']
        self.assertEqual(step['seeds'], {'front lace': [4], 'back lace': [8]})

    async def test_surface_rejects_one_face_for_competing_classes(self):
        face = await self.pick(await self.view(), _LOWER_RIGHT)
        before = self.state()
        with self.assertRaisesRegex(self.tool_error, 'more than once'):
            await self.call('partition_surface', parents=[2], seeds={'lace': [face, face], 'sole': [face]})
        self.assertEqual(self.state(), before)


if __name__ == '__main__':
    unittest.main()
