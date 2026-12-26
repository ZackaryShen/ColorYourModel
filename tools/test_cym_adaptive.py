"""Check the zero-reference launcher without invoking a provider."""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cym_astra
from test_cym_regions import cube


class AdaptiveLaunchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.mesh = self.out / 'mesh.json'
        v, f = cube()
        self.data = dict(vertices=v.tolist(), faces=f.tolist(), labels=[1] * len(f))
        self.run = self.enterContext(patch('cym_astra.run', return_value={}))
        self.render = self.enterContext(patch('cym_solid.solid_profile'))

    def launch(self, *args):
        self.mesh.write_text(json.dumps(self.data))
        with patch('sys.argv', ['pilot', str(self.mesh), str(self.out), *args]), \
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            cym_astra.main()

    def test_refuse_prior_or_multiple_labels(self):
        for args in [('--adaptive', '--prior', 'existing'), ('--adaptive', '--assembly', 'a'),
                     ('--silhouettes', '--paint-groups'), ('--adaptive', '--silhouettes')]:
            with self.assertRaises(SystemExit):
                self.launch(*args)
        self.data['labels'][0] = 2
        with self.assertRaises(SystemExit):
            self.launch('--adaptive')
        self.run.assert_not_called()

    def test_both_solid_modes_stop_before_paid_call(self):
        self.render.side_effect = RuntimeError('renderer absent')
        for mode in ('--adaptive', '--silhouettes'):
            with self.assertRaisesRegex(RuntimeError, 'renderer absent'):
                self.launch(mode)
        self.run.assert_not_called()

    def test_empty_submission_is_not_success(self):
        (self.out / 'preview.json').write_text('{"steps":[],"names":{}}')
        with self.assertRaisesRegex(RuntimeError, 'No named regions'):
            self.launch('--adaptive')

    def test_whole_shell_only_needs_no_volume(self):
        (self.out / 'preview.json').write_text('{"steps":[{"operation":"shells"}],"names":{"1":"case"}}')
        self.launch('--adaptive', '--paint-groups')
        self.assertIn(cym_astra.PAINT_GROUPS, self.run.call_args.args[3])
        self.assertFalse((self.out / 'constraints.scad').exists())
