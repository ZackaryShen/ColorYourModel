import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from figure_knee_review import _cuts_through_knee, _through_knee, corroborated, located_shin, review_unsplit
from review_figure_limbs import withhold_ankles


class BendReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.args = SimpleNamespace(output=Path(tmp.name))
        self.v = np.zeros((8, 3))
        self.f = np.array([[0, 1, 2], [1, 3, 2], [2, 3, 4], [4, 3, 5], [4, 5, 6], [5, 7, 6]])
        self.labels = np.array([1, 1, 2, 2, 3, 3])
        self.regions = dict(branch=6, shin=[0], kneeSide=[1], additionalKnee=[2, 3])
        self.path = [0, 1, 3, 4, 5]
        self.visible = np.ones(len(self.f), bool)
        self.check = Mock(return_value=dict(status='preview'))

    def run_case(self, proposals, parents=(1,), **options):
        routes = {i: dict(path=self.path, kind='leg', margin=.6) for i in parents}
        with patch('figure_knee_review.flexion_regions', side_effect=proposals), \
                patch('figure_routes.root_paths', return_value=routes), \
                patch('figure_exposure.classify_exposed_faces', return_value=self.visible), \
                patch('figure_knee_review.check_regions', self.check):
            return review_unsplit(self.args, self.v, self.f, self.labels, 0, parents,
                                  dict(trunk=[]), Mock(), **options)

    def test_must_traverse_edges_in_order_not_just_touch_vertices(self):
        self.assertTrue(_through_knee(self.f, self.path, self.regions))
        for path in (self.path[::-1], [0, 1, 3, 6], [1, 2, 5], [1], []):
            self.assertFalse(_through_knee(self.f, path, self.regions))

    def test_neighbor_is_only_a_suggestion(self):
        review = self.run_case([self.regions])['1']
        result = json.loads((self.args.output / review['regions']).read_text())
        self.assertEqual(result['additionalStatus'], 'review')
        self.assertEqual(result['kneeSide'], [1])
        self.assertEqual(result['additionalKnee'], [2, 3])
        self.assertNotIn('paintable', review)

    def test_reject_reserved_or_enclosed_crossing_instead_of_keeping_half_knee(self):
        self.assertFalse(self.run_case([self.regions], reserved=self.labels == 2))
        self.visible[3] = False
        self.assertFalse(self.run_case([self.regions]))
        self.check.assert_not_called()

    def test_two_parents_cannot_claim_one_bone_or_shared_surface(self):
        rival = dict(self.regions, shin=[4], kneeSide=[5])
        for other in (dict(branch=6, shin=[4], kneeSide=[5]), dict(rival, branch=7, kneeSide=[1])):
            self.assertFalse(self.run_case([self.regions, other], parents=(1, 3)))
        self.check.assert_not_called()

    def test_only_an_entire_shin_inside_the_foot_can_challenge_the_cut(self):
        regions = dict(branch=6, shin=[0, 1], kneeSide=[2])
        self.labels[2] = 1
        for tip in ([0], [0, 1, 2], [2]):
            mask = np.isin(np.arange(len(self.f)), tip)
            self.assertFalse(self.run_case([regions], cuts={1: mask}))
        self.check.assert_not_called()
        self.assertIn('1', self.run_case([regions], cuts={1: np.arange(len(self.f)) < 2}))

    def test_geometric_objection_requires_crossing_inside_the_knee(self):
        foot = np.arange(len(self.f)) < 2
        knee = [1, 2, 3]
        self.assertTrue(_cuts_through_knee(self.f, self.path, knee, foot))
        for path in (self.path[::-1], [2, 3, 4], [1, 3, 7, 4, 5], []):
            self.assertFalse(_cuts_through_knee(self.f, path, knee, foot))
        self.labels[:4] = 1
        self.check.return_value = dict(status='review', reason='joint evidence unavailable')
        result = self.run_case([dict(branch=6, shin=[0], kneeSide=knee)], cuts={1: foot})
        self.assertTrue(result['1']['boundaryUnresolved'])
        self.assertFalse(result['1']['ankleConflict'])
        scene = Mock()
        decisions = {'1': dict(status='retained', selectedNode='leg')}
        withhold_ankles(scene, decisions, result)
        self.assertEqual(decisions['1']['status'], 'review')
        self.assertIsNone(decisions['1']['selectedNode'])
        scene.set_active_split.assert_called_once_with(1)

    def test_visual_shin_can_veto_a_foot_without_approving_a_knee(self):
        cells = {k: dict(teal=['B2'], orange=['A1']) for k in ['V1', 'V2']}
        views = [dict(view=k, teal='B2', orange='A1') for k in cells]
        reply = dict(teal='shin', orange='shin', views=views)
        self.assertTrue(located_shin(reply, cells))
        self.assertFalse(corroborated(reply, cells))
        self.assertFalse(located_shin(dict(reply, orange='unknown'), cells))
        self.assertFalse(located_shin(dict(reply, views=views[:1]), cells))
        self.assertFalse(located_shin(dict(reply, views=views * 2), cells))
        self.assertFalse(located_shin(reply, dict(cells, V1=dict(teal=['C3'], orange=['A1']))))

    def test_veto_removes_selection_and_dependent_anchors(self):
        scene = Mock()
        decisions = {'1': dict(status='retained', selectedNode='proximal'),
                     '2': dict(status='anatomy', anchors=['1', '3'], selectedNode='tip'),
                     '3': dict(status='retained')}
        withhold_ankles(scene, decisions, {'1': dict(ankleConflict=True, status='review'),
                                            '3': dict(ankleConflict=False)})
        scene.set_active_split.assert_called_once_with(1)
        self.assertTrue(decisions['1']['boundaryReview'])
        self.assertFalse(decisions['1']['terminalCorroborated'])
        self.assertIsNone(decisions['1']['selectedNode'])
        self.assertIsNone(decisions['2']['selectedNode'])
        self.assertEqual(decisions['2']['status'], 'review')
        self.assertEqual(decisions['3'], dict(status='retained'))
