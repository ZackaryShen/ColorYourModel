import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from figure_atlas import Proposal, best_triple
from repartition_figure import compete, held_out, second_angles, vote_atlas


class CompetitionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.args = SimpleNamespace(output=Path(folder.name), part=None, replay=None,
                                    reobserve=True, prepare=False)
        self.v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]])
        self.f = np.array([[0, 1, 2]] * 6)
        self.parent = np.ones(6, bool)
        self.zones = np.array([1, 1, 1, 2, 2, 2])
        rows = [dict(view=view, positive=[i], negative=[i+3]) for i, view in enumerate('ABC')]
        self.proposal = Proposal('garment', rows, {1: 'clothing', 2: 'shoe'}, {'clothing'})

    def run_cut(self):
        return compete(self.args, self.v, self.f, self.parent, 0, 10, self.proposal, self.zones)

    def test_missing_camera_cannot_duplicate_one_vote_or_request_review(self):
        self.proposal.rows[2]['negative'] = []
        with patch('repartition_figure.solve', return_value=({}, self.zones == 1)) as solve, \
                patch('figure_review.review') as review:
            result = self.run_cut()
        self.assertEqual(solve.call_count, 2)
        self.assertIsNone(result['preview'])
        self.assertEqual(result['competition']['vote']['voters'], ['AB'])
        review.assert_not_called()

    def test_omitted_evidence_checks_each_side_and_skips_duplicates(self):
        row = dict(positive=[0, 0, 1, 2], negative=[3, 4])
        result = held_out(row, np.array([1, 1, 1, 0, 1, 0], bool), self.proposal.rows[:1])
        self.assertEqual(result['positive'], dict(hits=2, total=2, agrees=True))
        self.assertEqual(result['negative'], dict(hits=0, total=1, agrees=False))

    def test_reject_held_out_leak_and_review_only_winner(self):
        good = self.zones == 1
        bad = good.copy()
        bad[5] = True  # Majority of shoe area is still correctly excluded.
        def solve(args, parent, label, used, directory):
            return dict(directory=directory), bad if directory == 'candidate-AB' else good

        with patch('repartition_figure.solve', side_effect=solve), \
                patch('figure_review.review', return_value=dict(status='review', preview=None)) as review:
            result = self.run_cut()
        self.assertIsNone(result['preview'])
        self.assertEqual(result['competition']['cuts']['AB']['excluded'], 'omitted view unconfirmed')
        self.assertEqual(result['competition']['winner'], 'ABC')
        review.assert_called_once()
        self.assertEqual(review.call_args.kwargs['expected_roles'], {'clothing'})
        self.assertEqual(len(review.call_args.args[6]), 1)

    def test_reobserve_only_for_missing_coverage(self):
        flags = dict(status='no geometry consensus', competition=dict(
            vote=dict(reason='insufficient_votes'), cuts={'BC': dict(excluded='insufficient anchors')}))
        self.assertEqual(second_angles(0, 10, flags, {}, {})[0], (30, 10))
        flags['competition']['vote']['reason'] = 'no_agreement'
        for result in [flags, dict(status='review'), dict(status='preview'),
                       dict(status='insufficient multi-view evidence')]:
            self.assertIsNone(second_angles(0, 10, result, {}, dict(figure=False)))

    def test_choose_jointly_visible_patches_before_raw_badge_count(self):
        self.assertEqual(best_triple([{4, 5, 6, 7}, {2, 3}, {1, 2, 3}, {2, 3}, {7, 8}]), (1, 2, 3))

    def test_one_retry_cannot_change_target(self):
        output = self.args.output
        (output/'markers.json').write_text('{}')
        (output/'locate.json').write_text('{}')
        other = Proposal('hair', [], {}, {'hair'})
        def locate(args, *unused, **kwargs):
            if 'angles' in kwargs:
                (args.output/'angles.json').write_text(json.dumps(kwargs['angles']))
                return other, self.zones
            return self.proposal, self.zones
        failure = dict(status='no geometry consensus', preview=None, competition=dict(
            vote=dict(reason='insufficient_votes'), cuts={'AC': dict(excluded='insufficient anchors')}))
        with patch('figure_atlas.locate_patches', side_effect=locate) as calls, \
                patch('repartition_figure.compete', return_value=failure) as solve:
            result = vote_atlas(self.args, self.v, self.f, self.parent, 0, 10)
        self.assertIsNone(result['preview'])
        self.assertEqual(result['secondStatus'], 'missing or inconsistent target')
        self.assertEqual(calls.call_count, 2)
        solve.assert_called_once()
