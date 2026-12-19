import json
import unittest

import numpy as np

from figure_joints import joint_evidence


def _tube(radius=1.):
    angle = np.arange(12) * 2 * np.pi / 12
    rings = [
        np.column_stack((radius * np.cos(angle), radius * np.sin(angle), np.full(12, z)))
        for z in (-3., 0., 3.)
    ]
    faces = []
    for lower in (0, 12):
        for i in range(12):
            a, b = lower + i, lower + (i + 1) % 12
            faces.extend([(a, b, a + 12), (b, b + 12, a + 12)])
    return np.vstack(rings), np.array(faces), np.arange(len(faces)) < 24


class JointEvidenceTest(unittest.TestCase):
    def test_transverse_tube_cut_is_rotation_and_scale_invariant(self):
        v, f, selected = _tube()
        parent = np.ones_like(selected)
        labels = np.full(len(f), 101, dtype=np.uint32)

        seam = joint_evidence(v, f, parent, selected, labels)['seam']
        self.assertTrue(seam['supported'])
        self.assertTrue(seam['closed'])
        np.testing.assert_allclose(seam['center'], [0, 0, 0], atol=1e-12)
        np.testing.assert_allclose(seam['axialSeparation'], 1.)
        np.testing.assert_allclose(seam['normalAgreement'], 1.)

        transformed = 4 * v[:, [2, 0, 1]] + [5, -6, 19]
        rotated = joint_evidence(transformed, f, parent, selected, labels)['seam']
        self.assertTrue(rotated['supported'])
        np.testing.assert_allclose(rotated['center'], [5, -6, 19])
        np.testing.assert_allclose(rotated['length'], 4 * seam['length'])
        json.dumps(rotated, allow_nan=False)

    def test_distinct_boundary_components_stay_distinct(self):
        v, f, selected = _tube()
        v2, f2, selected2 = _tube(.9)
        selected = np.r_[selected, selected2]
        result = joint_evidence(
            np.vstack([v, v2 + [9, 0, 0]]), np.vstack([f, f2 + len(v)]),
            np.ones_like(selected), selected, np.full(len(selected), 101, dtype=np.uint32),
        )['seam']
        self.assertFalse(result['supported'])
        self.assertEqual(result['reason'], 'fragmented_seam')
        self.assertEqual(len(result['components']), 2)
        self.assertGreater(result['components'][0]['length'], result['components'][1]['length'])

    def test_outside_label_can_continue_the_same_tube(self):
        v, f, selected = _tube()
        labels = np.where(selected, 101, 202).astype(np.uint32)
        result = joint_evidence(v, f, selected, selected, labels)
        self.assertFalse(result['seam']['supported'])
        self.assertEqual(len(result['neighbors']), 1)
        self.assertEqual(result['neighbors'][0]['label'], 202)
        self.assertEqual(result['neighbors'][0]['relation'], 'continuation')

    def test_folded_edge_supports_contact_but_not_joint(self):
        v = np.array([[0, 0, 0], [0, 1, 0], [0, 0, 1], [1, 0, 0]], dtype=float)
        f = np.array([[0, 1, 2], [1, 0, 3]])
        selected = np.array([True, False])
        result = joint_evidence(v, f, selected, selected, np.array([101, 202]))
        self.assertEqual(result['neighbors'][0]['relation'], 'contact')
        self.assertFalse(result['neighbors'][0]['supported'])

    def test_coincident_positions_do_not_manufacture_topology(self):
        v = np.array([[0, 0, 0], [0, 1, 0], [0, 0, 1],
                      [0, 0, 0], [0, 1, 0], [1, 0, 0]], dtype=float)
        f = np.array([[0, 1, 2], [4, 3, 5]])
        selected = np.array([True, False])
        labels = np.array([101, 202])
        result = joint_evidence(v, f, selected, selected, labels)
        self.assertEqual(result['neighbors'], [])
        self.assertEqual(result['seam']['reason'], 'no_shared_manifold_edge')

    def test_nonmanifold_edge_is_excluded(self):
        v = np.array([[0, 0, 0], [0, 1, 0], [0, 0, 1],
                      [1, 0, 0], [-1, 0, 0]], dtype=float)
        f = np.array([[0, 1, 2], [1, 0, 3], [1, 0, 4]])
        selected = np.array([True, False, False])
        labels = np.array([101, 202, 303])
        result = joint_evidence(v, f, selected, selected, labels)
        self.assertEqual(result['neighbors'], [])


if __name__ == '__main__':
    unittest.main()
