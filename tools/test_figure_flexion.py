import unittest
from unittest.mock import Mock

import numpy as np

from figure_flexion import flexion_regions
from figure_knee_review import review_unsplit


def circular_tube(points, radius=1.7):
    """Sweep circular rings along a planar three-point path with a miter at the bend."""
    points = np.asarray(points, dtype=float)
    incoming, outgoing = np.diff(points, axis=0)
    incoming /= np.linalg.norm(incoming)
    outgoing /= np.linalg.norm(outgoing)
    middle = incoming + outgoing
    middle /= np.linalg.norm(middle)
    centers = np.concatenate([
        np.linspace(points[0], points[1], 31, endpoint=False),
        np.linspace(points[1], points[2], 32),
    ])
    tangents = np.repeat([incoming, middle, outgoing], [31, 1, 31], axis=0)
    binormal = np.array([0, 1, 0])
    normals = np.cross(tangents, binormal)
    sides = 24
    angle = np.arange(sides) * 2 * np.pi / sides
    ring = (np.cos(angle)[None, :, None] * binormal
            + np.sin(angle)[None, :, None] * normals[:, None, :])
    v = (centers[:, None, :] + radius * ring).reshape(-1, 3)
    f = []
    for row in range(len(centers) - 1):
        for side in range(sides):
            a = row * sides + side
            b = row * sides + (side + 1) % sides
            f.extend(((a, b, a + sides), (b, b + sides, a + sides)))
    return v, np.asarray(f)


def skeleton_for(points):
    return dict(trunk={'index': 1}, branches=[
        dict(kind='arm', index=2, fits=[]),
        dict(kind='leg', index=3, fits=[dict(points=np.asarray(points), views=['A', 'B', 'C'])]),
    ])


class FigureFlexionTest(unittest.TestCase):
    def setUp(self):
        self.path = np.array([[-10., 0., 0.], [0., 0., 0.], [0., 0., -10.]])
        self.v, self.f = circular_tube(self.path)
        self.centers = self.v[self.f].mean(axis=1)
        # The parent ends partway up the thigh but the mesh carries the full tube.
        self.parent = self.centers[:, 0] > -4
        self.landmarks = self.path.copy()
        self.landmarks[1] += [.19, .13, -.17]
        self.skeleton = skeleton_for(self.landmarks)

    def test_right_angle_bend_identifies_joint_and_lower_shaft(self):
        result = flexion_regions(self.v, self.f, self.parent, self.skeleton)
        self.assertIsNotNone(result)
        np.testing.assert_allclose(result['center'], self.path[1], atol=.2)
        knee, shin = (set(result[key]) for key in ('kneeSide', 'shin'))
        self.assertTrue(knee)
        self.assertTrue(shin)
        self.assertFalse(knee & shin)
        self.assertLessEqual(knee | shin, set(np.flatnonzero(self.parent)))

        knee_centers = self.centers[sorted(knee)]
        self.assertLess(np.linalg.norm(knee_centers, axis=1).max(), 2.8)
        shin_centers = self.centers[sorted(shin)]
        self.assertTrue(np.all((-9 < shin_centers[:, 2]) & (shin_centers[:, 2] < -2)))
        self.assertLess(np.abs(shin_centers[:, 0]).max(), 1.8)

    def test_rigid_transform_and_uniform_scaling_preserve_face_selection(self):
        result = flexion_regions(self.v, self.f, self.parent, self.skeleton)
        self.assertIsNotNone(result)
        rotation = np.array([[.36, -.8, .48], [.48, .6, .64], [-.8, 0., .6]])
        translation = np.array([7., -11., 5.])
        for scale in (.3, 1., 4.):
            with self.subTest(scale=scale):
                v = scale * (self.v @ rotation.T) + translation
                landmarks = scale * (self.landmarks @ rotation.T) + translation
                moved = flexion_regions(v, self.f, self.parent, skeleton_for(landmarks))
                self.assertIsNotNone(moved)
                np.testing.assert_allclose(
                    moved['center'], scale * (np.asarray(result['center']) @ rotation.T) + translation,
                    atol=1e-6,
                )
                for key in ('kneeSide', 'shin'):
                    self.assertEqual(set(moved[key]), set(result[key]))

    def test_disconnected_bend_cannot_trigger_visual_review(self):
        # The leg-shaped tube has no route to either end of this torso.
        trunk = [[-10, 10, 8], [-10, 10, 0]]
        v = np.vstack([self.v, trunk, [-10, 12, 4]])
        f = np.vstack([self.f, len(self.v) + np.arange(3)])
        labels = np.r_[self.parent.astype(int), 0]
        skeleton = dict(self.skeleton, trunk=trunk)
        self.assertIsNotNone(flexion_regions(v, f, labels == 1, skeleton))
        infer = Mock()
        self.assertEqual(review_unsplit(None, v, f, labels, 0, [1], skeleton, infer), {})
        infer.assert_not_called()

    def test_single_sided_boot_cannot_stand_in_for_a_knee(self):
        boot = self.centers[:, 2] < -1.6
        self.assertIsNone(flexion_regions(self.v, self.f, boot, self.skeleton))

    def test_competing_legs_in_the_same_parent_are_ambiguous(self):
        arm, leg = self.skeleton['branches']
        skeleton = dict(self.skeleton, branches=[arm, leg, dict(leg, index=4)])
        self.assertIsNone(flexion_regions(self.v, self.f, self.parent, skeleton))

    def test_straight_tube_cannot_supply_a_joint(self):
        path = np.array([[0., 0., 10.], [0., 0., 0.], [0., 0., -10.]])
        v, f = circular_tube(path)
        self.assertIsNone(flexion_regions(v, f, np.ones(len(f), bool), skeleton_for(path)))

    def test_collapsed_cross_sections_cannot_supply_a_joint(self):
        v, f = circular_tube(self.path, radius=0.)
        self.assertIsNone(flexion_regions(v, f, self.parent, self.skeleton))

    def test_coincident_knee_and_ankle_cannot_supply_a_shin(self):
        landmarks = self.landmarks.copy()
        landmarks[2] = landmarks[1]
        self.assertIsNone(flexion_regions(self.v, self.f, self.parent, skeleton_for(landmarks)))

    def test_leg_without_trunk_evidence_is_not_classified(self):
        skeleton = dict(self.skeleton)
        del skeleton['trunk']
        self.assertIsNone(flexion_regions(self.v, self.f, self.parent, skeleton))

    def test_leg_without_arm_evidence_is_not_classified(self):
        skeleton = dict(self.skeleton, branches=self.skeleton['branches'][1:])
        self.assertIsNone(flexion_regions(self.v, self.f, self.parent, skeleton))


if __name__ == '__main__':
    unittest.main()
