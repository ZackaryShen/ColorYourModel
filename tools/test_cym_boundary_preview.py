import asyncio
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_boundary_preview import BoundaryPreview
from cym_scene import Scene
from cym_views import SIZE
import test_cym_detail_repair as detail_cases
import test_cym_snap as seam_cases
from test_cym_subdivision import patch_mesh


_SUBDIVISION_NAMES = {9: 'coat', 11: 'trim'}
_BOX = [0, 0, SIZE - 1, SIZE - 1]


class BoundaryFixture(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mesh = Path(tmp.name) / 'plate.json'

    def mesh_scene(self, vertices, faces, labels, names):
        self.mesh.write_text(json.dumps(dict(vertices=vertices.tolist(), faces=faces.tolist(),
                                            labels=labels.tolist())))
        scene = Scene(self.mesh)
        scene.names = names.copy()
        return scene

    def subdivision_scene(self):
        return self.mesh_scene(*patch_mesh(), _SUBDIVISION_NAMES)

    @staticmethod
    def view(scene, elevation, **options):
        return scene.render(0, elevation, **options)[1]['view_id']

    def replay(self, scene, expected_operation):
        step, = scene.steps
        self.assertEqual(step['operation'], expected_operation)
        replay = Scene(self.mesh)
        replay.names = scene.names.copy()
        replay.modify(step['operation'], **json.loads(json.dumps(step['parameters'])))
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)


