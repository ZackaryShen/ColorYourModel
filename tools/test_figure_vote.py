import json
import unittest

import numpy as np

from figure_vote import elect


class FigureVoteTest(unittest.TestCase):
    def vote(self, areas, **selections):
        mask = {key: np.isin(np.arange(len(areas)), faces) for key, faces in selections.items()}
        winner, report = elect(areas, np.ones(len(areas), dtype=bool), mask)
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        self.assertEqual(report['winner'], winner)
        return winner, report

    def test_baseline_only_breaks_an_exact_ranking_tie(self):
        winner, report = self.vote([1, 1], ABC=[0], AC=[0], BC=[0])
        self.assertEqual(winner, 'ABC')
        self.assertEqual(report['voters'], ['AC', 'BC'])
        self.assertEqual(report['support_groups'], [['AC', 'BC']])
        self.assertEqual(report['disputed_area'], 0)

    def test_baseline_can_represent_consensus_if_it_is_closer_to_both(self):
        winner, report = self.vote([95, 2, 2, 95], AB=[0], AC=[0, 1, 2], ABC=[0, 1])
        self.assertEqual(winner, 'ABC')
        self.assertGreater(report['rankings']['ABC']['worst_iou'], report['rankings']['AC']['worst_iou'])
        self.assertEqual(report['disputed_area'], 4)

    def test_baseline_cannot_represent_only_half_of_consensus(self):
        winner, report = self.vote([95, 5, 7, 100], AB=[0], AC=[0, 1], ABC=[0, 2])
        self.assertEqual(winner, 'AB')
        self.assertNotIn('ABC', report['rankings'])
        self.assertEqual([pair['agrees'] for pair in report['pair_scores']], [True, True, False])

    def test_one_vote_with_identical_baseline_is_insufficient(self):
        for candidates in ({}, {'AB': [0]}, {'ABC': [0]}, {'AB': [0], 'ABC': [0]}):
            with self.subTest(candidates=candidates):
                winner, report = self.vote([1, 1], **candidates)
                self.assertIsNone(winner)
                self.assertEqual(report['reason'], 'insufficient_votes')
                self.assertEqual(report['support_groups'], [])

    def test_two_conflicting_votes_cannot_be_broken_by_baseline(self):
        winner, report = self.vote([1, 1], ABC=[0], AB=[0], BC=[1])
        self.assertIsNone(winner)
        self.assertEqual(report['reason'], 'no_agreement')
        self.assertEqual(report['disputed_area'], 2)
        self.assertEqual(report['support_groups'], [])

    def test_baseline_cannot_bridge_two_conflicting_votes(self):
        winner, report = self.vote([9, 1, 1, 100], AB=[0], AC=[0, 1, 2], ABC=[0, 1])
        self.assertIsNone(winner)
        self.assertEqual(report['reason'], 'no_agreement')
        self.assertEqual([pair['agrees'] for pair in report['pair_scores']], [False, True, True])

    def test_three_votes_in_a_chain_are_ambiguous(self):
        winner, report = self.vote([9, 1, 1, 100], AB=[0], AC=[0, 1], BC=[0, 1, 2], ABC=[0, 1])
        self.assertIsNone(winner)
        self.assertEqual(report['reason'], 'chain_conflict')
        self.assertEqual(report['support_groups'], [['AB', 'AC'], ['AC', 'BC']])
        self.assertEqual(report['pair_scores'][0]['target_iou'], 0.90)
        self.assertEqual(report['consensus'], [])

    def test_two_mutually_supporting_votes_can_reject_one_outlier(self):
        winner, report = self.vote([9, 1, 100], AB=[0], AC=[0, 1], BC=[2], ABC=[2])
        self.assertEqual(winner, 'AB')
        self.assertEqual(report['consensus'], ['AB', 'AC'])
        self.assertEqual(report['disputed_area'], 110)

    def test_three_way_consensus_elects_the_stable_candidate(self):
        winner, report = self.vote([95, 2, 2, 95], AB=[0], AC=[0, 1], BC=[0, 1, 2])
        self.assertEqual(winner, 'AC')
        self.assertEqual(len(report['support_groups']), 3)
        self.assertEqual(report['consensus'], ['AB', 'AC', 'BC'])

    def test_small_complement_must_also_agree(self):
        winner, report = self.vote([100, 1, 1], AB=[0], AC=[0, 1])
        self.assertIsNone(winner)
        scores = report['pair_scores'][0]
        self.assertGreater(scores['target_iou'], 0.90)
        self.assertEqual(scores['complement_iou'], 0.5)
        self.assertEqual(scores['disputed_area'], 1)

    def test_tiny_faces_disagree_in_count_but_not_in_surface_area(self):
        areas = [10, *([0.001] * 100), 10]
        winner, report = self.vote(areas, AB=[0], BC=range(101))
        self.assertEqual(winner, 'AB')
        self.assertAlmostEqual(report['disputed_area'], 0.1)
        self.assertAlmostEqual(report['pair_scores'][0]['target_iou'], 10 / 10.1)

    def test_zero_area_sides_are_ineligible(self):
        winner, report = self.vote([0, 1, 1], ABC=[0, 1, 2], AB=[0], AC=[1], BC=[1])
        self.assertEqual(winner, 'AC')
        self.assertEqual(report['excluded'], {'ABC': 'zero_area_side', 'AB': 'zero_area_side'})
        winner, report = self.vote([0, 0], AB=[0], AC=[0])
        self.assertIsNone(winner)
        self.assertEqual(report['parent_area'], 0)

    def test_parent_limits_area_and_inputs_stay_unchanged(self):
        areas = np.array([1., 2., 100.])
        parent = np.array([True, True, False])
        target = np.array([True, False, False])
        winner, report = elect(areas, parent, {'AB': target, 'AC': target})
        self.assertEqual(winner, 'AB')
        self.assertEqual(report['parent_area'], 3)
        np.testing.assert_array_equal(areas, [1., 2., 100.])
        np.testing.assert_array_equal(parent, [True, True, False])
        np.testing.assert_array_equal(target, [True, False, False])

    def test_invalid_inputs(self):
        for areas in ([[1, 2]], [1, -2], [1, np.nan], [1, np.inf], [1e308, 1e308],
                      [True, True], [1 + 2j, 3], ['1', '2']):
            with self.subTest(areas=areas), self.assertRaises(ValueError):
                elect(areas, [True, True], {})
        for parent in ([1, 0], [True], [[True, False]]):
            with self.subTest(parent=parent), self.assertRaises(ValueError):
                elect([1, 2], parent, {})
        for masks in (None, {'A': [True, False]}, {'AB': [True]}, {'AB': [0, 1]},
                      {'AB': [False, True]}, {'AB': [[True, False]]}):
            with self.subTest(masks=masks), self.assertRaises(ValueError):
                elect([1, 2], [True, False], masks)


if __name__ == '__main__':
    unittest.main()
