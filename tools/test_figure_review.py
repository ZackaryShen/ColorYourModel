import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

from figure_review import PANEL_SIZE, _panels, _verdict, review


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

    def test_blind_verdict_requires_a_matching_independent_role(self):
        for role in ('limb', 'unknown', 'invented', [], None):
            with self.subTest(role=role):
                reply = self.reply if role is None else dict(self.reply, role=role)
                verdict = _verdict(reply, self.occupied, expected_roles={'effect'})
                self.assertEqual(verdict['decision'], 'review')
                self.assertEqual(verdict['choice'], 0)
                self.assertEqual(verdict['observations'], self.reply['observations'])
        match = dict(self.reply, role='effect')
        self.assertEqual(_verdict(match, self.occupied, expected_roles={'effect'})['decision'], 'keep')

    def test_combined_head_and_neck_requires_the_principal_role_head(self):
        expected = {'head', 'neck', 'hair'}
        for role, decision in [('head', 'keep'), ('hair', 'review'), ('neck', 'review')]:
            with self.subTest(role=role):
                verdict = _verdict(dict(self.reply, role=role), self.occupied, expected_roles=expected)
                self.assertEqual(verdict['decision'], decision)
        verdict = _verdict(dict(self.reply, role='hair'), self.occupied, expected_roles={'hair'})
        self.assertEqual(verdict['decision'], 'keep')

    def test_blind_role_does_not_relax_geometry_and_evidence_checks(self):
        defect = [observation(view, finding='foreign_shape') for view in ('V1', 'V2')]
        mixed = dict(self.reply, role='effect', identity='mixed', observations=defect)
        self.assertEqual(_verdict(mixed, self.occupied, expected_roles={'effect'})['decision'], 'reject')
        self.assertEqual(_verdict(mixed, self.occupied, expected_roles={'limb'})['decision'], 'review')
        cited_whole = dict(self.reply, role='effect', observations=[observation('V1'), observation('V2', 'W')])
        self.assertEqual(_verdict(cited_whole, self.occupied, expected_roles={'effect'})['decision'], 'review')

    def test_blind_layers_require_both_fields_to_match(self):
        for body, surface in [('head', 'skin'), ('head', 'hair'), ('foot', 'shoe'),
                              ('leg', 'clothing'), ('leg', 'skin'), ('none', 'effect')]:
            with self.subTest(body=body, surface=surface):
                layers = dict(body=body, surface=surface)
                verdict = _verdict(dict(self.reply, **layers), self.occupied, expected_layers=layers)
                self.assertEqual(verdict['decision'], 'keep')
                self.assertEqual((verdict['body'], verdict['surface']), (body, surface))

        for layers in [dict(body='leg', surface='skin'), dict(body='head', surface='clothing'),
                       dict(body='none', surface='skin'), dict(body='leg', surface='unknown'),
                       dict(body='unknown', surface='clothing'), dict(body='leg'),
                       dict(body=[], surface='clothing'), dict(role='limb')]:
            with self.subTest(layers=layers):
                verdict = _verdict(dict(self.reply, **layers), self.occupied,
                                   expected_layers=dict(body='leg', surface='clothing'))
                self.assertEqual(verdict['decision'], 'review')
                self.assertEqual(verdict['choice'], 0)
                self.assertEqual(verdict['observations'], self.reply['observations'])
                for field in layers.keys() & {'body', 'surface'}:
                    self.assertEqual(verdict[field], layers[field])

    def test_blind_layers_keep_visual_evidence_requirements(self):
        layers = dict(body='foot', surface='shoe')
        for row in [observation('V1'), observation('V2', 'W')]:
            reply = dict(self.reply, **layers, observations=[observation('V1'), row])
            self.assertEqual(_verdict(reply, self.occupied, expected_layers=layers)['decision'], 'review')

        missing = [observation(view, 'R', 'C1', 'target_left_behind') for view in ('V1', 'V2')]
        reply = dict(self.reply, **layers, observations=self.reply['observations'] + missing)
        verdict = _verdict(reply, self.occupied, expected_layers=layers)
        self.assertEqual(verdict['decision'], 'review')
        self.assertEqual((verdict['body'], verdict['surface']), ('foot', 'shoe'))

        reply['coverage'] = 'substantial_target_left'
        self.assertEqual(_verdict(reply, self.occupied, expected_layers=layers)['decision'], 'reject')
        wrong_layers = dict(body='leg', surface='clothing')
        self.assertEqual(_verdict(reply, self.occupied, expected_layers=wrong_layers)['decision'], 'review')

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

    def test_whole_panel_preserves_the_grid_panels_and_shows_the_actual_assembly(self):
        vertices = np.array([[-2, 0, 0], [-1, 0, 0], [-2, 0, 1],
                             [1, 0, -2], [2, 0, -2], [1, 0, -1],
                             [-10, 0, 7], [10, 0, 7], [0, 0, 9]], float)
        faces = np.arange(9).reshape(-1, 3)
        parent = np.array([True, True, False])
        selected = np.array([True, False, False])
        standard, cells = _panels(vertices, faces, parent, selected, (0, 0))
        blind, blind_cells = _panels(vertices, faces, parent, selected, (0, 0), whole=True)
        self.assertEqual(list(blind), ['W', 'I', 'C', 'R'])
        self.assertEqual(blind_cells, cells)
        for key, image in standard.items():
            np.testing.assert_array_equal(np.asarray(image), np.asarray(blind[key]))
        r, g, b = np.asarray(blind['W'], dtype=int).transpose(2, 0, 1)
        teal = np.argwhere(g - r > 80)
        orange = np.argwhere(r - b > 80)
        self.assertGreater(len(teal), 0)
        self.assertGreater(len(orange), 0)
        self.assertLess(teal[:, 0].max(), orange[:, 0].min())
        self.assertLess(teal[:, 1].max(), orange[:, 1].min())
        gray = (r < g) & (g < b) & (b < 200)
        self.assertTrue(gray[:PANEL_SIZE//2].any())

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
                    self.assertEqual(image.width, 3 * PANEL_SIZE + 4 * 14)
            self.assertEqual(set(evidence), {'selected', 'cells'})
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

    def test_blind_review_checks_once_without_revealing_the_expected_classification(self):
        vertices = np.array([[-2, 0, 0], [0, 0, 0], [-1, 0, 2],
                             [0, 0, 0], [2, 0, 0], [1, 0, 2]], float)
        faces = np.arange(6).reshape(-1, 3)
        parent = np.ones(2, bool)
        selected = np.array([True, False])
        calls = []

        def infer(args, stage, prompt, paths, evidence):
            self.assertNotIn('hidden target description', prompt)
            self.assertNotIn('hidden candidate label', prompt)
            self.assertIn('W (left)', prompt)
            if '"role"' not in prompt:
                self.assertIn('"body"', prompt)
                self.assertIn('"surface"', prompt)
            images = []
            for path in paths:
                with Image.open(path) as image:
                    self.assertEqual(image.width, 4 * PANEL_SIZE + 5 * 14)
                images.append(path.read_bytes())
            calls.append((stage, prompt, images, evidence))
            observations = [observation(view, cell=panels['I']['target_shape'][0])
                            for view, panels in evidence['cells'].items()]
            classification = dict(role='limb') if '"role"' in prompt else dict(body='leg', surface='clothing')
            return dict(self.reply, observations=observations, **classification)

        with tempfile.TemporaryDirectory() as output:
            args = SimpleNamespace(output=Path(output), part='hidden target description')
            meta = dict(label='hidden candidate label', directory='candidate-0')
            options = [(meta, selected)]
            expectations = [
                (dict(expected_roles={'effect'}), 'review', None),
                (dict(expected_roles={'limb'}), 'preview', 'candidate-0'),
                (dict(expected_layers=dict(body='leg', surface='skin')), 'review', None),
                (dict(expected_layers=dict(body='leg', surface='clothing')), 'preview', 'candidate-0'),
            ]
            for expectation, status, preview in expectations:
                with self.subTest(expectation=expectation):
                    result = review(args, vertices, faces, parent, 0, 0, options, infer, **expectation)
                    self.assertEqual(result['status'], status)
                    self.assertEqual(result['preview'], preview)
            with self.assertRaises(ValueError):
                review(args, vertices, faces, parent, 0, 0, options, infer,
                       expected_roles={'limb'}, expected_layers=dict(body='leg', surface='clothing'))
            with self.assertRaises(ValueError):
                review(args, vertices, faces, parent, 0, 0, options, infer,
                       expected_layers=dict(body='leg'))
        self.assertEqual([call[0] for call in calls], ['verify'] * 4)
        self.assertIn('"role"', calls[0][1])
        self.assertNotIn('"role"', calls[2][1])
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(calls[2], calls[3])


if __name__ == '__main__':
    unittest.main()
