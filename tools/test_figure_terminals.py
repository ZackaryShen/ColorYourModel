import unittest
from unittest.mock import Mock, patch

import numpy as np

from figure_terminals import adjudicate, read_shapes, _tile, _traced_cut


class TerminalTest(unittest.TestCase):
    def test_shape_requires_different_landmarks_and_rotations(self):
        def read(feature, view, kind='hand'):
            row = dict(id='T1', kind=kind, observations=[
                dict(feature='thumb', view=1, detail='opposed projection'),
                dict(feature=feature, view=view, detail='folded block')])
            return read_shapes(dict(patches=[row]), {'T1': 'k'})['k']

        self.assertEqual(read('fingers', 2), 'hand')
        for feature, view in [('thumb', 5), ('sole', 5), ('fingers', 1), ('knuckles', 9),
                              ('knuckles', True), ('other', 3), ([], 4)]:
            self.assertEqual(read(feature, view), 'unknown')
        self.assertEqual(read('fingers', 2, 'foot'), 'unknown')

    def test_duplicate_or_unknown_sheet_invalidates_batch(self):
        for rows in [[dict(id='T1')]*2, [dict(id='T2'), dict(id='T3')], [None, None]]:
            self.assertEqual(read_shapes(dict(patches=rows), {'T1': 'a', 'T2': 'b'}), {})

    def setUp(self):
        self.v = np.array([[x+i, 0., j] for x in (0, 4, 8, 12)
                           for i, j in ((0, 0), (1, 0), (0, 1))])
        self.f = np.arange(12).reshape(-1, 3)
        self.tips = {k: np.arange(4) == i for i, k in enumerate('xabc')}
        self.origins = {}
        self.ev = dict(inputs=dict(locate='current'), expected=dict(joint='ankle'), geometry=True,
                       review=dict(shapeDecision='keep'), voters=['AB', 'AC', 'BC'])
        self.records = {k: dict(observation=dict(evidence=self.ev)) for k in 'xabcd'}
        self.entry = dict(status='review', kind=None, reason='opposite torso attachment',
                          node='proximal', distal='distal')
        self.decisions = {'x': self.entry}
        self.routes, self.reports = {}, {}
        for i, k in enumerate('xabc'):
            if k != 'x':
                self.decisions[k] = dict(kind='arm' if k == 'c' else 'leg', status='retained',
                                         terminalCorroborated=True, local=dict(joint='ankle'))
            self.routes[k] = dict(kind='arm' if k in 'xc' else 'leg', path=[i],
                                  radius=1., center=[4.*i, 0., 0.])
            self.reports[k] = dict(kind='leg', terminal='foot', status='uncertain',
                                   observations=[dict(root='unknown', middle='unknown')],
                                   segments=['terminal'], relations={
                                       t: dict(status='different') for t in 'xabc' if t != k})

    def check(self, shape='hand', prior=True):
        with patch('figure_terminals._traced_cut', return_value={'joint': 'wrist'} if prior else None), \
                patch('figure_terminals.compare', return_value={'x': shape}) as compare:
            adjudicate(None, None, self.v, self.f, self.tips, {'x': ~self.tips['x']}, self.records,
                       self.decisions, self.reports, self.routes, self.origins, None)
        return compare.call_count

    def test_selects_distal_node_as_anatomy_without_relabeling_local_cut(self):
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.entry['body'], 'hand')
        self.assertEqual(self.entry['status'], 'anatomy')
        self.assertEqual(self.entry['selectedNode'], 'distal')
        self.assertEqual(self.entry['node'], 'proximal')
        self.assertTrue(self.entry['boundaryReview'])
        self.assertIsNone(self.entry['surface'])

    def test_trace_and_shape_are_both_required(self):
        self.assertEqual(self.check(prior=False), 0)
        for shape in ('unknown', 'foot', 'mixed', 'other'):
            self.check(shape)
            self.assertEqual(self.entry['status'], 'review')

    def test_unresolved_route_requires_whole_body_corroboration(self):
        self.routes['x']['kind'] = None
        self.assertEqual(self.check(), 0)
        self.reports['x'].update(kind='arm', terminal='hand')
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.entry['kind'], 'arm')

    def test_root_conflict_duplicate_or_missing_anchors_skip_request(self):
        self.reports['x']['observations'][0]['middle'] = 'knee'
        self.assertEqual(self.check(), 0)
        self.reports['x']['observations'][0]['middle'] = 'unknown'
        self.reports['x']['relations']['c']['status'] = 'same'
        self.assertEqual(self.check(), 0)
        self.reports['x']['relations']['c']['status'] = 'different'
        self.routes['a']['path'] = [0]
        self.assertEqual(self.check(), 0)
        self.routes['a']['path'] = [1]
        self.decisions['a']['terminalCorroborated'] = False
        self.assertEqual(self.check(), 0)

    def test_partial_separation_needs_current_root_route_and_shape(self):
        self.reports['x']['relations']['a'].update(status='unknown', partialDifferent=True)
        self.assertEqual(self.check(), 0)
        self.entry.update(reason='origin requires independent corroboration',
                          local=dict(suggestion='hand'))
        self.ev.update(expected=dict(joint='wrist'), branch=dict(kind='arm'), voters=['AB', 'AC'])
        self.reports['x'].update(kind='arm', terminal='hand')
        self.assertEqual(self.check(), 0)
        self.origins['x'] = dict(roots=3, root='shoulder')
        self.routes['x']['kind'] = None
        self.assertEqual(self.check(), 0)
        self.routes['x']['kind'] = 'arm'
        self.assertEqual(self.check('unknown'), 1)
        self.assertEqual(self.entry['status'], 'review')
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.entry['status'], 'anatomy')

    def disputed_tip(self):
        self.entry.update(reason='contradictory whole-body observations',
                          local=dict(status='review', suggestion='hand', jointCandidate='wrist'))
        self.ev.update(expected=dict(joint='wrist'), branch=dict(kind='arm'), voters=['AC', 'BC'])
        self.origins['x'] = dict(roots=3, root='shoulder')
        self.reports['x']['observations'][0].update(kind='leg', terminal='foot', segments=['terminal'])

    def test_only_terminal_disputed_requires_independent_shape(self):
        self.disputed_tip()
        self.routes['x']['kind'] = None
        self.assertEqual(self.check('foot', prior=False), 1)
        self.assertEqual(self.entry['status'], 'review')
        self.assertEqual(self.check(prior=False), 1)
        self.assertEqual(self.entry['body'], 'hand')
        self.assertTrue(self.entry['boundaryReview'])
        self.assertFalse(self.entry['terminalCorroborated'])

    def test_uncertain_terminal_cannot_override_attachment_or_weak_evidence(self):
        self.disputed_tip()
        report = self.reports['x']
        for obj, field, value in [
            (report['observations'][0], 'segments', ['middle', 'terminal']),
            (report, 'status', 'supported'), (report['observations'][0], 'middle', 'knee'),
            (report['observations'][0], 'root', 'hip'), (self.routes['x'], 'kind', 'leg'),
            (self.origins['x'], 'roots', 2), (self.ev, 'voters', ['AC']),
            (self.ev['branch'], 'kind', 'leg'), (self.entry['local'], 'jointCandidate', 'ankle'),
            (report['relations']['a'], 'status', 'unknown'),
        ]:
            with self.subTest(field=field, value=value), patch.dict(obj, {field: value}):
                self.assertEqual(self.check(), 0)
                self.assertEqual(self.entry['status'], 'review')

    def test_recovered_tip_may_not_claim_an_occupied_pose_branch(self):
        self.disputed_tip()
        self.ev['inputs']['poseFit'] = 'same-pose'
        self.ev['branch'].update(index=0, sources={'A': 1})
        self.check()
        self.assertEqual(self.entry['status'], 'review')

    def test_overlapping_claims_and_full_slots_never_promote(self):
        self.tips['c'] = self.tips['x']
        self.check()
        self.assertEqual(self.entry['status'], 'review')
        self.tips['c'] = np.arange(4) == 3
        self.reports['d'] = self.reports['c']
        self.decisions['d'] = dict(kind='arm', status='retained')
        self.check()
        self.assertEqual(self.entry['status'], 'review')

    def test_trace_must_use_another_localization_and_both_sides(self):
        scene = Mock()
        old = dict(id='old', proposal=dict(body='hand'), inputs=dict(locate='old'),
                   geometry=True, expected=dict(joint='wrist'), origin=dict(root='shoulder', roots=3),
                   decision=dict(status='review', suggestion='hand', jointCandidate='wrist'))
        scene.split_history.return_value = [('prior', [old])]
        scene.face_indices.return_value = np.array([0])

        def trace():
            return _traced_cut(scene, '23', self.v, self.f, self.tips['x'], ~self.tips['x'], self.ev)

        self.assertIsNotNone(trace())
        old['inputs']['locate'] = 'current'
        self.assertIsNone(trace())
        old['inputs']['locate'] = 'old'
        scene.face_indices.return_value = np.array([0, 1])
        self.assertIsNone(trace())

    def test_paired_rendering_keeps_footprint_and_excludes_context_in_isolation(self):
        v = np.array([[0., 0, 0], [1., 0, 0], [0., 0, 1], [1., 0, 1]])
        f = np.array([[0, 1, 2], [2, 1, 3]])
        left, right = map(np.asarray, _tile(v, f, np.array([True, False]), (0, 0), 96))
        patch = left[:, :, 2] > left[:, :, 0]
        self.assertTrue(patch.any())
        self.assertTrue(np.array_equal(left[patch], right[patch]))
        self.assertTrue((left[~patch] != right[~patch]).any())
