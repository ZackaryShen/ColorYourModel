import asyncio
import importlib.util
import json
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from cym_scene import Scene
from test_cym_boundary_preview import BoundaryFixture
from test_cym_subdivision import patch_mesh


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install requirements-cym-mcp.txt')
class FootwearPreviewTests(BoundaryFixture):
    def setUp(self):
        super().setUp()
        from cym_mcp import create_server
        from mcp.server.fastmcp.exceptions import ToolError

        vertices, faces, labels = patch_mesh()
        labels[40:42] = 9
        labels[[60, 61, 63]] = 11
        labels[65:70] = [12, 13, 14, 15, 16]
        self.scene = self.mesh_scene(vertices, faces, labels,
                                     {9: 'left shoe', 11: 'left foot', 12: 'left sandal strap',
                                      13: 'right foot', 14: 'right shoe sole', 15: 'left sandal',
                                      16: 'base'})
        self.server = create_server(self.scene, defer_renames=True)
        self.tool_error = ToolError
        self.views = [self.view(self.scene, angle) for angle in (80, 50)]
        self.algorithm = Mock()
        module = patch.dict(sys.modules, cym_footwear=SimpleNamespace(propose_footwear=self.algorithm))
        module.start()
        self.addCleanup(module.stop)

    def call(self, tool, **arguments):
        result = asyncio.run(self.server.call_tool(tool, arguments))
        blocks = result[0] if isinstance(result, tuple) else result
        return json.loads(blocks[0].text), blocks[1:]

    def preview(self, footwear=9, **overrides):
        arguments = dict(view_ids=self.views, footwear=footwear)
        return self.call('preview_footwear_rim', **(arguments | overrides))

    def candidates(self, *faces):
        self.algorithm.side_effect = None
        self.algorithm.return_value = (np.array(faces, dtype=np.intp),
                                       dict(selectedFaces=len(faces), selectedArea=1.,
                                            footwearLength=10., sectionCount=72, supportedSections=65,
                                            usableSections=72, selectedAreaRatio=.16))

    def test_preview_read_only_until_confirmation_and_split_undo(self):
        self.candidates(40, 41)
        original_names = self.scene.names.copy()
        annotations = {tool.name: tool.annotations for tool in asyncio.run(self.server.list_tools())}
        self.assertTrue(annotations['preview_footwear_rim'].readOnlyHint)
        self.assertNotIn('rename_regions', annotations)
        with self.assertRaises(self.tool_error):
            self.call('apply_boundary', preview='unconfirmed')
        proposal, images = self.preview()
        self.assertEqual([image.mimeType for image in images], ['image/jpeg'] * 2)
        self.assertEqual((proposal['selectedFaces'], proposal['visibleFaces']), (2, 2))
        self.assertTrue(all(camera['visibleSeamEdges'] for camera in proposal['cameras']))
        self.assertEqual(proposal['updatedLegend']['82'][0], 'left shoe sole')
        self.assertEqual((self.scene.revision, self.scene.steps, self.scene.history), (0, [], []))
        self.assertEqual(self.scene.names[9], 'left shoe')
        self.assertNotIn(82, self.scene.names)
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)
        confirmed, _ = self.call('apply_boundary', preview=proposal['preview'])
        self.assertEqual((confirmed['label'], confirmed['changedFaces'], confirmed['revision']), (82, 2, 1))
        self.assertEqual(self.scene.names[82], 'left shoe sole')
        np.testing.assert_array_equal(np.flatnonzero(self.scene.regions.labels != self.scene.base), [40, 41])
        step, = json.loads(json.dumps(self.scene.steps))
        replay = Scene(self.mesh)
        replay.names = original_names
        replay.modify(step['operation'], **step['parameters'])
        self.assertEqual(replay.names, self.scene.names)
        np.testing.assert_array_equal(replay.regions.labels, self.scene.regions.labels)
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.call('apply_boundary', preview=proposal['preview'])
        self.views = [self.view(self.scene, angle) for angle in (80, 50)]
        with self.assertRaisesRegex(self.tool_error, 'existing sole'):
            self.preview(name='left outsole')
        self.call('revert_preview', action='undo')
        self.assertNotIn(82, self.scene.names)
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)

    def test_apply_exact_same_side_foot_faces_to_existing_sandal(self):
        self.candidates(60, 61)
        original_names = self.scene.names.copy()
        proposal, _ = self.preview(15, foot=11, strap=12)
        self.assertEqual(proposal['updatedLegend']['15'][0], 'left sandal')
        self.assertTrue(all(camera['visibleSeamEdges'] for camera in proposal['cameras']))
        self.call('apply_boundary', preview=proposal['preview'])
        self.assertEqual(self.scene.names, original_names)
        np.testing.assert_array_equal(self.scene.regions.labels[[60, 61, 65]], [15, 15, 12])
        step, = self.scene.steps
        self.assertEqual(step['operation'], 'outline')
        self.assertEqual(step['parameters'], dict(parents=[11], name='left sandal', faces=[60, 61]))

    def test_discards_old_revision_and_noncorroborating_or_filtered_views(self):
        self.candidates(40)
        proposal, _ = self.preview()
        self.scene.modify('rename', names={'plinth': 16})
        with self.assertRaises(self.tool_error):
            self.call('apply_boundary', preview=proposal['preview'])
        with self.assertRaisesRegex(self.tool_error, 'current unfiltered'):
            self.preview()
        first = self.view(self.scene, 80)
        same_angle = self.view(self.scene, 80)
        elsewhere = self.view(self.scene, 50, focus=[8., 8., 0.], zoom=6.)
        for other in (same_angle, elsewhere):
            proposal, _ = self.preview(view_ids=[first, other])
            self.assertIsNone(proposal['preview'])
        filtered = self.view(self.scene, 50, only=[9])
        with self.assertRaisesRegex(self.tool_error, 'unfiltered'):
            self.preview(view_ids=[first, filtered])
        with self.assertRaises(self.tool_error):
            self.preview(view_ids=[first])
        self.assertEqual(self.scene.revision, 1)
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)

    def test_visible_bottom_or_foot_interior_does_not_authorize_rim(self):
        for footwear, foot, faces in ((9, None, (40, 41)), (15, 11, (60, 61))):
            with self.subTest(footwear=footwear):
                self.candidates(*faces)
                triangle_points = self.scene.v[self.scene.f[faces[0]]]
                focus = triangle_points.mean(axis=0)
                views = [self.view(self.scene, angle, focus=focus, zoom=50.) for angle in (80, 50)]
                proposal, images = self.preview(footwear, view_ids=views, foot=foot)
                self.assertEqual(len(images), 2)
                self.assertTrue(all(camera['visibleFaces'] for camera in proposal['cameras']))
                self.assertIsNone(proposal['preview'])
                self.assertEqual([camera['visibleSeamEdges'] for camera in proposal['cameras']], [0, 0])
                one_seam, _ = self.preview(footwear, foot=foot, view_ids=[self.views[0], views[1]])
                self.assertGreater(one_seam['cameras'][0]['visibleSeamEdges'], 0)
                self.assertIsNone(one_seam['preview'])
        self.assertEqual(self.scene.revision, 0)
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)

    def test_occluded_shared_edge_does_not_count_at_an_overlapping_silhouette(self):
        from cym_mcp import create_server

        vertices = np.array([[-1, 0, 0], [1, 0, 0], [0, 1, .5], [0, 2, 0],
                             [-2, -.4, 1], [2, -.4, 1], [2, .4, 1], [-2, .4, 1]])
        faces = np.array([[0, 1, 2], [1, 0, 3], [4, 5, 6], [4, 6, 7]])
        scene = self.mesh_scene(vertices, faces, np.array([9, 9, 16, 16]),
                                {9: 'left shoe', 16: 'base'})
        self.server = create_server(scene)
        self.candidates(0)
        self.views = [scene.render(az, el)[1]['view_id'] for az, el in ((0, 90), (180, 63))]
        for view_id in self.views:
            self.assertTrue({0, 1}.issubset(scene.views.visible_faces(view_id)))
        proposal, _ = self.preview()
        self.assertIsNone(proposal['preview'])
        self.assertEqual([camera['visibleSeamEdges'] for camera in proposal['cameras']], [0, 0])

    def test_rejects_ambiguous_and_nonleading_sides(self):
        self.candidates(60)
        for name in ('red right sandal', 'red left sandal', 'left right sandal',
                     'left left sandal', 'sandal (right)', 'R sandal', 'sandal L'):
            with self.subTest(name=name):
                self.scene.modify('rename', names={name: 15})
                self.views = [self.view(self.scene, angle) for angle in (80, 50)]
                with self.assertRaisesRegex(self.tool_error, 'side'):
                    self.preview(15, foot=11, strap=12)
        self.scene.modify('rename', names={'left sandal': 15, 'foot right': 11})
        self.views = [self.view(self.scene, angle) for angle in (80, 50)]
        with self.assertRaisesRegex(self.tool_error, 'side'):
            self.preview(15, foot=11, strap=12)

    def test_existing_sole_variants_protect_same_shoe(self):
        self.candidates(40)
        for name in ('left outsole', 'left-shoe-sole', 'LeftShoeSole', 'shoe sole (left)',
                     'Left Out Soles', 'sole of left shoe'):
            with self.subTest(name=name):
                self.scene.modify('rename', names={name: 14})
                self.views = [self.view(self.scene, angle) for angle in (80, 50)]
                with self.assertRaisesRegex(self.tool_error, 'existing sole'):
                    self.preview(name='left rubber sole')

    def test_rejects_conflicting_ids_names_and_existing_sole(self):
        self.candidates(40)
        for overrides in (dict(footwear=0), dict(footwear=80), dict(footwear=16),
                          dict(footwear=14), dict(name='left SHOE SOLE  '), dict(name='plinth'),
                          dict(name='left sandal'), dict(name='right sole'), dict(name='RIGHT SHOE SOLE'),
                          dict(footwear=15, foot=13, strap=12), dict(footwear=15, foot=11, strap=11),
                          dict(footwear=15, foot=11, strap=16),
                          dict(footwear=15, foot=11, name='left sandal sole')):
            with self.subTest(overrides=overrides), self.assertRaises(self.tool_error):
                self.preview(**overrides)
        self.scene.modify('rename', names={'left shoe sole': 14})
        self.views = [self.view(self.scene, angle) for angle in (80, 50)]
        with self.assertRaisesRegex(self.tool_error, 'existing sole'):
            self.preview(name='left outsole')

    def test_weak_geometry_or_wrong_source_cannot_be_applied(self):
        self.candidates(40)
        valid, _ = self.preview()
        self.algorithm.side_effect = ValueError('No supported rim')
        with self.assertRaisesRegex(self.tool_error, 'No supported rim'):
            self.preview()
        with self.assertRaisesRegex(self.tool_error, 'fresh nonempty'):
            self.call('apply_boundary', preview=valid['preview'])
        self.candidates(60, 65)
        with self.assertRaises(self.tool_error):
            self.preview(15, foot=11, strap=12)
        self.assertEqual((self.scene.revision, self.scene.steps), (0, []))
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)
