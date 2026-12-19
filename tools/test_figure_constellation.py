import tempfile
import unittest
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from figure_constellation import ANATOMY, MIN_PIXELS, SIZE, VIEWS, _reports, _sheet, review


def target(badge, kind, segments=()):
    root, middle, terminal = ANATOMY[kind]
    return dict(id=badge, observations=[
        dict(view=view, kind=kind, root=root, middle=middle, terminal=terminal,
             segments=list(segments), detail='Visible sculpted form')
        for view in VIEWS
    ])


def pair(a, b, relation):
    return dict(ids=[b, a], observations=[
        dict(view=view, relation=relation, detail='Traceable in this view') for view in VIEWS
    ])


class ConstellationTest(unittest.TestCase):
    def setUp(self):
        self.badges = ['X01', 'X02', 'X03']
        self.originals = dict(zip(self.badges, ['A hand', 'B hand', 'A fold']))
        self.masks = dict(zip(self.badges, np.eye(3, dtype=bool)))
        self.pixels = {view: dict.fromkeys(self.badges, 100) for view in VIEWS}
        self.reply = dict(targets=[target('X01', 'arm', ['terminal']),
                                   target('X02', 'arm', ['terminal']),
                                   target('X03', 'other')],
                          pairs=[pair('X01', 'X02', 'different'),
                                 pair('X01', 'X03', 'not_applicable'),
                                 pair('X02', 'X03', 'not_applicable')])

    def reports(self):
        return _reports(self.reply, self.pixels, self.masks, self.originals)

    def test_two_distinct_terminals_and_a_non_limb(self):
        reports = self.reports()
        self.assertEqual([row['status'] for row in reports.values()], ['supported'] * 3)
        self.assertEqual(reports['A hand']['relations']['B hand']['status'], 'different')
        self.assertEqual(reports['A fold']['kind'], 'other')

    def test_cross_kind_na_abstains_only_on_corroborated_distinct_terminals(self):
        self.reply['targets'][1] = target('X02', 'leg', ['terminal'])
        self.reply['pairs'][0] = pair('X01', 'X02', 'not_applicable')
        rows = self.reply['pairs'][0]['observations']
        for row in rows[2:]:
            row['relation'] = 'unknown'
        report = self.reports()['A hand']
        self.assertEqual(report['relations']['B hand']['status'], 'unknown')
        self.assertFalse(report['relations']['B hand']['observations'])
        self.assertNotEqual(report['status'], 'conflict')
        rows[2]['relation'] = 'same'
        self.assertEqual(self.reports()['A hand']['status'], 'conflict')
        rows[2]['relation'] = 'unknown'
        self.reply['targets'][1]['observations'][0]['terminal'] = 'unknown'
        self.assertEqual(self.reports()['A hand']['status'], 'conflict')
        self.reply['targets'][1] = target('X02', 'arm', ['terminal'])
        self.assertEqual(self.reports()['A hand']['status'], 'conflict')

    def test_partial_pair_is_only_a_hint_and_never_a_vote(self):
        pair_row = self.reply['pairs'][0]
        pair_row['observations'] = pair_row['observations'][:1]
        report = self.reports()['A hand']
        relation = report['relations']['B hand']
        self.assertEqual(report['status'], 'uncertain')
        self.assertEqual(relation['status'], 'unknown')
        self.assertFalse(relation['observations'])
        self.assertTrue(relation['partialDifferent'])
        for relation in ('same', 'unknown', 'not_applicable'):
            pair_row['observations'][0]['relation'] = relation
            self.assertFalse(self.reports()['A hand']['relations']['B hand']['partialDifferent'])
        pair_row['observations'][0]['relation'] = 'different'
        self.pixels['V1']['X02'] = 0
        self.assertNotIn('partialDifferent', self.reports()['A hand']['relations']['B hand'])
        self.pixels['V1']['X02'] = 100
        pair_row['observations'] *= 2
        self.assertNotIn('partialDifferent', self.reports()['A hand']['relations']['B hand'])

    def test_same_limb_distinct_segments_or_duplicate_segment(self):
        self.reply['pairs'][0] = pair('X01', 'X02', 'same')
        reports = self.reports()
        self.assertEqual(reports['A hand']['status'], 'conflict')
        self.assertEqual(reports['B hand']['status'], 'conflict')
        self.assertEqual(reports['A fold']['status'], 'supported')
        self.reply['targets'][1] = target('X02', 'arm', ['middle'])
        self.assertEqual(self.reports()['A hand']['status'], 'supported')

    def test_shared_faces_conflict_even_when_model_reports_different(self):
        self.masks['X02'] = self.masks['X01'].copy()
        reports = self.reports()
        self.assertEqual(reports['A hand']['relations']['B hand']['status'], 'conflict')
        self.assertIn('Candidates share original mesh faces', reports['B hand']['reasons'])

    def test_same_limb_group_disallows_transitive_contradiction(self):
        self.reply['targets'] = [
            target(badge, 'leg', [segment])
            for badge, segment in zip(self.badges, ('root', 'middle', 'terminal'))
        ]
        self.reply['pairs'] = [pair('X01', 'X02', 'same'), pair('X02', 'X03', 'same'),
                               pair('X01', 'X03', 'different')]
        self.assertTrue(all(report['status'] == 'conflict' for report in self.reports().values()))

    def test_dissent_and_hidden_votes_do_not_confer_support(self):
        self.reply['pairs'][0]['observations'][0]['relation'] = 'same'
        self.assertEqual(self.reports()['A hand']['status'], 'conflict')
        self.reply['pairs'][0] = pair('X01', 'X02', 'different')
        for view in VIEWS[:-1]:
            self.pixels[view]['X01'] = 1
        reports = self.reports()
        self.assertEqual(reports['A hand']['kind'], 'unknown')
        self.assertEqual(reports['B hand']['status'], 'uncertain')

    def test_detached_hand_keeps_only_local_evidence(self):
        for row in self.reply['targets'][0]['observations']:
            row.update(root='unknown', middle='unknown')
        report = self.reports()['A hand']
        self.assertEqual((report['status'], report['root'], report['terminal']),
                         ('uncertain', 'unknown', 'hand'))

    def test_invalid_schema_cannot_support_a_candidate(self):
        self.reply['targets'][0]['observations'][0]['segments'] = [{'invalid': True}]
        self.reply['pairs'][1] = self.reply['pairs'][2]
        reports = self.reports()
        self.assertEqual(reports['A hand']['kind'], 'unknown')
        self.assertEqual(reports['B hand']['status'], 'uncertain')
        self.assertEqual(reports['A fold']['status'], 'uncertain')

    def test_single_view_does_not_count_as_consensus(self):
        for i in range(1, len(VIEWS)):
            self.reply['targets'][0]['observations'][i] = target('X01', 'unknown')['observations'][i]
            self.reply['pairs'][0]['observations'][i]['relation'] = 'unknown'
        reports = self.reports()
        self.assertEqual(reports['A hand']['kind'], 'unknown')
        self.assertEqual(reports['B hand']['relations']['A hand']['status'], 'unknown')

    def test_rendering_does_not_see_through_occluder(self):
        triangle = np.array([[-1., 0, -1], [1., 0, -1], [0., 0, 1]])
        v = np.concatenate((triangle, triangle+[0, -1, 0]))
        f = np.array([[0, 1, 2], [3, 4, 5]])
        masks = {'X01': np.array([True, False]), 'X02': np.array([False, True])}
        colors = {'X01': [198, 85, 123], 'X02': [110, 157, 230]}
        image, counts = _sheet(v, f, (0, 0), 'V1', masks, colors)
        self.assertEqual(image.size, (900, 1000))
        self.assertEqual(counts['X01'], 0)
        self.assertGreater(counts['X02'], 1000)

    def test_companion_grid_preserves_whole_model_and_marks_target_color(self):
        v = np.array([[-1., 0, -1], [0.1, 0, -1], [-.5, 0, 1],
                      [0., 0, -1], [.5, 0, -1], [.15, 0, 1]])
        f = np.array([[0, 1, 2], [3, 4, 5]])
        masks = {'X01': np.array([True, False])}
        colors = {'X01': [211, 67, 103]}
        whole, visible = _sheet(v, f, (0, 0), 'V1', masks, colors)
        with_grid, same_visible = _sheet(v, f, (0, 0), 'V1', masks, colors,
                                         {'X01': np.array([False, True])})
        self.assertEqual(visible, same_visible)
        np.testing.assert_array_equal(np.asarray(whole), np.asarray(with_grid)[:, :SIZE])
        crop = np.asarray(with_grid)[72:324, SIZE + 10:SIZE + 262].astype(float)
        self.assertGreater(np.count_nonzero(crop[..., 0] > 1.7 * crop[..., 1]), 100)
        self.assertGreater(np.count_nonzero((crop[..., 0] < 197) &
                                            (crop[..., 2] > crop[..., 0] + 5)), 100)

    def test_review_uses_one_blind_call_and_replay_stable_images(self):
        v = np.array([[-1., 0, 0], [1., 0, 0], [0., 1, 0], [0., 0, 1]])
        f = np.array([[0, 1, 2], [0, 1, 3]])
        targets = {'sensitive anatomical hint': np.array([True, False]),
                   'sensitive path hint': np.array([False, True])}
        signatures = []

        def infer(args, stage, prompt, paths, evidence):
            self.assertEqual(stage, 'constellation')
            self.assertEqual(len(paths), 4)
            self.assertNotIn('sensitive', prompt + str(evidence))
            signatures.append([path.read_bytes() for path in paths])
            badges = sorted(evidence['masks'])
            return dict(targets=[target(badge, 'unknown') for badge in badges],
                        pairs=[pair(a, b, 'unknown') for a, b in combinations(badges, 2)])

        with tempfile.TemporaryDirectory() as output:
            args = SimpleNamespace(output=Path(output))
            reports = review(args, v, f, 5, 10, targets, infer)
            repeated = review(args, v, f, 5, 10, dict(reversed(list(targets.items()))), infer)
        self.assertEqual(reports, repeated)
        self.assertEqual(len(signatures), 2)
        self.assertEqual(signatures[0], signatures[1])
        self.assertEqual(set(reports), set(targets))

    def test_coverage_review_keeps_two_visible_views_of_occluded_targets(self):
        triangle = np.array([[-1., 0, -1], [1., 0, -1], [0., 0, 1]])
        v = np.concatenate((triangle, triangle+[0, -1, 0]))
        f = np.array([[0, 1, 2], [3, 4, 5]])
        targets = {'first target': np.array([True, False]),
                   'second target': np.array([False, True])}
        calls = []

        def infer(args, stage, prompt, paths, evidence):
            self.assertEqual(stage, 'constellation')
            self.assertEqual(len(paths), 4)
            self.assertIn('Occlusion or an incomplete outline alone cannot establish', prompt)
            self.assertNotIn('first target', prompt + str(evidence))
            for badge in evidence['masks']:
                visible = sum(row[badge] >= MIN_PIXELS for row in evidence['visiblePixels'].values())
                self.assertGreaterEqual(visible, 2)
            yaw = [evidence['angles'][view][0] for view in VIEWS]
            self.assertTrue(all(60 <= gap <= 120 for gap in np.diff([*yaw, yaw[0]+360])))
            calls.append((evidence, [path.read_bytes() for path in paths]))
            return {}

        with tempfile.TemporaryDirectory() as output:
            args = SimpleNamespace(output=Path(output), coverage_views=True)
            review(args, v, f, 0, 0, targets, infer)
            self.assertEqual(len(calls), 1)
            renamed = {'new second': targets['second target'], 'new first': targets['first target']}
            review(args, v, f, 0, 0, renamed, infer)
        self.assertEqual(calls[0], calls[1])


if __name__ == '__main__':
    unittest.main()
