import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

from figure_review import _panels, _verdict, review


def observation(view, panel='I', cell='B2', finding='target_shape'):
    return dict(view=view, panel=panel, cell=cell, finding=finding, detail='a curled lobe')


class FigureReviewTest(unittest.TestCase):
    def setUp(self):
        self.occupied = {view: {
            'I': {'target_shape': ['B2'], 'foreign_shape': ['B2']},
            'R': {'target_left_behind': ['C1']},
        } for view in ('V1', 'V2')}
        self.reply = dict(identity='target', coverage='sufficient', reason='same rounded forms',
                          observations=[observation('V1'), observation('V2')])

    def test_require_support_from_distinct_views_and_occupied_cells(self):
        self.assertEqual(_verdict(self.reply, self.occupied)['decision'], 'keep')
        wrong = [
            [observation('V1'), observation('V1')],
            [observation('V1'), observation('V3')],
            [observation('V1'), observation('V2', cell='A3')],
            [observation('V1'), observation('V2', panel='R')],
            [observation('V1'), observation('V2') | {'detail': ''}],
        ]
        for observations in wrong:
            with self.subTest(observations=observations):
                reply = dict(self.reply, choice=1, decision='keep', observations=observations)
                self.assertEqual(_verdict(reply, self.occupied)['decision'], 'review')

    def test_foreign_and_missing_surfaces_never_keep(self):
        for kind, panel, cell, flags in [
            ('foreign_shape', 'I', 'B2', {'identity': 'mixed'}),
            ('target_left_behind', 'R', 'C1', {'coverage': 'substantial_target_left'}),
        ]:
            rows = [observation(view, panel, cell, kind) for view in ('V1', 'V2')]
            for amount, expected in [(1, 'review'), (2, 'reject')]:
                reply = dict(self.reply, observations=self.reply['observations'] + rows[:amount], **flags)
                self.assertEqual(_verdict(reply, self.occupied)['decision'], expected)

    def test_extra_positive_notes_do_not_count_or_hide_objections(self):
        extra = [observation('V1', panel='C'), observation('V1', panel='R'),
                 observation('V3'), observation('V2', cell='C3'), observation('V2', cell=None)]
        reply = dict(self.reply, observations=self.reply['observations'] + extra)
        verdict = _verdict(reply, self.occupied)
        self.assertEqual(verdict['decision'], 'keep')
        self.assertEqual(verdict['observations'], self.reply['observations'])

        for row in [observation('V1', finding='foreign_shape'),
                    observation('V1', panel='R', cell='C1', finding='target_left_behind'),
                    observation('V1', panel='R', cell='C2', finding='target_left_behind')]:
            with self.subTest(row=row):
                contradicted = dict(reply, observations=reply['observations'] + [row])
                self.assertEqual(_verdict(contradicted, self.occupied)['decision'], 'review')

    def test_context_can_hide_selected_geometry_still_present_in_isolation(self):
        vertices = np.array([[-1, 0, 0], [1, 0, 0], [0, 0, 2],
                             [-1, -1, 0], [1, -1, 0], [0, -1, 2]], float)
        faces = np.array([[0, 1, 2], [3, 4, 5]])
        parent = np.array([True, True])
        selected = np.array([True, False])
        _, occupied = _panels(vertices, faces, parent, selected, (0, 0))
        self.assertTrue(occupied['I']['target_shape'])
        self.assertFalse(occupied['C']['foreign_shape'])
        self.assertTrue(occupied['C']['target_left_behind'])

    def test_review_renders_and_checks_once_for_disconnected_selected_faces(self):
        vertices = np.array([[-2, 0, 0], [-1, 1, 0], [-1, 0, 2],
                             [2, 0, 0], [1, 1, 0], [1, 0, 2],
                             [-2, -1, -1], [2, -1, -1], [0, -1, 2]], float)
        faces = np.array([[0, 1, 2], [3, 4, 5], [6, 7, 8]])
        parent = np.ones(len(faces), bool)
        selected = np.array([True, True, False])
        calls = []

        def infer(args, stage, prompt, paths, evidence):
            calls.append(stage)
            self.assertIn('sample target', prompt)
            self.assertEqual(len(paths), 3)
            for path in paths:
                with Image.open(path) as image:
                    self.assertGreater(image.width, image.height)
            observations = [observation(view, cell=panels['I']['target_shape'][0])
                            for view, panels in evidence['cells'].items()
                            if panels['I']['target_shape']]
            return dict(self.reply, observations=observations)

        with tempfile.TemporaryDirectory() as output:
            args = SimpleNamespace(output=Path(output), part=None)
            meta = dict(label='sample target', directory='candidate-0')
            result = review(args, vertices, faces, parent, 0, 0, [(meta, selected)], infer)
        self.assertEqual(calls, ['verify'])
        self.assertEqual(result['status'], 'preview')
        self.assertEqual(result['preview'], 'candidate-0')
        self.assertEqual(result['candidates'], [meta])


if __name__ == '__main__':
    unittest.main()
