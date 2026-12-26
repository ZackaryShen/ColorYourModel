"""Large geometry inventory and cautious pair evidence on known surfaces."""

import json
import unittest
from unittest.mock import patch

import numpy as np
from scipy.spatial.transform import Rotation

import cym_large_structure as large
import cym_structure as exact
from test_cym_structure import TETRAHEDRON, TETRAHEDRON_FACES, _mesh, _subdivide


def _describe(vertices, faces, labels, wanted, limit=20):
    return large.large_structure(vertices, faces, labels, wanted, limit=limit, reason='meshBudget')


class LargeEvidenceTest(unittest.TestCase):
    def test_area_sorted_inventory_and_surface_covariance_with_unclaimed_faces(self):
        points = np.array([[0., 0., 0.], [2., 0., 0.], [2., 1., 0.], [0., 1., 0.]])
        triangles = np.array([[0, 1, 2], [0, 2, 3]])
        fine_points, fine_triangles = _subdivide(points / 4, triangles)
        vertices, faces = _mesh([(points, triangles), (fine_points + [5., 3., 1.], fine_triangles),
                                 (points + [0., 0., 4.], triangles)])
        labels = np.repeat([80, 1, 0], [2, len(fine_triangles), 2]).astype(np.uint32)
        original = vertices.copy(), faces.copy(), labels.copy()
        data = _describe(vertices, faces, labels, [1, 80])
        self.assertEqual([row['label'] for row in data['largeLeaves']], [80, 1])
        first, second = data['largeLeaves']
        self.assertEqual(first['faceCount'], 2)
        self.assertGreater(second['faceCount'], first['faceCount'])
        self.assertAlmostEqual(first['area'], 2.)
        self.assertAlmostEqual(first['sceneAreaFraction'], 2. / 4.125)
        self.assertEqual(first['aabb'], [[0., 0., 0.], [2., 1., 0.]])
        np.testing.assert_allclose(first['centroid'], [1., .5, 0.], atol=1e-12)
        np.testing.assert_allclose(first['surfaceCovariance'], np.diag([1 / 3, 1 / 12, 0]), atol=1e-12)
        np.testing.assert_array_equal(vertices, original[0])
        np.testing.assert_array_equal(faces, original[1])
        np.testing.assert_array_equal(labels, original[2])
        json.dumps(data, allow_nan=False)

    def test_rotation_mirror_scale_retriangulation_and_order(self):
        rotation = Rotation.from_euler('xyz', [17., 34., 129.], degrees=True).as_matrix()
        fine_points, fine_triangles = _subdivide(TETRAHEDRON, TETRAHEDRON_FACES)
        vertices, faces = _mesh([(TETRAHEDRON, TETRAHEDRON_FACES),
                                 (fine_points @ rotation + 17., fine_triangles),
                                 (fine_points @ np.diag([-1., 1., 1.]) * 2. + 7., fine_triangles[::-1]),
                                 (TETRAHEDRON * [1.18, .72, 1.11] + 34., TETRAHEDRON_FACES)])
        labels = np.repeat([100, 200, 300, 400], [4, 12, 12, 4])
        order = np.random.default_rng(83).permutation(len(faces))
        for scale in (1., 1e-6, 25000.):
            with self.subTest(scale=scale):
                data = _describe(vertices * scale, faces[order], labels[order], [400, 300, 100, 200])
                index = {row['label']: row for row in data['largeLeaves']}
                shapes = {index[label]['shapeFingerprint'] for label in (100, 200, 300)}
                self.assertEqual(len(shapes), 1)
                self.assertNotIn(index[400]['shapeFingerprint'], shapes)
                pairs = {tuple(row['labels']): row for row in data['coarsePairs']}
                self.assertEqual(set(pairs), {(100, 200), (100, 300), (200, 300)})
                self.assertTrue(pairs[100, 200]['similarSize'])
                self.assertFalse(pairs[100, 300]['similarSize'])
                self.assertAlmostEqual(pairs[100, 300]['secondToFirstRmsRatio'], 2.)
                self.assertEqual(pairs[100, 300]['parity'], 'undetermined')

    def test_per_leaf_anchor_preserves_small_leaf_near_a_large_world_offset(self):
        vertices, faces = _mesh([(TETRAHEDRON * 1e-7, TETRAHEDRON_FACES),
                                 (TETRAHEDRON * 1e18 + 1e20, TETRAHEDRON_FACES)])
        labels = np.repeat([np.uint32(4_294_967_290), np.uint32(7)], 4)
        data = _describe(vertices, faces, labels, [7, 4_294_967_290])
        first, small = data['largeLeaves']
        self.assertEqual(small['label'], 4_294_967_290)
        self.assertGreater(small['area'], 0.)
        self.assertEqual(small['shapeFingerprint'], first['shapeFingerprint'])

    def test_larger_scene_uses_named_leaves_and_keeps_exact_families_empty(self):
        vertices, faces = _mesh([(TETRAHEDRON, TETRAHEDRON_FACES),
                                 (TETRAHEDRON + 7., TETRAHEDRON_FACES)])
        labels = np.repeat([31, 42], 4)
        with patch.object(exact, 'MAX_FACES', 3), patch.object(exact, 'shell_ids') as shells:
            result = exact.structure_evidence(vertices, faces, labels, [31, 42])
        shells.assert_not_called()
        self.assertEqual(result['status'], 'coarse_only')
        self.assertEqual(result['families'], [])
        self.assertEqual(result['approximateFamilies'], [])
        summary = exact.prompt_structure(result, limit=1)
        self.assertEqual(len(summary['largeLeaves']), 1)
        self.assertEqual(len(summary['largeLeaves'][0]['normalSpectrum']), 3)
        self.assertEqual(summary['coverageLimits']['inventoryLeaves'], 1)
        self.assertEqual(summary['coarsePairs'][0]['labels'], [31, 42])
        self.assertEqual(summary['coarseMode']['reason'], 'meshBudget')
        self.assertEqual(summary['coarseMode']['scanFaces'], 8)

    def test_large_leaf_adds_pair_clues_without_replacing_small_exact_results(self):
        points, triangles = _subdivide(TETRAHEDRON, TETRAHEDRON_FACES)
        vertices, faces = _mesh([(TETRAHEDRON, TETRAHEDRON_FACES),
                                 (TETRAHEDRON + 8., TETRAHEDRON_FACES), (points + 17., triangles)])
        labels = np.repeat([1, 2, 3], [4, 4, len(triangles)])
        with patch.object(exact, 'MAX_PART_FACES', 5):
            data = exact.structure_evidence(vertices, faces, labels, [1, 2, 3])
        self.assertEqual(data['status'], 'ok')
        self.assertEqual([member['label'] for member in data['families'][0]['members']], [1, 2])
        summary = exact.prompt_structure(data)
        self.assertEqual(summary['coarseMode']['reason'], 'partBudget')
        self.assertEqual({tuple(pair['labels']) for pair in summary['coarsePairs']}, {(1, 3), (2, 3)})

    def test_memory_budget_and_invalid_named_leaves(self):
        labels = np.ones(4, dtype=np.uint32)
        with patch.object(large, 'MAX_SCAN_FACES', 3), patch.object(large, '_inventory') as inventory:
            result = _describe(TETRAHEDRON, TETRAHEDRON_FACES, labels, [1])
        inventory.assert_not_called()
        self.assertEqual(result['status'], 'large_mesh_scan_budget_exceeded')
        with patch.object(large, 'MAX_NAMED_LEAVES', 1):
            result = _describe(TETRAHEDRON, TETRAHEDRON_FACES, labels, [1, 2])
        self.assertEqual(result['status'], 'large_leaf_inventory_budget_exceeded')
        for wanted in ([0], [2], [True]):
            with self.subTest(wanted=wanted), self.assertRaises(ValueError):
                _describe(TETRAHEDRON, TETRAHEDRON_FACES, labels, wanted)


if __name__ == '__main__':
    unittest.main()
