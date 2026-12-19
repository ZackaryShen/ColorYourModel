import unittest

import numpy as np

from figure_atlas import Proposal
from figure_graph import FigureGraph
from figure_history import choose_history
from figure_vote import elect


class FigureHistoryTest(unittest.TestCase):
    def setUp(self):
        count = 220
        self.parent = np.arange(count) < 200
        self.areas = self.parent.astype(float)
        self.zones = np.where(np.arange(count) < 100, 1, 2)
        self.mask = self.cut(100)
        self.proposal = Proposal('hand/skin', [
            dict(view='A', positive=[10, 11], negative=[150, 151]),
            dict(view='B', positive=[12, 13], negative=[152, 153]),
            dict(view='C', positive=[14, 15], negative=[]),
        ], {1: 'hand/skin', 2: 'arm/skin'}, {'hand/skin'}, dict(body='hand', surface='skin'))
        self.scene = FigureGraph(np.array([(0., 0, 0), (1, 0, 0), (0, 1, 0)]),
                                 np.tile([0, 1, 2], (count, 1)),
                                 np.where(self.parent, 1, 2))

    def cut(self, end):
        return np.arange(len(self.parent)) < end

    def observe(self, mask=None, label=1, **fields):
        mask = self.mask if mask is None else mask
        evidence = dict(id='old', inputs=dict(locate='previous'), proposal=self.proposal.layers,
                        roles=self.proposal.check_areas(self.zones, self.areas, self.mask),
                        expected=dict(joint='wrist', neighbor='arm'), geometry=True,
                        decision=dict(status='anatomy', body='hand', joint='wrist'),
                        review=dict(body='hand', joint='wrist', neighbor='arm', shapeDecision='keep'),
                        voters=['AB', 'AC'], cameraGroups=[[(120, 0), (160, 0)]])
        evidence.update(fields)
        return self.scene.observe(label, mask, dict(neighbors=[]), evidence)

    def choose(self, masks=None, locate='current', excluded='insufficient anchors'):
        if masks is None:
            masks = dict(AB=self.cut(99), ABC=self.cut(101))
        winner, vote = elect(self.areas, self.parent, masks)
        cuts = {key: dict(roleCheck=self.proposal.check_areas(self.zones, self.areas, mask))
                for key, mask in masks.items()}
        cuts.update({key: dict(excluded=excluded) for key in ('AB', 'AC', 'BC') if key not in masks})
        return choose_history(self.scene, 1, self.proposal, self.zones, self.areas,
                              self.parent, masks, dict(winner=winner, vote=vote, cuts=cuts), locate,
                              camera_groups=[[(0, 0), (40, 0)]])

    def test_rechecks_history_and_submits_current_abc(self):
        node = self.observe()
        choice, audit = self.choose()
        self.assertEqual((choice['node'], choice['source'], choice['mode']), (node, 'old', 'recover'))
        np.testing.assert_array_equal(choice['mask'], self.cut(101))
        self.assertEqual(set(audit['checked'][0]['overlap']), {'AB', 'ABC'})

    def test_rejected_global_observation_cannot_support_recovery(self):
        import tempfile
        from pathlib import Path
        node = self.observe()
        self.scene.withhold_support(1, node, 'old', 'opposite torso attachment')
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'reviewed-graph.json'
            self.scene.save(path)
            self.scene = FigureGraph.open(self.scene._v, self.scene._f, self.scene._labels, path)
        self.assertIsNone(self.choose()[0])
        self.assertEqual(self.scene.history(1, self.mask), [])
        self.assertEqual(self.scene.split_history(1), ((node, ()),))

    def test_failed_current_cross_check_cannot_borrow_an_old_vote(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from repartition_figure import history_competition
        self.observe()
        with tempfile.TemporaryDirectory() as root:
            out = Path(root)
            (out/'angles.json').write_text('[[0,0],[40,0],[90,0]]')
            (out/'locate.sha256').write_text('current')
            args = SimpleNamespace(scene=self.scene, previous_graph=out/'graph.json',
                                   output=out, replay=None, label=1)
            masks = dict(AB=self.cut(99), ABC=self.cut(101))
            winner, vote = elect(self.areas, self.parent, masks)
            cuts = {k: dict(roleCheck=self.proposal.check_areas(self.zones, self.areas, m))
                    for k, m in masks.items()}
            record = dict(winner=winner, vote=vote, cuts=cuts, failedCrossCheck=True)
            history_competition(args, self.proposal, self.zones, self.areas, self.parent, masks, record)
            self.assertIsNone(record['winner'])
            record.pop('failedCrossCheck')
            history_competition(args, self.proposal, self.zones, self.areas, self.parent, masks, record)
            self.assertEqual(record['winner'], 'ABC')
            self.assertEqual(record['vote']['voters'], ['AB'])

    def test_rejects_unconfirmed_and_history_selected_nodes(self):
        self.observe(id='failure', decision=dict(status='review'))
        self.observe(id='recovery', historyChoice=dict(node='old'))
        self.observe(id='one-pair', voters=['AB'])
        self.observe(id='wrong-side', proposal=dict(body='arm', surface='skin'))
        choice, audit = self.choose()
        self.assertIsNone(choice)
        self.assertEqual(sum(audit['rejected'].values()), 4)

    def test_rejects_same_atlas_and_camera_pair(self):
        self.observe(id='same-input', inputs=dict(locate='current'))
        self.observe(id='same-camera', cameraGroups=[[(120, 0), (360, 0)]])
        choice, audit = self.choose()
        self.assertIsNone(choice)
        self.assertEqual(audit['rejected'], {'no independent historical camera pair': 1,
                                             'repeated locate input': 1})

    def test_legacy_candidate_needs_same_atlas_and_pair_to_prove_disjointness(self):
        self.observe(self.cut(101), geometry=False,
                     decision=dict(status='preview', body='hand', joint=None,
                                   jointCandidate='wrist'),
                     voters=['first/AC', 'second/AB'], cameraGroups=None,
                     inputs=dict(firstLocate='other', locate='current'))
        choice, _ = self.choose()
        self.assertIsNotNone(choice)
        self.assertIsNone(self.choose(locate='other')[0])
        self.assertIsNone(self.choose(locate='new')[0])
        self.assertIsNone(self.choose(locate=['current', 'other'])[0])
        choice, audit = self.choose(dict(AB=self.cut(99), ABC=self.cut(100)))
        self.assertIsNone(choice)
        self.assertEqual(audit['checked'][0]['reason'], 'unverified joint requires exact current ABC')

    def test_ambiguity_does_not_choose_a_candidate(self):
        self.observe()
        self.observe(self.cut(101), id='different-node')
        choice, audit = self.choose()
        self.assertIsNone(choice)
        self.assertEqual(audit['reason'], 'ambiguous historical cuts')

    def test_rejects_current_opposing_vote(self):
        self.observe()
        self.assertIsNone(self.choose(excluded='omitted view unconfirmed')[0])

    def test_rejects_historical_anchor_violation(self):
        mask = self.mask.copy()
        mask[10] = False
        self.observe(mask)
        choice, audit = self.choose()
        self.assertIsNone(choice)
        self.assertEqual(audit['checked'][0]['reason'], 'historical cut violates current anchors')

    def test_rejects_historical_role_violation(self):
        self.zones[:] = 0
        self.zones[[10, 100, 101]] = 1
        self.zones[150] = 2
        self.areas[100] = 3
        valid = self.cut(101)
        self.observe(self.cut(100), roles=self.proposal.check_areas(self.zones, self.areas, valid))
        choice, audit = self.choose(dict(AB=valid, ABC=valid))
        self.assertIsNone(choice)
        self.assertEqual(audit['checked'][0]['reason'], 'historical cut violates current role evidence')

    def test_rejects_history_when_only_target_iou_agrees(self):
        for row in self.proposal.rows[:2]:
            row['negative'] = [198, 199]
        self.zones = np.where(np.arange(len(self.parent)) < 195, 1, 2)
        self.observe(self.cut(197))
        current = self.cut(192)
        choice, audit = self.choose(dict(AB=current, ABC=current))
        self.assertIsNone(choice)
        overlap = audit['checked'][0]['overlap']['ABC']
        self.assertGreater(overlap['target_iou'], .9)
        self.assertLess(overlap['complement_iou'], .9)

    def test_stabilizes_only_when_boundary_is_better_supported(self):
        self.observe(inputs=dict(locate='current'), cameraGroups=[[(0, 0), (40, 0)]])
        choice, _ = self.choose(dict(AB=self.cut(97), AC=self.cut(103)))
        self.assertEqual(choice['mode'], 'stabilize')
        np.testing.assert_array_equal(choice['mask'], self.mask)
        choice, audit = self.choose(dict(AB=self.cut(99), AC=self.cut(99)))
        self.assertIsNone(choice)
        self.assertEqual(audit['reason'], 'current cut at least as stable')


if __name__ == '__main__':
    unittest.main()
