import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from figure_knee_review import review_unsplit


class DisputedAnkleBendTest(unittest.TestCase):
    def test_route_and_foot_evidence_can_support_independent_review_of_an_abstention(self):
        from review_figure_limbs import bend_review_ankles

        key = '42'
        decision = dict(status='review', reason='shape objection', terminalCorroborated=True,
                        selectedNode=None)
        evidence = dict(expected=dict(joint='ankle'), geometry=True,
                        review=dict(shapeDecision='review', body='leg'))
        route = dict(kind='leg')
        origin = dict(roots=3, root='hip')
        tip = np.array([False, False, True])

        def eligible():
            return bend_review_ankles({key: decision}, {key: dict(observation=dict(evidence=evidence))},
                                     {key: route}, {key: origin}, {key: tip})

        self.assertIs(eligible()[42], tip)
        for record, change in (
                (decision, dict(terminalCorroborated=False)),
                (decision, dict(status='retained')),
                (route, dict(kind='arm')),
                (origin, dict(root='shoulder')),
                (evidence, dict(geometry=False)),
                (evidence, dict(terminalConflict=True)),
                (evidence['expected'], dict(joint='wrist')),
                (evidence['review'], dict(shapeDecision='reject')),
                (evidence['review'], dict(body='arm'))):
            with self.subTest(change=change), patch.dict(record, change):
                self.assertEqual(eligible(), {})
        self.assertEqual(decision, dict(status='review', reason='shape objection',
                                        terminalCorroborated=True, selectedNode=None))
        with patch.dict(decision, reason='insufficient evidence'):
            self.assertEqual(eligible(), {42: None})

    def test_corroborated_foot_cannot_enter_either_review_core(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(output=Path(tmp))
            f = np.array([[0, 1, 2], [1, 2, 3], [2, 3, 4]])
            v = np.zeros((5, 3))
            labels = np.full(len(f), 42)
            route = dict(kind='leg', path=[0, 1, 2, 3], margin=.5)
            check = Mock(return_value=dict(status='preview'))
            proposal = dict(branch=2, kneeSide=[0], shin=[1])
            tip = np.array([False, False, True])
            with patch('figure_knee_review.flexion_regions', return_value=proposal), \
                    patch('figure_routes.root_paths', return_value={42: route}), \
                    patch('figure_exposure.classify_exposed_faces', return_value=np.ones(len(f), bool)), \
                    patch('figure_knee_review.check_regions', check):
                def review():
                    return review_unsplit(args, v, f, labels, 0, [42], dict(trunk=[]), Mock(),
                                          unresolved={42: tip})

                for role in ('kneeSide', 'shin'):
                    with self.subTest(role=role), patch.dict(proposal, {role: [2]}):
                        self.assertEqual(review(), {})
                check.assert_not_called()
                outcome = review()['42']
                check.assert_called_once()
                self.assertTrue(check.call_args.kwargs['require_chain'])
                for field in ('ankleConflict', 'boundaryUnresolved', 'selectedNode', 'paintable'):
                    self.assertNotIn(field, outcome)
