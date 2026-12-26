import json
import unittest

import numpy as np

from cym_islands import inspect_islands, inspect_named_islands
from cym_regions import Regions
from cym_views import MARGIN, SIZE, Views


class IslandTests(unittest.TestCase):
    def test_sparse_label_ranked_by_area_and_camera_keeps_island_in_view(self):
        label = 2**32 - 1
        regions = Regions(
            [[0, 0, 0], [1, 0, 0], [0, 0, 1], [1, 0, 1],
             [30, 0, 30], [34, 0, 30], [30, 0, 34],
             [60, 0, 60], [70, 0, 60], [60, 0, 70]],
            [[0, 1, 2], [2, 1, 3], [4, 5, 6], [7, 8, 9]],
            [label, label, label, 12],
        )
        result = inspect_islands(regions, label, limit=1)
        self.assertEqual(result['label'], label)
        self.assertEqual(result['face_count'], 3)
        self.assertEqual(result['area'], 9.)
        self.assertEqual(result['island_count'], 2)
        self.assertEqual(result['tail'], dict(island_count=1, face_count=2,
                                              area=1., area_fraction=1/9))
        first = result['islands'][0]
        self.assertEqual(first['area_fraction'], 8/9)
        self.assertEqual(first['face_count'], 1)
        self.assertEqual(first['bounds'], dict(min=[30, 0, 30], max=[34, 0, 34], size=[4, 0, 4]))
        self.assertEqual(first['focus'], [32, 0, 32])
        view = Views(regions._vertices, regions._faces, regions.labels)
        screen, _, _, _ = view._project(first['azimuth'], first['elevation'],
                                        first['zoom'], first['focus'])
        self.assertTrue((screen[4:7, :2] >= MARGIN).all())
        self.assertTrue((screen[4:7, :2] <= SIZE - MARGIN).all())
        self.assertTrue((screen[:4, 0] < 0).all())
        self.assertEqual(regions.labels.tolist(), [label, label, label, 12])
        json.dumps(result, allow_nan=False)

    def test_native_vertex_contact_and_coincident_edge_do_not_connect(self):
        regions = Regions(
            [[0, 0, 0], [1, 0, 0], [0, 1, 0], [-1, 0, 0], [0, -1, 0],
             [0, 0, 0], [1, 0, 0], [0, 0, 1]],
            [[0, 1, 2], [0, 3, 4], [6, 5, 7]], [10, 10, 10],
        )
        result = inspect_islands(regions, 10)
        self.assertEqual(result['island_count'], 3)
        self.assertEqual([row['face_count'] for row in result['islands']], [1, 1, 1])

    def test_two_incidences_must_be_opposite_and_third_face_blocks(self):
        vertices = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1],
                    [.5, 0, 0]]
        forward, reverse, third = [0, 1, 2], [1, 0, 3], [1, 0, 4]
        cases = [
            ([forward, reverse], [7, 7], 1),
            ([forward, reverse[::-1]], [7, 7], 2),
            ([forward, reverse, third], [7, 7, 9], 2),
            ([forward, reverse, third], [7, 7, 7], 3),
            ([forward, reverse, [1, 0, 5]], [7, 7, 0], 2),
        ]
        for faces, labels, count in cases:
            with self.subTest(faces=faces, labels=labels):
                self.assertEqual(inspect_islands(Regions(vertices, faces, labels), 7)['island_count'],
                                 count)
        regions = Regions(vertices, [forward, reverse, third], [7, 7, 9])
        self.assertEqual(inspect_named_islands(regions, {7: 'part', 9: 'third'})['regions'][0]
                         ['island_count'], 2)

    def test_zero_area_face_counts_as_island_and_cannot_bridge(self):
        vertices = [[0, 0, 0], [1, 0, 0], [2, 0, 0], [0, 1, 0], [2, -1, 0]]
        regions = Regions(vertices, [[0, 1, 3], [1, 0, 2], [2, 0, 4]], [7, 7, 7])
        result = inspect_islands(regions, 7)
        self.assertEqual([row['area'] for row in result['islands']], [1., .5, 0.])
        self.assertEqual(result['island_count'], 3)
        self.assertEqual(result['islands'][-1]['face_count'], 1)
        regions.labels[1] = 8
        result = inspect_islands(regions, 8)
        self.assertEqual(result['islands'][0]['area_fraction'], 0.)
        json.dumps(result, allow_nan=False)

    def test_positive_present_label_and_bounded_limit(self):
        regions = Regions([[0, 0, 0], [0, 1, 0], [0, 0, 1]], [[0, 1, 2]], [7])
        for label in (0, -1, 3, True, 7.0, 2**32):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, 'label|Label'):
                inspect_islands(regions, label)
        for limit in (0, 31, True, 2.0, '2'):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, 'limit|Limit'):
                inspect_islands(regions, 7, limit)

    def test_named_hints_filter_unnamed_and_keep_thresholds_separate(self):
        vertices, faces, labels = [], [], []

        def rectangle(label, width):
            x = len(vertices) * 100
            offset = len(vertices)
            vertices.extend([[x, 0, 0], [x + width, 0, 0], [x + width, 1, 0],
                             [x, 1, 0], [x + width / 2, .5, 0]])
            faces.extend([[offset + corner, offset + (corner + 1) % 4, offset + 4]
                          for corner in range(4)])
            labels.extend([label] * 4)

        for label, width in [(90, 90), (90, 10), (91, 91), (91, 9), (92, 100), (93, 90), (93, 10)]:
            rectangle(label, width)
        faces.append([len(vertices), len(vertices) + 1, len(vertices) + 2])
        vertices.extend([[0, 10, 0], [1, 10, 0], [0, 11, 0]])
        labels.append(92)
        regions = Regions(vertices, faces, labels)
        names = {90: 'at threshold', 91: 'below threshold', 92: 'tiny remainder'}
        result = inspect_named_islands(regions, names)
        self.assertEqual(result['inspected_label_count'], 3)
        self.assertEqual(result['secondary_area_threshold'], .1)
        self.assertEqual(result['small_island_max_faces'], 3)
        self.assertEqual([row['label'] for row in result['regions']], [90, 92])
        self.assertEqual(result['regions'][0]['secondary_area_fraction'], .1)
        self.assertEqual(result['regions'][0]['small_islands']['face_count'], 0)
        self.assertEqual(result['regions'][1]['small_islands'],
                         dict(island_count=1, face_count=1, area=.5))
        np.testing.assert_array_equal(regions.labels, labels)
        json.dumps(result, allow_nan=False)

    def test_a_row_of_small_equal_pieces_is_flagged_as_a_whole(self):
        vertices = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
        faces = np.array([[0, 1, 2], [2, 1, 3], [1, 0, 3], [0, 2, 3]])
        regions = Regions(np.vstack([vertices + [2*i, 0, 0] for i in range(24)]),
                          np.vstack([faces + 4*i for i in range(24)]), [8]*96)
        result = inspect_named_islands(regions, {8: 'Controls'})
        row, = result['regions']
        self.assertAlmostEqual(row['secondary_area_fraction'], 1/24)
        self.assertAlmostEqual(row['remaining_area_fraction'], 23/24)
        self.assertEqual(row['small_islands']['island_count'], 0)

    def test_named_inspection_bounded_to_first_64_names(self):
        labels = list(range(2, 67))
        vertices = [[0, 0, 0], [0, 1, 0], [0, 0, 1]]
        regions = Regions(vertices, [[0, 1, 2]] * len(labels), labels)
        result = inspect_named_islands(regions, {label: str(label) for label in labels})
        self.assertEqual(result['named_label_count'], 65)
        self.assertEqual(result['inspected_label_count'], 64)
        self.assertEqual(result['regions'], [])
        self.assertEqual(inspect_named_islands(regions, {})['inspected_label_count'], 0)


if __name__ == '__main__':
    unittest.main()
