import asyncio
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_astra import run
from cym_scene import Scene, load_mesh
from score_cym_astra import audit_trace
from test_cym_regions import cube


class PreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mesh = self.root / 'plate.json'
        self.output = self.root / 'preview.json'
        v, f = cube()
        self.document = dict(vertices=v.tolist(), faces=f.tolist(), labels=[1] * len(f))
        self.mesh.write_text(json.dumps(self.document))
        self.scene = Scene(self.mesh, output=self.output)

    def test_transactions(self):
        s = self.scene
        _, meta = s.render(0, 0, mode='labels')
        s.modify('split', label=1, plane=[1, 0, 0, .5])
        self.assertNotIn(meta['view_id'], s.frames)
        with self.assertRaises(KeyError):
            s.views.pick(meta['view_id'], 300, 300)
        self.assertEqual(set(s.regions.labels), {1, 2})
        with self.assertRaises(ValueError):
            s.modify('group', groups={'a': [1], 'b': [1]})
        self.assertEqual(s.revision, 1)
        s.modify('group', groups={'first': [2], 'second': [1]})
        s.modify('merge', ids=[1, 2])
        s.modify('undo')
        self.assertEqual(s.names, {1: 'first', 2: 'second'})
        s.modify('reset')
        np.testing.assert_array_equal(s.regions.labels, s.base)
        self.assertEqual(s.names, {})
        self.assertEqual(json.loads(self.mesh.read_text()), self.document)

    def test_atomic_one_shot_submit(self):
        s = self.scene
        s.render(0, 10)
        with self.assertRaises(ValueError):
            s.submit(0, 'solid only')
        s.render(10, 10, mode='labels', hide=[1])
        with self.assertRaises(ValueError):
            s.submit(0, 'empty frame')
        s.render(10, 10, mode='labels')
        with self.assertRaises(ValueError):
            s.submit(1, 'stale')
        with patch('cym_scene.json.dump', side_effect=OSError('write failed')):
            with self.assertRaises(OSError):
                s.submit(0, 'test')
        self.assertFalse(self.output.exists())
        s.submit(0, 'one')
        self.assertEqual(json.loads(self.output.read_text())['labels'], self.document['labels'])
        with self.assertRaises(ValueError):
            s.modify('reset')
        second = Scene(self.mesh, output=self.output)
        second.render(0, 0, mode='labels')
        with self.assertRaises(FileExistsError):
            second.submit(0, 'two')
        self.assertEqual(json.loads(self.output.read_text())['rationale'], 'one')

    def test_invalid_mesh(self):
        for invalid in [dict(labels=[1]), dict(faces=[[100, 1, 2]] * 12),
                        dict(vertices=[[float('nan')] * 3] * 8), dict(labels=[-1] * 12)]:
            self.mesh.write_text(json.dumps({**self.document, **invalid}))
            with self.assertRaises(ValueError):
                load_mesh(self.mesh)

    def test_ungrouped_faces_stay_unclaimed(self):
        self.document['labels'][0] = 0
        self.mesh.write_text(json.dumps(self.document))
        s = Scene(self.mesh)
        s.modify('group', groups={'metal': [1]})
        self.assertEqual(s.regions.labels.tolist(), self.document['labels'])
        s.modify('shells')
        self.assertEqual(set(s.regions.labels), {1})
        s.modify('undo')
        self.assertEqual(s.regions.labels.tolist(), self.document['labels'])

    def test_trace_requires_real_exploration(self):
        def call(tool, **arguments):
            return dict(server='cym', status='completed', tool=tool, arguments=arguments)
        calls = [call('reference_image', index=0), call('inspect_regions'),
                 call('rotate_model', azimuth=0, elevation=0),
                 call('rotate_model', azimuth=360, elevation=0, mode='labels'),
                 call('submit_preview', revision=0, rationale='reviewed')]
        trace = dict(returncode=0, calls=calls, elapsed=3)
        preview = dict(revision=0, steps=[], rationale='reviewed')
        with self.assertRaises(ValueError):
            audit_trace(trace, preview, 1)
        calls[3]['arguments']['azimuth'] = 90
        self.assertEqual(audit_trace(trace, preview, 1)['directions'], 2)
        with self.assertRaises(ValueError):
            audit_trace(trace, preview, 2)
        calls.insert(-1, call('propose_parts'))
        with self.assertRaises(ValueError):
            audit_trace(trace, dict(preview, revision=1, steps=[{}]), 1)

    def test_contact_edits_require_reinspection(self):
        def call(tool, **args):
            return dict(tool=tool, server='cym', status='completed', arguments=args)

        for tool in ('split_silhouettes', 'split_profile', 'split_contact'):
            calls = [call('rotate_model', azimuth=0, elevation=20, mode='labels'),
                     call('rotate_model', azimuth=90, elevation=20), call('pick_surface'),
                     call(tool), call('submit_preview', revision=1, rationale='checked')]
            trace = dict(returncode=0, calls=calls, elapsed=1)
            preview = dict(revision=1, steps=[{}], rationale='checked')
            with self.assertRaises(ValueError):
                audit_trace(trace, preview, 0)
            calls.insert(-1, call('rotate_model', azimuth=180, elevation=15, mode='named'))
            self.assertEqual(audit_trace(trace, preview, 0)['directions'], 3)

    def test_patch_requires_final_plate_inspection_from_audited_directions(self):
        def call(tool, **arguments):
            return dict(server='cym', status='completed', tool=tool, arguments=arguments)
        calls = [call('rotate_model', azimuth=0, elevation=0, mode='labels'),
                 call('propose_motorcycle'), call('review_materials', azimuth=90, elevation=0),
                 call('preview_patch'), call('reassign_patch'),
                 call('rotate_model', azimuth=0, elevation=0, mode='labels'),
                 call('submit_preview', revision=2, rationale='checked')]
        trace = dict(returncode=0, calls=calls, elapsed=12)
        preview = dict(revision=2, steps=[{}, {}], rationale='checked')
        with self.assertRaises(ValueError):
            audit_trace(trace, preview, 0)
        calls[-2]['arguments']['azimuth'] = 90
        self.assertEqual(audit_trace(trace, preview, 0)['directions'], 2)
        calls[-2], calls[-3] = calls[-3], calls[-2]
        with self.assertRaises(ValueError):
            audit_trace(trace, preview, 0)

    def test_export_refuses_changed_baseline_or_overwrite(self):
        from cym_export import export_preview

        self.scene.render(0, 15, mode='labels')
        self.scene.submit(0, 'test')
        dest = self.root / 'test.3mf'
        native = self.root / 'unused'
        dest.write_bytes(b'original')
        with self.assertRaisesRegex(ValueError, 'new 3MF'):
            export_preview(native, self.mesh, self.output, dest)
        self.assertEqual(dest.read_bytes(), b'original')
        self.document['labels'][1] = 2
        self.mesh.write_text(json.dumps(self.document))
        with self.assertRaisesRegex(ValueError, 'baseline'):
            export_preview(native, self.mesh, self.output, self.root / 'new.3mf')

    def test_timeout_keeps_incomplete_trace(self):
        job = self.root / 'job'
        with patch('cym_astra.subprocess.run', side_effect=subprocess.TimeoutExpired('codex', 1)):
            with self.assertRaises(RuntimeError):
                run(self.mesh, [], job, 'inspect')
        trace = json.loads((job / 'trace.json').read_text())
        self.assertTrue(trace['timedOut'])
        self.assertNotEqual(trace['returncode'], 0)

    def test_astra_defers_renames_only_when_requested(self):
        prior = self.root / 'prior.json'
        peer = self.root / 'peer.json'
        prior.write_text('{}')
        peer.write_text('{}')
        for defer_renames in (False, True):
            with self.subTest(defer_renames=defer_renames):
                job = self.root / f'job-{defer_renames}'
                kwargs = {'defer_renames': True} if defer_renames else {}
                with patch('cym_astra.subprocess.run', side_effect=subprocess.TimeoutExpired('codex', 1)) as run_process:
                    with self.assertRaisesRegex(RuntimeError, 'No completed preview'):
                        run(self.mesh, [], job, 'inspect', prior=prior, peer=peer, **kwargs)
                cmd, = run_process.call_args.args
                server_args = json.loads(next(item.split('=', 1)[1] for item in cmd
                                              if item.startswith('mcp_servers.cym.args=')))
                self.assertEqual('--defer-renames' in server_args, defer_renames)
                request = json.loads((job / 'request.json').read_text())
                self.assertIs(request.get('deferRenames'), True if defer_renames else None)
                self.assertEqual(request['peer']['file'], str(peer.resolve()))

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install requirements-cym-mcp.txt')
    def test_stdio(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def exercise():
            cmd = StdioServerParameters(command=sys.executable,
                args=['-B', str(Path(__file__).with_name('cym_mcp.py')), str(self.mesh),
                      '--output', str(self.output)])
            async with stdio_client(cmd) as (rx, tx), ClientSession(rx, tx) as client:
                await client.initialize()
                tools = {t.name for t in (await client.list_tools()).tools}
                self.assertIn('fit_limb', tools)
                self.assertNotIn('inspect_assembly', tools)
                view = await client.call_tool('rotate_model', dict(azimuth=0, elevation=0, mode='labels'))
                self.assertEqual(view.content[1].mimeType, 'image/jpeg')
                frame = json.loads(view.content[0].text)['view_id']
                overlay = await client.call_tool('inspect_folds', dict(view_id=frame))
                self.assertEqual(overlay.content[1].mimeType, 'image/jpeg')
                self.assertEqual(json.loads(overlay.content[0].text)['view_id'], frame)
                hit = await client.call_tool('pick_surface', dict(view_id=frame, pixels=[['370', '330']]))
                self.assertFalse(hit.isError, hit.content)
                self.assertEqual(json.loads(hit.content[0].text)['hits'][0]['label'], 1)
                for value in (False, 1.3, '01', '-1', '4294967296'):
                    bad = await client.call_tool('pick_surface', dict(view_id=frame, pixels=[[value, 20]]))
                    self.assertTrue(bad.isError)
                extra = await client.call_tool('propose_parts', dict(height=5))
                self.assertTrue(extra.isError)
                islands = await client.call_tool('inspect_islands', dict(label=1))
                self.assertEqual(json.loads(islands.content[0].text)['island_count'], 1)
                survey = await client.call_tool('inspect_unassigned', dict(limit=1))
                self.assertEqual(json.loads(survey.content[0].text)['regions'][0]['label'], 1)
                bad = await client.call_tool('partition_surface',
                    dict(parents=[1], seeds={'top': [2], 'bottom': [0]}))
                self.assertTrue(bad.isError)
                picked = await client.call_tool('pick_surface',
                    dict(view_id=frame, pixels=[[145, 145], [620, 620]]))
                a, b = [hit['face'] for hit in json.loads(picked.content[0].text)['hits']]
                self.assertNotEqual(a, b)
                split = await client.call_tool('partition_surface',
                    dict(parents=[1], seeds={'top': [a], 'LowerPart': [b]}))
                self.assertFalse(split.isError, split.content)
                self.assertEqual(json.loads(split.content[0].text)['changedFaces'], 12)
                old = await client.call_tool('inspect_folds', dict(view_id=frame))
                self.assertTrue(old.isError)
                info = json.loads((await client.call_tool('describe_model', {})).content[0].text)
                label = info['nameFormatHints']['lower part']
                self.assertEqual(info['names'][str(label)], 'LowerPart')
                self.assertEqual(info['revision'], 1)
                stale = await client.call_tool('submit_preview', dict(revision=1, rationale='test'))
                self.assertTrue(stale.isError)
                await client.call_tool('rotate_model', dict(azimuth=120, elevation=40, mode='named'))
                ok = await client.call_tool('submit_preview', dict(revision=1, rationale='test'))
                self.assertFalse(ok.isError)

        asyncio.run(exercise())
