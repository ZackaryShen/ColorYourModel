import json
import unittest
from unittest.mock import patch

import numpy as np
from scipy.spatial.transform import Rotation

import cym_structure as structure


TETRAHEDRON = np.array([[0., 0., 0.], [3., 0., 0.], [0., 2., 0.], [.47, .21, 1.17]])
TETRAHEDRON_FACES = np.array([[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]])
CUBE = np.array([[0., 0., 0.], [3., 0., 0.], [3., 3., 0.], [0., 3., 0.],
                 [0., 0., 3.], [3., 0., 3.], [3., 3., 3.], [0., 3., 3.]])
CUBE_FACES = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7],
                       [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
                       [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])


def _mesh(parts):
    vertices = []
    faces = []
    count = 0
    for points, triangles in parts:
        vertices.append(points)
        faces.append(triangles + count)
        count += len(points)
    return np.concatenate(vertices), np.concatenate(faces)


def _subdivide(points, faces):
    extended = np.concatenate((points, points[faces].mean(axis=1)))
    centers = np.arange(len(points), len(extended))
    subfaces = np.concatenate(
        [np.column_stack((faces[:, edge], faces[:, (edge + 1) % 3], centers)) for edge in range(3)]
    )
    return extended, subfaces


def _groups(rows):
    return [[row['label'] for row in family['members']] for family in rows]


