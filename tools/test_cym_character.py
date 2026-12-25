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
            self.assertEqual(character_task(stage, expected), STAGES[stage])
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
                                        Path('output'), STAGES['anatomy'],
                                        assembly=None, prior=Path('first'))
