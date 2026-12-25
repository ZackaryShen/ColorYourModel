import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_export import export_preview, project_labels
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


if __name__ == '__main__':
    unittest.main()
