"""Regression cases for seed-restricted cuts of a fused native mesh."""
import asyncio
import importlib.util
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_contact import contact_faces, contact_samples, _profile_faces, silhouette_cutters
from cym_scene import Scene
from test_cym_regions import cube


@unittest.skipUnless(shutil.which('node') and
                     (Path(__file__).resolve().parents[1] / 'node_modules/openscad-wasm').is_dir(),
                     'Install Node and run npm ci for OpenSCAD contact tests')
class ContactTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        v, f = cube()
        path = Path(tmp.name) / 'plate.json'
        path.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(), labels=[1] * len(f))))
        self.scene = Scene(path)
        self.cut = dict(kind='box', start=[-1, -1, .5], end=[2, 2, 2], angle=180,
                        parents=[1], name='cap', radius=0)

    def test_contact_preserves_crossing_faces_and_reverts(self):
        s = self.scene
        result = s.modify('contact', seeds=[2], **self.cut)
        self.assertEqual(result['changedFaces'], 2)
        self.assertEqual(result['area'], 1)
        np.testing.assert_array_equal(np.where(s.regions.labels == 2)[0], [2, 3])
        before = s.regions.labels.copy()
        with self.assertRaises(ValueError):
            s.modify('contact', seeds=[0], **self.cut)
        np.testing.assert_array_equal(s.regions.labels, before)
        self.assertEqual(s.revision, 1)
        s.modify('undo')
        np.testing.assert_array_equal(s.regions.labels, s.base)
        self.assertEqual(s.names, {})

    def test_full_parent_rejection_is_atomic(self):
        s = self.scene
        self.cut['start'] = [-1, -1, -1]
        with self.assertRaisesRegex(ValueError, 'complete parent'):
            s.modify('contact', seeds=[2], **self.cut)
        self.assertFalse(s.history)
        np.testing.assert_array_equal(s.regions.labels, s.base)

    def test_disconnected_and_crease_neighbors_are_protected(self):
        v, f = cube()
        # Coincident shells are disconnected, even inside the same cutter.
        ids, stats = contact_faces(np.vstack((v,v)), np.vstack((f,f + 8)), np.ones(24, int),
                                   [1], [2], 89, 'cylinder', start=[.5, .5, -1], end=[.5, .5, 2], radius=1)
        np.testing.assert_array_equal(ids, [2, 3])
        self.assertEqual(stats['unseededFaces'], 22)

    def test_third_incidence_outside_parent_still_blocks(self):
        v, f = cube()
        f = np.vstack((f, [4, 6, 0])).astype(np.uint32)
        ids, _ = contact_faces(v, f, np.array([1] * 12 + [2]), [1], [2], 180, 'box',
                               start=[-1, -1, .5], end=[2, 2, 2], radius=0)
        np.testing.assert_array_equal(ids, [2])

    def test_profile_notch_and_depth(self):
        points = np.array([[1, 4, 3], [3, 4, 3], [3, 4, 1], [1, 7, 3], [0, 4, 2]], float)
        loop = [[0, 0], [4, 0], [4, 2], [2, 2], [2, 4], [0, 4]]
        inside = _profile_faces(points, np.repeat(np.arange(5)[:, None], 3, axis=1), 'y', [3, 5], loop)
        np.testing.assert_array_equal(inside, [True, False, True, False, True])

    def test_duplicate_zoom_background_and_stale_views(self):
        s = self.scene
        def shot(a, e):
            return s.render(a, e)[1]['view_id']
        a, b, c = shot(0, 45), shot(0, 45), shot(90, 45)
        for values in [{a: [[384, 384]]}, {a: [[384, 384]], b: [[370, 350]]},
                       {a: [[0, 0]], c: [[384, 384]]}]:
            with self.assertRaises(ValueError):
                contact_samples(s, values)
        s.modify('reset')
        with self.assertRaises(ValueError):
            contact_samples(s, {a: [[384, 384]], c: [[384, 384]]})

    def test_silhouette_baseline_and_view_binding(self):
        s = self.scene
        a, b = (s.render(az, 0)[1]['view_id'] for az in (0, 180))
        outlines = {k: [[0, 0], [768, 0], [768, 768], [0, 768]] for k in (a, b)}
        samples = {k: [[384, 384]] for k in (a, b)}
        with self.assertRaisesRegex(ValueError, 'same 2-4'):
            silhouette_cutters(s, outlines, {a: samples[a]})
        with self.assertRaisesRegex(ValueError, '30-150'):
            s.modify('contact', parents=[1], name='test', angle=180,
                     **silhouette_cutters(s, outlines, samples))
        self.assertFalse(s.steps)
        s.modify('reset')
        with self.assertRaisesRegex(ValueError, 'current'):
            silhouette_cutters(s, outlines, samples)

    def test_silhouette_conflict_shows_pixel_corners_without_editing(self):
        s = self.scene
        a, b = (s.render(az, 0)[1]['view_id'] for az in (0, 90))
        outlines = {k: [[300, 300], [500, 300], [500, 500], [300, 500]] for k in (a, b)}
        samples = {k: [[384, 384]] for k in (a, b)}
        with self.assertRaisesRegex(ValueError, 'Projected corners'):
            s.modify('contact', parents=[1], name='test', angle=180,
                     **silhouette_cutters(s, outlines, samples))
        self.assertFalse(s.history)
        np.testing.assert_array_equal(s.base, s.regions.labels)

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install the MCP SDK')
    def test_mcp_silhouettes_oblique_zoom_replay_and_undo(self):
        from cym_mcp import create_server
        s = self.scene
        outlines, samples = {}, {}
        for az, el, zoom in [(27, 20, 1.2), (118, 25, .8)]:
            meta = s.render(az, el, focus=[.5, .5, 1], zoom=zoom)[1]
            key = meta['view_id']
            # All four top corners project inside this upper band, bottom ones do not.
            outlines[key] = [[-100, -100], [900, -100], [900, 548], [-100, 548]]
            samples[key] = [[384, 384]]
        server = create_server(s)
        asyncio.run(server.call_tool('split_silhouettes', dict(
            parents=[1], name='cap', outlines=outlines, observations=samples)))
        np.testing.assert_array_equal(np.flatnonzero(s.regions.labels == 2), [2, 3])
        params = json.loads(json.dumps(s.steps[-1]['parameters'], allow_nan=False))
        self.assertNotIn(next(iter(samples)), json.dumps(params))
        s.modify('undo')
        np.testing.assert_array_equal(s.regions.labels, s.base)
        s.modify('contact', **params)
        np.testing.assert_array_equal(np.flatnonzero(s.regions.labels == 2), [2, 3])

    def test_export_only_active_numeric_extrusions(self):
        from cym_export_constraints import scad
        cut = dict(basis=np.eye(3).tolist(), span=[-3, 2], origin=[1, 2, 3],
                   profile=[[0, 0], [0, 1], [1, 0]])
        edit = dict(operation='contact', parameters=dict(
            kind='silhouettes', name='untrusted text', cutters=[cut, cut]))
        reset, undo = dict(operation='reset'), dict(operation='undo')
        text = scad([edit, reset, edit, edit, undo])
        self.assertEqual(text.count('intersection()'), 1)
        self.assertEqual(text.count('linear_extrude(height=5.0)'), 2)
        self.assertNotIn('untrusted text', text)
        self.assertIsNone(scad([edit, undo], allow_empty=True))
        for op in ('shells', 'rim', 'motorcycle'):
            replacement = dict(operation=op)
            self.assertIsNone(scad([edit, replacement], allow_empty=True))
            self.assertEqual(scad([edit, replacement, undo]), scad([edit]))
        with self.assertRaisesRegex(ValueError, 'No active'):
            scad([edit, reset])
        with self.assertRaises(ValueError):
            scad([undo])
        cut['profile'][0][0] = 'not a coordinate'
        with self.assertRaises(ValueError):
            scad([edit])

    def test_coarse_triangle_cannot_bridge_a_concavity(self):
        loop = [[0, 0], [4, 0], [4, 4], [3, 4], [3, 1], [1, 1], [1, 4], [0, 4]]
        v = np.array([[.2, 3, 0], [3.8, 3, 0], [.3, .5, 0], [.9, 3.1, 0]])
        faces = np.array([[0, 1, 2], [0, 2, 3]])
        valid = _profile_faces(v, faces, 'z', [-1, 1], loop)
        np.testing.assert_array_equal(valid, [False, True])

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install the MCP SDK')
    def test_both_tools_through_mcp(self):
        from cym_mcp import create_server
        s = self.scene
        server = create_server(s)
        async def run():
            for tool, args in [
                ('split_contact', self.cut),
                ('split_profile', dict(parents=[1], name='cap', axis='z', span=[.5, 1.5],
                                       profile=[[-1, -1], [2, -1], [2, 2], [-1, 2]])),
            ]:
                obs = {s.render(a, 75)[1]['view_id']: [[384, 384]] for a in (0, 90)}
                await server.call_tool(tool, dict(args, observations=obs))
                self.assertEqual(s.names, {2: 'cap'})
                np.testing.assert_array_equal(np.where(s.regions.labels == 2)[0], [2, 3])
                s.modify('undo')
        asyncio.run(run())


if __name__ == '__main__':
    unittest.main()
