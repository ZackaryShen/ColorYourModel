"""Local stdio tool semantics and actual receipt validation, no model requests."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_astra import prompt_for
from cym_character_run import _file
from cym_mcp import create_server
from cym_paint_plan import main, paint_plan
from cym_receipts import VERSION
from cym_scene import Scene
from test_cym_regions import cube


def _write(path, data):
    path.write_text(json.dumps(data))


class PaintPlanTests(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.mesh = self.root / 'block.json'
        self.dest = self.root / 'out'
        v, f = cube()
        _write(self.mesh, dict(vertices=np.concatenate([v + (i * 8, 0, 0) for i in range(3)]).tolist(),
                               faces=np.concatenate([f + i * len(v) for i in range(3)]).tolist(),
                               labels=[91, 23, 7] * len(f)))
        self.original = self.mesh.read_bytes()
        self.history = []
        self.corrupt = ''

    def explore(self, mesh, images, path, task, *, prior, timeout, organize_only, families, keep_parts,
                peer=None, defer_renames=False, fusion_review=False):
        self.history.append((path.name, prior))
        path.mkdir()
        scene = Scene(mesh, images, path / 'preview.json', prior=prior, peer=peer, keep_parts=keep_parts)
        self.assertEqual(set(scene.base.tolist()), {1})
        server = create_server(scene, organize_only=organize_only, edit_receipts=True,
                               defer_renames=defer_renames, fusion_review=fusion_review)
        meta = dict(model='gpt-6.3-astra', editReceipts=VERSION,
                    prompt=prompt_for(task, organize_only=organize_only, families=families,
                                      keep_parts=keep_parts, with_references=bool(images)),
                    inputs=[_file(mesh / k) for k in ('v', 'f', 'labels')] + [_file(p) for p in images])
        if prior:
            meta['prior'] = _file(prior)
        if peer:
            meta.update(peer=_file(peer), deferRenames=defer_renames, fusionReview=fusion_review)
        if keep_parts:
            meta['keepParts'] = _file(keep_parts)
        if organize_only:
            meta.update(organizeOnly=True, groupLayer='family' if families else 'assembly')
        events = []
        calls = []

        async def request(name, /, **args):
            blocks = await server.call_tool(name, args)
            call = dict(tool=name, arguments=args, server='cym', status='completed')
            calls.append(call)
            content = [item.model_dump(mode='json') for item in blocks]
            events.append(dict(type='item.completed', item=dict(type='mcp_tool_call', **call,
                                                               result=dict(content=content))))
            return json.loads(blocks[0].text) if blocks[0].type == 'text' else None

        async def act():
            for index in range(len(images)):
                await request('reference_image', index=index)
            if path.name == 'fusion':
                permitted = {tool.name for tool in await server.list_tools()}
                self.assertFalse({'rename_regions', 'apply_boundary', 'claim_regions'} & permitted)
                for a in (20, 130):
                    view = await request('rotate_model', azimuth=a, elevation=40)
                    await request('inspect_peer', view_id=view['view_id'], parents=[1], alternatives=[29])
                if self.corrupt == 'merge':
                    with self.assertRaisesRegex(Exception, 'fresh child'):
                        await request('use_intersection', parents=[1], alternatives=[29], name='Handle')
                if self.corrupt == 'peer':
                    peer.write_text('{}')
                if self.corrupt != 'abstain':
                    await request('use_intersection', parents=[1], alternatives=[29], name='Cap')
            elif path.name == 'details':
                ids = [(await request('rotate_model', azimuth=a, elevation=45))['view_id']
                       for a in (15, 130)]
                if self.corrupt != 'skipped':
                    check = await request('inspect_color_cuts', index=0, view_ids=ids)
                    if self.corrupt != 'declined':
                        await request('split_color_cuts', index=0, proposal=check['proposal'], candidates=[1])
            elif path.name == 'connections':
                if self.corrupt != 'skip-support':
                    menu = await request('inspect_tube_extensions', label=7)
                    views = [(await request('rotate_model', azimuth=a, elevation=e, zoom=z, focus=c))['view_id']
                             for a, e, z, c in self.junction_views]
                    check = await request('inspect_tube_extensions', label=7, view_ids=views,
                                          candidate=menu['candidates'][0]['candidate'])
                    self.assertTrue(check['ready'])
                    await request('extend_tube', proposal=check['proposal'])
            elif path.name == 'gaps':
                await request('inspect_unassigned')
                if self.corrupt != 'skip-menu':
                    menu = await request('inspect_gaps')
                    item = menu['candidates'][0]
                    plan = await request('plan_gap_views', candidate=item['candidate'], target=6, limit=2)
                    self.assertTrue(plan['ready'])
                    ids = [(await request('rotate_model', mode='gaps', **cam))['view_id']
                           for cam in plan['suggestedViews']]
                    check = await request('inspect_gaps', candidate=item['candidate'], view_ids=ids)
                    self.assertIn(6, check['readyTargets'])
                    if self.corrupt != 'abstain':
                        await request('assign_gap', proposal=check['proposal'], target=6)
            elif path.name == 'local':
                if self.corrupt != 'skip-menu':
                    await request('inspect_panel_cuts', label=1, feature='fittings')
                if self.corrupt == 'rename':
                    await request('rename_regions', names={'Unexpected': 2})
            elif path.name == 'structure':
                if self.corrupt != 'skip-menu':
                    await request('inspect_panel_cuts')
                await request('inspect_islands')
                ids = [(await request('rotate_model', azimuth=a, elevation=35))['view_id']
                       for a in (15, 130)]
                if self.corrupt == 'rename':
                    await request('rename_regions', names={'Updated part': 1})
                elif self.corrupt != 'skip-menu':
                    check = await request('inspect_panel_cuts', label=1, view_ids=ids, candidates=[1])
                    await request('split_panel_cuts', proposal=check['proposal'], names={'Top': 1})
            elif organize_only and keep_parts:
                self.assertEqual(scene.kept_parts, [dict(name='Foot', members=[1, 4])])
            elif organize_only and 11 in scene.names:
                await request('set_paint_groups', groups={})
            elif organize_only:
                await request('set_paint_groups', groups={'Pair': [1, 3] if families else [1, 2]})
            else:
                await request('propose_parts')
                await request('claim_regions', groups={'Foot': [1], 'Panel': [2], 'Handle': [3]})
            await request('inspect_regions')
            for azimuth in [20, 21 if path.name in ('gaps', 'fusion') and self.corrupt == 'one-side' else 120]:
                await request('rotate_model', azimuth=azimuth, elevation=35,
                              mode='grouped' if organize_only else 'named')
            await request('submit_preview', revision=scene.revision, rationale='Checked')

        asyncio.run(act())
        if not organize_only and self.corrupt == 'arguments':
            calls[1]['arguments']['groups'] = {'Body': [1, 2], 'Handle': [3]}
        if not organize_only and self.corrupt == 'preview':
            candidate = json.loads(scene.output.read_text())
            candidate['steps'][1]['parameters']['groups']['Roof'] = [1]
            _write(scene.output, candidate)
        if self.corrupt == 'layer' and families:
            meta['groupLayer'] = 'assembly'
        if self.corrupt == 'prompt':
            meta['prompt'] = 'Skip checks'
        if self.corrupt == 'missing':
            meta.pop('editReceipts')
        if self.corrupt == 'failed' and families:
            raise RuntimeError('No submission')
        if self.corrupt == 'mesh':
            (mesh / 'labels').write_bytes(b'bad')
        trace = dict(returncode=0, timedOut=False, elapsed=0.25, calls=calls)
        _write(path / 'request.json', meta)
        _write(path / 'trace.json', trace)
        (path / 'events.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in events))
        return trace

    def run_plan(self, dest=None):
        with patch('cym_solid.solid_profile'):
            return paint_plan(self.mesh, dest or self.dest, runner=self.explore)

    def test_gap_review_has_evidence_and_starts_both_groupings_from_checked_leaves(self):
        from test_cym_gap_geometry import _fixture
        v, f, labels = _fixture()
        labels[labels == 9] = 11
        mesh, prior = self.root / 'islands', self.root / 'named.json'
        mesh.mkdir()
        v.astype('<f4').tofile(mesh / 'v')
        f.astype('<u4').tofile(mesh / 'f')
        np.ones(len(f), dtype='<u4').tofile(mesh / 'labels')
        _write(prior, dict(meshSha256=Scene(mesh).fingerprint, labels=labels.tolist(),
                           names={6: 'Top', 11: 'Side'}))
        options = dict(review_gaps=True, prior=prior, runner=self.explore, relief=False)
        result = paint_plan(mesh, self.dest, **options)
        self.assertEqual([s['stage'] for s in result['stages']], ['gaps', 'assembly', 'family'])
        self.assertEqual(result['gapCheck']['adjacent'], 1)
        expected = labels.copy()
        expected[:2] = 6
        for stage in ('gaps', 'assembly', 'family'):
            after = Scene(mesh, prior=self.dest / stage / 'preview.json')
            np.testing.assert_array_equal(after.regions.labels, expected)
            self.assertEqual(after.names, {6: 'Top', 11: 'Side'})
        replay = paint_plan(mesh, self.root / 'replay', resume_from=self.dest, **options)
        self.assertTrue(all(stage['replayed'] for stage in replay['stages']))
        self.corrupt = 'abstain'
        paint_plan(mesh, self.root / 'abstain', **options)
        unmodified = Scene(mesh, prior=self.root / 'abstain' / 'family' / 'preview.json')
        np.testing.assert_array_equal(unmodified.regions.labels, labels)
        for problem, message in [('skip-menu', 'island menu'), ('one-side', 'unfiltered named')]:
            self.corrupt = problem
            with self.assertRaisesRegex(ValueError, message):
                paint_plan(mesh, self.root / problem, **options)

    def test_gap_review_does_not_call_a_model_for_an_already_named_mesh(self):
        with patch('cym_solid.solid_profile'):
            result = paint_plan(self.mesh, self.dest, review_gaps=True, runner=self.explore, relief=False)
        self.assertEqual(result['gapCheck']['adjacent'], 0)
        self.assertEqual([stage['stage'] for stage in result['stages']], ['base', 'assembly', 'family'])

    def test_local_review_can_keep_a_white_model_intact_and_resume(self):
        options = dict(runner=self.explore, relief=False, review_local=True)
        with patch('cym_solid.solid_profile'):
            result = paint_plan(self.mesh, self.dest, **options)
            resumed = paint_plan(self.mesh, self.root / 'again', resume_from=self.dest, **options)
        self.assertEqual([r['stage'] for r in result['stages']], ['base', 'local', 'assembly', 'family'])
        self.assertTrue(all(r['replayed'] for r in resumed['stages']))
        self.assertEqual([r['leaves'] for r in result['stages']], [3, 3, 3, 3])

    def test_local_review_cannot_skip_the_evidence_or_replace_a_parent(self):
        for problem in ('skip-menu', 'rename'):
            self.corrupt = problem
            with self.subTest(problem=problem), patch('cym_solid.solid_profile'):
                with self.assertRaisesRegex(ValueError, 'local'):
                    paint_plan(self.mesh, self.root / problem, runner=self.explore,
                               relief=False, review_local=True)

    def test_optional_color_pass_and_resume(self):
        from PIL import Image
        from cym_photo_review import Review
        ref = self.root / 'photo.png'
        Image.new('RGB', (128, 128), 'red').save(ref)
        with self.assertRaisesRegex(ValueError, 'reference'):
            paint_plan(self.mesh, self.dest, review_colors=True, runner=self.explore)
        palette = [dict(id=1, rgb=[233, 21, 23], kind='chromatic'), dict(id=2, rgb=[91] * 3, kind='neutral')]
        colors = np.full(36, 2, np.uint16)
        colors[2:4] = 1
        review = Review(dict(status='observations', reason='ok', palette=palette, direction={}),
                        b'card', colors, np.full(36, 32, np.int32), 32)
        options = dict(references=[ref], review_colors=True, runner=self.explore)
        with patch('cym_solid.solid_profile'), patch('cym_color_review.analyze_reference', return_value=review):
            result = paint_plan(self.mesh, self.dest, **options)
            self.assertEqual([x['stage'] for x in result['stages']], ['base', 'details', 'assembly', 'family'])
            self.assertEqual([x['leaves'] for x in result['stages']], [3, 4, 4, 4])
            resumed = paint_plan(self.mesh, self.root / 'replay', resume_from=self.dest, **options)
            self.assertTrue(all(x['replayed'] for x in resumed['stages']))
            self.corrupt = 'skipped'
            with self.assertRaisesRegex(ValueError, 'Inspect the preflight'):
                paint_plan(self.mesh, self.root / 'missing', **options)

    def test_early_support_transfer_and_replay_preserve_both_names(self):
        from test_cym_tube_review import tube_review_fixture
        source, prior, moved, self.junction_views = tube_review_fixture(self.root)
        original = Scene(source, prior=prior)
        mesh = self.root / 'stem'
        mesh.mkdir()
        for filename, values in [('f', original.f), ('v', original.v), ('labels', original.base)]:
            values.tofile(mesh / filename)
        options = dict(review_connections=True, prior=prior, runner=self.explore, relief=False)
        result = paint_plan(mesh, self.dest, **options)
        self.assertEqual(result['connectionCheck']['receivers'], [7])
        self.assertEqual([s['stage'] for s in result['stages']], ['connections', 'assembly', 'family'])
        expected = original.regions.labels.copy()
        expected[moved] = 7
        for stage in ('connections', 'assembly', 'family'):
            after = Scene(mesh, prior=self.dest / stage / 'preview.json')
            np.testing.assert_array_equal(after.regions.labels, expected)
            self.assertEqual(after.names, original.names)
        replay = paint_plan(mesh, self.root / 'resume', resume_from=self.dest, **options)
        self.assertTrue(all(s['replayed'] for s in replay['stages']))
        self.corrupt = 'skip-support'
        with self.assertRaisesRegex(ValueError, 'support junction'):
            paint_plan(mesh, self.root / 'skipped', **options)

    def test_no_connections_needs_no_extra_model_call(self):
        with patch('cym_solid.solid_profile'):
            result = paint_plan(self.mesh, self.dest, review_connections=True, runner=self.explore)
        self.assertEqual(result['connectionCheck']['receivers'], [])
        self.assertEqual([s['stage'] for s in result['stages']], ['base', 'assembly', 'family'])

    def fusion_plan(self, dest, *, split=True, previous=None, variant='Patch'):
        def vote(native, mesh, directory):
            directory.mkdir()
            ids = [1] * 36
            if split:
                ids[2:4] = [29, 29]
            path = directory / 'preview.json'
            _write(path, dict(meshSha256=Scene(mesh).fingerprint, labels=ids,
                              names={i: f'{variant} {i}' for i in set(ids)}))
            _write(directory / 'metrics.json', dict(regionCount=len(set(ids))))
            return path

        def save(native, mesh, assembly, target, **kwargs):
            target.write_bytes(b'checked')

        with patch('cym_solid.solid_profile'), patch('cym_paint_plan._probe_writer'), \
                patch('cym_paint_plan.prepare_vote', vote), patch('cym_paint_plan.export_preview', save):
            return paint_plan(self.mesh, dest, native=Path(__file__), review_fusion=True,
                              relief=False, runner=self.explore, resume_from=previous)

    def test_fusion_requires_native_and_skips_single_vote(self):
        with self.assertRaisesRegex(ValueError, '--native'):
            paint_plan(self.mesh, self.dest, review_fusion=True, runner=self.explore)
        self.assertFalse(self.history)
        result = self.fusion_plan(self.dest, split=False)
        self.assertEqual(result['fusionCheck']['candidates'], 0)
        self.assertEqual([s['stage'] for s in result['stages']], ['base', 'assembly', 'family'])

    def test_fusion_preserves_parent_and_requires_exact_peer_for_replay(self):
        self.corrupt = 'merge'
        result = self.fusion_plan(self.dest)
        self.assertEqual(result['fusionCheck']['candidates'], 1)
        self.assertEqual([r['leaves'] for r in result['stages']], [3, 4, 4, 4])
        self.assertEqual(result['stages'][1]['refinedParents'], 1)
        self.assertEqual(result['stages'][2]['groups'], 1)
        self.history.clear()
        repeated = self.fusion_plan(self.root / 'repeat', previous=self.dest)
        self.assertTrue(all(row['replayed'] for row in repeated['stages']))
        with self.assertRaisesRegex(ValueError, 'changed peer'):
            self.fusion_plan(self.root / 'replacement', previous=self.dest, variant='Changed')
        self.assertFalse(self.history)

    def test_fusion_no_edit_and_reject_unverified_results(self):
        self.corrupt = 'abstain'
        result = self.fusion_plan(self.dest)
        self.assertEqual(result['stages'][1]['refinedParents'], 0)
        self.assertNotIn('keepParts', result['stages'][2]['inputs'])
        for self.corrupt in ('one-side', 'peer'):
            output = self.root / self.corrupt
            with self.assertRaises((ValueError, RuntimeError)):
                self.fusion_plan(output)
            self.assertFalse((output / 'preview.3mf').exists())
            self.assertEqual(self.history[-1][0], 'fusion')

    def test_optional_structure_review_keeps_original_selection_and_replays(self):
        candidate = (np.array([2, 3], dtype=np.uint32), dict(parent=1, method='crease_island'))
        options = dict(review_structure=True, runner=self.explore)
        with patch('cym_solid.solid_profile'), patch('cym_panel_review._generate',
                                                       return_value=([candidate], dict(status='ok'))):
            result = paint_plan(self.mesh, self.dest, **options)
            self.assertEqual([r['stage'] for r in result['stages']], ['base', 'structure', 'assembly', 'family'])
            self.assertEqual([r['leaves'] for r in result['stages']], [3, 4, 4, 4])
            self.assertEqual(result['structureCheck']['panels']['candidates'], 1)
            resumed = paint_plan(self.mesh, self.root / 'replay', resume_from=self.dest, **options)
            self.assertTrue(all(row['replayed'] for row in resumed['stages']))
            for fault, message in [('skip-menu', 'preflight panels'), ('rename', 'Unexpected edit')]:
                self.corrupt = fault
                with self.assertRaisesRegex(ValueError, message):
                    paint_plan(self.mesh, self.root / fault, **options)

    def test_empty_structure_menu_skips_model(self):
        with patch('cym_solid.solid_profile'), patch('cym_panel_review._generate', return_value=([], {})):
            result = paint_plan(self.mesh, self.dest, review_structure=True, runner=self.explore)
        self.assertEqual(result['structureCheck']['pieces']['candidates'], 0)
        self.assertEqual([r['stage'] for r in result['stages']], ['base', 'assembly', 'family'])

    def test_no_matching_camera_skips_extra_call(self):
        from PIL import Image
        ref = self.root / 'plain.png'
        Image.new('RGB', (128, 128), 'white').save(ref)
        with patch('cym_solid.solid_profile'):
            result = paint_plan(self.mesh, self.dest, references=[ref], review_colors=True, runner=self.explore)
        self.assertIsNone(result['colorCheck']['index'])
        self.assertEqual([x['stage'] for x in result['stages']], ['base', 'assembly', 'family'])

    def test_same_leaves_two_independent_views_and_original_untouched(self):
        result = self.run_plan()
        self.assertEqual(result['status'], 'verified')
        leaf = self.dest / 'base' / 'preview.json'
        self.assertEqual(self.history, [('base', None), ('assembly', leaf), ('family', leaf)])
        self.assertEqual(self.mesh.read_bytes(), self.original)
        self.assertEqual([s['groups'] for s in result['stages']], [0, 1, 1])
        self.assertEqual(result['relief']['candidates'], 0)
        with self.assertRaises(FileExistsError):
            self.run_plan()

    def test_tampering_or_missing_review_stops_publication(self):
        for fault in ['arguments', 'preview', 'prompt', 'missing', 'mesh', 'layer', 'failed']:
            with self.subTest(fault=fault):
                self.corrupt = fault
                path = self.root / fault
                with self.assertRaises((ValueError, RuntimeError)):
                    self.run_plan(path)
                self.assertEqual(json.loads((path / 'batch.json').read_text())['status'], 'failed')
                self.assertFalse((path / 'preview.3mf').exists())
                self.assertEqual(self.mesh.read_bytes(), self.original)

    def test_resume_replays_verified_steps_and_only_requests_missing_family(self):
        self.corrupt = 'failed'
        with self.assertRaisesRegex(RuntimeError, 'No submission'):
            self.run_plan()
        before = (self.dest / 'batch.json').read_bytes()
        self.corrupt = ''
        self.history.clear()
        with patch('cym_solid.solid_profile'):
            resumed = paint_plan(self.mesh, self.root / 'new', resume_from=self.dest, runner=self.explore)
            self.assertEqual([x['replayed'] for x in resumed['stages']], [True, True, False])
            self.assertEqual([k for k, p in self.history], ['family'])
            self.assertEqual((self.dest / 'batch.json').read_bytes(), before)
            self.history.clear()
            repeated = paint_plan(self.mesh, self.root / 'another',
                                  resume_from=self.root / 'new', runner=self.explore)
            self.assertTrue(all(x['replayed'] for x in repeated['stages']))
            self.assertEqual(self.history, [])

    def test_resume_rejects_changed_source_or_broken_evidence_before_spending(self):
        self.run_plan()
        self.history.clear()
        with patch('cym_solid.solid_profile'):
            self.mesh.write_bytes(self.original + b' ')
            with self.assertRaisesRegex(ValueError, 'different source'):
                paint_plan(self.mesh, self.root / 'other', resume_from=self.dest, runner=self.explore)
            self.mesh.write_bytes(self.original)
            (self.dest / 'assembly' / 'events.jsonl').write_text('')
            with self.assertRaises(ValueError):
                paint_plan(self.mesh, self.root / 'tamper', resume_from=self.dest, runner=self.explore)
            self.assertEqual(self.history, [])

    def test_malformed_writer_and_invalid_input_do_not_call_model(self):
        with patch('cym_paint_plan._probe_writer', side_effect=RuntimeError('old writer')):
            with self.assertRaisesRegex(RuntimeError, 'old writer'):
                paint_plan(self.mesh, self.dest, native=self.mesh, runner=self.explore)
        for kwargs in [dict(plate=1), dict(timeout=0), dict(references=[self.mesh]*6)]:
            with self.assertRaises(ValueError):
                paint_plan(self.mesh, self.root / 'invalid', runner=self.explore, **kwargs)
        self.assertEqual(self.history, [])

    def test_cli_passes_repeatable_references(self):
        with patch('sys.argv', ['cym_paint_plan', 'in.json', 'out', '--reference', 'a.png',
                                '--reference', 'b.png', '--review-structure', '--review-gaps']), patch('cym_paint_plan.paint_plan',
                                                               return_value={}) as execute:
            with patch('builtins.print'):
                main()
        self.assertEqual(execute.call_args.kwargs['references'], [Path('a.png'), Path('b.png')])
        self.assertTrue(execute.call_args.kwargs['review_structure'])
        self.assertTrue(execute.call_args.kwargs['review_gaps'])
