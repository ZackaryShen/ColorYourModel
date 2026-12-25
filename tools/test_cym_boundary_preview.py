import asyncio
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_boundary_preview import BoundaryPreview
from cym_scene import Scene
from cym_views import SIZE
import test_cym_detail_repair as detail_cases
import test_cym_groove as groove_cases
import test_cym_snap as seam_cases
import test_cym_wrap as wrap_cases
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

    def test_mcp_refit_preserves_named_anchor_and_replays_only_visible_extensions(self):
        fixture = detail_cases.DetailRepairTests()
        fixture.mesh = self.mesh
        scene = fixture.plate(extra=(.05, .1, .05, .1, 3))
        self.use_server(scene)
        views = fixture.refit_views(scene, zoom=.55)
        frames = fixture.refit_frames(scene, views)
        self.enterContext(patch.object(scene.views, '_get_frame', side_effect=lambda view, **_: frames[view]))
        self.enterContext(patch('cym_detail_repair.relief_mask', side_effect=fixture.positive_depth_fit))
        args = dict(donor=1, target=2, view_ids=views)
        first, _ = self.call('preview_relief_refit', **args)
        with self.assertRaises(self.tool_error):
            self.call('preview_relief_refit', **dict(args, view_ids=views[:1]))
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.call('apply_boundary', preview=first['preview'])
        proposal, images = self.call('preview_relief_refit', **args)
        self.assertEqual(len(images), 2)
        self.assertTrue(all(v['depthEvidence']['status'] == 'ok' for v in proposal['views']))
        self.assertGreater(proposal['visibleFaces'], 0)
        self.assertEqual(proposal['hiddenFaces'], 0)
        np.testing.assert_array_equal(scene.regions.labels, scene.base)
        result, _ = self.call('apply_boundary', preview=proposal['preview'])
        self.assertEqual((result['changedFaces'], result['label']), (proposal['visibleFaces'], 2))
        self.assertTrue(np.all(scene.base[scene.steps[0]['parameters']['faces']] == 1))
        with self.assertRaises(self.tool_error):
            self.call('preview_relief_refit', **args)
        self.replay(scene, 'outline')
        self.call('revert_preview', action='undo')
        np.testing.assert_array_equal(scene.regions.labels, scene.base)

    def test_mcp_refit_on_flat_surface_cannot_authorize_an_edit(self):
        fixture = detail_cases.DetailRepairTests()
        fixture.mesh = self.mesh
        scene = fixture.plate()
        self.use_server(scene)
        views = fixture.refit_views(scene, zoom=.55)
        proposal, _ = self.call('preview_relief_refit', donor=1, target=2, view_ids=views)
        self.assertIsNone(proposal['preview'])
        self.assertEqual(proposal['selectedFaces'], 0)
        np.testing.assert_array_equal(scene.regions.labels, scene.base)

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

    def groove_inputs(self):
        mesh, across, along = groove_cases._mesh(angle=15.)
        scene = self.mesh_scene(mesh.v, mesh.f, mesh.regions.labels, mesh.names)
        self.use_server(scene)
        first, other = (self.call('rotate_model', azimuth=0, elevation=el)[0] for el in (90, 55))
        trace = [groove_cases._pixel(first, 0., t, across, along) for t in (-.9, 0., .9)]
        return scene, dict(view_ids=[first['view_id'], other['view_id']],
                           path=trace, side=groove_cases._pixel(first, .08, 0., across, along),
                           parent=groove_cases._PARENT, name='pocket welt')

    def test_mcp_groove_requires_two_views_and_replays_the_authorized_side(self):
        scene, args = self.groove_inputs()
        proposal, images = self.call('preview_groove', **args)
        self.assertEqual(len(images), 2)
        self.assertGreater(proposal['selectedFaces'], 0)
        self.assertEqual(proposal['hiddenFaces'], 0)
        self.assertIsInstance(proposal['preview'], str)
        self.assertNotIn(args['name'], scene.names.values())
        np.testing.assert_array_equal(scene.regions.labels, scene.base)
        row, _ = self.call('apply_boundary', preview=proposal['preview'])
        self.assertEqual(row['changedFaces'], proposal['selectedFaces'])
        self.assertEqual(scene.names[row['label']], args['name'])
        self.replay(scene, 'outline')
        self.call('revert_preview', action='undo')
        np.testing.assert_array_equal(scene.regions.labels, scene.base)
        self.assertNotIn(args['name'], scene.names.values())

    def test_mcp_groove_blocks_unsupported_and_conflicting_proposals(self):
        scene, args = self.groove_inputs()
        valid, _ = self.call('preview_groove', **args)
        for override in (dict(view_ids=args['view_ids'][:1]), dict(name='?'),
                         dict(name=scene.names[args['parent']])):
            with self.assertRaises(self.tool_error):
                self.call('preview_groove', **{**args, **override})
        with self.assertRaises(self.tool_error):
            self.call('apply_boundary', preview=valid['preview'])
        flat, _ = self.call('preview_groove', **{**args, 'path': [[15, 130], [100, 130]]})
        self.assertIsNone(flat['preview'])
        self.assertEqual(flat['selectedFaces'], 0)

    def wrap_views(self, azimuths=(0, 180), **options):
        return [self.call('rotate_model', azimuth=azimuth, elevation=50,
                          focus=[0., 0., .1], zoom=2., **options)[0]['view_id']
                for azimuth in azimuths]

    def test_mcp_wrap_two_views_apply_replay_and_undo_exact_wall_faces(self):
        mesh, groups = wrap_cases._plate()
        scene = self.mesh_scene(mesh._vertices, mesh._faces, mesh.labels, wrap_cases._NAMES)
        self.use_server(scene)
        donor, detail = wrap_cases._DONOR, wrap_cases._TARGET
        views = self.wrap_views(azimuths=(0, 45))
        proposal, images = self.call('preview_wrap', view_ids=views, donor=donor, targets=[detail])
        wall = np.r_[groups['upper wall'], groups['lower wall']]
        self.assertEqual(proposal['selectedFaces'], len(wall))
        self.assertEqual([image.mimeType for image in images], ['image/jpeg', 'image/jpeg'])
        self.assertTrue(all(row['visibleFaces'] > 0 for row in proposal['cameras']))
        self.assertGreater(proposal['hiddenFaces'], 0)
        self.assertIsInstance(proposal['preview'], str)
        np.testing.assert_array_equal(scene.regions.labels, scene.base)

        result, _ = self.call('apply_boundary', preview=proposal['preview'])
        self.assertEqual((result['revision'], result['changedFaces']), (1, len(wall)))
        np.testing.assert_array_equal(np.flatnonzero(scene.regions.labels != scene.base), wall)
        np.testing.assert_array_equal(scene.regions.labels[wall], np.full(len(wall), detail))
        self.replay(scene, 'wrap')
        self.call('revert_preview', action='undo')
        np.testing.assert_array_equal(scene.regions.labels, scene.base)
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.call('apply_boundary', preview=proposal['preview'])

    def test_mcp_wrap_refuses_to_authorize_an_unseen_independent_detail(self):
        for hidden_target in (wrap_cases._TARGET, wrap_cases._THIRD):
            with self.subTest(hidden_target=hidden_target):
                first, _ = wrap_cases._plate()
                hidden, _ = wrap_cases._plate()
                detail, donor = wrap_cases._TARGET, wrap_cases._DONOR
                hidden.labels[hidden.labels == detail] = hidden_target
                labels = np.r_[first.labels, hidden.labels]
                vertices = np.vstack((first._vertices, hidden._vertices + [12., 0., 0.]))
                faces = np.vstack((first._faces, hidden._faces + len(first._vertices)))
                scene = self.mesh_scene(vertices, faces, labels, wrap_cases._NAMES)
                self.use_server(scene)
                targets = sorted({detail, hidden_target})
                candidates, _ = scene.propose_boundary('wrap', donor=donor, targets=targets)
                self.assertTrue(any(face >= len(first.labels) for face in candidates[hidden_target]))
                views = self.wrap_views()
                for view in views:
                    self.assertTrue((scene.views.visible_faces(view) < len(first.labels)).all())

                proposal, _ = self.call('preview_wrap', view_ids=views, donor=donor, targets=targets)
                self.assertGreater(proposal['visibleFaces'], 0)
                self.assertIsNone(proposal['preview'])
                with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
                    self.call('apply_boundary', preview='unapproved-wrap')
                self.assertEqual((scene.revision, scene.steps), (0, []))
                np.testing.assert_array_equal(scene.regions.labels, labels)

    def test_mcp_wrap_rejects_single_filtered_and_expired_camera_evidence(self):
        mesh, _ = wrap_cases._plate()
        scene = self.mesh_scene(mesh._vertices, mesh._faces, mesh.labels, wrap_cases._NAMES)
        self.use_server(scene)
        args = dict(donor=wrap_cases._DONOR, targets=[wrap_cases._TARGET])
        views = self.wrap_views()
        with self.assertRaisesRegex(self.tool_error, 'at least two directions'):
            self.call('preview_wrap', view_ids=views[:1], **args)
        nearby, _ = self.call('preview_wrap', view_ids=self.wrap_views(azimuths=(0, 5)), **args)
        self.assertIsNone(nearby['preview'])
        with self.assertRaisesRegex(self.tool_error, 'unfiltered'):
            self.call('preview_wrap', view_ids=self.wrap_views(hide=[]), **args)
        proposal, _ = self.call('preview_wrap', view_ids=views, **args)
        self.assertIsInstance(proposal['preview'], str)
        self.call('rename_regions', names={'etched mark': wrap_cases._TARGET})
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.call('apply_boundary', preview=proposal['preview'])
        with self.assertRaisesRegex(self.tool_error, 'current unfiltered'):
            self.call('preview_wrap', view_ids=views, **args)
        self.assertEqual(scene.revision, 1)
        np.testing.assert_array_equal(scene.regions.labels, scene.base)


if __name__ == '__main__':
    unittest.main()
