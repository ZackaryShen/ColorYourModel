import unittest
from unittest.mock import patch

import numpy as np

from figure_ankle import connected
from figure_flexion import _hinge, flexion_regions
from figure_foldfoot import fold_regions
from test_figure_flexion import circular_tube, skeleton_for


PATH = np.array([[-16., 0., 0.], [0., 0., 0.], [0., 0., -11.]])
RADIUS = 1.75


def sample_leg(flare):
    vertices, faces = circular_tube(PATH, radius=RADIUS)
    depth = -vertices[:, 2]
    shoe = np.zeros(len(vertices), bool)
    if flare == 'one_side':
        onset = 3.7 + .7 * vertices[:, 0] / RADIUS
        blend = np.clip((depth - onset) / 1.2, 0, 1)
        growth = .48 * blend * np.clip(.65 - vertices[:, 0] / RADIUS, 0, None)
        vertices[:, 0] -= growth
        shoe = growth > .25
    elif flare == 'cuff':
        vertices[:, :2] *= 1 + .4 * np.clip((depth - 4.3) / 1.2, 0, 1)[:, None]
    return vertices, faces, shoe[faces].all(1)


def recover(vertices, faces, points, parent):
    tri = vertices[faces]
    edges = np.sort(faces[:, [[0, 1], [1, 2], [2, 0]]], axis=2)
    keys = edges[:, :, 0] * len(vertices) + edges[:, :, 1]
    hinges = [_hinge(tri, keys, points, phase) for phase in (0, .025)]
    if any(hinge is None for hinge in hinges):
        raise AssertionError('the synthetic shaft must have two fitted hinges')
    ids = np.flatnonzero(parent)
    return fold_regions(vertices, faces, ids, tri[ids], tri, keys, points, hinges)


class FigureFoldfootTest(unittest.TestCase):
    def test_single_sided_flare_allows_shin_to_continue_around_the_fold(self):
        vertices, faces, shoe = sample_leg('one_side')
        centroids = vertices[faces].mean(1)
        parent = centroids[:, 0] > -5
        result = recover(vertices, faces, PATH, parent)
        self.assertIsNotNone(result)
        self.assertEqual(result['status'], 'review')
        knee, shin = (set(result[key]) for key in ('kneeSide', 'shin'))
        self.assertFalse(knee & shin)
        self.assertLessEqual(knee | shin, set(np.flatnonzero(parent)))
        shin_mask = np.isin(np.arange(len(faces)), list(shin))
        self.assertFalse(np.any(shin_mask & shoe))
        self.assertTrue(connected(faces, shin_mask, len(vertices)))
        self.assertTrue(np.any(shin_mask & (centroids[:, 2] < -4.8)))

    def test_plain_shaft_and_symmetric_cuff_have_no_fold_evidence(self):
        for flare in ('plain', 'cuff'):
            with self.subTest(flare=flare):
                vertices, faces, _ = sample_leg(flare)
                self.assertIsNone(recover(vertices, faces, PATH, np.ones(len(faces), bool)))

    def test_dense_retry_requires_both_hinges_and_asymmetric_flare(self):
        def miss_coarse_phase(tri, keys, points, phase, *, dense_lower=False):
            if not dense_lower and phase > 0:
                return None
            return _hinge(tri, keys, points, phase, dense_lower=dense_lower)

        vertices, faces, shoe = sample_leg('one_side')
        skeleton = skeleton_for(PATH)
        parent = vertices[faces].mean(1)[:, 0] > -5
        with patch('figure_flexion._hinge', side_effect=miss_coarse_phase):
            self.assertIsNone(flexion_regions(vertices, faces, parent, skeleton))
            result = flexion_regions(vertices, faces, parent, skeleton, allow_fold=True)
            self.assertIsNotNone(result)
            self.assertFalse(np.any(shoe[result['shin']]))
            cuff, _, _ = sample_leg('cuff')
            self.assertIsNone(flexion_regions(cuff, faces, parent, skeleton, allow_fold=True))

        def miss_second_phase(tri, keys, points, phase, *, dense_lower=False):
            if phase > 0:
                return None
            return _hinge(tri, keys, points, phase, dense_lower=dense_lower)

        with patch('figure_flexion._hinge', side_effect=miss_second_phase):
            self.assertIsNone(flexion_regions(vertices, faces, parent, skeleton, allow_fold=True))

    def test_boot_without_parent_knee_does_not_supply_joint_evidence(self):
        vertices, faces, _ = sample_leg('one_side')
        parent = vertices[faces].mean(1)[:, 2] < -3.2
        self.assertIsNone(recover(vertices, faces, PATH, parent))

    def test_shifted_pose_keeps_the_measured_surface(self):
        vertices, faces, _ = sample_leg('one_side')
        parent = vertices[faces].mean(1)[:, 0] > -5
        reference = recover(vertices, faces, PATH, parent)
        self.assertIsNotNone(reference)
        for shift in ([.1, .1, 0], [-.2, 0, .12], [.12, 0, -.2], [.2, .2, .2]):
            points = PATH.copy()
            points[1] += shift
            recovered = recover(vertices, faces, points, parent)
            self.assertIsNotNone(recovered)
            for key in ('kneeSide', 'shin'):
                self.assertEqual(recovered[key], reference[key])

    def test_rotating_and_scaling_preserves_face_selection(self):
        vertices, faces, _ = sample_leg('one_side')
        parent = vertices[faces].mean(1)[:, 0] > -5
        result = recover(vertices, faces, PATH, parent)
        rotation = np.array([[.36, -.8, .48], [.48, .6, .64], [-.8, 0., .6]])
        moved = 2.6 * (vertices @ rotation.T) + [7., -4., 12.]
        points = 2.6 * (PATH @ rotation.T) + [7., -4., 12.]
        transformed = recover(moved, faces, points, parent)
        self.assertIsNotNone(result)
        self.assertIsNotNone(transformed)
        for key in ('kneeSide', 'shin'):
            self.assertEqual(result[key], transformed[key])


if __name__ == '__main__':
    unittest.main()
