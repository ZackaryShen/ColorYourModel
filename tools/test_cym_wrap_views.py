"""Regression coverage for read-only camera hints on invisible wrap components."""

import asyncio
import importlib.util
import json
import unittest
from unittest.mock import patch

import numpy as np

from cym_boundary_preview import BoundaryPreview
from cym_disagreement_views import suggest_wrap_views
from test_cym_boundary_preview import BoundaryFixture
from test_cym_disagreement_views import _BOX_FACES, _BOX_VERTICES
from test_cym_wrap import _DONOR, _NAMES, _TARGET, _THIRD, _plate


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install requirements-cym-mcp.txt')
class WrapViewTests(BoundaryFixture):
    def test_full_view_hint_finds_unseen_component_of_already_visible_target(self):
        from cym_mcp import create_server

        mesh, _ = _plate()
        vertices = np.vstack((mesh._vertices, mesh._vertices + [12., 0., 0.]))
        faces = np.vstack((mesh._faces, mesh._faces + len(mesh._vertices)))
        labels = np.tile(mesh.labels, 2)
        scene = self.mesh_scene(vertices, faces, labels, _NAMES)
        server = create_server(scene)

        def call(tool, **args):
            result = asyncio.run(server.call_tool(tool, args))
            blocks = result[0] if isinstance(result, tuple) else result
            return json.loads(blocks[0].text)

        first = [call('rotate_model', azimuth=az, elevation=50, focus=[0., 0., .1], zoom=2.)['view_id']
                 for az in (0, 45)]
        cached = list(scene.views._frames.items())
        history = list(scene.views._history.items())
        frames = scene.frames.copy()
        params = dict(view_ids=first, donor=_DONOR, targets=[_TARGET])
        preview = call('preview_wrap', **params)
        self.assertIsNone(preview['preview'])
        self.assertEqual(preview['unseenTargets'], [_TARGET])
        self.assertEqual(preview['byTarget'][str(_TARGET)]['unseenComponents'], 1)
        self.assertEqual(scene.frames, frames)
        self.assertEqual(list(scene.views._frames), [key for key, _ in cached])
        self.assertTrue(all(scene.views._frames[key] is frame for key, frame in cached))
        self.assertEqual(list(scene.views._history.items()), history)
        self.assertEqual((scene.revision, scene.steps), (0, []))
        np.testing.assert_array_equal(scene.regions.labels, labels)

        suggestion, = preview['suggestedViews']
        self.assertEqual(suggestion['target'], _TARGET)
        self.assertEqual(suggestion['visibleComponents'], 1)
        camera = call('rotate_model', **suggestion['camera'])
        self.assertFalse(camera['filtered'])
        components = {}
        scene.propose_boundary('wrap', donor=_DONOR, targets=[_TARGET], components=components)
        changed, _ = components[_TARGET]
        changed = changed[changed >= len(mesh.labels)]
        hit = np.intersect1d(changed, scene.views.visible_faces(camera['view_id']))
        self.assertEqual(hit.size, suggestion['visibleFaces'])
        self.assertGreater(hit.size, 0)

        ready = call('preview_wrap', **{**params, 'view_ids': [*first, camera['view_id']]})
        self.assertEqual(ready['unseenTargets'], [])
        self.assertIsInstance(ready['preview'], str)
        self.assertNotIn('suggestedViews', ready)
        np.testing.assert_array_equal(scene.regions.labels, labels)

    def test_enclosed_change_yields_no_hint_or_authorization(self):
        vertices = np.asarray(_BOX_VERTICES + [[-1, -1, 0], [1, -1, 0], [0, 1, 0]], float)
        faces = np.asarray(_BOX_FACES + [[8, 9, 10]])
        labels = np.array([_DONOR] * 12 + [_TARGET])
        scene = self.mesh_scene(vertices, faces, labels, _NAMES)
        boundary = BoundaryPreview(scene)
        current = [scene.render(az, 40)[1]['view_id'] for az in (0, 40)]
        count = len(_BOX_FACES)

        def propose(operation, **args):
            self.assertEqual(operation, 'wrap')
            args['components'][_TARGET] = (np.array([count]), np.array([0]))
            return {_DONOR: [count]}, {'byTarget': {_TARGET: {}}}

        with patch.object(scene, 'propose_boundary', side_effect=propose):
            blocked, _ = boundary.wrap(current, _DONOR, [_TARGET])
        self.assertEqual(blocked['unseenTargets'], [_TARGET])
        self.assertFalse(blocked.get('suggestedViews'))
        self.assertIsNone(blocked['preview'])
        self.assertIsNone(boundary.pending)
        self.assertEqual((scene.revision, scene.steps), (0, []))
        np.testing.assert_array_equal(scene.regions.labels, labels)

    def test_target_projection_and_render_budgets(self):
        vertices = np.asarray(_BOX_VERTICES, float)
        faces = np.asarray(_BOX_FACES)
        scene = self.mesh_scene(vertices, faces, np.ones(len(faces), dtype=int), {1: 'shell'})
        unseen = {index + 1: (np.array([index]), np.array([0])) for index in range(3)}
        with patch('cym_disagreement_views._raster_faces', return_value=None) as budget, \
                patch('cym_disagreement_views._rasterize') as raster:
            self.assertEqual(suggest_wrap_views(scene, unseen, []), [])
        self.assertLessEqual(budget.call_count, 12)
        self.assertGreater(budget.call_count, 0)
        raster.assert_not_called()

        with patch('cym_disagreement_views._wrap_observation', return_value=None) as observe:
            self.assertEqual(suggest_wrap_views(scene, unseen, []), [])
        self.assertEqual(observe.call_count, 6)
        focused_faces = {tuple(call.args[2]) for call in observe.call_args_list}
        self.assertEqual(focused_faces, {(0,), (1,)})

    def test_all_original_views_miss_when_two_hints_can_supply_coverage(self):
        mesh, _ = _plate()
        vertices = np.vstack((mesh._vertices, mesh._vertices + [12., 0., 0.]))
        faces = np.vstack((mesh._faces, mesh._faces + len(mesh._vertices)))
        labels = np.r_[np.where(mesh.labels == _TARGET, _THIRD, mesh.labels), mesh.labels]
        scene = self.mesh_scene(vertices, faces, labels, _NAMES)
        boundary = BoundaryPreview(scene)
        current = [scene.render(az, 50, focus=[0., 0., .1], zoom=2.)[1]['view_id'] for az in (0, 45)]
        blocked, _ = boundary.wrap(current, _DONOR, [_TARGET])
        self.assertEqual(blocked['visibleFaces'], 0)
        self.assertIsNone(blocked['preview'])
        self.assertEqual(len(blocked['suggestedViews']), 2)
        suggested = [scene.render(**hint['camera'])[1]['view_id'] for hint in blocked['suggestedViews']]
        ready, _ = boundary.wrap(suggested, _DONOR, [_TARGET])
        self.assertEqual(ready['unseenTargets'], [])
        self.assertTrue(ready['preview'])