class BoundaryPreviewTests(BoundaryFixture):
    def test_subdivision_requires_two_noncollinear_views_seeing_a_candidate(self):
        scene = self.subdivision_scene()
        update = BoundaryPreview(scene)
        first = self.view(scene, 80)
        with self.assertRaisesRegex(ValueError, 'two or more'):
            update.subdivision([first])
        with self.assertRaisesRegex(ValueError, 'distinct'):
            update.subdivision([first, first])
        for second in (self.view(scene, 80), self.view(scene, -90),
                       self.view(scene, 50, focus=[.5, .5, 0], zoom=4.)):
            with self.subTest(second=second):
                meta, pictures = update.subdivision([first, second])
                self.assertIsNone(meta['preview'])
                self.assertEqual((meta['selectedFaces'], len(pictures)), (3, 2))
        self.assertEqual(meta['cameras'][1]['visibleFaces'], 0)
        hidden_views = [self.view(scene, angle, focus=[.5, .5, 0], zoom=4.) for angle in (80, 50)]
        hidden, _ = update.subdivision(hidden_views)
        self.assertEqual((hidden['selectedFaces'], hidden['visibleFaces'], hidden['hiddenFaces']), (3, 0, 3))
        self.assertIsNone(hidden['preview'])
        np.testing.assert_array_equal(scene.regions.labels, scene.base)

    def test_pending_subdivision_ignores_caller_mutation_and_reports_hidden_faces(self):
        scene = self.subdivision_scene()
        update = BoundaryPreview(scene)
        views = [self.view(scene, angle, focus=[4, 4.55, 0], zoom=7.) for angle in (80, 50)]
        targets = [9, 11]
        meta, pictures = update.subdivision(views, targets=targets)
        self.assertEqual((meta['selectedFaces'], meta['visibleFaces'], meta['hiddenFaces']), (3, 2, 1))
        self.assertEqual([row['visibleFaces'] for row in meta['cameras']], [2, 2])
        self.assertEqual(len(pictures), 2)
        targets[:] = [9]
        result = update.apply(meta['preview'])
        self.assertEqual((result['revision'], result['changedFaces']), (1, 3))
        self.assertEqual(scene.regions.labels[[88, 200, 91]].tolist(), [9, 9, 11])
        self.replay(scene, 'subdivision')
        with self.assertRaisesRegex(ValueError, 'fresh nonempty'):
            update.apply(meta['preview'])
        scene.modify('undo')
        np.testing.assert_array_equal(scene.regions.labels, scene.base)

    def test_filtered_views_and_old_revisions_cannot_authorize_application(self):
        scene = self.subdivision_scene()
        update = BoundaryPreview(scene)
        first = self.view(scene, 80)
        second = self.view(scene, 50)
        for filter_arg in ({'only': [9]}, {'hide': []}, {'clip': [1, 0, 0, 12]}):
            filtered = self.view(scene, 50, **filter_arg)
            with self.subTest(filter_arg=filter_arg), self.assertRaisesRegex(ValueError, 'unfiltered'):
                update.subdivision([first, filtered])
        prior, _ = update.subdivision([first, second])
        scene.modify('rename', names={'binding': 11})
        with self.assertRaisesRegex(ValueError, 'fresh nonempty'):
            update.apply(prior['preview'])
        with self.assertRaisesRegex(ValueError, 'current unfiltered'):
            update.subdivision([first, second])
        self.assertEqual(scene.revision, 1)
        np.testing.assert_array_equal(scene.regions.labels, scene.base)

    def test_empty_proposal_invalidates_old_token_and_replay_does_not_edit(self):
        scene = self.subdivision_scene()
        update = BoundaryPreview(scene)
        views = [self.view(scene, angle) for angle in (80, 50)]
        prior, _ = update.subdivision(views)
        self.assertIsInstance(prior['preview'], str)
        seam, _ = update.seam(views[0], 9, 11, _BOX, [], [], False)
        self.assertEqual((seam['selectedFaces'], seam['preview']), (0, None))
        with self.assertRaisesRegex(ValueError, 'fresh nonempty'):
            update.apply(prior['preview'])
        with self.assertRaisesRegex(ValueError, 'No supported boundary change'):
            scene.modify('seam', left=9, right=11, faces=list(range(len(scene.f))),
                         seeds_left=[], seeds_right=[], allow_unassigned=False)
        self.assertEqual((scene.revision, scene.steps, scene.history), (0, [], []))
        np.testing.assert_array_equal(scene.regions.labels, scene.base)

    def test_pending_seam_keeps_its_reviewed_anchor_list(self):
        fixture = seam_cases.SnapSeamTests()
        mesh = fixture.mesh()
        scene = self.mesh_scene(mesh._vertices, mesh._faces, mesh.labels, fixture.names)
        update = BoundaryPreview(scene)
        seed = int(fixture.strip(fixture.crease, 6, 7)[0])
        anchors = [seed]
        preview, _ = update.seam(self.view(scene, 90), 1, 2, _BOX, anchors, [], False)
        self.assertGreater(preview['selectedFaces'], 0)
        anchors.clear()
        result = update.apply(preview['preview'])
        self.assertEqual(result['changedFaces'], preview['selectedFaces'])
        self.assertEqual(scene.regions.labels[seed], 1)


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install requirements-cym-mcp.txt')
class BoundaryMCPTests(BoundaryFixture):
    def use_server(self, scene):
        from cym_mcp import create_server
        from mcp.server.fastmcp.exceptions import ToolError

        self.server = create_server(scene)
        self.tool_error = ToolError

    def call(self, tool, **arguments):
        result = asyncio.run(self.server.call_tool(tool, arguments))
        blocks = result[0] if isinstance(result, tuple) else result
        return json.loads(blocks[0].text), blocks[1:]

    def test_mcp_subdivision_preview_serializes_two_images_and_uses_latest_token(self):
        scene = self.subdivision_scene()
        self.use_server(scene)
        views = [self.call('rotate_model', azimuth=0, elevation=angle)[0]['view_id'] for angle in (80, 50)]
        prior, _ = self.call('preview_subdivision', view_ids=views)
        proposal, images = self.call('preview_subdivision', view_ids=views, targets=[11])
        self.assertEqual([image.mimeType for image in images], ['image/jpeg', 'image/jpeg'])
        self.assertEqual(proposal['selectedFaces'], 1)
        self.assertEqual(list(proposal['updatedLegend']), ['11'])
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.call('apply_boundary', preview=prior['preview'])
        result, _ = self.call('apply_boundary', preview=proposal['preview'])
        self.assertEqual((result['revision'], result['changedFaces']), (1, 1))
        self.assertEqual(np.flatnonzero(scene.regions.labels != scene.base).tolist(), [91])

    def test_mcp_seam_allows_one_view_and_rejects_unsampled_anchors(self):
        fixture = seam_cases.SnapSeamTests()
        mesh = fixture.mesh()
        scene = self.mesh_scene(mesh._vertices, mesh._faces, mesh.labels, fixture.names)
        self.use_server(scene)
        view = self.view(scene, 90)
        seed = int(fixture.strip(fixture.crease, 6, 7)[0])
        args = dict(view_id=view, left=1, right=2, box=_BOX)
        with self.assertRaisesRegex(self.tool_error, 'Pick the seam anchors'):
            self.call('preview_seam', **args, seeds_left=[seed])
        proposal, images = self.call('preview_seam', **args)
        self.assertEqual((proposal['selectedFaces'], proposal['windowFaces'], len(images)), (24, 512, 1))
        result, _ = self.call('apply_boundary', preview=proposal['preview'])
        self.assertEqual((result['changedFaces'], result['revision']), (24, 1))
        np.testing.assert_array_equal(np.flatnonzero(scene.regions.labels != scene.base), fixture.strip(fixture.crease))
        self.replay(scene, 'seam')

    def test_mcp_retrace_requires_evidence_and_replays_exact_outline_faces(self):
        fixture = detail_cases.DetailRepairTests()
        fixture.mesh = self.mesh
        scene = fixture.plate()
        self.use_server(scene)
        outlines = fixture.pair(scene)
        with self.assertRaises(self.tool_error):
            self.call('preview_retrace', donor=1, target=2, outlines=dict(list(outlines.items())[:1]))
        proposal, images = self.call('preview_retrace', donor=1, target=2, outlines=outlines)
        self.assertEqual((proposal['selectedFaces'], proposal['visibleFaces'], len(images)), (2, 2, 2))
        result, _ = self.call('apply_boundary', preview=proposal['preview'])
        self.assertEqual((result['changedFaces'], result['label'], result['revision']), (2, 2, 1))
        self.assertEqual(scene.steps[0]['parameters']['faces'], [4, 5])
        self.replay(scene, 'outline')
        self.call('revert_preview', action='undo')
        np.testing.assert_array_equal(scene.regions.labels, scene.base)


if __name__ == '__main__':
    unittest.main()
