import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from figure_knee_review import check_regions, _measured_chain, _route_support
import test_figure_knee_challenge


class SkeletonReviewTest(unittest.TestCase):
    def setUp(self):
        self.f = np.array([[0, 1, 2], [1, 3, 2], [2, 3, 4], [4, 3, 5]])
        self.v = np.zeros((6, 3))
        self.regions = dict(kneeSide=[0, 1], shin=[2, 3])
        self.route = dict(path=[2, 1, 0], kind='leg', margin=.8)
        self.chain = dict(strong=True, reason='ok')
        cases = test_figure_knee_challenge.KneeChallengeTest()
        cases.setUp()
        self.clear = cases.clear
        self.objection = cases.objection
        self.infer = Mock(return_value=self.clear)
        self.panels = [({}, {'C': dict(foreign_shape=v['teal'], target_left_behind=v['orange'])})
                       for v in cases.visible.values()]

    def run_case(self, reobserve=False, **kwargs):
        with tempfile.TemporaryDirectory() as directory, \
                patch('figure_knee_review._measured_chain', return_value=self.chain), \
                patch('figure_knee_review.contact_angles', return_value=[(0, 0), (80, 0), (160, 0)]), \
                patch('figure_knee_review._panels', side_effect=self.panels), \
                patch('figure_knee_review._graph_sheet'):
            return check_regions(SimpleNamespace(output=Path(directory), reobserve=reobserve), self.v, self.f,
                                 0, 1, self.regions, self.infer, route=self.route, **kwargs)

    def test_chain_names_and_visual_only_challenges_the_preview(self):
        result = self.run_case()
        self.assertEqual(result['source'], 'skeleton')
        self.assertEqual(result['status'], 'preview')
        self.assertEqual(result['proposedRoles'], dict(kneeSide='knee', shin='shin'))
        self.assertNotIn('paintable', result)
        self.assertEqual(self.infer.call_args.args[1], 'challenge-1')
        self.infer.return_value = self.objection
        self.assertEqual(self.run_case()['status'], 'review')
        self.infer.return_value = dict(teal='knee', orange='shin')
        self.assertEqual(self.run_case()['status'], 'review')
        self.infer.side_effect = ValueError('provider payload')
        failed = self.run_case()
        self.assertEqual(failed['status'], 'review')
        self.assertNotIn('provider payload', str(failed))

    def test_panel_suffix_does_not_count_as_evidence_without_a_fresh_check(self):
        qualified = dict(self.clear, views=[dict(row, view=row['view']+' / W') for row in self.clear['views']])
        self.infer.return_value = qualified
        self.assertEqual(self.run_case()['status'], 'review')
        self.panels *= 2
        for reply, status in ((self.clear, 'preview'), (self.objection, 'review'), (qualified, 'review')):
            self.infer.reset_mock()
            self.infer.side_effect = [qualified, reply]
            result = self.run_case(reobserve=True)
            self.assertEqual(result['status'], status)
            self.assertEqual(result['initialChallenge']['status'], 'unavailable')
            self.assertTrue(result['recheck']['swapped'])
            self.assertEqual(self.infer.call_count, 2)
        self.infer.reset_mock()
        self.infer.side_effect = [self.objection]
        self.assertEqual(self.run_case(reobserve=True)['status'], 'review')
        self.assertEqual(self.infer.call_count, 1)

    def test_missing_chain_or_contradiction_cannot_resolve_disputed_cut(self):
        self.chain = dict(strong=False, conflict=True, reason='rival')
        self.assertEqual(self.run_case()['status'], 'review')
        self.chain = None
        self.assertEqual(self.run_case(require_chain=True)['status'], 'review')
        self.infer.assert_not_called()

    def test_touching_the_knee_is_not_a_path_through_it(self):
        self.assertTrue(_route_support(self.f, self.regions, self.route))
        for path in ([4, 2, 1], [5, 4, 3], []):
            self.route['path'] = path
            self.assertEqual(self.run_case(require_chain=True)['status'], 'review')
        self.infer.assert_not_called()

    def test_ankle_trace_cannot_assign_the_same_surface_to_two_branches(self):
        legs = [dict(index=i, kind='leg') for i in range(2)]
        proposal = dict(self.regions, offsets=[1., 1.1], status='review')
        ankle = dict(center=[0., 0., 0.], axis=[0., 0., 1.])
        with patch('figure_knee_review.chain_evidence', return_value=self.chain):
            match = _measured_chain(self.v, self.f, dict(branches=legs), proposal, ankle)
        self.assertTrue(match['conflict'])
        self.assertFalse(match['strong'])
