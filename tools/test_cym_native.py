"""Protocol failures must not publish the candidate or modify the input."""
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_export import export_preview
from cym_native import OPERATIONS, is_cli
from cym_prepare import prepare
from cym_scene import Scene


class NativeExchangeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / '协议 空格'
        self.root.mkdir()
        self.native = self.root / 'cym-native'
        self.native.touch()
        self.mesh = self.root / 'mesh.json'
        self.preview = self.root / 'preview.json'
        self.family = self.root / 'family.json'
        self.output = self.root / 'out.3mf'
        self.geometry = dict(vertices=[[0,0,0],[1,0,0],[0,1,0],[0,0,1]],
                             faces=[[0,2,1],[0,1,3],[1,2,3],[2,0,3]], labels=[1]*4)
        self.mesh.write_text(json.dumps(self.geometry))
        base = dict(meshSha256=Scene(self.mesh).fingerprint, labels=[1,2,3,3],
                    names={'1':'A', '2':'B', '3':'C'})
        for path, members in ((self.preview, [1,2]), (self.family, [2,3])):
            path.write_text(json.dumps(dict(base, paintGroups=[dict(name='Set', members=members)])))
        self.calls = []
        self.problem = None

    def simulate(self, args, *, cwd, env, **opts):
        _, command, *flags = args
        self.calls.append(command)
        self.assertFalse(any(k.startswith('CYM_') for k in env))
        self.assertTrue(opts['timeout'] > 0)
        if self.problem == 'timeout':
            raise TimeoutExpired(args, opts['timeout'])
        if command == '--protocol':
            return CompletedProcess(args, 0, json.dumps(dict(
                protocolVersion=1, version='1.0', operations=[] if self.problem == 'old' else OPERATIONS)))
        options = dict(zip(flags[::2], flags[1::2]))
        out = Path(options['--out'])
        self.assertEqual(out.parent, Path(cwd))
        out.mkdir()
        summary = dict(formatVersion=1, vertexCount=4, faceCount=4)
        if command == 'prepare-white':
            summary.update(partitionMode='white_only')
            (out/'white.json').write_text(json.dumps(summary))
            data = out/'white'
            data.mkdir()
            np.asarray(self.geometry['vertices'], '<f4').tofile(data/'v')
            np.asarray(self.geometry['faces'], '<u4').tofile(data/'f')
            np.asarray([1,1,1,2 if self.problem == 'nonwhite' else 1], '<u4').tofile(data/'labels')
        elif command == 'export-review':
            metadata = json.loads(Path(options['--metadata']).read_bytes())
            self.assertEqual(metadata['names'], ['A','B','C'])
            self.assertEqual(json.loads(Path(options['--labels']).read_bytes()), [1,2,3,3])
            (out/'project.3mf').write_bytes(b'candidate')
            self.report = dict(summary, engineeringState='restored', paintGroups=metadata['paintGroups'],
                               paintFamilies=metadata['paintFamilies'], segments=[
                                   dict(id=1, name='A', faceCount=1, paintGroup='Set'),
                                   dict(id=2, name='B', faceCount=1, paintGroup='Set', paintFamily='Set'),
                                   dict(id=3, name='C', faceCount=2, paintFamily='Set')])
            (out/'readback.json').write_text(json.dumps(self.report))
        elif command == 'readback-review':
            self.assertEqual(Path(options['--input']).read_bytes(), b'candidate')
            if self.problem == 'unrestored':
                self.report['engineeringState'] = 'ignored'
            if self.problem == 'name':
                self.report['segments'][0]['name'] = 'C'
            if self.problem == 'group':
                self.report['paintFamilies'][0]['members'] = [1,3]
            if self.problem == 'counts':
                self.report['segments'][1]['faceCount'] += 1
            (out/'readback.json').write_text(json.dumps(self.report))
            v = np.asarray(self.geometry['vertices'], '<f4')
            v[0,0] += float(self.problem == 'moved')
            v.tofile(out/'v')
            f = np.asarray(self.geometry['faces'], '<u4')
            (f[::-1] if self.problem == 'reordered' else f).tofile(out/'f')
            np.array([1,2,3,1 if self.problem == 'labels' else 3], '<u4').tofile(out/'labels')
            if self.problem == 'collision':
                self.output.write_bytes(b'already present')
        else:
            self.fail('Unexpected protocol call')
        return CompletedProcess(args, 0, json.dumps(dict(summary, operation=command, protocolVersion=1)))

    def export(self):
        with patch('cym_native.subprocess.run', side_effect=self.simulate):
            export_preview(self.native, self.mesh, self.preview, self.output, family_preview=self.family)

    def test_explicit_versioned_round_trip(self):
        self.assertTrue(is_cli('CYM-NATIVE.EXE'))
        self.assertFalse(is_cli('old-test-fixture'))
        self.export()
        self.assertEqual(self.calls, ['--protocol', 'export-review', 'readback-review'])
        self.assertEqual(self.output.read_bytes(), b'candidate')

    def test_failures_never_publish(self):
        for example in ('old', 'timeout', 'unrestored', 'name', 'counts', 'group', 'moved',
                        'reordered', 'labels'):
            with self.subTest(reason=example):
                self.problem = example
                with self.assertRaises(RuntimeError):
                    self.export()
                self.assertFalse(self.output.exists())

    def test_output_collision_preserves_original(self):
        self.problem = 'collision'
        with self.assertRaises(FileExistsError):
            self.export()
        self.assertEqual(self.output.read_bytes(), b'already present')

    def test_white_exchange_and_legacy_mode_rejection(self):
        source = self.root / '白模.stl'
        source.write_bytes(b'source')
        with patch('cym_native.subprocess.run', side_effect=self.simulate):
            with self.assertRaisesRegex(ValueError, 'binary-white'):
                prepare(self.native, source, self.root/'invalid')
            self.assertFalse(self.calls)
            proof = prepare(self.native, source, self.root/'ok', white_only=True, binary_white=True)
            self.assertEqual(proof['partitionMode'], 'white_only')
            self.assertEqual(set(proof['outputs']), {'white/v','white/f','white/labels'})
            self.problem = 'nonwhite'
            with self.assertRaisesRegex(ValueError, 'uniform'):
                prepare(self.native, source, self.root/'bad', white_only=True, binary_white=True)
            self.assertFalse((self.root/'bad'/'white').exists())
            self.assertEqual(source.read_bytes(), b'source')