class RepeatedGeometryTest(unittest.TestCase):
    def test_rigid_and_reflection_leave_anisotropic_decoy_out(self):
        rotation = Rotation.from_euler('xyz', [27, 63, 109], degrees=True).as_matrix()
        vertices, faces = _mesh([
            (TETRAHEDRON, TETRAHEDRON_FACES),
            (TETRAHEDRON @ rotation + [8., 11., 15.], TETRAHEDRON_FACES[::-1]),
            (TETRAHEDRON @ np.diag([-1, 1, 1]) + [12., 14., 16.], TETRAHEDRON_FACES),
            (TETRAHEDRON * [1.12, .93, 1.18] + [-8., 7., 0.], TETRAHEDRON_FACES),
        ])
        copies = vertices.copy(), faces.copy()
        result = structure.structure_evidence(vertices, faces)
        self.assertEqual(_groups(result['families']), [[1, 2, 3]])
        self.assertEqual(result['families'][0]['match'], 'includesReflection')
        self.assertEqual(result['approximateFamilies'], [])
        self.assertEqual(result['approximatePairs'], [])
        np.testing.assert_array_equal(vertices, copies[0])
        np.testing.assert_array_equal(faces, copies[1])
        json.dumps(result, allow_nan=False)

    def test_arbitrarily_rotated_cube_does_not_need_unique_pca_axes(self):
        rotation = Rotation.from_euler('xyz', [33, 67, 96], degrees=True).as_matrix()
        vertices, faces = _mesh([
            (CUBE, CUBE_FACES),
            (CUBE @ rotation + [11., 7., 15.], CUBE_FACES[::-1]),
        ])
        result = structure.structure_evidence(vertices, faces)
        self.assertEqual(_groups(result['families']), [[1, 2]])
        self.assertEqual(result['families'][0]['match'], 'rigid')

    def test_same_surface_with_new_tessellation_is_only_approximate(self):
        replacement, refined_faces = _subdivide(TETRAHEDRON, TETRAHEDRON_FACES)
        vertices, faces = _mesh([
            (TETRAHEDRON, TETRAHEDRON_FACES),
            (replacement + [19., -8., 23.], refined_faces),
        ])
        result = structure.structure_evidence(vertices, faces)
        self.assertEqual(result['families'], [])
        self.assertEqual(_groups(result['approximateFamilies']), [[1, 2]])
        self.assertLess(result['approximateFamilies'][0]['worstP95RelativeRadius'], 1e-6)

    def test_placement_bands_keep_leaves_and_report_axis(self):
        positions = [[-8., 0., 0.], [0., -8., 0.], [8., 0., 15.], [0., 8., 15.]]
        vertices, faces = _mesh([
            (TETRAHEDRON + position, TETRAHEDRON_FACES) for position in positions
        ])
        labels = np.repeat([81, 32, 99, 53], 4)
        result = structure.structure_evidence(vertices, faces, labels, [81, 32, 99, 53])
        self.assertEqual(_groups(result['families']), [[32, 53, 81, 99]])
        groups = result['families'][0]['placementBands']
        self.assertEqual(groups['worldAxis'], 'Z')
        self.assertEqual(groups['members'], [[32, 81], [53, 99]])
        np.testing.assert_array_equal(labels, np.repeat([81, 32, 99, 53], 4))

    def test_prompt_preserves_complete_membership_of_highest_area_family(self):
        positions = [[-8., 0., 0.], [0., -8., 0.], [8., 0., 15.], [0., 8., 15.]]
        vertices, faces = _mesh([(TETRAHEDRON + point, TETRAHEDRON_FACES) for point in positions])
        evidence = structure.structure_evidence(vertices, faces)
        prompt = structure.prompt_structure(evidence, limit=1)
        self.assertEqual(prompt['families'][0]['labels'], [1, 2, 3, 4])
        self.assertEqual(prompt['families'][0]['coordinateBands']['members'], [[1, 2], [3, 4]])
        json.dumps(prompt, allow_nan=False)

    def test_sparse_leaf_ids_and_reversed_names_do_not_affect_predictions(self):
        vertices, faces = _mesh([
            (TETRAHEDRON, TETRAHEDRON_FACES),
            (TETRAHEDRON + [8., 5., -9.], TETRAHEDRON_FACES),
        ])
        labels = np.repeat([17, 4_294_967_290], 4).astype(np.uint32)
        names = {17: 'upper frame', 4_294_967_290: 'lower frame'}
        switched = {4_294_967_290: 'upper frame', 17: 'lower frame'}
        first = structure.structure_evidence(vertices, faces, labels, names)
        second = structure.structure_evidence(vertices, faces, labels, switched)
        self.assertEqual(first, second)
        self.assertEqual(_groups(first['families']), [[17, 4_294_967_290]])

    def test_uniform_world_unit_changes_preserve_shape_and_area_fractions(self):
        vertices, faces = _mesh([
            (TETRAHEDRON, TETRAHEDRON_FACES),
            (TETRAHEDRON + [8., 5., -9.], TETRAHEDRON_FACES),
        ])
        evidence = structure.structure_evidence(vertices, faces)
        reference = evidence['families'][0]
        positions = [member['center'] for member in reference['members']]
        for scale in (1e-5, 25000.):
            with self.subTest(scale=scale):
                scaled = structure.structure_evidence(vertices * scale, faces)
                family = scaled['families'][0]
                self.assertEqual(family['match'], reference['match'])
                self.assertEqual(family['sceneAreaFraction'], reference['sceneAreaFraction'])
                actual = [member['center'] for member in family['members']]
                np.testing.assert_allclose(actual, np.asarray(positions) * scale, rtol=1e-8)

    def test_absent_and_zero_leaf_ids_are_rejected(self):
        for label in (0, 2, True, 1.9, 2**32):
            with self.subTest(label=label), self.assertRaises(ValueError):
                structure.structure_evidence(
                    TETRAHEDRON, TETRAHEDRON_FACES, np.ones(4, dtype=int), [label]
                )

    def test_pair_chains_do_not_make_an_unverified_family(self):
        self.assertEqual(structure._complete_families({(1, 2), (2, 3)}), [[1, 2]])
        self.assertEqual(structure._complete_families({(1, 2), (1, 3), (2, 3)}), [[1, 2, 3]])

    def test_single_shell_and_triangle_soup_abstain(self):
        result = structure.structure_evidence(TETRAHEDRON, TETRAHEDRON_FACES)
        self.assertEqual(result['comparedPairs'], 0)
        self.assertEqual(result['families'], [])
        vertices = TETRAHEDRON[TETRAHEDRON_FACES].reshape(-1, 3)
        faces = np.arange(len(vertices)).reshape(-1, 3)
        result = structure.structure_evidence(vertices, faces)
        self.assertEqual(result['candidateCount'], 0)
        self.assertEqual(result['approximateFamilies'], [])

    def test_work_budget_skips_oversized_model_before_connectivity(self):
        with patch.object(structure, 'MAX_FACES', 3), patch.object(structure, 'shell_ids') as shells:
            result = structure.structure_evidence(TETRAHEDRON, TETRAHEDRON_FACES)
        self.assertEqual(result['status'], 'mesh_budget_exceeded')
        shells.assert_not_called()

    def test_refinement_finds_nearest_long_triangle_missed_by_center(self):
        target = np.array([[[-100., -1., 0.], [100., -1., 0.], [-100., 2., 0.]]])
        nearby_triangles = np.repeat(
            np.array([[[-1., -1., 2.], [1., -1., 2.], [-1., 1., 2.]]]), 13, axis=0
        )
        triangles = np.concatenate([target, nearby_triangles])
        part = structure._describe(1, triangles, np.ones(len(triangles)))
        points = np.array([[-2., 0., 0.]]) - part.center
        upper = structure._point_surface_distance(points, part)
        self.assertGreater(upper[0], 1.)
        self.assertTrue(structure._refine_distances(points, part, upper, 1., [1000, False]))
        self.assertLess(upper[0], 1e-8)


if __name__ == '__main__':
    unittest.main()
