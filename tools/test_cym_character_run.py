import json
from functools import partial
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_astra import digest
from cym_character import character_task
from cym_character_run import run_batch
from cym_scene import Scene
from test_cym_astra import _NODE_REASON, node_result, tool_item
from test_cym_regions import cube


class CharacterBatchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mesh = self.root / 'mesh'
        self.mesh.mkdir()
        v, f = cube()
        v.astype('<f4').tofile(self.mesh / 'v')
        f.astype('<u4').tofile(self.mesh / 'f')
        np.ones(len(f), dtype='<u4').tofile(self.mesh / 'labels')
        self.prior = self.root / 'prior.json'
        self.peer = self.root / 'peer.json'
        self.reference = self.root / 'photo.png'
        self.reference.write_bytes(b'synthetic reference')
        self.directory = self.root / 'batch'
        fingerprint = Scene(self.mesh).fingerprint
        self.write(self.prior, dict(meshSha256=fingerprint, names={1: 'Body'}, labels=[1] * len(f)))
        self.write(self.peer, dict(meshSha256=fingerprint, names={42: 'Boot'}, labels=[42] + [0] * 11))
        self.calls = []

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data))

    @staticmethod
    def write_events(folder, events):
        (folder / 'events.jsonl').write_text(''.join(json.dumps(event) + '\n' for event in events))

    @staticmethod
    def events(folder):
        return [json.loads(line) for line in (folder / 'events.jsonl').read_text().splitlines()]

    def fake_runner(self, mesh, references, folder, task, *, prior, peer, edit=True, inspect_peer=True,
                    defer_renames=False, rename_peer=False, rim=None):
        self.calls.append((folder, prior, peer, task, defer_renames))
        folder.mkdir()
        output = folder / 'preview.json'
        scene = Scene(mesh, references=references, output=output, prior=prior, peer=peer)
        meta = {'inputs': [dict(file=str(path), sha256=digest(path)) for path in
                           [mesh / key for key in ('v', 'f', 'labels')] + references]}
        for field, path in (('prior', prior), ('peer', peer)):
            if path:
                meta[field] = dict(file=str(path), sha256=digest(path))
        if defer_renames:
            meta['deferRenames'] = True
        self.write(folder / 'request.json', meta)

        calls, events = [], []
        image = dict(type='image', data='test image')

        def record(tool, result, *, has_image=False, **arguments):
            call = dict(tool=tool, arguments=arguments, server='cym', status='completed')
            calls.append(call)
            content = [dict(type='text', text=json.dumps(result))]
            if has_image:
                content.append(image)
            events.append(dict(type='item.completed', item=dict(type='mcp_tool_call', **call,
                               result=dict(content=content, structured_content=None))))

        for i in range(len(references)):
            record('reference_image', dict(content=[image], isError=False), index=i)
        _, meta = scene.render(0, 0)
        record('rotate_model', meta, azimuth=0, elevation=0, has_image=True)
        if rim is None:
            record('inspect_regions', scene.regions.describe())
        else:
            _, other = scene.render(60, 0)
            record('rotate_model', other, azimuth=60, elevation=0, has_image=True)
            views = [meta['view_id'], other['view_id']]
            cameras = [dict(viewId=view, visibleSeamEdges=edges, visibleFaces=1)
                       for view, edges in zip(views, rim['edges'])]
            if rim.get('scan'):
                seen = [dict(viewId=views[0], areaFraction=.8),
                        dict(viewId=views[1], missingComponentFaces=rim['extra'])]
                record('preview_detail_scan', dict(cameras=cameras, observations=seen,
                       visibleFaces=2, preview=rim['token']), donor=1, target=2,
                       method='wrap', has_image=rim['image'])
            elif rim.get('refit'):
                cameras = [dict(viewId=v, visibleFaces=n) for v, n in zip(views, rim['edges'])]
                record('preview_relief_refit', dict(cameras=cameras, visibleFaces=2, preview=rim['token']),
                       view_ids=views, donor=1, target=2, has_image=rim['image'])
            else:
                record('preview_footwear_rim', dict(cameras=cameras, visibleFaces=2, preview=rim['token']),
                       view_ids=views, footwear=1, has_image=rim['image'])
        if peer:
            if inspect_peer:
                overlap = scene.peer.overlap(scene.regions, scene.names, [1])
                record('inspect_peer', overlap, view_id=meta['view_id'], parents=[1], has_image=True)
            if edit:
                params = dict(parents=[1], alternatives=[42], name='Boot')
                result = scene.modify('intersection', **params)
                record('use_intersection', result, **params)
        if (prior and not peer) or rename_peer:
            params = dict(names={'Checked Body': 1})
            result = scene.modify('rename', **params)
            record('rename_regions', result, **params)
        elif not prior:
            params = dict(groups={'Body': [1]})
            result = scene.modify('group', **params)
            record('assign_materials', result, **params)
        _, meta = scene.render(45, 20, mode='named')
        record('rotate_model', meta, azimuth=45, elevation=20, mode='named', has_image=True)
        result = scene.submit(scene.revision, 'Synthetic candidate')
        record('submit_preview', result, revision=scene.revision, rationale='Synthetic candidate')
        self.write_events(folder, events)
        trace = dict(calls=calls, elapsed=0.1, returncode=0, timedOut=False)
        self.write(folder / 'trace.json', trace)
        return trace

    def run_batch(self, stages, **kwargs):
        kwargs.setdefault('runner', self.fake_runner)
        return run_batch(self.mesh, self.directory, stages, **kwargs)

    def manifest(self):
        return json.loads((self.directory / 'batch.json').read_text())

    def test_runs_exactly_one_request_per_stage_and_chains_only_verified_outputs(self):
        result = self.run_batch(['base', 'anatomy', 'compare'], references=[self.reference], peer=self.peer)
        self.assertEqual(result, self.manifest())
        self.assertEqual(result['status'], 'passed')
        base, anatomy, compare = result['stages']
        self.assertEqual([Path(row['directory']).name for row in result['stages']],
                         ['01-base', '02-anatomy', '03-compare'])
        self.assertEqual([call[1:3] for call in self.calls], [
            (None, None), (Path(base['output']['file']), None),
            (Path(anatomy['output']['file']), self.peer.resolve())])
        for row, stage, call in zip(result['stages'], ['base', 'anatomy', 'compare'], self.calls):
            self.assertEqual(row['status'], 'passed')
            self.assertEqual(row['requests'], 1)
            self.assertEqual(row['calls'], 7 if stage == 'compare' else 6)
            self.assertGreaterEqual(row['elapsed'], 0)
            self.assertEqual(row['output']['sha256'], digest(Path(row['output']['file'])))
            self.assertEqual(call[3], character_task(stage, prior=call[1]))
        self.assertEqual(compare['inputs']['peer']['sha256'], digest(self.peer))
        self.assertEqual([call[-1] for call in self.calls], [False, False, True])
        for row in (base, anatomy):
            self.assertNotIn('deferRenames', json.loads((Path(row['directory']) / 'request.json').read_text()))
        self.assertIs(json.loads((Path(compare['directory']) / 'request.json').read_text())['deferRenames'], True)
        final = json.loads(Path(compare['output']['file']).read_text())
        self.assertNotIn('deferRenames', final)
        self.assertEqual(final['labels'], [2] + [1] * 11)
        self.assertEqual(final['names'], {'1': 'Checked Body', '2': 'Boot'})

    def test_all_invalid_plans_fail_before_creating_a_directory_or_request(self):
        for stages, options in [([], {}), (['anatomy'], {}), (['base', 'unknown'], {}),
                                (['base', 'base'], {}), (['base', 'detail', 'detail'], {}),
                                (['base', 'compare'], {}), (['base'], {'peer': self.peer}),
                                (['base'], {'prior': self.prior}), (['detail', 'base'], {'prior': self.prior})]:
            with self.subTest(stages=stages, options=options), self.assertRaises(ValueError):
                self.run_batch(stages, **options)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.directory.exists())

    def test_invalid_peer_in_a_future_stage_is_rejected_before_the_base_request(self):
        invalid = json.loads(self.peer.read_text())
        invalid['meshSha256'] = '0' * 64
        self.write(self.peer, invalid)
        with self.assertRaisesRegex(ValueError, 'meshSha256'):
            self.run_batch(['base', 'compare'], peer=self.peer)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.directory.exists())

    def test_review_can_start_from_external_prior(self):
        row, = self.run_batch(['surface'], prior=self.prior)['stages']
        self.assertEqual(row['inputs']['prior']['sha256'], digest(self.prior))
        self.assertEqual(self.calls[0][1], self.prior.resolve())

    def test_failure_stops_next_stage_but_preserves_successful_candidate(self):
        def runner(mesh, refs, folder, task, **kwargs):
            trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
            if folder.name == '02-anatomy':
                raise RuntimeError('synthetic runner failure')
            return trace

        with self.assertRaisesRegex(RuntimeError, 'anatomy failed: synthetic runner failure'):
            self.run_batch(['base', 'anatomy', 'detail'], runner=runner)
        result = self.manifest()
        self.assertEqual(result['failedStage'], 'anatomy')
        base, anatomy, detail = result['stages']
        self.assertEqual([base['status'], anatomy['status'], detail['status']], ['passed', 'failed', 'pending'])
        self.assertEqual(digest(Path(base['output']['file'])), base['output']['sha256'])
        self.assertEqual(digest(Path(anatomy['output']['file'])), anatomy['output']['sha256'])
        self.assertEqual(anatomy['requests'], 1)
        self.assertEqual(anatomy['calls'], 5)
        self.assertFalse(Path(detail['directory']).exists())
        self.assertEqual(len(self.calls), 2)

    def test_fails_if_request_digest_does_not_match_the_batch_snapshot(self):
        def runner(mesh, refs, folder, task, **kwargs):
            trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
            path = folder / 'request.json'
            meta = json.loads(path.read_text())
            meta['inputs'][0]['sha256'] = '0' * 64
            self.write(path, meta)
            return trace

        with self.assertRaisesRegex(RuntimeError, 'Request input mismatch'):
            self.run_batch(['base'], runner=runner)

    def test_runner_reads_a_fixed_private_reference_snapshot(self):
        original = self.reference.read_bytes()
        source_digest = digest(self.reference)

        def runner(mesh, refs, folder, task, **kwargs):
            self.reference.write_bytes(b'changed while the stage ran')
            self.assertNotEqual(refs[0], self.reference)
            self.assertEqual(refs[0].read_bytes(), original)
            return self.fake_runner(mesh, refs, folder, task, **kwargs)

        result = self.run_batch(['base'], references=[self.reference], runner=runner)
        reference, = result['references']
        self.assertEqual(reference['source'], dict(file=str(self.reference.resolve()), sha256=source_digest))
        self.assertEqual(reference['snapshot'], result['stages'][0]['inputs']['inputs'][-1])
        self.assertEqual(reference['snapshot']['sha256'], source_digest)

    def test_fails_when_reference_snapshot_changes_during_the_request(self):
        def runner(mesh, refs, folder, task, **kwargs):
            trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
            refs[0].write_bytes(b'changed while the stage ran')
            return trace

        with self.assertRaisesRegex(RuntimeError, 'Input changed during batch'):
            self.run_batch(['base'], references=[self.reference], runner=runner)

    def test_audit_rejects_trace_that_differs_from_raw_completed_calls(self):
        def runner(mesh, refs, folder, task, **kwargs):
            trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
            events = self.events(folder)
            events[0]['item']['arguments']['azimuth'] = 15
            self.write_events(folder, events)
            return trace

        with self.assertRaisesRegex(RuntimeError, 'trace calls differ'):
            self.run_batch(['base'], runner=runner)

    def test_stage_audit_rejects_backend_failure_in_archived_or_mislabeled_tool_result(self):
        for status in ("failed", "completed"):
            with self.subTest(status=status):
                destination = self.root / f'audit-{status}'

                def runner(mesh, refs, folder, task, **kwargs):
                    trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
                    item = tool_item("split_silhouettes", status, node_result())
                    events = self.events(folder)
                    events.insert(-1, {"type": "item.completed", "item": item})
                    self.write_events(folder, events)
                    trace["calls"].insert(-1, {k: item[k] for k in ("server", "tool", "arguments", "status")})
                    self.write(folder / 'trace.json', trace)
                    return trace

                with self.assertRaisesRegex(RuntimeError, "OpenSCAD backend blocked by Node filesystem access"):
                    run_batch(self.mesh, destination, ['base'], runner=runner)
                manifest = json.loads((destination / 'batch.json').read_text())
                self.assertEqual(manifest["status"], "failed")
                self.assertEqual(manifest["stages"][0]["error"], _NODE_REASON)

    def test_audit_rejects_a_second_direction_with_an_empty_model_view(self):
        def runner(mesh, refs, folder, task, **kwargs):
            trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
            events = self.events(folder)
            content = events[0]['item']['result']['content'][0]
            meta = json.loads(content['text'])
            meta['content_bounds'] = None
            content['text'] = json.dumps(meta)
            self.write_events(folder, events)
            return trace

        with self.assertRaisesRegex(RuntimeError, 'Missing CYM result evidence'):
            self.run_batch(['base'], runner=runner)

    def test_audit_rejects_pick_calls_with_no_surface_hit_as_the_only_measurement(self):
        def runner(mesh, refs, folder, task, **kwargs):
            trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
            events = self.events(folder)
            view_id = json.loads(events[0]['item']['result']['content'][0]['text'])['view_id']
            call = trace['calls'][1]
            call.update(tool='pick_surface', arguments=dict(view_id=view_id, pixels=[[0, 0]]))
            events[1]['item'].update(call)
            events[1]['item']['result']['content'][0]['text'] = json.dumps(dict(hits=[None]))
            self.write(folder / 'trace.json', trace)
            self.write_events(folder, events)
            return trace

        with self.assertRaisesRegex(RuntimeError, 'Missing CYM result evidence'):
            self.run_batch(['base'], runner=runner)

    def test_detail_scan_audits_the_replacement_camera(self):
        evidence = dict(edges=[1, 1], token='preview', image=True, scan=True, extra=1)
        result = self.run_batch(['detail'], prior=self.prior, runner=partial(self.fake_runner, rim=evidence))
        self.assertEqual(result['status'], 'passed')
        self.directory = self.root / 'incomplete-scan'
        with self.assertRaisesRegex(RuntimeError, 'Missing CYM result evidence'):
            self.run_batch(['detail'], prior=self.prior, runner=partial(self.fake_runner, rim=evidence | dict(extra=0)))

    def test_refit_requires_an_image_token_and_two_visible_camera_results(self):
        evidence = dict(edges=[1, 2], token='preview', image=True, refit=True)
        result = self.run_batch(['detail'], prior=self.prior, runner=partial(self.fake_runner, rim=evidence))
        self.assertEqual(result['status'], 'passed')
        for i, override in enumerate([dict(edges=[1, 0]), dict(token=None), dict(image=False)]):
            self.directory = self.root / f'incomplete-refit-{i}'
            with self.subTest(override=override), self.assertRaisesRegex(RuntimeError, 'Missing CYM result evidence'):
                self.run_batch(['detail'], prior=self.prior, runner=partial(self.fake_runner, rim=evidence | override))

    def test_footwear_rim_counts_as_a_measurement_with_two_visible_seams(self):
        rim = dict(edges=[3, 1], token='valid', image=True)
        result = self.run_batch(['detail'], prior=self.prior, runner=partial(self.fake_runner, rim=rim))
        self.assertEqual(result['status'], 'passed')

    def test_footwear_rim_rejects_incomplete_measurement_evidence(self):
        for i, override in enumerate([dict(edges=[2, 0]), dict(token=None), dict(image=False)]):
            with self.subTest(override=override):
                self.directory = self.root / f'incomplete-{i}'
                rim = dict(edges=[2, 3], token='valid', image=True) | override
                with self.assertRaisesRegex(RuntimeError, 'Missing CYM result evidence'):
                    self.run_batch(['detail'], prior=self.prior, runner=partial(self.fake_runner, rim=rim))

    def test_compare_requires_peer_evidence_but_no_edit(self):
        runner = partial(self.fake_runner, edit=False)
        with self.assertRaisesRegex(RuntimeError, 'no successful peer inspection'):
            self.run_batch(['compare'], prior=self.prior, peer=self.peer,
                           runner=partial(runner, inspect_peer=False))
        self.directory = self.root / 'with-peer-inspection'
        result = self.run_batch(['compare'], prior=self.prior, peer=self.peer, runner=runner)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['stages'][0]['output']['sha256'], digest(self.directory / '01-compare' / 'preview.json'))
        preview = json.loads((self.directory / '01-compare' / 'preview.json').read_text())
        self.assertEqual(preview['revision'], 0)

    def test_compare_rejects_explicit_rename_without_rewriting_candidate(self):
        runner = partial(self.fake_runner, edit=False, rename_peer=True)
        with self.assertRaisesRegex(RuntimeError, 'Compare stage.*rename'):
            self.run_batch(['compare'], prior=self.prior, peer=self.peer, runner=runner)
        result = self.manifest()
        self.assertEqual(result['failedStage'], 'compare')
        row, = result['stages']
        preview = json.loads(Path(row['output']['file']).read_text())
        self.assertEqual(preview['steps'], [dict(operation='rename', parameters=dict(names={'Checked Body': 1}))])
        self.assertEqual(preview['names'], {'1': 'Checked Body'})
        self.assertEqual(preview['labels'], [1] * 12)

    def test_compare_requires_the_request_flag(self):
        def runner(mesh, refs, folder, task, **kwargs):
            trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
            path = folder / 'request.json'
            meta = json.loads(path.read_text())
            meta.pop('deferRenames', None)
            self.write(path, meta)
            return trace

        with self.assertRaisesRegex(RuntimeError, 'Request.*deferRenames'):
            self.run_batch(['compare'], prior=self.prior, peer=self.peer, runner=runner)

    def test_audit_requires_real_exploration_evidence(self):
        def runner(mesh, refs, folder, task, **kwargs):
            trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
            trace['calls'] = [call for call in trace['calls'] if call['tool'] != 'inspect_regions']
            self.write(folder / 'trace.json', trace)
            return trace

        with self.assertRaisesRegex(RuntimeError, 'Missing CYM exploration'):
            self.run_batch(['base'], runner=runner)

    def test_replay_checks_each_label_and_the_names(self):
        for field in ('labels', 'names'):
            with self.subTest(field=field):
                self.directory = self.root / (field + '-batch')

                def runner(mesh, refs, folder, task, **kwargs):
                    trace = self.fake_runner(mesh, refs, folder, task, **kwargs)
                    path = folder / 'preview.json'
                    preview = json.loads(path.read_text())
                    if field == 'labels':
                        preview['labels'][-1] = 2
                    else:
                        preview['names']['1'] = 'Unexpected name'
                    self.write(path, preview)
                    return trace

                with self.assertRaisesRegex(RuntimeError, 'Replayed preview differs'):
                    self.run_batch(['base'], runner=runner)

    def test_cli_requires_explicit_stages(self):
        script = Path(__file__).with_name('cym_character_run.py')
        proc = subprocess.run([sys.executable, str(script), str(self.mesh), str(self.directory)],
                              capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 2)
        self.assertIn('--stages', proc.stderr)
        self.assertFalse(self.directory.exists())


if __name__ == '__main__':
    unittest.main()
