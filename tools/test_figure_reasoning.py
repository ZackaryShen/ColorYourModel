import unittest

from figure_reasoning import attachment, resolve


class RelationTest(unittest.TestCase):
    def setUp(self):
        self.layers = dict(body='leg', surface='skin')
        self.expected = dict(joint='ankle', neighbor='foot')
        self.blind = dict(body='leg', surface='clothing', neighbor='foot', joint='ankle',
                          shapeDecision='keep', decision='review')

    def check(self, geometry=True, history=(), **fields):
        return resolve(self.layers, self.expected, geometry, dict(self.blind, **fields), history)

    def test_unique_neighbor_and_joint_only(self):
        evidence = {'hand/skin': dict(target=True), 'arm/skin': dict(target=False)}
        self.assertEqual(attachment('hand', evidence), dict(joint='wrist', neighbor='arm'))
        evidence['leg/clothing'] = dict(target=False)
        self.assertIsNone(attachment('hand', evidence))
        self.assertIsNone(attachment('head', {'head/skin': dict(target=False)}))
        self.assertIsNone(attachment('none', {'hair': dict(target=False)}))

    def test_anatomy_and_surface_are_independent(self):
        self.assertEqual(self.check(), dict(status='anatomy', body='leg', surface=None,
                                           reason='surface undecided', joint='ankle'))
        self.assertEqual(self.check(surface='skin', decision='keep')['status'], 'preview')
        self.assertEqual(self.check(surface='unknown')['status'], 'anatomy')
        self.assertEqual(self.check(geometry=False)['status'], 'review')

    def test_unrelated_objects_and_objections_cannot_promote(self):
        for mismatch in (dict(body='arm'), dict(neighbor='arm'), dict(surface='hair'),
                         dict(joint='wrist'), dict(shapeDecision='review'), dict(shapeDecision='reject')):
            self.assertEqual(self.check(**mismatch)['status'], 'review')
        self.assertEqual(self.check(neighbor='leg', surface='skin', decision='keep')['status'], 'review')
        self.assertEqual(resolve(self.layers, None, True, self.blind, [])['status'], 'review')

    def test_previous_joint_cannot_switch_ends_on_the_same_faces(self):
        history = [dict(decision=dict(body='leg', joint='hip', surface='skin'))]
        verdict = self.check(history=history, surface='skin', decision='keep')
        self.assertEqual(verdict['status'], 'review')
        self.assertEqual(verdict['reason'], 'prior joint conflict')

    def test_previous_identity_blocks_drift_without_counting_repeats(self):
        history = [dict(decision=dict(body='arm', surface='skin'))]
        self.assertEqual(self.check(history=history, surface='skin', decision='keep')['status'], 'review')
        previous = [dict(decision=dict(body='leg', surface='armor'))]
        result = self.check(history=previous, surface='skin', decision='keep')
        self.assertEqual(result['status'], 'anatomy')
        self.assertEqual(result, self.check(history=previous * 10, surface='skin', decision='keep'))


