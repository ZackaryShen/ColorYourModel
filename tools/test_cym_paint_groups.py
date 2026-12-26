"""A parent selection must never consume any editable leaf or its original name."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_scene import Scene
from test_cym_regions import cube


class PaintGroupTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mesh = self.root / 'mesh.json'
        self.out = self.root / 'preview.json'
        v, f = cube()
        self.mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(),
                                             labels=[34, 8, 1, 99, 0, 99] * 2)))
        self.s = Scene(self.mesh, output=self.out)
        self.s.modify('claim', groups={'Rim': [34], 'Hub': [8], 'Shaft': [1]})
        self.groups = [{'name': 'Wheel', 'members': [34, 8]}]

    def test_parent_render_has_shared_color_but_distinct_picks_and_faces(self):
        s = self.s
        before = s.regions.labels.copy()
        names = s.names.copy()
        result = s.modify('paint_groups', groups=self.groups)
        self.assertEqual(result['changedFaces'], 0)
        self.assertEqual(s.names, names)
        np.testing.assert_array_equal(s.regions.labels, before)
        s.render(0, 0, mode='named')
        with self.assertRaisesRegex(ValueError, 'grouped'):
            s.submit(2, 'no parent review')
        _, meta = s.render(0, 5, mode='grouped')
        self.assertEqual(meta['legend'][34], meta['legend'][8])
        self.assertNotEqual(meta['legend'][1], meta['legend'][8])
        self.assertNotIn(99, meta['legend'])
        self.assertEqual(meta['paintGroups'], self.groups)
        s.submit(2, 'done')
        doc = json.loads(self.out.read_text())
        self.assertEqual(doc['labels'], before.tolist())
        self.assertEqual(doc['paintGroups'], self.groups)
        reopened = Scene(self.mesh, prior=self.out)
        self.assertEqual(reopened.paint_groups, self.groups)
        self.assertEqual(reopened.names, names)

    def test_edit_invalidation_and_undo(self):
        self.s.modify('paint_groups', groups=self.groups)
        self.s.modify('rename', names={'Rotor': 8})
        self.assertEqual(self.s.paint_groups, self.groups)
        self.s.modify('shells')
        self.assertEqual(self.s.paint_groups, [])
        self.s.modify('undo')
        self.assertEqual(self.s.paint_groups, self.groups)
        self.s.modify('undo')
        self.assertEqual(self.s.names[8], 'Hub')
        self.s.modify('undo')
        self.assertEqual(self.s.paint_groups, [])

    def test_rejects_invalid_sets_before_edit_or_import(self):
        self.s.render(0, 0, mode='labels')
        self.s.submit(1, 'base')
        doc = json.loads(self.out.read_text())
        choices = [None, {}, [None], self.groups * 2,
                   [{'name': 'A', 'members': [8, 34]}, {'name': 'B', 'members': [34, 1]}]]
        choices += [[{'name': name, 'members': [34, 8]}]
                    for name in ['', ' ', 'a ', 'A\nb', 'x'*97]]
        choices += [[{'name': 'A', 'members': ids}]
                    for ids in ([1], [1, 1], [0, 34], [True, 34], [1.0, 8], [8, 99], [34, 404])]
        for groups in choices:
            with self.subTest(groups=groups):
                self.out.write_text(json.dumps({**doc, 'paintGroups': groups}))
                with self.assertRaises(ValueError):
                    Scene(self.mesh, prior=self.out)
                s = Scene(self.mesh)
                s.modify('claim', groups={'Rim': [34], 'Hub': [8], 'Shaft': [1]})
                with self.assertRaises(ValueError):
                    s.modify('paint_groups', groups=groups)
                self.assertEqual(s.revision, 1)
                self.assertEqual(s.paint_groups, [])
                np.testing.assert_array_equal(s.regions.labels, s.base)

    def test_organize_server_excludes_destructive_and_geometry_tools(self):
        from cym_mcp import create_server
        from cym_structure import structure_evidence

        async def check():
            server = create_server(self.s, organize_only=True)
            tools = {t.name for t in await server.list_tools()}
            self.assertTrue({'set_paint_groups', 'rotate_model', 'submit_preview'} <= tools)
            self.assertFalse({'claim_regions', 'assign_materials', 'merge_adjacent',
                              'split_silhouettes', 'rename_regions', 'propose_parts'} & tools)
            with self.assertRaises(Exception):
                await server.call_tool('propose_parts', {})
            with patch('cym_structure.structure_evidence', wraps=structure_evidence) as detect:
                server = create_server(self.s, organize_only=True)
                for _ in range(2):
                    response = await server.call_tool('describe_model', {})
                    self.assertIn('existingLeaves', str(response))
                self.assertEqual(detect.call_count, 1)
            await server.call_tool('set_paint_groups', {'groups': {'Wheel': [34, 8]}})
            self.assertEqual(self.s.paint_groups, self.groups)
            with self.assertRaises(Exception):
                await server.call_tool('revert_preview', {'action': 'reset'})
            self.assertEqual(self.s.revision, 2)
            await server.call_tool('revert_preview', {'action': 'undo'})
            self.assertEqual(self.s.paint_groups, [])
        asyncio.run(check())

    def test_assembly_evidence_is_optional_cached_and_respects_preserved_parts(self):
        from cym_mcp import create_server

        async def exercise():
            suggestions = [{'members': [34, 8], 'method': 'native_axial_cap'}]
            with patch('cym_assembly_geometry.propose_assembly_groups',
                       return_value=(suggestions, {})) as propose:
                plain = create_server(self.s)
                self.assertNotIn('assemblySuggestions', str(await plain.call_tool('describe_model', {})))
                propose.assert_not_called()
                server = create_server(self.s, organize_only=True)
                for _ in range(2):
                    reply = str(await server.call_tool('describe_model', {}))
                    self.assertIn('assemblySuggestions', reply)
                    self.assertIn('native_axial_cap', reply)
                self.assertEqual(propose.call_count, 1)
                self.assertEqual(self.s.paint_groups, [])
                self.s.kept_parts = [{'name': 'Reserved', 'members': [8, 1]}]
                fixed = create_server(self.s, organize_only=True)
                reply = str(await fixed.call_tool('describe_model', {}))
                self.assertIn('fixedParts', reply)
                self.assertNotIn('native_axial_cap', reply)
        asyncio.run(exercise())

    def test_sparse_export_and_unknowns_keep_their_own_ids(self):
        from cym_export import project_layers
        raw = np.array([34, 8, 1, 99, 0, 102], dtype=np.uint32)
        labels, names, groups = project_layers(raw, self.s.names, self.groups, group_unassigned=True)
        np.testing.assert_array_equal(labels, [1, 2, 3, 4, 0, 5])
        self.assertEqual(names, ['Rim', 'Hub', 'Shaft'])
        self.assertEqual(groups, [dict(name='Wheel', members=[1, 2]),
                                  dict(name='待确认', members=[4, 5])])
        labels, names, groups = project_layers(raw[:4], self.s.names, self.groups, group_unassigned=True)
        self.assertEqual(names[-1], '待确认')
        self.assertEqual(len(groups), 1)

    def test_silent_old_writer_or_dropped_member_rejected(self):
        from subprocess import CompletedProcess
        from cym_export import export_preview
        self.s.modify('paint_groups', groups=self.groups)
        self.s.render(0, 0, mode='grouped')
        self.s.submit(2, 'checked')
        target = self.root / 'test.3mf'

        def writer(args, **options):
            request, = json.loads(Path(options['env']['CYM_OPERATOR_TRIALS']).read_text())
            self.assertEqual(request['paintGroups'], [dict(name='Wheel', members=[1, 2])])
            if response is not None:
                Path(request['paintGroupsReadback']).write_text(json.dumps(response))
            Path(request['project']).write_bytes(b'3mf')
            return CompletedProcess(args, 0, '1 passed; 0 failed', '')

        with patch('cym_export.subprocess.run', side_effect=writer):
            for response in (None, [], [dict(name='Wheel', members=[1, 3])]):
                with self.assertRaisesRegex(RuntimeError, 'readback'):
                    export_preview(self.mesh, self.mesh, self.out, target)
                self.assertFalse(target.exists())
            response = [dict(name='Wheel', members=[2, 1])]
            export_preview(self.mesh, self.mesh, self.out, target)
            self.assertTrue(target.exists())

    def test_published_edits_and_inputs_cannot_rewrite_members_after_submit(self):
        from copy import deepcopy
        draft = deepcopy(self.groups)
        response = self.s.modify('paint_groups', groups=draft)
        draft[0]['name'] = 'Other name'
        response['paintGroups'][0]['members'].append(1)
        _, frame = self.s.render(0, 3, mode='grouped')
        frame['paintGroups'][0]['members'].clear()
        self.assertEqual(self.s.paint_groups, self.groups)
        self.assertEqual(self.s.steps[-1]['parameters']['groups'], self.groups)

    def test_organizing_needs_two_real_views_after_the_last_change(self):
        self.s.render(25, 35, mode='grouped')
        self.s.modify('paint_groups', groups=self.groups)
        self.s.render(0, 15, mode='grouped')
        self.s.render(360, 15, mode='grouped')
        self.s.render(1, 15, mode='grouped')
        self.s.render(90, 15, mode='grouped', zoom=50)
        self.s.render(130, 25, mode='grouped', focus=[0, 0, 0])
        self.s.render(180, 0, mode='grouped', only=[8])
        self.s.render(75, 0, mode='named')
        with self.assertRaisesRegex(ValueError, 'two unfiltered'):
            self.s.submit(2, 'done', organize_only=True)
        self.s.render(45, 10, mode='grouped')
        self.s.submit(2, 'done', organize_only=True)

    def test_organization_events_bind_full_members_and_unchanged_faces(self):
        from cym_paint_groups import verify_group_edit
        args = dict(groups={'Wheel': ['34', 8]})
        reply = dict(paintGroups=self.groups, revision=1, changedFaces=0)
        step = verify_group_edit('set_paint_groups', args, reply, 1)
        self.assertEqual(step['parameters']['groups'], self.groups)
        for edit in [dict(paintGroups=[]), dict(changedFaces=1), dict(revision=2)]:
            with self.assertRaises(ValueError):
                verify_group_edit('set_paint_groups', args, reply | edit, 1)
        with self.assertRaises(ValueError):
            verify_group_edit('revert_preview', {'action': 'reset'}, reply, 1)

    def test_sparse_sole_unknown_gets_a_live_name_and_both_layers_share_ids(self):
        from cym_export import project_selections
        labels = np.array([1, 2, 3, 99, 0, 2], dtype=np.uint32)
        names = {1:'A', 2:'B', 3:'C'}
        first = [dict(name='Body', members=[1, 2])]
        second = [dict(name='Paint', members=[1, 3])]
        projected, titles, assemblies, families = project_selections(
            labels, names, first, second, group_unassigned=True)
        self.assertEqual(titles, ['A', 'B', 'C', '待确认'])
        np.testing.assert_array_equal(projected, [1, 2, 3, 4, 0, 2])
        self.assertEqual(first, assemblies)
        self.assertEqual(second, families)

    def test_families_require_identical_per_face_membership_and_names(self):
        from cym_export import export_preview
        self.s.render(0, 0, mode='named')
        self.s.submit(1, 'base')
        document = json.loads(self.out.read_text())
        family = self.root / 'family.json'
        for changed in [dict(labels=document['labels'][::-1]),
                        dict(names={**document['names'], '1': 'Changed name'})]:
            family.write_text(json.dumps(document | changed))
            with self.assertRaisesRegex(ValueError, 'same leaf'):
                export_preview(self.mesh, self.mesh, self.out, self.root / 'export.3mf',
                               family_preview=family)

    def test_dual_export_requires_independent_positive_native_readbacks(self):
        from subprocess import CompletedProcess
        from cym_export import export_preview
        self.s.modify('paint_groups', groups=self.groups)
        self.s.render(0, 0, mode='grouped')
        self.s.submit(2, 'checked')
        family = self.root / 'family.json'
        other = json.loads(self.out.read_text())
        other['paintGroups'] = [dict(name='Metal', members=[8, 1])]
        family.write_text(json.dumps(other))
        target = self.root / 'test.3mf'

        def writer(args, **options):
            trial, = json.loads(Path(options['env']['CYM_OPERATOR_TRIALS']).read_text())
            self.assertEqual(trial['paintGroups'], [dict(name='Wheel', members=[1, 2])])
            self.assertEqual(trial['paintFamilies'], [dict(name='Metal', members=[2, 3])])
            Path(trial['paintGroupsReadback']).write_text(json.dumps(trial['paintGroups']))
            if response is not None:
                Path(trial['paintFamiliesReadback']).write_text(json.dumps(response))
            Path(trial['project']).write_bytes(b'3mf')
            return CompletedProcess(args, 0, '1 passed; 0 failed', '')

        with patch('cym_export.subprocess.run', side_effect=writer):
            for response in (None, [], [dict(name='Wheel', members=[1, 2])]):
                with self.assertRaisesRegex(RuntimeError, 'readback'):
                    export_preview(self.mesh, self.mesh, self.out, target, family_preview=family)
                self.assertFalse(target.exists())
            response = [dict(name='Metal', members=[3, 2])]
            export_preview(self.mesh, self.mesh, self.out, target, family_preview=family)
            self.assertTrue(target.exists())
