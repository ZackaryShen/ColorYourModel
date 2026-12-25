import json
import unittest
from unittest.mock import patch

import numpy as np

from cym_regions import Regions
from cym_surface import compete


class SurfaceCompetitionTest(unittest.TestCase):
    def test_competing_seeds_and_explicit_keep_have_native_order(self):
        regions = Regions(
            [(0, 0, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -2, 0),
             (4, 0, 0), (5, 0, 0), (4, 1, 0), (4, 0, 1)],
            [(0, 1, 2), (0, 2, 3), (0, 3, 4), (5, 6, 7), (6, 5, 8)],
            [4, 9, 9, 4, 2],
        )
        owners, stats = compete(regions, [4, 9], {'?': [2], 'coat': [0]})
        self.assertEqual(owners.dtype, np.int32)
        np.testing.assert_array_equal(owners, [2, 2, 1, 0, 0])
        self.assertEqual(stats, {'sizes': {'?': 1, 'coat': 2},
                                 'areas': {'?': 1.0, 'coat': 1.0}, 'untouched': 1})
        self.assertEqual(json.loads(json.dumps(stats, allow_nan=False)), stats)
        np.testing.assert_array_equal(regions.labels, [4, 9, 9, 4, 2])

    def test_parent_boundary_stops_growth_through_unselected_faces(self):
        regions = Regions(
            [(0, 0, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0)],
            [(0, 1, 2), (0, 2, 3), (0, 3, 4)], [4, 9, 4],
        )
        np.testing.assert_array_equal(compete(regions, [4], {'coat': [0]})[0], [1, 0, 0])
        np.testing.assert_array_equal(compete(regions, [4, 9], {'coat': [0]})[0], [1, 1, 1])

    def test_normal_fold_penalizes_distance_without_closing_the_edge(self):
        vertices = np.array([(0, 0, 0), (0, 0, 1), (0, 1, 0), (-1, 0, 0), (0, -2, 0)])
        faces = [(0, 1, 2), (0, 2, 3), (0, 3, 4)]
        seeds = {'coat': [0], 'smoke': [2]}
        mesh = Regions(vertices, faces, [4, 4, 4])
        np.testing.assert_array_equal(compete(mesh, [4], seeds, crease=0)[0], [1, 1, 2])
        np.testing.assert_array_equal(compete(mesh, [4], seeds)[0], [1, 2, 2])
        np.testing.assert_array_equal(compete(mesh, [4], {'coat': [0]})[0], [1, 1, 1])
        moved = Regions(vertices * 23 + [17, 4, -2], faces, [4, 4, 4])
        np.testing.assert_array_equal(compete(moved, [4], seeds)[0], [1, 2, 2])

    def test_folded_faces_use_surface_distance_even_without_crease_penalty(self):
        regions = Regions(
            [(0, 0, 0), (-1, 0, 0.01), (0, 1, 0), (-1, 0, 0), (0, -0.5, 0)],
            [(0, 1, 2), (0, 2, 3), (0, 3, 4)], [4, 4, 4],
        )
        # Face 0 is almost coincident with face 1, but farther via their edge.
        owners, _ = compete(regions, [4], {'coat': [0], 'smoke': [2]}, crease=0)
        np.testing.assert_array_equal(owners, [1, 2, 2])

    def test_point_contact_and_coincident_separate_shells_are_closed(self):
        regions = Regions(
            [(0, 0, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0),
             (0, 0, 0), (1, 0, 0), (0, -1, 0)],
            [(0, 1, 2), (0, 3, 4), (6, 5, 7)], [2, 2, 2],
        )
        np.testing.assert_array_equal(compete(regions, [2], {'coat': [0]})[0], [1, 0, 0])

    def test_nonmanifold_incidence_outside_parents_is_still_counted(self):
        vertices = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0), (0.5, 0, 0)]
        regions = Regions(vertices, [(0, 1, 2), (1, 0, 3), (0, 1, 4)], [2, 2, 3])
        with patch('cym_surface._FACE_BLOCK', 1):
            np.testing.assert_array_equal(compete(regions, [2], {'coat': [0]})[0], [1, 0, 0])
            np.testing.assert_array_equal(compete(regions, [2, 3], {'coat': [0]})[0], [1, 0, 0])

    def test_wrong_winding_and_degenerate_neighbors_are_closed(self):
        vertices = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0), (0.5, 0, 0)]
        wrong_winding = Regions(vertices, [(0, 1, 2), (0, 1, 3)], [2, 2])
        degenerate = Regions(vertices, [(0, 1, 2), (1, 0, 4)], [2, 2])
        for regions in (wrong_winding, degenerate):
            np.testing.assert_array_equal(compete(regions, [2], {'coat': [0]})[0], [1, 0])
        with self.assertRaisesRegex(ValueError, 'degenerate'):
            compete(degenerate, [2], {'coat': [1]})

    def test_multiple_seeds_can_support_one_group_across_shells(self):
        regions = Regions(
            [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0),
             (5, 0, 0), (6, 0, 0), (5, 1, 0), (5, -1, 0)],
            [(0, 1, 2), (1, 0, 3), (4, 5, 6), (5, 4, 7)], [2, 2, 2, 2],
        )
        np.testing.assert_array_equal(compete(regions, [2], {'coat': [0, 2]})[0], [1, 1, 1, 1])

    def test_rejects_invalid_parents_seed_inputs_and_crease(self):
        regions = Regions([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0)],
                          [(0, 1, 2), (1, 0, 3)], [2, 3])
        for parents, seeds, crease, message in (
            ([], {'coat': [0]}, 8, 'parent labels'),
            ([0], {'coat': [0]}, 8, 'positive'),
            ([True], {'coat': [0]}, 8, 'integer'),
            ([2, 2], {'coat': [0]}, 8, 'unique'),
            ([2, 9], {'coat': [0]}, 8, 'must have native faces'),
            ([2], {}, 8, 'named seed groups'),
            ([2], {'': [0]}, 8, 'group names'),
            ([2], {'coat': []}, 8, 'seed faces per group'),
            ([2], {'coat': [-1]}, 8, 'native face range'),
            ([2], {'coat': [2]}, 8, 'native face range'),
            ([2], {'coat': [False]}, 8, 'integer'),
            ([2], {'coat': [0.0]}, 8, 'integer'),
            ([2], {'coat': [0, 0]}, 8, 'more than once'),
            ([2], {'coat': [0], '?': [0]}, 8, 'more than once'),
            ([2], {'coat': [1]}, 8, 'selected parents'),
            ([2], {'coat': [0]}, float('inf'), 'Crease'),
            ([2], {'coat': [0]}, -1, 'Crease'),
            ([2], {'coat': [0]}, True, 'Crease'),
        ):
            with self.subTest(parents=parents, seeds=seeds, crease=crease):
                with self.assertRaisesRegex(ValueError, message):
                    compete(regions, parents, seeds, crease)

    def test_budgets_count_parent_faces_and_total_seeds(self):
        regions = Regions([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0)],
                          [(0, 1, 2), (1, 0, 3)], [2, 3])
        with patch('cym_surface._MAX_PARENT_FACES', 1):
            np.testing.assert_array_equal(compete(regions, [2], {'coat': [0]})[0], [1, 0])
            with self.assertRaisesRegex(ValueError, 'parent faces'):
                compete(regions, [2, 3], {'coat': [0]})
        with patch('cym_surface._MAX_SEEDS', 1):
            with self.assertRaisesRegex(ValueError, 'total seed faces'):
                compete(regions, [2, 3], {'coat': [0], '?': [1]})


if __name__ == '__main__':
    unittest.main()