class CrossCheckTest(unittest.TestCase):
    def setUp(self):
        import numpy as np
        self.areas = np.ones(100)
        self.mask = np.arange(100) < 90
        def pair(key, offset):
            return dict(key=key, cameras={(offset, 0), (offset+30, 0)},
                        mask=self.mask.copy(), layers={'body': 'hand', 'surface': 'skin'},
                        link={'joint': 'wrist', 'neighbor': 'arm'},
                        rows=[dict(view=view, positive=[offset//30+i], negative=[90+offset//30+i])
                              for i, view in enumerate(key)])
        self.first = pair('AC', 0)
        self.second = pair('AB', 60)

    def check(self):
        from figure_reasoning import cross_check
        return cross_check(self.first, self.second, self.areas, self.mask)

    def test_two_pairs_must_not_reuse_cameras_or_anchors(self):
        self.assertEqual(self.check()['voters'], ['first/AC', 'second/AB'])
        self.second['cameras'] = {(30, 0), (60, 0)}
        self.assertIsNone(self.check())
        self.second['cameras'] = {(45, 0), (65, 0)}
        self.second['rows'] = self.first['rows']
        self.assertIsNone(self.check())

    def test_cross_agreement_checks_anchors_and_small_complement(self):
        self.first['mask'][92] = True
        self.assertIsNone(self.check())  # This is a negative witness of the second pair.
        self.first['mask'][92] = False
        self.first['mask'][97:99] = True
        self.assertIsNone(self.check())  # Only the complement fails.
        self.first['mask'][97:99] = False
        self.first['link']['joint'] = 'ankle'
        self.assertIsNone(self.check())

    def test_full_ankle_atlas_requires_measurement_on_both_sides(self):
        from figure_reasoning import cross_check
        for row in [self.first, self.second]:
            row.update(link=dict(joint='ankle', neighbor='foot'), layers=dict(body='leg'))
        self.first.update(key='ABC', measuredAnkle=True)
        def compare():
            return cross_check(self.first, self.second, self.areas, self.mask, full_atlas=True)
        self.assertIsNone(compare())
        self.second['measuredAnkle'] = True
        self.assertIsNotNone(compare())

    def test_sparse_ankle_requires_a_measured_section_and_no_contrary_vote(self):
        from types import SimpleNamespace
        from figure_reasoning import pair_witness
        baseline = dict(roleCheck={'foot/skin': dict(target=False)}, ankle={})
        record = dict(vote=dict(reason='insufficient_votes', voters=[], pair_scores=[]),
                      cuts={'ABC': baseline, 'AB': dict(excluded='omitted view unconfirmed', heldOut={})})
        item = SimpleNamespace(layers=dict(body='leg'), rows=self.first['rows'])
        def witness():
            return pair_witness(item, record, {'ABC': self.mask}, [(0, 0), (30, 0), (60, 0)])
        self.assertIsNone(witness())
        baseline['ankle']['terminals'] = dict(positive=10, negative=10)
        self.assertEqual(witness()['key'], 'ABC')
        record['cuts']['AB']['roleCheck'] = {'foot/skin': dict(agrees=False)}
        self.assertIsNone(witness())
        record['cuts']['AB'].pop('roleCheck')
        record['cuts']['AB']['heldOut'] = {'positive': dict(agrees=False)}
        self.assertIsNone(witness())

    def test_an_omitted_view_conflict_cannot_be_repaired_by_combining_votes(self):
        from types import SimpleNamespace
        from figure_reasoning import pair_witness
        record = dict(vote=dict(reason='insufficient_votes', voters=['AC'],
                                pair_scores=[dict(agrees=True)]),
                      cuts={'AC': dict(roleCheck={'arm/skin': dict(target=False)}),
                            'AB': dict(excluded='omitted view unconfirmed')})
        witness = SimpleNamespace(layers=dict(body='hand'), rows=self.first['rows'])
        eligible = {'AC': self.mask, 'ABC': self.mask}
        angles = [(0, 0), (30, 0), (60, 0)]
        self.assertIsNone(pair_witness(witness, record, eligible, angles))
        record['cuts']['AB']['excluded'] = 'insufficient anchors'
        self.assertIsNotNone(pair_witness(witness, record, eligible, angles))
        record['vote']['pair_scores'][0]['agrees'] = False
        self.assertIsNone(pair_witness(witness, record, eligible, angles))


class TerminalHistoryTest(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from unittest.mock import Mock
        self.parent = np.arange(120) < 100
        self.proximal = (np.arange(120) >= 40) & self.parent
        self.weights = np.ones(120)
        self.scene = Mock()
        self.scene.face_indices.return_value = np.arange(41)
        self.prior = dict(id='old', geometry=True, expected=dict(joint='wrist'),
                          proposal=dict(body='hand'), origin=dict(root='shoulder', roots=3),
                          decision=dict(status='review', suggestion='hand', jointCandidate='wrist'))
        self.scene.split_history.return_value = [('old-hand', [self.prior])]

    def check(self, body='leg', joint='ankle'):
        from figure_reasoning import opposed_terminal
        return opposed_terminal(self.scene, 7, self.parent, self.proximal, self.weights,
                                body, dict(joint=joint))

    def test_swapped_sides_with_independent_origin_block_the_wrong_extremity(self):
        conflict = self.check()
        self.assertAlmostEqual(conflict['distalIoU'], 40/41)
        self.assertAlmostEqual(conflict['proximalIoU'], 59/60)
        self.assertIsNone(self.check('foot'))
        self.assertIsNone(self.check('arm', 'wrist'))
        self.prior['origin']['roots'] = 2
        self.assertIsNone(self.check())
        self.prior['decision'] = dict(status='preview', joint='wrist')
        self.assertEqual(self.check()['source'], 'old')
        self.prior['historyChoice'] = {'source': 'earlier'}
        self.assertIsNone(self.check())

    def test_no_veto_for_small_side_drift_or_unsupported_joint(self):
        self.weights[40] = 5
        self.assertIsNone(self.check())
        self.weights[40] = 1
        self.prior['geometry'] = False
        self.assertIsNone(self.check())
