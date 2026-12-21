import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import repartition_figure


class TerminalPublicationTest(unittest.TestCase):
    def exercise_terminal(self, body, surface):
        with tempfile.TemporaryDirectory() as directory:
            mesh = Path(directory)
            np.asarray([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype='<f4').tofile(mesh/'v')
            np.asarray([[0, 1, 2]], dtype='<u4').tofile(mesh/'f')
            np.asarray([3], dtype='<u4').tofile(mesh/'labels')
            (mesh/'camera.json').write_text('[0, 10]')
            args = SimpleNamespace(mesh=mesh, output=mesh/'out', label=3, vote=True,
                                   graph=True, prepare=False, previous_graph=None)
            terminal = dict(body=body, observations=6, surfaces=[surface])
            hint = dict(status='unsplit terminal', terminal=terminal, preview=None)
            with patch.object(repartition_figure, 'vote_atlas', return_value=hint):
                result = repartition_figure.run(args)
            self.assertEqual(result['status'], 'unsplit terminal')
            self.assertEqual(result['terminal'], terminal)
            return result, (args.output/'paintable-candidate.json').exists()

    def test_unsupported_foot_stays_a_terminal_hint(self):
        result, has_file = self.exercise_terminal('foot', 'shoe')
        self.assertNotIn('paintable', result)
        self.assertFalse(has_file)

    def test_isolated_hand_stays_paintable(self):
        result, has_file = self.exercise_terminal('hand', 'skin')
        self.assertEqual(result['paintable']['count'], 1)
        self.assertTrue(has_file)
