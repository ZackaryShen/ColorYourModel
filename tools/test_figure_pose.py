import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from figure_atlas import consensus
from figure_pose import cameras, is_rectilinear_insert, match_branch, origin_support, reconstruct, trace_surface
from figure_reasoning import reconcile
from refine_geometry import frame


class RectilinearInsertTest(unittest.TestCase):
    def test_open_box_stays_rectilinear_after_rotation_and_subdivision(self):
        vertices = np.array([[0., 0, 0], [3, 0, 0], [3, 4, 0], [0, 4, 0],
                             [0, 0, 5], [3, 0, 5], [3, 4, 5], [0, 4, 5]])
        faces = np.array([[0, 1, 2], [0, 2, 3],
                          [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
                          [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])
        self.assertTrue(is_rectilinear_insert(vertices, faces, np.ones(len(faces), bool)))

        # Concentrate the extra triangles on just one plane.
        triangles = vertices[faces[:2]]
        for _ in range(4):
            a, b, c = triangles.transpose(1, 0, 2)
            ab, bc, ca = (a+b)/2, (b+c)/2, (c+a)/2
            triangles = np.concatenate([np.stack(corners, axis=1) for corners in
                                        ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])
        triangles = np.concatenate((triangles, vertices[faces[2:]],
                                    vertices[[[4, 5, 6], [4, 6, 7]]]))
        rotation, _ = np.linalg.qr([[3., 2, -1], [1, -3, 2], [3, 4, 5]])
        vertices = triangles.reshape(-1, 3) @ rotation * .02 + [1., -2, 5]
        faces = np.arange(len(vertices)).reshape(-1, 3)
        # The actual parent excludes the two top-cap faces.
        self.assertTrue(is_rectilinear_insert(vertices, faces, np.arange(len(faces)) < len(faces)-2))

    def test_unanimous_hand_claim_cannot_publish_a_box(self):
        from repartition_figure import vote_atlas
        vertices = np.array([[0., 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
        faces = np.array([[0, 1, 2], [0, 2, 3], [0, 1, 3]])
        with tempfile.TemporaryDirectory() as directory:
            args = SimpleNamespace(output=Path(directory), prepare=False, reobserve=True)
            (args.output/'alignment.json').write_text('{"terminal":{"body":"hand"}}')
            with patch('figure_atlas.locate_patches', return_value=None):
                result = vote_atlas(args, vertices, faces, np.ones(3, bool), 0, 0)
        self.assertEqual(result['status'], 'review')
        self.assertNotIn('terminal', result)

    def test_flat_and_capped_cylinder_are_not_rectilinear(self):
        size = 24
        angle = np.arange(size) * 2*np.pi / size
        ring = np.column_stack((np.cos(angle), np.sin(angle), np.zeros(size)))
        vertices = np.vstack((ring, ring + [0, 0, 2], [0, 0, 0], [0, 0, 2]))
        i = np.arange(size)
        j = (i + 1) % size
        bottom = np.column_stack((i, j, np.full(size, 2*size)))
        cylinder = np.vstack((bottom, bottom + [size, size, 1],
                             np.column_stack((i, j, j+size)),
                             np.column_stack((i, j+size, i+size))))
        self.assertFalse(is_rectilinear_insert(vertices, cylinder, np.arange(len(cylinder)) < size))
        self.assertFalse(is_rectilinear_insert(vertices, cylinder, np.ones(len(cylinder), bool)))
        self.assertFalse(is_rectilinear_insert(vertices, cylinder, np.zeros(len(cylinder), bool)))


class PoseTest(unittest.TestCase):
    def setUp(self):
        # A bent arm reaching below the hips. Its extremity remains a hand
        # after inversion, even if an unrelated surface is nearby.
        self.angles = [(0, 12), (-67, 0), (84, 15), (152, 30)]
        self.limb = np.array([[1., 0, 7], [3, 0, 5], [3, 0, 1], [3, 0, 0]])
        self.spine = np.array([[0., 0, 7], [0, 0, 3]])
        points = np.vstack([np.linspace(a, b, 20, endpoint=False)
                            for a, b in zip(self.limb, self.limb[1:])] + [self.limb[-1:]])
        self.v = np.repeat(points, 2, axis=0)
        self.v[1::2, 1] += .2
        self.v = np.vstack((self.v, self.spine, [-1, 0, 8]))
        self.f = np.array([[i, i+1, i+2] for i in range(120)])
        self.parent = np.arange(len(self.f)) >= 60

    def estimate(self, rotation, outlier=None):
        v = self.v @ rotation
        views, trunk = {}, {}
        for key, (m, b) in cameras(v, self.angles).items():
            views[key] = (self.limb @ rotation @ m.T + b).tolist()
            trunk[key] = (self.spine @ rotation @ m.T + b).tolist()
        if outlier:
            views[outlier] = [[2, 3]]*4
        reply = dict(figure=True, trunk=trunk, limbs=[dict(kind='arm', views=views)])
        return reconstruct(v, self.angles, reply)

    def test_balanced_roots_reduce_anchor_drift_without_an_upright_axis(self):
        rotation = np.array([[0, 1, 0], [0, 0, -1], [-1, 0, 0]])
        right = self.limb * [-1, 1, 1]
        vertices = np.vstack((self.v, self.v * [-1, 1, 1])) @ rotation
        expected = self.spine @ rotation
        shifted = (self.spine + [0, .4, .2]) @ rotation
        trunk, left_views, right_views = {}, {}, {}
        for view, (matrix, offset) in cameras(vertices, self.angles).items():
            trunk[view] = (shifted @ matrix.T + offset).tolist()
            a = (self.limb @ rotation @ matrix.T + offset).tolist()
            b = (right @ rotation @ matrix.T + offset).tolist()
            left_views[view], right_views[view] = (b, a) if view in 'BD' else (a, b)
        # A bad root in one view doesn't cause a large shift.
        right_views['D'][0] = [2, 3]
        # Elbows and tips can be hidden while proximal evidence is present.
        right_views['A'][1:] = [None, None, None]
        arms = [dict(kind='arm', views=row) for row in (left_views, right_views)]
        reply = dict(figure=True, trunk=trunk, limbs=arms)

        baseline = np.asarray(reconstruct(vertices, self.angles, dict(reply, limbs=arms[:1]))['trunk'])
        refined = np.asarray(reconstruct(vertices, self.angles, reply)['trunk'])
        self.assertLess(np.linalg.norm(refined[0] - expected[0]),
                        .85*np.linalg.norm(baseline[0] - expected[0]))
        np.testing.assert_allclose(refined[1], baseline[1])

    def test_duplicate_roots_cannot_pull_the_center_toward_one_limb(self):
        vertices = np.vstack((self.v, self.v * [-1, 1, 1]))
        trunk, views = {}, {}
        for view, (matrix, offset) in cameras(vertices, self.angles).items():
            trunk[view] = (self.spine @ matrix.T + offset).tolist()
            views[view] = (self.limb @ matrix.T + offset).tolist()
        arm = dict(kind='arm', views=views)
        reply = dict(figure=True, trunk=trunk, limbs=[arm, arm])
        np.testing.assert_allclose(reconstruct(vertices, self.angles, reply)['trunk'],
                                   self.spine, atol=1e-8)

    def test_core_needs_visible_roots_and_cannot_reassign_a_branch(self):
        trunk, views = {}, {}
        for view, (matrix, offset) in cameras(self.v, self.angles).items():
            trunk[view] = (self.spine @ matrix.T + offset).tolist()
            views[view] = (self.limb @ matrix.T + offset).tolist()
        leg = dict(kind='leg', views={'A': views['A']})
        reply = dict(figure=True, trunk=trunk, limbs=[dict(kind='arm', views=views), leg])
        with patch('figure_pose.torso_core', return_value=self.spine[::-1]) as core:
            baseline = reconstruct(self.v, self.angles, reply)
            core.assert_not_called()
            leg['views']['B'] = views['B']
            result = reconstruct(self.v, self.angles, reply)
            core.assert_called_once()
        self.assertTrue(baseline['branches'])
        self.assertEqual(result['branches'], baseline['branches'])
        np.testing.assert_allclose(result['trunk'], self.spine[::-1])

    def test_camera_maps_agree_with_raster(self):
        for (matrix, shift), angle in zip(cameras(self.v, self.angles).values(), self.angles):
            np.testing.assert_allclose(self.v @ matrix.T + shift, frame(self.v, *angle, 1000)[:, :2])

    def test_low_hand_and_inversion_with_one_bad_view(self):
        for rot in (np.eye(3), np.diag([1, -1, -1])):
            model = self.estimate(rot, 'B')
            match = match_branch(self.v @ rot, self.f, self.parent, model)
            self.assertEqual(match['kind'], 'arm')
            self.assertNotIn('B', match['views'])
            np.testing.assert_allclose(match['points'], self.limb @ rot, atol=1e-8)
            self.assertIn(match['path'][0], self.f[self.parent])

    def test_reject_disconnected_or_ambiguous_paths(self):
        s = self.estimate(np.eye(3))
        branch = s['branches'][0]
        gap = np.arange(len(self.f)) != 42
        gap[43] = False
        self.assertIsNone(trace_surface(self.v, self.f[gap], self.parent[gap], branch['fits'][0]))
        s['branches'].append(dict(branch, kind='leg'))
        self.assertIsNone(match_branch(self.v, self.f, self.parent, s))

    def test_competing_parent_requires_a_connected_path_for_both_kinds(self):
        skeleton = self.estimate(np.eye(3))
        skeleton['branches'].append(dict(skeleton['branches'][0], kind='leg'))
        with patch('figure_pose.trace_surface',
                   side_effect=lambda v, f, parent, fit: [60, 0] if fit['kind'] == 'arm' else None):
            match = match_branch(self.v, self.f, self.parent, skeleton)
        self.assertEqual(match['kind'], 'arm')
        self.assertEqual(match['path'], [60, 0])

    def test_no_anatomy_from_an_object_bust_or_single_view(self):
        for row in [dict(figure=False), dict(figure=True, limbs=[]),
                    dict(figure=True, limbs=[{}], trunk={'A': [[1, 2], [3, 4]]}),
                    dict(figure=True, limbs=[{}], trunk={'A': [None, False], 'B': [[3, 4], [5, 6]]})]:
            self.assertEqual(reconstruct(self.v, self.angles, row)['branches'], [])

    def compete_arms(self, swap=(), duplicate=False, split=False):
        mirrored = self.limb * [-1, 1, 1]
        mesh = np.vstack((self.v, self.v * [-1, 1, 1]))
        rows = [{}, {}]
        trunk = {}
        for view, (m, b) in cameras(mesh, self.angles).items():
            arms = [self.limb, self.limb if duplicate else mirrored]
            if view in swap:
                arms.reverse()
            trunk[view] = (self.spine @ m.T+b).tolist()
            for i, arm in enumerate(arms):
                rows[i][view] = (arm @ m.T+b).tolist()
        if split:
            rows = [rows[0]]
        reply = dict(figure=True, trunk=trunk,
                     limbs=[dict(kind='arm', views=row) for row in rows])
        return reconstruct(mesh, self.angles, reply)['branches']

    def test_joint_competition_recovers_swapped_camera_rows(self):
        branches = self.compete_arms(swap='BD')
        self.assertEqual(len(branches), 2)
        self.assertEqual({branch['index'] for branch in branches}, {0, 1})
        candidates = [branch['fits'][0] for branch in branches]
        for fit in candidates:
            self.assertEqual(fit['views'], 'ABCD')
            self.assertEqual(fit['sources']['A'], fit['sources']['C'])
            self.assertEqual(fit['sources']['B'], fit['sources']['D'])
            self.assertNotEqual(fit['sources']['A'], fit['sources']['B'])
        np.testing.assert_allclose(sorted(fit['points'][-1][0] for fit in candidates), [-3, 3])

    def test_joint_competition_deduplicates_reported_limbs(self):
        branches = self.compete_arms(duplicate=True)
        self.assertEqual(len(branches), 1)
        self.assertEqual(branches[0]['fits'][0]['views'], 'ABCD')

    def test_joint_competition_abstains_when_one_row_has_two_equally_valid_chains(self):
        self.assertEqual(self.compete_arms(swap='CD', split=True), [])

    def test_two_view_repair_needs_reciprocal_evidence(self):
        from figure_competition import Candidate, compete
        mixed = Candidate('arm', (('A', 0), ('B', 1)), self.limb, 0, 0, .6)
        unrelated = Candidate('arm', (('A', 1), ('C', 1)), self.limb+[-4, 0, 0], 0, 0, .6)
        paired = Candidate('arm', (('A', 1), ('B', 0)), unrelated.points, 0, 0, .6)
        self.assertEqual(compete([mixed], 8.), [])
        self.assertEqual([c for c, _ in compete([mixed, unrelated], 8.)], [unrelated])
        self.assertCountEqual([c for c, _ in compete([mixed, paired], 8.)], [mixed, paired])

    def test_joint_competition_abstains_on_equal_claim_to_one_terminal(self):
        from figure_competition import Candidate, compete
        points = self.limb.copy()
        leg = points.copy()
        leg[:2] += [0, 2, 0]
        candidates = [Candidate('arm', (('A', 0), ('B', 0)), points, 0, 0, .6),
                      Candidate('leg', (('A', 1), ('B', 1)), leg, 0, 0, .6),
                      Candidate('leg', (('A', 2), ('B', 2)), points+[-4, 0, 0], 0, 0, .6)]
        selected = compete(candidates, 8.)
        self.assertEqual([candidate for candidate, _ in selected], [candidates[2]])

    def test_alternate_requires_a_complete_bare_limb(self):
        maps = {v: {1: i, 2: i+5} for i, v in enumerate('ABC')}
        edges = {1: {2}, 2: {1}}
        for kind, other, tip, expected in [('arm', 'leg', 'foot', 'hand'), ('leg', 'arm', 'hand', 'leg')]:
            reply = dict(figure=True, patches=[dict(id=1, body=other, surface='skin', views='AB'),
                                               dict(id=2, body=tip, surface='skin', views='ABC')])
            opts = dict(layered=True, branch=dict(kind=kind), diagnostics={})
            p = consensus(reply, maps, edges, **opts)
            self.assertTrue(p.alternate)
            self.assertEqual(p.layers['body'], expected)
            reply['patches'][1]['surface'] = 'clothing'
            self.assertIsNone(consensus(reply, maps, edges, **opts))
            self.assertEqual(opts['diagnostics']['change'], 'conflict')

    def test_unattached_terminal_hint_never_creates_a_split(self):
        maps = {v: {1: i, 2: i+5} for i, v in enumerate('ABC')}
        rows = [dict(id=i, body='hand', surface='skin', views='ABC') for i in (1, 2)]
        diag = {}
        self.assertIsNone(consensus(dict(figure=True, patches=rows), maps, {1: set(), 2: set()},
                                    layered=True, diagnostics=diag))
        self.assertEqual(diag['terminal']['body'], 'hand')
        for row in rows:
            row['views'] = 'AB'
        consensus(dict(figure=True, patches=rows), maps, {1: set(), 2: set()}, layered=True, diagnostics=diag)
        self.assertIsNone(diag['terminal'])

    def test_origin_never_fabricates_an_occluded_joint(self):
        rows = [dict(view=v, root='shoulder', middle='unknown', detail='visible root') for v in 'XYZ']
        self.assertEqual(origin_support(dict(observations=rows), 'arm')['joints'], 0)
        self.assertFalse(origin_support(dict(observations=rows), 'leg'))
        rows[0]['middle'] = 'knee'
        self.assertFalse(origin_support(dict(observations=rows), 'arm'))
        self.assertFalse(origin_support(dict(observations=[rows[1]] * 3), 'arm'))

    def test_origin_suggestion_cannot_override_blind_rejection(self):
        with tempfile.TemporaryDirectory() as path:
            for stage in ('locate', 'verify', 'origin'):
                (Path(path)/(stage+'.sha256')).write_text(stage)
                (Path(path)/(stage+'.json')).write_text('{}')
            scene = Mock()
            scene.history.return_value = []
            args = SimpleNamespace(output=Path(path), replay=None, pose_key='pose', scene=scene,
                                   branch=dict(kind='arm'), label=1, skeleton=True)
            proposal = SimpleNamespace(layers=dict(body='hand', surface='skin'), alternate=True)
            record = dict(cuts=dict(ABC=dict(roleCheck={'arm/skin': dict(target=False)}, directory='ABC')),
                          winner='ABC', vote=dict(voters=['AB', 'BC'], cameraGroups=[]))
            result = dict(origin=dict(roots=3, joints=0),
                          verdict=dict(body='foot', shapeDecision='keep', decision='review'))
            reconcile(args, proposal, self.parent, record, dict(seam=dict(supported=True)), result,
                      np.ones(len(self.parent)))
            self.assertTrue(result['requiresJointReview'])
            self.assertEqual(result['resolution']['suggestion'], 'hand')
            self.assertEqual(result['status'], 'review')
            self.assertIsNone(result['preview'])
            self.assertNotIn('anatomyPreview', result)

    def test_both_joint_types_drop_withdrawn_cross_view_witnesses(self):
        from figure_reasoning import pair_witness
        for body, neighbor, joint in [('hand', 'arm', 'wrist'), ('leg', 'foot', 'ankle')]:
            cut = {'roleCheck': {neighbor + '/skin': dict(target=False)},
                   joint: {'withdrawn': {'A': {'positive': [1]}}}}
            record = dict(vote=dict(reason='insufficient_votes', voters=['AB'], pair_scores=[]),
                          cuts={'AB': cut})
            rows = [dict(view='A', positive=[1, 2], negative=[3])]
            proposal = SimpleNamespace(layers=dict(body=body), rows=rows)
            pair = pair_witness(proposal, record, {'AB': self.parent, 'ABC': self.parent},
                                [(0, 0), (30, 0), (60, 0)])
            self.assertEqual(pair['rows'][0]['positive'], [2])
            self.assertEqual(rows[0]['positive'], [1, 2])
