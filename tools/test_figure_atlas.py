import unittest

import numpy as np

from figure_atlas import Proposal, annotate, consensus
from figure_patches import patch_layout


def patch(i, role, views='AB'):
    return dict(id=i, role=role, views=views)


class AtlasTest(unittest.TestCase):
    def setUp(self):
        self.maps = {'A': {i: i for i in range(1, 7)}, 'B': {i: i+10 for i in range(1, 6)}}
        self.graph = {i: set() for i in range(1, 7)}

    def proposal(self, *items, figure=True, part=None):
        return consensus(dict(figure=figure, patches=items and list(items)), self.maps, self.graph, part)

    def test_visibility_and_identity(self):
        effect, skin = patch(1, 'effect'), patch(2, 'head')
        for invalid in (patch(1, 'effect', 'AA'), patch(6, 'effect'), patch(True, 'effect'),
                        patch(1, 'unknown'), patch(1, 'effect', 'ABC'), patch(42, 'effect')):
            self.assertIsNone(self.proposal(invalid, skin))
        self.assertIsNone(self.proposal(effect, skin, figure=False))
        self.assertIsNone(self.proposal(effect, skin, effect))
        self.assertIsNone(self.proposal(effect, patch(2, 'effect')))
        self.maps['B'][1] = self.maps['A'][1]
        self.assertIsNone(self.proposal(effect, skin))

    def test_scopes_and_user_target(self):
        face, neck, hair, chest = (patch(i+1, role) for i, role in enumerate(('head', 'neck', 'hair', 'torso')))
        self.assertEqual(self.proposal(hair, face).rows[0]['positive'], [3])
        self.assertEqual(self.proposal(hair, face, neck, chest).rows[0]['positive'], [1, 2, 3])
        self.assertEqual(self.proposal(hair, face, neck, chest, patch(5, 'effect')).rows[0]['positive'], [5])
        self.assertEqual(self.proposal(patch(2, 'target'), patch(4, 'other'), part='visor').name, 'visor')

    def test_branch_between_lobes_is_unconstrained(self):
        self.graph.update({1: {2, 3, 4}, 2: {1}, 3: {1}, 4: {1}})
        choice = self.proposal(patch(1, 'effect'), patch(2, 'effect'), patch(3, 'effect'), patch(4, 'torso'))
        self.assertEqual(choice.rows[0], dict(view='A', positive=[2, 3], negative=[4]))
        self.assertIn(1, choice.roles)

    def test_joint_cannot_lose_an_entire_role_or_leave_one_negative_patch(self):
        self.graph.update({1: {2, 3}, 2: {1, 3, 4}, 3: {1, 2, 4}, 4: {2, 3}})
        p = self.proposal(patch(1, 'head'), patch(2, 'neck'), patch(3, 'neck'),
                          patch(4, 'torso'), patch(5, 'torso'))
        self.assertEqual(p.rows[0], dict(view='A', positive=[1, 2, 3], negative=[4, 5]))

    def test_joint_restores_least_exposed_witness_when_all_are_on_boundary(self):
        self.graph.update({1: {2, 3}, 2: {1, 3, 4}, 3: {1, 2, 4, 5}, 4: {2, 3}, 5: {3}})
        p = self.proposal(patch(1, 'head'), patch(2, 'neck'), patch(3, 'neck'),
                          patch(4, 'torso'), patch(5, 'torso'))
        self.assertEqual(p.rows[0], dict(view='A', positive=[1, 2], negative=[4, 5]))
        self.assertEqual(p.roles[3], 'neck')

    def test_area_majority_not_face_count_and_no_tie(self):
        p = Proposal('hair', [], {1: 'hair', 2: 'head'}, {'hair'})
        zones = np.array([0, 1, 1, 1, 2, 2])
        v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 4, 0]])
        f = np.array([[0, 1, 2]] * 6)
        f[1, 2] = 3
        bad = p.assess(zones, v, f, np.array([0, 0, 1, 1, 1, 0], bool))
        self.assertFalse(bad['hair']['agrees'])
        self.assertFalse(bad['head']['agrees'])
        good = p.assess(zones, v, f, np.array([0, 1, 0, 0, 0, 0], bool))
        self.assertTrue(all(entry['agrees'] for entry in good.values()))

    def test_mixed_leg_requires_a_foot_and_excludes_other_body_parts(self):
        def classify(*roles, enabled=True):
            patches = [dict(id=i, body=body, surface=surface, views='AB')
                       for i, (body, surface) in enumerate(roles, 1)]
            return consensus(dict(figure=True, patches=patches), self.maps, self.graph,
                             layered=True, allow_mixed_leg=enabled)

        shin = ('leg', 'skin')
        clothing = ('leg', 'clothing')
        shoe = ('foot', 'shoe')
        proposal = classify(shin, clothing, shoe)
        self.assertTrue(proposal.mixed_leg)
        self.assertEqual(proposal.target, {'leg/skin', 'leg/clothing'})
        self.assertEqual(proposal.rows[0], dict(view='A', positive=[1, 2], negative=[3]))
        self.assertFalse(classify(shin, clothing).mixed_leg)
        self.assertFalse(classify(shin, clothing, shoe, ('arm', 'skin')).mixed_leg)
        self.assertFalse(classify(shin, clothing, shoe, enabled=False).mixed_leg)

    def test_mixed_leg_requires_pooled_area_and_both_anchor_polarities(self):
        proposal = Proposal('leg/skin', [], {1: 'leg/skin', 2: 'leg/clothing', 3: 'foot/shoe'},
                            {'leg/skin', 'leg/clothing'}, mixed_leg=True)
        zones = np.array([1, 1, 2, 3, 3])
        weights = np.array([1., 3., 4., 1., 3.])
        selected = np.array([True, False, True, False, False])
        retained = [dict(view='A', positive=[0], negative=[3])]
        good = proposal.check_areas(zones, weights, selected, retained=retained)
        self.assertEqual(good['leg/skin']['fraction'], .25)
        self.assertTrue(all(entry['agrees'] for entry in good.values()))
        self.assertFalse(proposal.check_areas(zones, weights, selected)['leg/skin']['agrees'])
        for face in (0, 2, 3):
            conflicting = selected.copy()
            conflicting[face] = ~conflicting[face]
            self.assertFalse(proposal.check_areas(
                zones, weights, conflicting, retained=retained)['leg/skin']['agrees'])

    def test_badge_does_not_select_background_or_occluder(self):
        raster = np.full((100, 100), -1, np.int32)
        raster[10:90, 10:90] = 0
        raster[10:90, 45:55] = 1
        raster[90:, :] = 2
        _, hits = annotate(raster, np.ones_like(raster), np.array([1, 0, 2]), 'A')
        self.assertEqual(hits, {1: 0})

    def test_layout_reports_only_opposite_shared_edges(self):
        v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]])
        f = np.array([[0, 1, 2], [2, 1, 3]])
        _, graph = patch_layout(v, f, np.ones(2, bool), 2)
        self.assertEqual(graph, {1: {2}, 2: {1}})
