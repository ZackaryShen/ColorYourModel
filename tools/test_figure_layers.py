import unittest

from figure_atlas import consensus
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
                         {'head/skin', 'neck/skin', 'head/hair'})
        self.assertEqual(layer_scope({'leg/skin', 'foot/shoe', 'none/effect'})[1], {'none/effect'})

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
