import json
import unittest
from unittest.mock import patch

import numpy as np

from cym_enclosed import enclosed
from cym_regions import Regions


_NAMES = {7: 'head', 9: 'left eyebrow', 11: 'right eyebrow'}


def grid(size=32, *, width=1., reserve=True):
    vertices = [(x * width, y, 0.) for y in range(size + 1) for x in range(size + 1)]
    faces = []
    for y in range(size):
        for x in range(size):
            p = y * (size + 1) + x
            faces.extend([(p, p + 1, p + size + 2), (p, p + size + 2, p + size + 1)])
    labels = [9] * len(faces)
    if reserve:
        i = len(vertices)
        vertices.extend([(-30, 0, 0), (-10, 0, 0), (-30, 20, 0)])
        faces.append((i, i + 1, i + 2))
        labels.append(7)
    return vertices, faces, labels


class EnclosedTests(unittest.TestCase):
    def test_selected_native_faces_are_sorted_and_input_is_unchanged(self):
        v, f, labels = grid()
        labels[200] = labels[720] = 7
        regions = Regions(v, f, labels)
        result, stats = enclosed(regions, _NAMES, np.int64(7), [np.uint32(9)])
        self.assertEqual(result, {9: [200, 720]})
        self.assertEqual((stats['eligibleIslands'], stats['selectedIslands'],
                          stats['selectedFaces'], stats['budgetSkippedIslands']), (2, 2, 2, 0))
        self.assertAlmostEqual(stats['selectedArea'], 1.)
        json.dumps(stats, allow_nan=False)
        np.testing.assert_array_equal(regions.labels, labels)

    def test_face_count_limit_keeps_connected_candidate_whole(self):
        v, f, labels = grid()
        labels[200] = labels[201] = 7
        regions = Regions(v, f, labels)
        self.assertEqual(enclosed(regions, _NAMES, 7, [9], max_faces=1)[0], {})
        self.assertEqual(enclosed(regions, _NAMES, 7, [9], max_faces=2)[0], {9: [200, 201]})

    def test_open_reversed_nonmanifold_third_label_and_degenerate_edges(self):
        donor = 200
        rim = 201
        for fault in ('open', 'reversed', 'nonmanifold', 'third', 'zero', 'degenerate'):
            with self.subTest(fault=fault):
                v, f, labels = grid()
                labels[donor] = 7
                if fault == 'open':
                    f.pop(rim)
                    labels.pop(rim)
                elif fault == 'reversed':
                    f[rim] = f[rim][::-1]
                elif fault == 'nonmanifold':
                    f.append(f[rim])
                    labels.append(11)
                elif fault in ('third', 'zero'):
                    labels[rim] = 11 if fault == 'third' else 0
                else:
                    shared = set(f[donor]) & set(f[rim])
                    a, b = list(shared)
                    other, = set(f[rim]) - shared
                    v[other] = tuple((np.array(v[a]) + v[b]) / 2)
                self.assertEqual(enclosed(Regions(v, f, labels), _NAMES, 7, [9])[0], {})

    def test_multiple_target_labels_cannot_share_one_island_boundary(self):
        v, f, labels = grid()
        labels[200], labels[201] = 7, 11
        self.assertEqual(enclosed(Regions(v, f, labels), _NAMES, 7, [9, 11])[0], {})

    def test_donor_largest_island_is_never_removed_even_if_enclosed(self):
        v, f, labels = grid(reserve=False)
        labels[200] = labels[720] = 7
        with patch('cym_enclosed._MAX_DONOR_FRACTION', 1.):
            result, stats = enclosed(Regions(v, f, labels), _NAMES, 7, [9])
        self.assertEqual(result, {})
        self.assertEqual(stats['eligibleIslands'], 0)

    def test_area_and_compactness_reject_large_or_slender_single_faces(self):
        for size, width in ((10, 1.), (32, .02)):
            with self.subTest(size=size, width=width):
                v, f, labels = grid(size, width=width)
                labels[2 * (size * 3 + 4)] = 7
                self.assertEqual(enclosed(Regions(v, f, labels), _NAMES, 7, [9])[0], {})

    def test_budget_accepts_smallest_candidates_without_discarding_target(self):
        v, f, labels = grid()
        labels[200] = labels[720] = labels[900] = 7
        # Narrow the last island's column. It should win even with the highest ID.
        for y in range(33):
            i = y * 33 + 3
            v[i] = (2.5, v[i][1], v[i][2])
        with patch('cym_enclosed._MAX_TARGET_FRACTION', .0004):
            result, stats = enclosed(Regions(v, f, labels), _NAMES, 7, [9])
        self.assertEqual(result, {9: [900]})
        self.assertEqual((stats['eligibleIslands'], stats['budgetSkippedIslands']), (3, 2))

    def test_requests_require_existing_distinct_positive_named_labels(self):
        regions = Regions(*grid())
        for donor, targets, cap in ((0, [9], 24), (True, [9], 24), (7, [], 24),
                                    (7, None, 24), (7, [7], 24), (7, [9, 9], 24),
                                    (7, [0], 24), (7, [True], 24), (7, [11], 24),
                                    (7, [12], 24), (7, [9], 0), (7, [9], 65)):
            with self.subTest(donor=donor, targets=targets, cap=cap), self.assertRaises(ValueError):
                enclosed(regions, _NAMES, donor, targets, cap)


if __name__ == '__main__':
    unittest.main()
