import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from figure_graph import FigureGraph
from figure_routes import root_paths, separate
from review_figure_limbs import choose, collect, focus_contacts, repeated_cut, unseen_contacts


class JointPassTest(unittest.TestCase):
    def setUp(self):
        self.records, self.reports, self.routes = {}, {}, {}
        for index, key in enumerate(('a', 'b', 'c')):
            decision = dict(status='preview', body='leg', joint='ankle')
            evidence = dict(expected=dict(joint='ankle'), review=dict(shapeDecision='keep'),
                            decision=decision, geometry=True, inputs=dict(pose='pose', poseFit='joint fit'))
            self.records[key] = dict(observation=dict(evidence=evidence), node=key, distal=key)
            self.reports[key] = dict(kind='leg', terminal='foot', segments=['terminal'],
                                     status='uncertain', observations=[1, 2], relations={t: dict(status='different',
                                     observations=[1, 2]) for t in 'abc' if t != key})
            self.routes[key] = dict(kind='leg', path=[index], center=[index*3., 0, 0], radius=1.)
        self.origins = {}

    def decide(self):
        return choose(self.records, self.reports, self.routes, self.origins)

    def propose_hand(self):
        ev = self.records['c']['observation']['evidence']
        ev.update(branch=dict(kind='arm', index=0, views='AB', sources={'A': 0, 'B': 0}), expected=dict(joint='wrist'),
                  decision=dict(status='review', suggestion='hand', jointCandidate='wrist'))
        self.origins['c'] = dict(root='shoulder', roots=3)
        self.reports['c'].update(kind='arm', terminal='hand')
        self.routes['c']['kind'] = 'arm'

    def test_open_contact_requires_whole_body_and_never_certifies_material(self):
        self.propose_hand()
        ev = self.records['c']['observation']['evidence']
        ev.update(contact=dict(contact=True), decision=dict(status='anatomy', body='hand', joint=None))
        outcome = self.decide()['c']
        self.assertEqual(outcome['status'], 'anatomy')
        self.assertIsNone(outcome['surface'])
        self.assertTrue(outcome['boundaryReview'])
        self.reports['c']['terminal'] = 'unknown'
        self.assertEqual(self.decide()['c']['status'], 'review')
        self.reports['c']['terminal'] = 'hand'
        self.routes['c']['kind'] = 'leg'
        self.assertEqual(self.decide()['c']['status'], 'review')

    def test_only_complete_unanimous_abstentions_trigger_another_view(self):
        decisions = {'x': dict(reason='unconfirmed open contact')}
        relation = dict(status='unknown', observations=[1]*4)
        report = dict(status='uncertain', observations=[dict(kind='unknown') for _ in range(4)],
                      relations={'y': relation})
        self.assertEqual(list(unseen_contacts(decisions, {'x': report})), ['x'])
        for obj, field, value in [(relation, 'status', 'same'), (relation, 'observations', []),
                                  (report, 'observations', []), (report, 'status', 'conflict'),
                                  (report['observations'][0], 'kind', 'leg')]:
            with patch.dict(obj, {field: value}):
                self.assertEqual(list(unseen_contacts(decisions, {'x': report})), [])

    def test_focus_keeps_original_pair_evidence_and_rejects_mixed_segments(self):
        report = dict(status='uncertain', kind='arm', terminal='hand', segments=['terminal'], relations={})
        original = {'x': dict(kind='unknown', relations={'y': dict(status='different')})}
        args = MagicMock(replay=None)
        with patch('review_figure_limbs.review', return_value={'x': report}):
            def attempt():
                return focus_contacts(args, None, None, 0, 0, {'x': 1, 'y': 3}, {'x': 2}, ['x'], original)[1]
            self.assertEqual(attempt()['x']['kind'], 'arm')
            self.assertEqual(attempt()['x']['relations'], original['x']['relations'])
            self.assertEqual(original['x']['kind'], 'unknown')
            with patch.dict(original['x']['relations']['y'], status='unknown'), \
                    patch('figure_terminals._distinct', return_value=False):
                self.assertEqual(attempt(), original)
            report['segments'].append('middle')
            self.assertEqual(attempt(), original)

    def test_repeated_cut_requires_two_supported_localizations(self):
        ev = self.records['a']['observation']['evidence']
        ev.update(proposal=dict(body='leg'), voters=['AB', 'AC', 'BC'], inputs=dict(locate='one'))
        ev['expected']['neighbor'] = 'foot'
        ev['review'].update(body='leg', joint='ankle', neighbor='foot')
        old = dict(ev, inputs=dict(locate='two'))
        self.assertTrue(repeated_cut(ev, [old]))
        for bad in (ev, dict(old, historyChoice='prior'), dict(old, voters=['AB']),
                    dict(old, geometry=False), dict(old, decision=dict(status='review'))):
            self.assertFalse(repeated_cut(ev, [bad]))

    def test_mixed_extent_only_keeps_repeated_anatomy_and_cannot_anchor(self):
        self.propose_hand()
        report = self.reports['a']
        report.update(status='supported', segments=['middle', 'terminal'])
        self.assertEqual(self.decide()['a']['status'], 'review')
        self.records['a']['repeated'] = True
        result = self.decide()
        self.assertEqual(result['a']['status'], 'anatomy')
        self.assertTrue(result['a']['boundaryReview'])
        self.assertFalse(result['a']['terminalCorroborated'])
        self.assertEqual(result['c']['status'], 'review')
        for route in (None, 'arm'):
            self.routes['a']['kind'] = route
            self.assertEqual(self.decide()['a']['status'], 'review')
        self.routes['a']['kind'] = 'leg'
        report['status'] = 'conflict'
        self.assertEqual(self.decide()['a']['status'], 'review')

    def test_three_claims_abstain_on_tie_without_forcing_a_hand(self):
        self.assertEqual({d['status'] for d in self.decide().values()}, {'review'})
        self.routes['c']['kind'] = None
        result = self.decide()
        self.assertEqual([result[k]['status'] for k in 'abc'], ['retained', 'retained', 'review'])
        self.assertIsNone(result['c']['kind'])

    def test_opposite_path_vetoes_even_unanimous_local_votes(self):
        self.routes['c']['kind'] = 'arm'
        result = self.decide()
        self.assertEqual(result['c']['reason'], 'opposite torso attachment')
        self.assertIsNone(result['c']['kind'])

    def test_confirmed_origin_and_distinct_anchors_allow_anatomy_only(self):
        self.propose_hand()
        decision = self.decide()['c']
        self.assertEqual(decision['status'], 'anatomy')
        self.assertEqual(decision['body'], 'hand')
        self.assertEqual(decision['selectedNode'], self.records['c']['distal'])
        self.routes['b']['path'].append(0)
        self.assertFalse(separate(self.routes['a'], self.routes['b']))
        self.assertEqual(self.decide()['c']['status'], 'review')
        self.routes['b']['path'] = [1]
        self.routes['b']['radius'] = 2.
        self.assertEqual(self.decide()['c']['status'], 'review')

    def test_no_promotion_with_hidden_conflicting_or_proximal_only_votes(self):
        self.propose_hand()
        self.reports['c'].update(kind='leg', terminal='foot')
        self.assertEqual(self.decide()['c']['status'], 'review')
        self.reports['c'].update(kind='unknown', terminal='unknown', segments=[])
        self.assertEqual(self.decide()['c']['status'], 'review')
        self.propose_hand()
        self.reports['c']['segments'] = ['middle']
        self.assertEqual(self.decide()['c']['status'], 'review')
        self.reports['c']['segments'] = ['terminal']
        self.reports['a']['relations']['b'].update(status='unknown', observations=[])
        self.assertEqual(self.decide()['c']['status'], 'review')

    def test_shared_camera_measurement_cannot_support_distinct_branches(self):
        self.propose_hand()
        for i, key in enumerate('ab'):
            self.records[key]['observation']['evidence']['branch'] = dict(
                kind='leg', index=i+2, views='AB', sources={'A': 3, 'B': i+2})
        self.assertEqual({d['status'] for d in self.decide().values()}, {'review'})

    def test_index_alone_is_not_an_identity_across_reconstructions(self):
        self.propose_hand()
        for key in 'ab':
            evidence = self.records[key]['observation']['evidence']
            evidence['inputs']['poseFit'] = key
            evidence['branch'] = dict(kind='leg', index=3, sources={'A': 3, 'B': 3})
        self.assertEqual(self.decide()['a']['status'], 'retained')
        self.reports['a']['observations'] = []
        self.assertEqual(self.decide()['a']['status'], 'review')
        self.assertEqual(self.decide()['c']['status'], 'review')

    def test_graph_masks_use_distal_half_and_do_not_assign_controls(self):
        v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [2, 1, 0]])
        f = np.array([[0, 1, 2], [1, 3, 2], [1, 4, 3]])
        labels = np.array([4, 4, 8])
        scene = FigureGraph(v, f, labels)
        evidence = dict(id='x', expected=dict(joint='ankle'), proposal=dict(body='leg'))
        scene.observe(4, np.array([True, False, False]),
                      dict(neighbors=[]), evidence)
        tips, proximal, records = collect(scene, labels, [8])
        self.assertEqual(tips['4'].tolist(), [False, True, False])
        self.assertEqual(proximal['4'].tolist(), [True, False, False])
        self.assertEqual(set(records), {'4'})
        with self.assertRaises(ValueError):
            collect(scene, labels, [4])

    def test_neighbor_only_completes_context_across_dominant_shared_edges(self):
        from review_figure_limbs import visual_context
        v = np.array([[0., 0, 0], [4, 0, 0], [0, 1, 0], [0, -1, 0], [-1, 0, 0]])
        f = np.array([[0, 1, 2], [1, 0, 3], [0, 2, 4]])
        labels = np.array([1, 2, 1])
        tips = {'1': np.array([True, False, False])}
        upstream = {'1': np.array([False, False, True])}
        context = visual_context(v, f, labels, tips, upstream)
        self.assertEqual(context['1'].tolist(), [False, True, True])
        self.assertEqual(upstream['1'].tolist(), [False, False, True])
        v[1, 0] = 1
        self.assertEqual(visual_context(v, f, labels, tips, upstream)['1'].tolist(),
                         [False, False, True])

    def test_routes_start_at_real_seam_and_follow_proximal_surface(self):
        # Narrow strip extends from the hip past the shoulder into a hand.
        v = np.array([[x, y, 0.] for x in range(18) for y in (0, .1)])
        f = np.array([t for a in range(0, 34, 2) for t in
                      [(a, a+2, a+1), (a+1, a+2, a+3)]])
        trunk = [[9., 0, 0], [1., 0, 0]]
        tip = np.arange(len(f)) >= 30
        upper = (np.arange(len(f)) >= 24) & ~tip
        paths = root_paths(v, f, trunk, {1: tip}, {1: upper})
        self.assertEqual(paths[1]['kind'], 'arm')
        self.assertIn(paths[1]['path'][0], (30, 31))
        # A lone shared vertex or an immediate jump into an unrelated limb
        # is insufficient even if the torso is reachable.
        self.assertFalse(root_paths(v, f, trunk, {1: tip}, {1: np.arange(len(f)) == 27}))
        self.assertFalse(root_paths(v, f, trunk, {1: tip}, {1: np.arange(len(f)) == 29}))
        self.assertFalse(root_paths(v, f, None, {1: tip}, {1: upper}))

    def test_missing_shoulder_can_only_challenge_a_knee_route(self):
        v = np.array([[x, y, 0.] for x in range(18) for y in (0, .1)])
        f = np.array([t for a in range(0, 34, 2) for t in
                      [(a, a+2, a+1), (a+1, a+2, a+3)]])
        tip = np.arange(len(f)) >= 30
        upper = (np.arange(len(f)) >= 24) & ~tip

        def paths(shoulder, hip, check=True):
            return root_paths(v, f, [shoulder, hip], {1: tip}, {1: upper}, check_leg=check)

        # Shoulder is 4 units off the surface, at 4/sqrt(65) of the spine.
        shoulder, hip = [2., -4., 0.], [9., 0., 0.]
        self.assertFalse(paths(shoulder, hip, False))
        self.assertEqual(paths(shoulder, hip)[1]['kind'], 'leg')
        self.assertFalse(paths([9., -4., 0.], [2., 0., 0.]))
        self.assertFalse(paths(hip, shoulder))
        self.assertFalse(paths([2., -5., 0.], hip))

    def test_only_losing_shortcut_can_be_checked_at_the_winning_seam_vertex(self):
        # Vertices 0 and 1 share a wrist seam. The shortest opposing
        # path at 1 immediately jumps to a different surface via 5.
        v = np.array([[x, 0., 0.] for x in range(7)])
        f = np.array([[0, 1, 2], [1, 0, 3], [0, 4, 3], [1, 5, 6]])
        tip = np.array([True, False, False, False])
        proximal = np.array([False, True, True, False])

        def compare(shortcut, alternate):
            arm = (np.array([1., 2., 0, 0, 0, 0, 0]), np.array([3, 3, -1, 4, -1, -1, -1]), None)
            leg = (np.array([6., shortcut, 0, 0, 0, 0, 0]), np.array([alternate, 5, -1, 4, -1, 6, -1]), None)
            with patch('figure_routes.dijkstra', side_effect=[arm, leg]):
                return root_paths(v, f, [[0., 0, 0], [6., 0, 0]], {1: tip}, {1: proximal})

        result = compare(4., 3)[1]
        self.assertEqual(result['kind'], 'arm')
        self.assertEqual(result['path'], [0, 3, 4])
        self.assertEqual(result['margin'], .5)  # Do not inflate it using the longer alternate.
        self.assertFalse(compare(.5, 3))  # The winning path itself jumps.
        self.assertFalse(compare(4., 5))  # Both opposing paths jump.
        self.assertFalse(compare(2., 3))  # Raw distances were ambiguous.

    def test_nonlimb_is_not_a_second_leg(self):
        from figure_constellation import _relation, VIEWS
        pixels = {view: {'a': 500, 'b': 500} for view in VIEWS}
        rows = [dict(view=view, relation='different', detail='leg vs prop') for view in VIEWS]
        result = _relation(rows, pixels, ('a', 'b'), {'a': dict(kind='leg'), 'b': dict(kind='other')})
        self.assertEqual(result['status'], 'not_applicable')
