import unittest
from unittest.mock import Mock, patch

import numpy as np

from figure_attachment import _aligned, _eligible, read_chain, review_attachments, trace


def answer():
    return dict(observations=[dict(view=v, route='continuous', root='shoulder',
                                   middle='elbow', joint='wrist', detail='visible sleeve')
                              for v in 'ABC'])


class AttachmentTest(unittest.TestCase):
    def setUp(self):
        self.ev = dict(expected=dict(joint='ankle'), geometry=True, review=dict(shapeDecision='keep'),
                       voters=['AB', 'BC', 'AC'], inputs={})
        self.records = {'1': dict(observation=dict(evidence=self.ev))}
        self.entry = dict(status='review', reason='opposite torso attachment', kind=None,
                          local=dict(status='review'), node='leg', distal='other half')
        self.decisions = {'1': self.entry, '2': dict(status='retained', kind='leg',
                           terminalCorroborated=True, local=dict(joint='ankle'))}
        self.routes = {'1': dict(kind='arm', center=[0., 0., 0.], radius=1., path=[0, 1, 2]),
                       '2': dict(kind='leg', center=[5., 0., 0.], radius=1., path=[3, 4, 5])}
        self.report = dict(status='uncertain', kind='arm', terminal='hand', segments=['terminal'],
                           observations=[dict(root='unknown', middle='unknown', segments=['terminal'])],
                           relations={'2': dict(status='different')})
        self.inputs = (self.records, self.decisions, {'1': self.report}, self.routes, {})

    def test_two_views_needed_and_objections_veto_even_one_landmark(self):
        for change in [dict(root='hip'), dict(joint='ankle'), dict(middle='knee'),
                       dict(route='crossing'), dict(detail=''), dict(view='A'), dict(view=[])]:
            with self.subTest(change=change):
                row = answer()
                row['observations'][2].update(change)
                self.assertIsNone(read_chain(row))
        row = answer()
        row['observations'][2].update(route='unknown', root='unknown')
        self.assertEqual(read_chain(row), dict(kind='arm', views=['A', 'B']))
        row['observations'][1].update(middle='unknown')
        self.assertIsNone(read_chain(row))

    def test_no_request_for_veto_overlap_or_weak_cut(self):
        for row, changes in [(self.ev, dict(geometry=False)), (self.ev, dict(voters=['AB', 'AC'])),
                             (self.ev, dict(historyChoice=True)), (self.ev, dict(contact=True)),
                             (self.ev['review'], dict(shapeDecision='review')),
                             (self.report, dict(status='conflict')), (self.report, dict(kind='leg')),
                             (self.report['relations']['2'], dict(status='same')),
                             (self.routes['2'], dict(path=[0, 2])),
                             (self.report['observations'][0], dict(root='hip'))]:
            with self.subTest(changes=changes), patch.dict(row, changes):
                self.assertIsNone(_eligible('1', *self.inputs))

    def test_direct_dispute_requires_current_branch_and_full_origin(self):
        self.entry.update(reason='contradictory whole-body observations',
                          local=dict(suggestion='hand', jointCandidate='wrist'))
        self.ev.update(expected=dict(joint='wrist'), branch=dict(kind='arm'), voters=['AC', 'BC'])
        self.report.update(kind='leg', terminal='foot')
        self.inputs[-1]['1'] = dict(root='shoulder', roots=3, joints=1)
        self.assertIsNone(_eligible('1', *self.inputs))
        self.inputs[-1]['1']['joints'] = 3
        self.assertEqual(_eligible('1', *self.inputs)['kind'], 'arm')

    def test_only_independently_verified_distal_node_can_be_selected(self):
        v = np.eye(3)
        f = np.array([[0, 1, 2]])
        tips = {'1': np.array([True])}
        with patch('figure_attachment._scope'), patch('figure_attachment.trace') as trace, \
                patch('figure_attachment.compare') as compare:
            def run(checks):
                review_attachments(None, v, f, tips, *self.inputs, checks, None)

            run({'1': dict(shape='foot')})
            trace.assert_not_called()
            trace.return_value = None
            run({})
            compare.assert_not_called()
            trace.return_value = answer()
            compare.return_value = {'1': 'foot'}
            run({})
            self.assertEqual(self.entry['status'], 'review')
            compare.return_value = {'1': 'hand'}
            run({})
        self.assertEqual(self.entry['node'], 'leg')
        self.assertEqual(self.entry['selectedNode'], 'other half')
        self.assertEqual(self.entry['body'], 'hand')
        self.assertIsNone(self.entry['surface'])
        self.assertTrue(self.entry['boundaryReview'])

    def test_bad_contact_skips_inference_but_replay_errors_propagate(self):
        args, infer = Mock(), Mock()
        with patch('figure_corridor.render_corridor', side_effect=ValueError('ambiguous')):
            self.assertIsNone(trace(args, None, None, None, [], infer))
        infer.assert_not_called()
        infer.side_effect = ValueError('Evidence changed')
        with patch('figure_corridor.render_corridor', return_value=['A', 'B', 'C']):
            with self.assertRaisesRegex(ValueError, 'Evidence changed'):
                trace(args, None, None, None, [], infer)

    def test_alignment_is_rigid(self):
        v = np.array([[1., 2., 3.], [4., 0., 1.], [-2., 1., 4.]])
        aligned = _aligned(v, [0, 1, 2])
        np.testing.assert_allclose(aligned[2, 1:], 0, atol=1e-12)
        np.testing.assert_allclose(np.linalg.norm(aligned, axis=1), np.linalg.norm(v-v[0], axis=1))
