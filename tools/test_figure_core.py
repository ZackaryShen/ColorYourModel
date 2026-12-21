import unittest

import numpy as np
from scipy.spatial import cKDTree

from figure_core import anatomical_trunk, torso_core
from figure_routes import ROOT_RADIUS_RATIO


def surface(waist):
    # Two round volumes with a variable constriction between them.
    z = np.linspace(-21, 21, 211)[:, None]
    radius = np.sqrt(np.maximum(0, 9**2 - (np.abs(z)-12)**2))
    radius = np.maximum(radius, waist * (np.abs(z) < 12))
    theta = np.arange(96) * (2*np.pi/96)
    rings = np.stack(np.broadcast_arrays(radius*np.cos(theta), radius*np.sin(theta), z), axis=2)
    if not waist:
        rings = rings[np.abs(z[:, 0]) >= 3]
    # Give the mesh distinct principal axes and room for extremities.
    return np.vstack([rings.reshape(-1, 3), [60, 0, 0], [-60, 0, 0], [0, 48, 0], [0, -48, 0]])


class TorsoCoreTest(unittest.TestCase):
    prior = np.array([[2., 0, 10], [-2., 1, -11]])

    def test_thick_core_improves_both_centers_and_reaches_surface(self):
        v = surface(7)
        tree = cKDTree(v)
        result = torso_core(v, tree, self.prior)
        np.testing.assert_allclose(result, [[0, 0, 12], [0, 0, -12]], atol=1)
        self.assertLessEqual(tree.query(result)[0].max(),
                             ROOT_RADIUS_RATIO*np.linalg.norm(result[0]-result[1]))

    def test_independent_of_print_orientation_and_units(self):
        v = surface(7)
        rotation, _ = np.linalg.qr([[3., 2, -1], [1, -3, 2], [3, 4, 5]])

        def transform(points):
            return points @ rotation * .02 + [3., -1., 5.]

        expected = transform(torso_core(v, cKDTree(v), self.prior))
        moved = transform(v)
        actual = torso_core(moved, cKDTree(moved), transform(self.prior))
        np.testing.assert_allclose(actual, expected, atol=1e-7)

    def test_gap_or_thin_neck_cannot_support_trunk(self):
        for waist in (0, 2):
            v = surface(waist)
            np.testing.assert_array_equal(torso_core(v, cKDTree(v), self.prior), self.prior)

    def test_no_remote_snap_or_axis_guess(self):
        v = surface(7)
        far = self.prior + [45, 0, 0]
        np.testing.assert_array_equal(torso_core(v, cKDTree(v), far), far)
        symmetric = v[:-4]
        np.testing.assert_array_equal(torso_core(symmetric, cKDTree(symmetric), self.prior), self.prior)


class AnatomicalTrunkTest(unittest.TestCase):
    def test_shoulder_moves_toward_sustained_taper(self):
        core = np.array([[0., 0, 0], [0., 0, -20]])
        z = np.linspace(-32, 24, 281)[:, None]
        theta = np.arange(96) * (2*np.pi/96)
        radius = np.clip(8 - .6*(z-6), 2, 8)

        def tree(profile, azimuths=theta):
            rings = np.broadcast_arrays(profile*np.cos(azimuths), profile*np.sin(azimuths), z)
            return cKDTree(np.stack(rings, axis=-1).reshape(-1, 3))

        moved = anatomical_trunk(tree(radius), core)
        self.assertGreater(moved[0, 2], 4)
        self.assertLess(moved[0, 2], 8)
        np.testing.assert_array_equal(moved[1], core[1])
        np.testing.assert_array_equal(core[0], [0, 0, 0])

        broad = np.full_like(radius, 8)
        rebounding = np.maximum(radius, np.clip(.9*(z-9), 0, 8))
        already_at_taper = np.clip(8 - .6*z, 2, 8)
        for profile in (broad, rebounding, already_at_taper):
            np.testing.assert_array_equal(anatomical_trunk(tree(profile), core), core)

        # The open half shell has the same axial clearance curve but
        # provides no transverse enclosure around the inferred shoulder.
        open_shell = tree(radius, theta[:len(theta)//2])
        np.testing.assert_array_equal(anatomical_trunk(open_shell, core), core)
