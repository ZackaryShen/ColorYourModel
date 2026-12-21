import unittest

import numpy as np

from figure_ankle import shin_guide, supports_shaft
from figure_atlas import Proposal, consensus
from figure_knee import knee_review
from figure_reasoning import resolve
from test_figure_ankle import limb, observations


class ShinTest(unittest.TestCase):
    def test_guidance_never_supplies_geometry_votes(self):
        v, f, parent = limb()
        proposal = Proposal('leg/skin', observations(), {1: 'leg/skin', 2: 'foot/skin'},
                            {'leg/skin'}, dict(body='leg', surface='skin'))
        guide = shin_guide(v, f, parent, proposal)
        self.assertEqual(set(np.unique(guide['zones'])), {0, 1, 2, 3})
        self.assertNotIn('constraints', guide)
        mask = v[f].mean(1)[:, 2] > 6
        self.assertTrue(supports_shaft(guide, guide, mask))
        self.assertFalse(supports_shaft(guide, dict(center=np.asarray(guide['center'])+5), mask))
        mask[guide['negative'][0]] = True
        self.assertFalse(supports_shaft(guide, guide, mask))
        proposal.alternate = True
        self.assertIsNone(shin_guide(v, f, parent, proposal))

    def test_anatomy_only_requires_two_views_and_never_guesses_fabric(self):
        maps = {'A': {1: 10, 2: 11, 3: 12}, 'B': {1: 20, 2: 21, 3: 22}}
        graph = {i: set() for i in (1, 2, 3)}
        reply = dict(figure=True, patches=[dict(id=i, body=body, views='AB')
                                          for i, body in enumerate(('foot', 'leg', 'leg'), 1)])
        self.assertIsNone(consensus(reply, maps, graph, layered=True))
        proposed = consensus(reply, maps, graph, layered=True, anatomy_only=True)
        self.assertEqual(proposed.layers, {'body': 'leg', 'surface': 'unknown'})
        reply['patches'][0]['views'] = 'A'
        self.assertIsNone(consensus(reply, maps, graph, layered=True, anatomy_only=True))
        link = dict(joint='ankle', neighbor='foot')
        blind = dict(link, body='leg', surface='skin', shapeDecision='keep', decision='keep')
        decision = resolve(proposed.layers, link, True, blind, [])
        self.assertEqual(decision['status'], 'anatomy')
        self.assertIsNone(decision['surface'])
        for change in (dict(shapeDecision='reject'), dict(joint='hip'), dict(body='arm')):
            self.assertEqual(resolve(proposed.layers, link, True, dict(blind, **change), [])['status'], 'review')
        self.assertEqual(resolve(proposed.layers, link, False, blind, [])['status'], 'review')


class KneeReviewTest(unittest.TestCase):
    def setUp(self):
        self.v, self.f, self.parent = limb(flare=False)
        x, _, z = self.v[self.f].mean(1).T
        # Retain two thirds of the circumference beyond the simulated seam.
        self.open = (z < 8) | (x > -.7)
        self.ankle = dict(axis=[0, 0, 1], center=[0, 0, 0], radius=1.4,
                          terminals={'positive': 10, 'negative': 10})

    def test_straight_shaft_with_a_one_sided_seam_stays_truncated(self):
        x, _, z = self.v[self.f].mean(1).T
        tapered_gap = (z < 8) | (x > -.7 + .12 * (z - 8))
        for selected in (self.parent, self.open, tapered_gap):
            with self.subTest(count=selected.sum()):
                result = knee_review(self.v, self.f, selected, self.ankle)
                self.assertEqual(result['status'], 'truncated')
                self.assertFalse(result['kneeSide'])
                self.assertGreater(z[result['shin']].max(), 9)
                self.assert_partition(result, selected)
        self.assertIsNone(knee_review(self.v, self.f, self.open, {}))

    def test_gap_does_not_bridge_to_an_unrelated_proximal_arc(self):
        z = self.v[self.f].mean(1)[:, 2]
        selected = self.open & ((z < 8) | (z > 10))
        self.v[:, 0] += np.maximum(0, self.v[:, 2] - 8)
        result = knee_review(self.v, self.f, selected, self.ankle)
        self.assertEqual(result['status'], 'truncated')
        self.assertFalse(result['kneeSide'])
        self.assertTrue((z[result['unclassified']] > 7).all())
        self.assert_partition(result, selected)

    def test_gradual_shape_change_does_not_supply_a_hinge(self):
        self.v[:, 0] += (self.v[:, 2] / 9)**2
        result = knee_review(self.v, self.f, self.open, self.ankle)
        self.assertEqual(result['status'], 'truncated')
        self.assertFalse(result['kneeSide'])
        self.assert_partition(result, self.open)

    def test_same_bend_is_supported_by_closed_and_open_sections(self):
        self.v[:, 0] += np.maximum(0, self.v[:, 2] - 8)
        for selected in (self.parent, self.open):
            result = knee_review(self.v, self.f, selected, self.ankle)
            self.assertEqual(result['status'], 'review')
            self.assertLess(max(abs(np.asarray(result['offsets']) - 8)), self.ankle['radius']/2)
            self.assertTrue(all(result[key] for key in ('shin', 'transition', 'kneeSide')))
            self.assert_partition(result, selected)
            moved = self.v[:, [2, 0, 1]] * 2 + 5
            ankle = dict(self.ankle, axis=[1, 0, 0], center=[5, 5, 5], radius=2.8)
            rotated = knee_review(moved, self.f, selected, ankle)
            for key in ('shin', 'transition', 'kneeSide', 'proximal', 'unclassified'):
                self.assertEqual(result[key], rotated[key])

    def assert_partition(self, result, selected):
        keys = ('shin', 'transition', 'kneeSide', 'proximal', 'unclassified')
        self.assertEqual(sorted(i for key in keys for i in result[key]), np.flatnonzero(selected).tolist())


class ShaftRetryTest(unittest.TestCase):
    def test_missing_votes_are_not_dissenting_votes(self):
        from repartition_figure import missing_ankle_views
        record = dict(vote=dict(reason='insufficient_votes', voters=[]), cuts=dict(
            ABC=dict(ankle=dict(terminals={'positive': 40, 'negative': 30})),
            AB=dict(excluded='omitted view unconfirmed', heldOut={}),
            AC=dict(excluded='insufficient anchors'), BC=dict(excluded='insufficient anchors')))
        self.assertTrue(missing_ankle_views(record))
        record['cuts']['AB']['heldOut']['negative'] = dict(agrees=False)
        self.assertFalse(missing_ankle_views(record))
        record['cuts']['AB'] = dict(excluded='region evidence')
        self.assertFalse(missing_ankle_views(record))

    def test_two_visible_views_can_dispute_anatomy_without_a_material_label(self):
        from figure_atlas import opposing_anatomy
        maps = {'A': {1: 10}, 'B': {1: 11}, 'C': {}}
        patch = dict(id=1, body='hand', views='AB', surface='unknown')
        reply = dict(figure=True, patches=[patch])
        self.assertTrue(opposing_anatomy(reply, maps))
        patch['views'] = 'AC'
        self.assertFalse(opposing_anatomy(reply, maps))
        self.assertTrue(opposing_anatomy(dict(figure=False), maps))
