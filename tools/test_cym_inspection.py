import asyncio
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from cym_peer import Inspection
from cym_scene import Scene
from test_cym_regions import cube


class InspectionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.mesh = root / 'mesh.json'
        self.prior = root / 'prior.json'
        self.peer = root / 'peer.json'
        self.output = root / 'output.json'
        v, f = cube()
        self.current = [3, 1, 1, 2, 1, 2, 1, 1, 1, 2, 2, 2]
        self.names = {1: 'Body', 2: 'Base', 3: 'Trim'}
        self.mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(), labels=self.current)))
        fingerprint = Scene(self.mesh).fingerprint
        self.prior.write_text(json.dumps(dict(meshSha256=fingerprint, labels=self.current, names=self.names)))
        self.peer.write_text(json.dumps(dict(meshSha256=fingerprint,
                                             labels=[0, 0, 0, 0, 41, 0, 42, 0, 41, 41, 42, 0],
                                             names={41: 'Boot', 42: 'Coat'})))
        self.scene = Scene(self.mesh, output=self.output, prior=self.prior, peer=self.peer)
        self.review = Inspection(self.scene)

    def view(self, azimuth, elevation=0, **params):
        return self.scene.render(azimuth, elevation, mode='named', **params)[1]['view_id']

    def inspect(self, azimuth, parents=None, alternatives=None, **params):
        parents = [1] if parents is None else parents
        alternatives = [41] if alternatives is None else alternatives
        return self.review.inspect(self.view(azimuth, **params), parents, alternatives)[0]

    def confirm(self, parents=None, alternatives=None):
        self.inspect(0, parents, alternatives)
        return self.inspect(35, parents, alternatives)

    def test_variants_recolor_the_same_cached_view_and_keep_current_pick(self):
        current, frame = self.scene.render(0, 0, mode='named')
        view_id = frame['view_id']
        y, x = np.argwhere(self.scene.views.label_raster(view_id)[0] == 4)[-100]
        native = self.scene.views.pick(view_id, int(x), int(y))
        overlap, peer = self.review.inspect(view_id, [1])
        selection, cyan = self.review.inspect(view_id, [1], [41])
        self.assertEqual((native['face'], native['label']), (4, 1))
        self.assertEqual(self.scene.views.pick(view_id, int(x), int(y)), native)
        self.assertIn(view_id, self.scene.frames)
        self.assertEqual(overlap['legend'][41][0], 'Boot')
        self.assertEqual(selection['visibleFaces'], 1)
        self.assertEqual(len({current, peer, cyan}), 3)
        with Image.open(io.BytesIO(cyan)) as decoded:
            r, g, b = decoded.convert('RGB').getpixel((int(x), int(y)))
            self.assertGreater(min(g, b), r + 60)

    def test_repeated_nearly_parallel_and_opposing_views_do_not_count(self):
        for angle in (0, 360, 19, 180, 199):
            with self.subTest(angle=angle):
                result = self.inspect(angle)
                self.assertGreater(result['visibleFaces'], 0)
                self.assertFalse(result['ready'])
        with self.assertRaisesRegex(ValueError, '20-160 degrees'):
            self.review.apply([1], [41], 'Boot')
        self.assertTrue(self.inspect(55)['ready'])

    def test_20_degree_boundary_is_inclusive(self):
        self.assertFalse(self.inspect(34)['ready'])
        self.assertTrue(self.inspect(54)['ready'])

    def test_160_degree_boundary_is_inclusive(self):
        self.assertFalse(self.inspect(8)['ready'])
        self.assertTrue(self.inspect(168)['ready'])

    def test_an_unseen_intersection_does_not_contribute_an_angle(self):
        self.assertFalse(self.inspect(0)['ready'])
        unseen = self.inspect(90)
        self.assertEqual(unseen['visibleFaces'], 0)
        self.assertFalse(unseen['ready'])
        self.assertTrue(self.inspect(35)['ready'])

    def test_filtered_frame_cannot_confirm_faces_it_did_not_show(self):
        self.assertFalse(self.inspect(0)['ready'])
        hidden = self.inspect(35, hide=[1])
        self.assertFalse(hidden['ready'])
        self.assertEqual(hidden['visibleFaces'], 0)
        self.assertTrue(self.inspect(35)['ready'])

    def test_each_contributing_parent_alternative_pair_needs_two_views(self):
        parents, alternatives = [1, 2], [41, 42]
        for angle in (35, 65, 210):
            result = self.inspect(angle, parents, alternatives)
            self.assertFalse(result['ready'])
        self.assertEqual({(row['parent'], row['alternative']) for row in result['needsAnotherView']},
                         {(2, 41), (2, 42)})
        with self.assertRaisesRegex(ValueError, '20-160 degrees'):
            self.review.apply(parents, alternatives, 'Detail')
        self.assertTrue(self.inspect(240, parents[::-1], alternatives[::-1])['ready'])

    def test_evidence_is_invalidated_by_a_successful_edit(self):
        self.assertTrue(self.confirm()['ready'])
        old_view = self.view(35)
        self.scene.modify('rename', names={'Panel': 1})
        with self.assertRaisesRegex(ValueError, 'Render a current'):
            self.review.inspect(old_view, [1], [41])
        with self.assertRaisesRegex(ValueError, '20-160 degrees'):
            self.review.apply([1], [41], 'Boot')
        self.assertFalse(self.inspect(0)['ready'])
        self.assertTrue(self.inspect(35)['ready'])

    def test_apply_creates_a_fresh_name_and_moves_only_the_intersection(self):
        self.assertTrue(self.confirm()['ready'])
        result = self.review.apply([1], [41], 'Boot')
        self.assertEqual((result['selectedFaces'], result['changedFaces'], result['revision']), (2, 2, 1))
        self.assertEqual(self.scene.names, {**self.names, result['label']: 'Boot'})
        expected = self.current.copy()
        expected[4] = expected[8] = result['label']
        np.testing.assert_array_equal(self.scene.regions.labels, expected)

    def test_apply_to_existing_group_then_undo_restores_labels_without_reusing_evidence(self):
        self.assertTrue(self.confirm()['ready'])
        initial = self.scene.regions.labels.copy()
        with self.assertRaisesRegex(ValueError, 'distinct destination'):
            self.review.apply([1], [41], 'Body')
        self.assertEqual(self.scene.revision, 0)
        np.testing.assert_array_equal(self.scene.regions.labels, initial)
        result = self.review.apply([1], [41], 'Trim')
        self.assertEqual(result['label'], 3)
        self.assertEqual(self.scene.names, self.names)
        self.assertEqual(np.flatnonzero(self.scene.regions.labels == 3).tolist(), [0, 4, 8])
        self.scene.modify('undo')
        self.assertEqual(self.scene.names, self.names)
        np.testing.assert_array_equal(self.scene.regions.labels, initial)
        with self.assertRaisesRegex(ValueError, '20-160 degrees'):
            self.review.apply([1], [41], 'Trim')

    def test_apply_cannot_introduce_a_peer_name_alias(self):
        self.assertTrue(self.confirm()['ready'])
        with self.assertRaises(ValueError):
            self.review.apply([1], [41], 'trim')
        self.assertEqual(self.scene.revision, 0)
        np.testing.assert_array_equal(self.scene.regions.labels, self.current)
        self.assertEqual(self.scene.names, self.names)

    def test_export_records_both_snapshot_digests_and_the_applied_intersection(self):
        original = self.mesh.read_bytes()
        snapshots = {key: path.read_bytes() for key, path in [('prior', self.prior), ('peer', self.peer)]}
        self.assertTrue(self.confirm()['ready'])
        self.review.apply([1], [41], 'Boot')
        self.view(0)
        self.assertTrue(self.scene.submit(1, 'Checked the boot in both views')['submitted'])
        report = json.loads(self.output.read_text())
        for key, raw in snapshots.items():
            self.assertEqual(report[f'{key}Sha256'], hashlib.sha256(raw).hexdigest())
            self.assertEqual(getattr(self, key).read_bytes(), raw)
        self.assertEqual(report['labels'], self.scene.regions.labels.tolist())
        self.assertEqual(report['steps'], [{'operation': 'intersection', 'parameters': {
            'parents': [1], 'alternatives': [41], 'name': 'Boot'}}])
        self.assertEqual(self.mesh.read_bytes(), original)

    def test_mcp_tools_are_visible_only_with_peer_and_inspection_reaches_stdio(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def connect(peer_enabled, *, defer_renames=False):
            cmd = ['-B', str(Path(__file__).with_name('cym_mcp.py')), str(self.mesh), '--prior', str(self.prior)]
            if peer_enabled:
                cmd.extend(['--peer', str(self.peer)])
            if defer_renames:
                cmd.append('--defer-renames')
            server = StdioServerParameters(command=sys.executable, args=cmd)
            async with stdio_client(server) as (rx, tx), ClientSession(rx, tx) as client:
                await client.initialize()
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                self.assertEqual('inspect_peer' in tools, peer_enabled)
                self.assertEqual('use_intersection' in tools, peer_enabled)
                self.assertEqual('rename_regions' in tools, not defer_renames)
                info = await client.call_tool('describe_model', {})
                self.assertFalse(info.isError, info.content)
                description = json.loads(info.content[0].text)
                self.assertEqual(description['names'], {str(key): name for key, name in self.names.items()})
                self.assertEqual('nameFormatHints' in description, not defer_renames)
                if defer_renames:
                    for tool in tools.values():
                        self.assertNotIn('rename_regions', tool.description or '')
                for tool in ('rank_disagreements', 'locate_disagreement'):
                    self.assertEqual(tool in tools, peer_enabled)
                    if peer_enabled:
                        self.assertTrue(tools[tool].annotations.readOnlyHint)
                if peer_enabled:
                    ranking = await client.call_tool('rank_disagreements', {'limit': 2})
                    self.assertFalse(ranking.isError, ranking.content)
                    rows = json.loads(ranking.content[0].text)
                    self.assertEqual(rows['revision'], 0)
                    self.assertEqual(rows['order'], 'crossing')
                    self.assertEqual(len(rows['items']), 2)
                    self.assertGreater(rows['disputedArea'], 0)
                    largest = await client.call_tool('rank_disagreements', {'order': 'area', 'limit': 1})
                    self.assertEqual(len(json.loads(largest.content[0].text)['items']), 1)
                    invalid = await client.call_tool('rank_disagreements', {'order': 'unknown'})
                    self.assertTrue(invalid.isError)
                    location = await client.call_tool('locate_disagreement', {'parent': 1, 'peer': 41})
                    self.assertFalse(location.isError, location.content)
                    cameras = json.loads(location.content[0].text)['cameras']
                    self.assertTrue(cameras)
                    for item in cameras:
                        self.assertGreater(item['visibleFaces'], 0)
                        self.assertEqual(set(item['rotate']), {'azimuth', 'elevation', 'zoom', 'focus'})
                    # Suggested cameras alone are not evidence of review.
                    premature = await client.call_tool('use_intersection', {'parents': [1],
                                                       'alternatives': [41], 'name': 'Boot'})
                    self.assertTrue(premature.isError)
                    self.assertTrue(tools['inspect_peer'].annotations.readOnlyHint)
                    self.assertFalse(tools['use_intersection'].annotations.readOnlyHint)
                    view = await client.call_tool('rotate_model', {'azimuth': 0, 'elevation': 0})
                    view_id = json.loads(view.content[0].text)['view_id']
                    candidate = await client.call_tool('inspect_peer', {'view_id': view_id,
                                                                        'parents': [1], 'alternatives': [41]})
                    self.assertFalse(candidate.isError, candidate.content)
                    self.assertFalse(json.loads(candidate.content[0].text)['ready'])
                    self.assertEqual(candidate.content[1].mimeType, 'image/jpeg')
                    result = await client.call_tool('use_intersection', {'parents': [1],
                                                                         'alternatives': [41], 'name': 'Boot'})
                    self.assertTrue(result.isError)
                    if defer_renames:
                        view = await client.call_tool('rotate_model', {'azimuth': 35, 'elevation': 0})
                        view_id = json.loads(view.content[0].text)['view_id']
                        candidate = await client.call_tool('inspect_peer', {'view_id': view_id,
                                                                            'parents': [1], 'alternatives': [41]})
                        self.assertTrue(json.loads(candidate.content[0].text)['ready'])
                        result = await client.call_tool('use_intersection', {'parents': [1],
                                                             'alternatives': [41], 'name': 'Boot'})
                        self.assertFalse(result.isError, result.content)
                        self.assertEqual(json.loads(result.content[0].text)['changedFaces'], 2)
                rename = await client.call_tool('rename_regions', {'names': {'Outer Panel': 1}})
                self.assertEqual(rename.isError, defer_renames)

        async def exercise():
            await connect(False)
            await connect(True)
            await connect(True, defer_renames=True)

        asyncio.run(exercise())

    def test_cli_rejects_peer_without_prior(self):
        cmd = [sys.executable, str(Path(__file__).with_name('cym_mcp.py')), str(self.mesh),
               '--peer', str(self.peer)]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=12)
        self.assertEqual(result.returncode, 2)
        self.assertIn('--peer requires --prior', result.stderr)


if __name__ == '__main__':
    unittest.main()
