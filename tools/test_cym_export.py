import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from cym_export import _native_timeout, check_editor_budget, export_preview, project_labels
from cym_scene import Scene
from test_cym_regions import cube


class ProjectLabelTests(unittest.TestCase):
    def test_grouping_preserves_exact_zero_and_named_face_memberships(self):
        labels = np.array([0, 37, 9, 99, 0, 37, 417, 2**32 - 1], dtype=np.uint32)
        original = labels.copy()
        labels.setflags(write=False)
        source_names = {'99': 'shoe', '37': 'face'}
        output, names = project_labels(labels, source_names, group_unassigned=True)
        self.assertEqual(names, ['shoe', 'face', '待确认'])
        np.testing.assert_array_equal(output, [0, 2, 3, 1, 0, 2, 3, 3])
        np.testing.assert_array_equal(labels, original)
        self.assertEqual(source_names, {'99': 'shoe', '37': 'face'})
        default, default_names = project_labels(labels, source_names)
        np.testing.assert_array_equal(default, [0, 2, 3, 1, 0, 2, 4, 5])
        self.assertEqual(default_names, ['shoe', 'face'])

    def test_new_name_avoids_conflicts_without_reordering_dense_ids(self):
        labels = np.array([2, 0, 6, 1, 7])
        source_names = {'2': '待确认 (2) ', '1': ' 待确认'}
        output, names = project_labels(labels, source_names, group_unassigned=True)
        self.assertEqual(names, [' 待确认', '待确认 (2) ', '待确认 (3)'])
        np.testing.assert_array_equal(output, [2, 0, 3, 1, 3])

    def test_empty_unknown_set_does_not_create_an_empty_group(self):
        labels = np.array([0, 37, 37, 0])
        projected, names = project_labels(labels, {'37': 'face'}, group_unassigned=True)
        self.assertEqual(names, ['face'])
        np.testing.assert_array_equal(projected, [0, 1, 1, 0])
        projected, names = project_labels(np.array([0, 0]), {}, group_unassigned=True)
        self.assertEqual(names, [])
        np.testing.assert_array_equal(projected, [0, 0])

    def test_can_group_entirely_unnamed_previews(self):
        labels = np.array([15, 0, 17, 17])
        projected, names = project_labels(labels, {}, group_unassigned=True)
        np.testing.assert_array_equal(projected, [1, 0, 1, 1])
        self.assertEqual(names, ['待确认'])
        default, names = project_labels(labels, {})
        np.testing.assert_array_equal(default, labels)
        self.assertEqual(names, [])


class ExportPreviewTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.mesh, self.preview, self.native = root/'plate.json', root/'preview.json', root/'native'
        self.native.touch()
        self.output = root/'grouped.3mf'
        vertices, faces = cube()
        self.labels = [0, 9, 11, 2, 9, 2, 11, 12, 13, 12, 14, 0]
        self.mesh.write_text(json.dumps(dict(vertices=vertices.tolist(), faces=faces.tolist(),
                                            labels=self.labels)), encoding='utf-8')
        self.submission = dict(meshSha256=Scene(self.mesh).fingerprint, labels=self.labels,
                               names={'9': 'hair', '11': 'eye'})
        self.write_submission()

    def write_submission(self, **overrides):
        self.preview.write_text(json.dumps({**self.submission, **overrides}), encoding='utf-8')

    def test_native_request_receives_only_the_projected_copy(self):
        original_preview = self.preview.read_bytes()
        original_mesh = self.mesh.read_bytes()

        def native(args, **kwargs):
            request, = json.loads(Path(kwargs['env']['CYM_OPERATOR_TRIALS']).read_text())
            self.assertEqual(request['names'], ['hair', 'eye', '待确认'])
            self.assertEqual(json.loads(Path(request['labels']).read_text()),
                             [0, 1, 2, 3, 1, 3, 2, 3, 3, 3, 3, 0])
            self.assertEqual(Path(request['geometry']), self.mesh.resolve())
            Path(request['project']).write_bytes(b'project')
            return CompletedProcess(args, 0, '1 passed; 0 failed', '')

        with patch('cym_export.subprocess.run', side_effect=native) as run:
            export_preview(self.native, self.mesh, self.preview, self.output, group_unassigned=True)
            run.assert_called_once()
        self.assertEqual(self.output.read_bytes(), b'project')
        self.assertEqual(self.preview.read_bytes(), original_preview)
        self.assertEqual(self.mesh.read_bytes(), original_mesh)

    def test_invalid_preview_is_rejected_prior_to_native_export(self):
        bad = (dict(labels=[True, *self.labels[1:]]), dict(labels=[-1, *self.labels[1:]]),
               dict(labels=[2**32, *self.labels[1:]]), dict(labels=self.labels[:-1]),
               dict(meshSha256='foreign'), dict(names={'0': 'zero'}), dict(names={'17': 'absent'}),
               dict(names={'9': 'Eye', '11': ' eye '}), dict(names={'09': 'one', '9': 'two'}))
        with patch('cym_export.subprocess.run') as run:
            for overrides in bad:
                self.write_submission(**overrides)
                with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                    export_preview(self.native, self.mesh, self.preview, self.output, group_unassigned=True)
            self.write_submission()
            duplicate = self.preview.read_text().replace('"names":', '"names": {}, "names":', 1)
            self.preview.write_text(duplicate)
            with self.assertRaisesRegex(ValueError, 'duplicate keys'):
                export_preview(self.native, self.mesh, self.preview, self.output, group_unassigned=True)
            run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_native_readback_failure_is_not_published(self):
        def bad_native(args, **kwargs):
            request, = json.loads(Path(kwargs['env']['CYM_OPERATOR_TRIALS']).read_text())
            Path(request['project']).write_bytes(b'failed readback')
            return CompletedProcess(args, 1, 'assertion failed', '')

        with patch('cym_export.subprocess.run', side_effect=bad_native):
            with self.assertRaisesRegex(RuntimeError, 'readback failed'):
                export_preview(self.native, self.mesh, self.preview, self.output, group_unassigned=True)
        self.assertFalse(self.output.exists())

    def test_binary_geometry_and_labels_round_trip_across_blocks(self):
        geometry = json.loads(self.mesh.read_text())
        vertices = np.asarray(geometry['vertices'], dtype='<f4')
        faces = np.asarray(geometry['faces'], dtype='<u4')
        vertices[0, 0] = np.nextafter(np.float32(1.), np.float32(2.))
        vertices[0, 1] = np.float32(-0.)
        self.mesh = self.mesh.with_name('binary')
        self.mesh.mkdir()
        for name, data in [('v', vertices), ('f', faces), ('labels', np.asarray(self.labels, dtype='<u4'))]:
            data.tofile(self.mesh / name)
        self.write_submission(meshSha256=Scene(self.mesh).fingerprint)
        before = {p.name: p.read_bytes() for p in self.mesh.iterdir()}

        def native(args, **kwargs):
            request, = json.loads(Path(kwargs['env']['CYM_OPERATOR_TRIALS']).read_text())
            observed = json.loads(Path(request['geometry']).read_text())
            self.assertEqual(before['v'], np.asarray(observed['vertices'], dtype='<f4').tobytes())
            self.assertEqual(before['f'], np.asarray(observed['faces'], dtype='<u4').tobytes())
            self.assertEqual(json.loads(Path(request['labels']).read_text()),
                             [0, 1, 2, 3, 1, 3, 2, 3, 3, 3, 3, 0])
            self.assertEqual(kwargs['timeout'], 300)
            Path(request['project']).write_bytes(b'project')
            return CompletedProcess(args, 0, '1 passed; 0 failed', '')

        with patch('cym_export._EXPORT_BLOCK', 3), patch('cym_export.subprocess.run', side_effect=native):
            export_preview(self.native, self.mesh, self.preview, self.output, group_unassigned=True)
        self.assertEqual({p.name: p.read_bytes() for p in self.mesh.iterdir()}, before)

    def test_abstaining_two_layer_reviews_keep_separate_unnamed_leaves(self):
        family = self.preview.with_name('family.json')
        family.write_bytes(self.preview.read_bytes())

        def native(args, **kwargs):
            request, = json.loads(Path(kwargs['env']['CYM_OPERATOR_TRIALS']).read_text())
            self.assertEqual(request['names'], ['hair', 'eye'])
            self.assertEqual(json.loads(Path(request['labels']).read_text()),
                             [0, 1, 2, 3, 1, 3, 2, 4, 5, 4, 6, 0])
            self.assertNotIn('paintGroups', request)
            self.assertNotIn('paintFamilies', request)
            Path(request['project']).write_bytes(b'project')
            return CompletedProcess(args, 0, '1 passed; 0 failed', '')

        with patch('cym_export.subprocess.run', side_effect=native):
            export_preview(self.native, self.mesh, self.preview, self.output, group_unassigned=True,
                           family_preview=family)
        self.assertEqual(self.output.read_bytes(), b'project')

    def test_export_timeout_has_a_size_budget_and_does_not_publish(self):
        self.assertEqual(_native_timeout(1_000_000), 300)
        self.assertEqual(_native_timeout(3_000_000), 900)
        self.assertEqual(_native_timeout(20_000_000), 1800)
        with patch('cym_export.subprocess.run', side_effect=TimeoutExpired('native', 300)):
            with self.assertRaisesRegex(RuntimeError, 'timed out after 300 seconds'):
                export_preview(self.native, self.mesh, self.preview, self.output)
        self.assertFalse(self.output.exists())

    def test_editor_budget_is_enforced_before_writing_a_project(self):
        check_editor_budget(9_000_000, 3_000_000)
        for vertices, faces in [(9_000_001, 1), (1, 3_000_001)]:
            with self.subTest(vertices=vertices, faces=faces), self.assertRaisesRegex(ValueError, 'one plate'):
                check_editor_budget(vertices, faces)
        with patch('cym_export._MAX_EDITOR_FACES', 11), patch('cym_export.subprocess.run') as native:
            with self.assertRaisesRegex(ValueError, 'budget exceeded'):
                export_preview(self.native, self.mesh, self.preview, self.output)
            native.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_native_topology_copies_each_white_label_to_its_native_children(self):
        vertices, faces = cube()
        points = np.vstack((vertices, vertices[faces[3]].mean(axis=0)))
        xyz = faces[3].tolist()
        children = [[xyz[0], xyz[1], len(vertices)], [xyz[1], xyz[2], len(vertices)],
                    [xyz[2], xyz[0], len(vertices)]]
        native_faces = np.vstack((faces[4:], children, faces[:3]))
        parent_ids = np.array([*range(4, 12), 3, 3, 3, 0, 1, 2], dtype=np.uint32)
        topology = SimpleNamespace(vertices=points, faces=native_faces, parents=parent_ids)
        family = self.preview.with_name('family.json')
        family.write_bytes(self.preview.read_bytes())

        def native(args, **kwargs):
            request, = json.loads(Path(kwargs['env']['CYM_OPERATOR_TRIALS']).read_text())
            self.assertNotEqual(Path(request['geometry']), self.mesh)
            seen = json.loads(Path(request['geometry']).read_text())
            np.testing.assert_array_equal(seen['vertices'], points)
            np.testing.assert_array_equal(seen['faces'], native_faces)
            compact_white = np.array([0, 1, 2, 3, 1, 3, 2, 4, 5, 4, 6, 0])
            np.testing.assert_array_equal(json.loads(Path(request['labels']).read_text()), compact_white[parent_ids])
            Path(request['project']).write_bytes(b'project')
            return CompletedProcess(args, 0, '1 passed; 0 failed', '')

        with patch('cym_export.subprocess.run', side_effect=native):
            export_preview(self.native, self.mesh, self.preview, self.output,
                           family_preview=family, native_topology=topology)
        self.assertEqual(self.output.read_bytes(), b'project')

    def test_native_topology_rejects_invalid_parents_and_uses_native_budget(self):
        vertices, faces = cube()
        with patch('cym_export.subprocess.run') as native:
            for parents in (np.arange(11), np.arange(12, dtype=float), np.arange(-1, 11),
                            np.arange(1, 13), np.zeros(12, np.uint32), np.ones(12, np.bool_)):
                topology = SimpleNamespace(vertices=vertices, faces=faces, parents=parents)
                with self.subTest(parents=parents), self.assertRaises(ValueError):
                    export_preview(self.native, self.mesh, self.preview, self.output, native_topology=topology)
            topology = SimpleNamespace(vertices=vertices, faces=np.vstack((faces, faces[0])),
                                       parents=np.array([*range(12), 0]))
            with patch('cym_export._MAX_EDITOR_FACES', 12), self.assertRaisesRegex(ValueError, '13 faces'):
                export_preview(self.native, self.mesh, self.preview, self.output, native_topology=topology)
            native.assert_not_called()
        self.assertFalse(self.output.exists())


if __name__ == '__main__':
    unittest.main()
