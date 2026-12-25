import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np

from cym_disagreements import rank_disagreements
from cym_peer import Peer
from cym_regions import Regions


class DisagreementsTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'peer.json'

    def peer(self, regions, labels, names):
        scene = SimpleNamespace(regions=regions, f=regions._faces, fingerprint='synthetic-mesh')
        self.path.write_text(json.dumps({
            'meshSha256': scene.fingerprint, 'labels': list(map(int, labels)), 'names': names,
        }))
        return Peer(scene, self.path)

    def fixtures(self, areas, current, alternative, names, peer_names):
        vertices = []
        for index, area in enumerate(areas):
            x = index * 30
            vertices.extend([[x, 0, 0], [x + 2 * area, 0, 0], [x, 1, 0]])
        faces = np.arange(len(vertices)).reshape((-1, 3))
        regions = Regions(vertices, faces, current)
        return regions, names, self.peer(regions, alternative, peer_names)

    def test_geometric_assignment_ignores_relabels_and_names(self):
        args = self.fixtures([5, 3, 2], [2, 5, 0], [5, 2, 70],
                             {2: 'Hand', 5: 'Base'}, {5: 'Base', 2: 'Revised hand'})
        report = rank_disagreements(*args)
        self.assertEqual(report, {
            'totalArea': 10.0, 'disputedArea': 0.0, 'oneUnnamedArea': 0.0,
            'bothUnnamedArea': 2.0, 'count': 0, 'items': [],
        })

    def test_same_name_crossings_are_ranked_and_sums_precede_limit(self):
        args = self.fixtures([10, 5, 4, 9], [1, 1, 2, 2], [10, 20, 10, 20],
                             {1: 'Body', 2: 'Trim'}, {10: 'Trim', 20: 'Body'})
        report = rank_disagreements(*args, limit=1)
        self.assertEqual((report['count'], report['disputedArea']), (2, 9.0))
        self.assertEqual([(item['parentName'], item['peerName'], item['area'])
                          for item in report['items']], [('Body', 'Body', 5.0)])

    def test_crossing_order_prioritizes_mutual_overlap_over_containment(self):
        args = self.fixtures(
            [20, 7, 3, 12, 7], [1, 1, 1, 2, 1], [10, 30, 20, 20, 40],
            {1: 'Body', 2: 'Trim'}, {10: 'Outer', 20: 'Inner', 30: 'Split', 40: 'Slice'},
        )
        by_area = rank_disagreements(*args, limit=1)
        by_crossing = rank_disagreements(*args, limit=1, order='crossing')
        self.assertEqual((by_area['count'], by_area['disputedArea']), (3, 17.0))
        self.assertEqual((by_crossing['count'], by_crossing['disputedArea']), (3, 17.0))
        top, = by_area['items']
        self.assertEqual((top['peer'], top['area'], top['crossingPriority']), (30, 7.0, 0.0))
        top, = by_crossing['items']
        self.assertEqual((top['peer'], top['area']), (20, 3.0))
        self.assertAlmostEqual(top['crossingPriority'], 2.4)
        limited = rank_disagreements(*args, limit=3, order='crossing')
        self.assertEqual([item['peer'] for item in limited['items']], [20, 30, 40])

    def test_assignment_maximizes_total_intersection_area(self):
        for areas, expected in [([9, 5, 5], [(1, 10, 9.0)]),
                                ([7, 3, 3], [(1, 20, 3.0), (2, 10, 3.0)])]:
            with self.subTest(areas=areas):
                args = self.fixtures(areas, [1, 1, 2], [10, 20, 10],
                                     {1: 'Body', 2: 'Trim'}, {10: 'Outer', 20: 'Inner'})
                rows = rank_disagreements(*args)['items']
                self.assertEqual([(row['parent'], row['peer'], row['area']) for row in rows],
                                 expected)

    def test_area_fractions_and_focus_use_native_geometry(self):
        high = 2**32 - 1
        args = self.fixtures(
            [20, 3, 1, 0, 8, 5, 7, 2, 0], [high] * 4 + [7, 7, 0, 401, 7],
            [10, 20, 20, 20, 20, 4_200_000_000, 10, 999, 10],
            {high: 'Body', 7: 'Trim', 2001: 'Empty'}, {10: 'Outer', 20: 'Inner'},
        )
        regions, names, peer = args
        before = self.path.read_bytes()
        report = rank_disagreements(*args)
        self.assertEqual(report, {
            'totalArea': 46.0, 'disputedArea': 4.0, 'oneUnnamedArea': 12.0,
            'bothUnnamedArea': 2.0, 'count': 1, 'items': [{
                'parent': high, 'peer': 20, 'parentName': 'Body', 'peerName': 'Inner',
                'area': 4.0, 'faceCount': 3, 'parentFraction': 4 / 24, 'peerFraction': 4 / 12,
                'crossingPriority': 4 * (1 - 4 / 12),
                'hasRemainder': True, 'focus': [32., 1 / 3, 0.], 'focusFace': 1,
            }],
        })
        json.dumps(report, allow_nan=False)
        np.testing.assert_array_equal(regions.labels, [high] * 4 + [7, 7, 0, 401, 7])
        np.testing.assert_array_equal(peer.labels, [10, 20, 20, 20, 20, 4_200_000_000, 10, 999, 10])
        self.assertEqual(names, {high: 'Body', 7: 'Trim', 2001: 'Empty'})
        self.assertEqual(self.path.read_bytes(), before)

    def test_remainder_counts_degenerate_faces_outside_intersection(self):
        args = self.fixtures([2, 8, 0], [5, 9, 5], [10, 10, 20],
                             {5: 'Small', 9: 'Large'}, {10: 'Both', 20: 'Degenerate'})
        regions, _, _ = args
        item, = rank_disagreements(*args)['items']
        self.assertEqual(item['parentFraction'], 1)
        self.assertTrue(item['hasRemainder'])
        regions.labels[-1] = 0
        item, = rank_disagreements(*args)['items']
        self.assertFalse(item['hasRemainder'])

    def test_equal_weights_are_stable_under_renumbering_and_renaming(self):
        args = self.fixtures([1, 1, 1, 1], [1, 1, 2, 2], [10, 20, 10, 20],
                             {1: 'Body', 2: 'Trim'}, {10: 'Outer', 20: 'Inner'})
        regions, _, _ = args
        original = rank_disagreements(*args)
        regions.labels[:] = [42, 42, 17, 17]
        peer = self.peer(regions, [200, 100, 200, 100], {200: 'Inner', 100: 'Outer'})
        renumbered = rank_disagreements(regions, {17: 'Body', 42: 'Trim'}, peer)
        self.assertEqual(original['count'], 2)
        original_faces = [item['focusFace'] for item in original['items']]
        self.assertEqual(original_faces, sorted(original_faces))
        self.assertEqual(original_faces, [item['focusFace'] for item in renumbered['items']])

    def test_empty_named_coverage_and_degenerate_geometry(self):
        args = self.fixtures([0, 2, 3], [1, 0, 2], [10, 10, 0],
                             {1: 'Degenerate', 2: '  ', 99: 'Empty'}, {10: 'Other'})
        report = rank_disagreements(*args)
        self.assertEqual(report, {
            'totalArea': 5.0, 'disputedArea': 0.0, 'oneUnnamedArea': 2.0,
            'bothUnnamedArea': 3.0, 'count': 0, 'items': [],
        })
        args = self.fixtures([0], [1], [10], {1: 'Degenerate'}, {10: 'Also degenerate'})
        self.assertEqual(rank_disagreements(*args), {
            'totalArea': 0.0, 'disputedArea': 0.0, 'oneUnnamedArea': 0.0,
            'bothUnnamedArea': 0.0, 'count': 0, 'items': [],
        })

    def test_requires_an_integer_limit_and_owned_regions(self):
        args = self.fixtures([3], [1], [10], {1: 'Body'}, {10: 'Outer'})
        for limit in [0, 13, -1, True, np.bool_(False), 1., '1', None, np.array(1)]:
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, 'limit'):
                rank_disagreements(*args, limit=limit)
        self.assertEqual(rank_disagreements(*args, limit=np.int64(12))['items'], [])
        with self.assertRaisesRegex(ValueError, 'order'):
            rank_disagreements(*args, order='name')
        regions, names, peer = args
        foreign = Regions(regions._vertices, regions._faces, regions.labels)
        with self.assertRaisesRegex(ValueError, 'belong to the peer preview mesh'):
            rank_disagreements(foreign, names, peer)
        with self.assertRaisesRegex(ValueError, 'belong to the peer preview mesh'):
            rank_disagreements(regions, names, None)

    def test_million_faces_with_a_million_unknown_ids(self):
        count = 1_000_000
        current = np.arange(3_000_000_000, 3_000_000_000 + count, dtype=np.uint32)
        alternative = np.arange(4_000_000_000, 4_000_000_000 + count, dtype=np.uint32)
        current[:4] = [8, 8, 8, 8]
        alternative[:3] = [2**32 - 1, 2**32 - 1, 99]
        faces = np.broadcast_to([0, 1, 2], (count, 3))
        regions = Regions([[0, 0, 0], [2, 0, 0], [0, 1, 0]], faces, current)
        peer = self.peer(regions, alternative, {2**32 - 1: 'Major', 99: 'Minor'})
        report = rank_disagreements(regions, {8: 'Area'}, peer)
        self.assertEqual(report['totalArea'], count)
        self.assertEqual(report['bothUnnamedArea'], count - 4)
        self.assertEqual(report['oneUnnamedArea'], 1)
        self.assertEqual(report['disputedArea'], 1)
        self.assertEqual(report['count'], 1)
        self.assertEqual(report['items'][0]['focusFace'], 2)


if __name__ == '__main__':
    unittest.main()
