from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import cym_astra
from cym_character import STAGES, character_task


class CharacterTests(unittest.TestCase):
    def test_review_requires_a_preview_and_base_starts_clean(self):
        prior = Path('preview.json')
        for stage in STAGES:
            expected = None if stage == 'base' else prior
            self.assertIn(STAGES[stage], character_task(stage, expected))
            with self.assertRaises(ValueError):
                character_task(stage, prior if stage == 'base' else None)
        with self.assertRaises(ValueError):
            character_task('unknown')

    def test_selecting_one_stage_makes_one_request_with_its_actual_prior(self):
        with patch.object(cym_astra, 'run', return_value={}) as run, patch('builtins.print'):
            args = ['cym_astra', 'mesh', 'output', '--character', 'anatomy', '--prior', 'first',
                    '--reference', 'front', '--reference', 'side']
            with patch.object(sys, 'argv', args):
                cym_astra.main()
            run.assert_called_once_with(Path('mesh'), [Path('front'), Path('side')],
                                        Path('output'), character_task('anatomy', Path('first')),
                                        assembly=None, prior=Path('first'), peer=None)

    def test_compare_requires_a_peer_and_passes_both_snapshots(self):
        args = ['cym_astra', 'mesh', 'output', '--character', 'compare', '--prior', 'first']
        with patch.object(cym_astra, 'run', return_value={}) as run, patch('builtins.print'):
            with patch.object(sys, 'argv', args), patch('sys.stderr'), self.assertRaises(SystemExit):
                cym_astra.main()
            run.assert_not_called()
            with patch.object(sys, 'argv', args + ['--peer', 'second']):
                cym_astra.main()
            run.assert_called_once_with(Path('mesh'), [], Path('output'),
                                        character_task('compare', Path('first')),
                                        assembly=None, prior=Path('first'), peer=Path('second'))
