import json
import struct
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cym_astra import digest
from cym_prepare import prepare


_BASELINE = 'commands::segment::reset_tests::record_geometry_fusion_baseline'
_ASSEMBLY_LABELS = 'commands::reference::source_registration_tests::record_reference_geometry_labels'
_ASSEMBLY_FIXTURE = 'commands::reference::source_registration_tests::record_reference_fixture'


class PrepareTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.native = self.root / 'native test'
        self.native.write_bytes(b'executable identity')
        self.project = self.root / '角色 3MF.3MF'
        self.stl = self.root / '角色 STL.STL'
        for source in (self.project, self.stl):
            source.write_bytes(b'geometry source')
        self.calls = []

    def fake_native(self, marker=None, labels=None):
        def export(argv, *, env, cwd, **kwargs):
            self.assertEqual(argv[:2], [str(self.native), '--exact'])
            self.assertEqual(argv[-1], '--ignored')
            case, = json.loads(Path(env['CYM_FUSION_CASES']).read_text())
            self.assertEqual(Path(env['CYM_FUSION_RESULTS']), Path(cwd))
            test = argv[2]
            self.calls.append((test, case, env))
            if test == _BASELINE:
                mesh = dict(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                            faces=[[0, 1, 2]], labels=[1] if labels is None else labels)
                if marker is not None:
                    mesh['partitionMode'] = marker
                if case.get('binary_white'):
                    raw = Path(cwd) / '0.white'
                    raw.mkdir()
                    (raw / 'v').write_bytes(struct.pack('<9f', 0, 0, 0, 1, 0, 0, 0, 1, 0))
                    (raw / 'f').write_bytes(struct.pack('<3I', 0, 1, 2))
                    (raw / 'labels').write_bytes(b''.join(struct.pack('<I', n) for n in mesh['labels']))
                    mesh = dict(partitionMode=marker, formatVersion=1, vertexCount=3, faceCount=1)
                (Path(cwd) / '0.json').write_text(json.dumps(mesh))
            elif test == _ASSEMBLY_LABELS:
                Path(env['CYM_REFERENCE_GEOMETRY_OUTPUT']).write_text('[27]')
            elif test == _ASSEMBLY_FIXTURE:
                Path(env['CYM_REFERENCE_FIXTURE']).write_text('{}')
            else:
                self.fail(f'Unexpected native export {test}')
            return subprocess.CompletedProcess(argv, 0, '1 passed; 0 failed', '')

        return patch('cym_prepare.subprocess.run', side_effect=export)

    def test_white_buffers_are_neutral_and_hashed(self):
        out = self.root / 'white-case'
        with self.fake_native('white_only'):
            proof = prepare(self.native, self.stl, out, white_only=True, binary_white=True)
        self.assertEqual(proof['outputs'], {f'white/{key}': digest(out / 'white' / key)
                                            for key in ('v', 'f', 'labels')})
        self.assertEqual(proof['partitionMode'], 'white_only')
        self.assertFalse((out / 'mesh.json').exists())

    def test_white_mode_never_accepts_old_or_colored_output(self):
        for i, (binary, label, mode) in enumerate(((True, [2], 'white_only'), (True, [], 'white_only'),
                                                  (False, [2], 'white_only'), (False, [1], None),
                                                  (True, [1], 'reference_partition'))):
            out = self.root / f'bad-white-{i}'
            with self.subTest(i=i), self.fake_native(mode, label), self.assertRaises((ValueError, RuntimeError)):
                prepare(self.native, self.stl, out, white_only=True, binary_white=binary)
            self.assertEqual(list(out.iterdir()), [])

    def test_white_mode_incompatible_options(self):
        for options in (dict(white_only=True, assembly=True), dict(white_only=True, reference_patches=True),
                        dict(binary_white=True), dict(white_topology=True),
                        dict(white_topology=True, white_only=True)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                prepare(self.native, self.stl, self.root / 'invalid', **options)
        self.assertEqual(self.calls, [])

    def test_reference_patches_use_one_native_test_on_project_or_stl(self):
        for i, (source, plate, native_plate) in enumerate(((self.project, 3, 3), (self.stl, 0, None))):
            with self.subTest(source=source):
                out = self.root / f'patches-{i}'
                with self.fake_native('reference_partition', [77]):
                    proof = prepare(self.native, source, out, plate=plate, reference_patches=True)
                self.assertEqual(self.calls[-1][:2], (_BASELINE, dict(
                    input=str(source), plate=native_plate, reference_patches=True)))
                self.assertFalse(any(k.startswith('CYM_REFERENCE_') for k in self.calls[-1][2]))
                self.assertEqual(set(p.name for p in out.iterdir()), {'mesh.json', 'input.json'})
                mesh = json.loads((out / 'mesh.json').read_text())
                self.assertEqual(set(mesh), {'vertices', 'faces', 'labels'})
                self.assertEqual(mesh['labels'], [77])
                self.assertEqual(proof, dict(partitionMode='reference_partition', plate=plate,
                                            nativeSha256=digest(self.native), sourceSha256=digest(source),
                                            outputs={'mesh.json': digest(out / 'mesh.json')}))
                self.assertEqual(json.loads((out / 'input.json').read_text()), proof)
        self.assertEqual(len(self.calls), 2)

    def test_old_native_or_default_partition_cannot_satisfy_explicit_reference_request(self):
        for i, marker in enumerate((None, 'q0')):
            with self.subTest(marker=marker):
                out = self.root / f'old-{i}'
                with self.fake_native(marker), self.assertRaisesRegex(RuntimeError, 'Rebuild the test executable'):
                    prepare(self.native, self.stl, out, reference_patches=True)
                self.assertEqual(list(out.iterdir()), [])

    def test_acknowledgement_does_not_bypass_mesh_validation(self):
        out = self.root / 'bad-labels'
        with self.fake_native('reference_partition', []), self.assertRaisesRegex(ValueError, 'label count'):
            prepare(self.native, self.stl, out, reference_patches=True)
        self.assertEqual(list(out.iterdir()), [])

    def test_plain_q0_still_accepts_old_native_without_a_mode_marker(self):
        out = self.root / 'q0'
        with self.fake_native():
            proof = prepare(self.native, self.project, out)
        self.assertEqual(self.calls[0][:2], (_BASELINE, dict(input=str(self.project), plate=0)))
        self.assertEqual(set(proof), {'sourceSha256', 'nativeSha256', 'plate', 'outputs'})
        self.assertEqual(json.loads((out / 'mesh.json').read_text())['labels'], [1])

    def test_assembly_keeps_its_legacy_native_calls_and_output(self):
        out = self.root / 'assembly'

        def record(_, vertices, faces, placements):
            self.assertEqual((len(vertices), len(faces)), (3, 1))
            placements.write_text('{}')

        with self.fake_native(), patch('cym_prepare.record_motorcycle_assembly', side_effect=record):
            with patch('cym_prepare.motorcycle_geometry') as validate:
                proof = prepare(self.native, self.project, out, plate=2, assembly=True)
        validate.assert_called_once()
        self.assertEqual([test for test, _, _ in self.calls], [_BASELINE, _ASSEMBLY_LABELS, _ASSEMBLY_FIXTURE])
        self.assertFalse(any('reference_patches' in case for _, case, _ in self.calls))
        self.assertEqual(set(proof['outputs']), {'mesh.json', 'assembly.json'})
        self.assertNotIn('partitionMode', proof)
        self.assertEqual(json.loads((out / 'mesh.json').read_text())['labels'], [27])

    def test_invalid_mode_or_stl_plate_is_rejected_before_native_export(self):
        out = self.root / 'invalid'
        with self.fake_native():
            with self.assertRaisesRegex(ValueError, 'either --assembly or --reference-patches'):
                prepare(self.native, self.project, out, assembly=True, reference_patches=True)
            with self.assertRaisesRegex(ValueError, 'Expected a 3MF plate or one STL'):
                prepare(self.native, self.stl, out, plate=1, reference_patches=True)
        self.assertFalse(out.exists())
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
