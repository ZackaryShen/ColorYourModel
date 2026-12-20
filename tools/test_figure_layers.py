import unittest

from figure_atlas import Proposal, consensus
from figure_reasoning import same_joint_different_finish
import numpy as np
from figure_layers import layer_scope, patch_role


class LayersTest(unittest.TestCase):
    def test_valid_pairs_only(self):
        for body, surface in [('hand', 'hair'), ('none', 'shoe'), ('torso', 'effect'),
                              (None, 'skin'), ([], {}), ('arm', 'unknown'), ('unknown', 'prop')]:
            self.assertIsNone(patch_role(dict(body=body, surface=surface, role='head')))
        self.assertEqual(patch_role(dict(body='hand', surface='armor')), 'hand/armor')

    def test_boundaries(self):
        for shoe in ('foot/skin', 'foot/shoe'):
            self.assertEqual(layer_scope({'leg/skin', shoe}), ('leg/skin', {'leg/skin'}))
        self.assertEqual(layer_scope({'hand/clothing', 'arm/clothing'}),
                         ('hand/clothing', {'hand/clothing'}))
        self.assertIsNone(layer_scope({'leg/clothing', 'arm/clothing'}))
        self.assertEqual(layer_scope({'head/skin', 'head/hair'}), ('head/hair', {'head/hair'}))
        self.assertEqual(layer_scope({'head/skin', 'torso/skin', 'neck/skin'})[1],
                         {'head/skin', 'neck/skin'})
        self.assertEqual(layer_scope({'leg/skin', 'foot/shoe', 'none/effect'})[1], {'none/effect'})

    def test_visible_details_are_not_combined_with_the_skin_below(self):
        for roles, detail in [
            ({'arm/clothing', 'hand/skin', 'hand/armor'}, 'hand/armor'),
            ({'leg/skin', 'foot/shoe', 'foot/skin'}, 'foot/shoe'),
            ({'neck/skin', 'head/skin', 'torso/skin', 'head/hair'}, 'head/hair'),
        ]:
            self.assertEqual(layer_scope(roles), (detail, {detail}))

    def test_jaw_name_does_not_move_neck_seeds_onto_shoulder_hub(self):
        maps = {v: {i: i + offset for i in range(1, 6)} for v, offset in [('A', 0), ('B', 10)]}
        neighbors = {1: {2, 3}, 2: {1, 3, 4}, 3: {1, 2, 4, 5}, 4: {2, 3}, 5: {3}}

        def locate(jaw):
            patches = [dict(id=i, body=r, surface='skin', views='AB') for i, r in
                       enumerate(['head', jaw, 'neck', 'torso', 'torso'], 1)]
            return consensus(dict(figure=True, patches=patches), maps, neighbors, layered=True)

        a, b = locate('head'), locate('neck')
        self.assertEqual(a.rows, b.rows)
        self.assertEqual(a.rows[0]['positive'], [1, 2])
        self.assertEqual(a.centers[3], {3, 13})
        self.assertNotEqual(a.roles, b.roles)

    def test_neck_patch_straddling_fold_needs_all_badges_and_same_surface(self):
        proposal = Proposal('head/skin', [], {1: 'head/skin', 2: 'neck/skin', 3: 'torso/skin'},
                            {'head/skin', 'neck/skin'}, dict(body='head', surface='skin'),
                            centers={1: {0, 1}, 2: {4, 5}})
        zones = np.array([1]*4 + [2]*5 + [3]*2)
        mask = np.arange(len(zones)) < 6

        def neck():
            return proposal.check_areas(zones, np.ones(len(zones)), mask)['neck/skin']

        self.assertTrue(neck()['pooledSurface'])
        proposal.centers[2].add(6)
        self.assertFalse(neck()['agrees'])
        proposal.centers[2] = {4, 5}
        proposal.roles[1] = 'head/hair'
        proposal.target = {'head/hair', 'neck/skin'}
        self.assertFalse(neck()['agrees'])

    def test_material_dispute_cannot_reassign_joint_or_merge_mixed_skin(self):
        def hand(surface, neighbor='arm/clothing'):
            name = 'hand/' + surface
            return Proposal(name, [], {1: name, 2: neighbor}, {name},
                            dict(body='hand', surface=surface))
        first, second = hand('skin'), hand('clothing')
        self.assertTrue(same_joint_different_finish(first, second))
        self.assertFalse(same_joint_different_finish(first, hand('clothing', 'leg/clothing')))
        second.roles[3] = 'hand/skin'
        self.assertFalse(same_joint_different_finish(first, second))

    def test_patch_witnesses_need_both_dimensions(self):
        maps = {'A': {1: 21, 2: 22}, 'B': {1: 11, 2: 12}}
        graph = {1: set(), 2: set()}
        leg = dict(id=1, body='leg', surface='clothing', views='AB')
        shoe = dict(id=2, body='foot', surface='shoe', views='AB')
        def choose(second):
            return consensus(dict(figure=True, patches=[leg, second]), maps, graph, layered=True)
        proposal = choose(shoe)
        self.assertEqual(proposal.layers, dict(body='leg', surface='clothing'))
        self.assertEqual(proposal.rows[0]['negative'], [22])
        for changes in [dict(views='AA'), dict(body='arm'), dict(surface=None), dict(id=1)]:
            self.assertIsNone(choose(dict(shoe, **changes)))
