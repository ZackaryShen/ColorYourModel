"""Native triangle fixtures for shoe soles and skin/sole boundary proposals."""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from scipy.spatial.transform import Rotation

from cym_footwear import propose_footwear
from cym_surface import _face_geometry


_SHOE, _FOOT, _STRAP = 17, 82, 91
_NAMES = {_SHOE: 'footwear', _FOOT: 'bare foot', _STRAP: 'strap'}


def _rings(profile, *, count=96, bottom_offset=0.):
    """Close a family of elliptical cross sections with heel rise or tread."""
    radians = np.arange(count) * (2 * np.pi / count)
    ellipse = np.column_stack((np.cos(radians), .54 * np.sin(radians)))
    vertices, triangles = [], []
    for i, (height, radius) in enumerate(profile):
        heel = bottom_offset * np.maximum(ellipse[:, 0], 0)**3 if i < 2 else 0.
        z = np.full(count, height) + heel
        vertices.extend(np.column_stack((radius * ellipse, z)))
    lower, upper = len(vertices), len(vertices) + 1
    vertices.extend([[0, 0, profile[0][0] + bottom_offset / 2], [0, 0, profile[-1][0]]])
    a = np.arange(count)
    b = np.roll(a, -1)
    for band in range(len(profile) - 1):
        rows = count * band + np.column_stack((a, b, a + count, b, b + count, a + count))
        triangles.extend(rows.reshape(-1, 3))
    triangles.extend(np.column_stack((np.full(count, lower), b, a)))
    top = count * (len(profile) - 1)
    triangles.extend(np.column_stack((np.full(count, upper), a + top, b + top)))
    return np.asarray(vertices, dtype=float), np.asarray(triangles, dtype=np.uint32)


def _scene(v, f, labels):
    return SimpleNamespace(v=v, f=f, names=_NAMES.copy(),
                           regions=SimpleNamespace(labels=np.asarray(labels, dtype=np.uint32)))


def _shoe():
    profile = [(-.26, .94), (-.22, 1), (-.14, 1), (-.122, .99), (-.101, .91),
               (-.088, .88), (-.055, .88), (.04, .87), (.16, .82), (.27, .56), (.31, .1)]
    v, f = _rings(profile, count=80, bottom_offset=-.12)
    return _scene(v, f, np.full(len(f), _SHOE)), v[f].mean(axis=1)[:, 2] < -.088


def _sandal():
    profile = [(-.15, .93), (-.13, .99), (-.09, 1), (-.06, 1), (-.04, .995), (-.02, .986),
               (0, .96), (.025, .93), (.05, .924), (.08, .92), (.16, .88), (.25, .60), (.31, .12)]
    v, f = _rings(profile, count=104)
    x, _, z = v[f].mean(axis=1).T
    labels = np.where(z < -.035, _SHOE, _FOOT)
    labels[(x > .1) & (z > .16)] = _STRAP
    return _scene(v, f, labels), z < .025


def _mask(size, ids):
    result = np.zeros(size, dtype=bool)
    result[ids] = True
    return result


class FootwearTests(unittest.TestCase):
    def _propose(self, scene, footwear=_SHOE, foot=None, strap=None):
        before = scene.regions.labels.copy()
        names = scene.names.copy()
        for array in (scene.v, scene.f, scene.regions.labels):
            array.setflags(write=False)
        faces, stats = propose_footwear(scene, footwear, foot, strap)
        self.assertEqual(faces.dtype, np.dtype(np.intp))
        np.testing.assert_array_equal(faces, np.unique(faces))
        np.testing.assert_array_equal(scene.regions.labels, before)
        self.assertEqual(scene.names, names)
        self.assertTrue(np.all(before[faces] == (foot if foot is not None else footwear)))
        self.assertGreater(stats['selectedArea'], 0)
        self.assertEqual(stats['selectedFaces'], len(faces))
        json.dumps(stats, allow_nan=False)
        return _mask(len(before), faces)

    def test_closed_stepped_shoe_splits_and_follows_its_own_pose_and_scale(self):
        scene, expected = _shoe()
        result = self._propose(scene)
        _, area = _face_geometry(scene.v, scene.f)
        self.assertGreater(area[expected & result].sum() / area[expected | result].sum(), .88)

        rotation = Rotation.from_euler('xyz', [31, -67, 110], degrees=True)
        moved = 6.3 * rotation.apply(scene.v) + [7, -3, 200]
        moved_scene = _scene(moved, scene.f, scene.regions.labels)
        np.testing.assert_array_equal(result, self._propose(moved_scene))

    def test_sandal_proposes_exposed_foot_faces_only_and_preserves_strap(self):
        scene, expected = _sandal()
        added = self._propose(scene, foot=_FOOT, strap=_STRAP)
        _, area = _face_geometry(scene.v, scene.f)
        bottom = added | (scene.regions.labels == _SHOE)
        self.assertGreater(area[bottom & expected].sum() / area[bottom | expected].sum(), .90)
        self.assertFalse(np.any(added & (scene.regions.labels == _STRAP)))

        rotation = Rotation.from_euler('xyz', [-75, 13, 31], degrees=True)
        moved = 13.8 * rotation.apply(scene.v) + [-450, -8, 44]
        moved_scene = _scene(moved, scene.f, scene.regions.labels)
        np.testing.assert_array_equal(added, self._propose(moved_scene, foot=_FOOT, strap=_STRAP))

    def test_second_fit_keeps_a_mostly_aligned_rim_with_one_small_gap(self):
        scene, _ = _sandal()
        first = self._propose(scene, foot=_FOOT, strap=_STRAP)
        labels = scene.regions.labels.copy()
        labels[first] = _SHOE
        x, y, depth = scene.v[scene.f].mean(axis=1).T
        arc = np.abs(np.arctan2(y, x)) < np.deg2rad(17)
        small_gap = first & arc & (depth > -.005)
        self.assertTrue(small_gap.any())
        labels[small_gap] = _FOOT
        almost_aligned = _scene(scene.v, scene.f, labels)
        with self.assertRaisesRegex(ValueError, 'existing footwear boundary'):
            propose_footwear(almost_aligned, _SHOE, _FOOT, _STRAP)

    def test_detached_shell_with_the_same_labels_cannot_join_the_main_sole(self):
        scene, _ = _sandal()
        baseline = self._propose(scene, foot=_FOOT, strap=_STRAP)
        other = scene.v * .1 + [0., 1.5, -.025]
        merged = _scene(np.vstack((scene.v, other)), np.vstack((scene.f, scene.f + len(scene.v))),
                        np.tile(scene.regions.labels, 2))
        revised = self._propose(merged, foot=_FOOT, strap=_STRAP)
        np.testing.assert_array_equal(revised[:len(baseline)], baseline)
        self.assertFalse(revised[len(baseline):].any())

    def test_sandal_keeps_a_substantial_part_of_the_exposed_foot(self):
        scene, _ = _sandal()
        z = scene.v[scene.f].mean(axis=1)[:, 2]
        labels = np.where(z < -.035, _SHOE, np.where(z < .035, _FOOT, _STRAP))
        narrow_foot = _scene(scene.v, scene.f, labels)
        with self.assertRaisesRegex(ValueError, 'too much of the foot'):
            propose_footwear(narrow_foot, _SHOE, _FOOT, _STRAP)

    def test_smooth_part_has_no_sole_evidence(self):
        angles = np.linspace(-np.pi/2 + .01, np.pi/2 - .01, 35)
        v, f = _rings([(.34 * np.sin(a), np.cos(a)) for a in angles])
        scene = _scene(v, f, np.full(len(f), _SHOE))
        with self.assertRaisesRegex(ValueError, 'perimeter|direction'):
            propose_footwear(scene, _SHOE)

    def test_planar_open_patch_and_degenerate_faces_raise(self):
        scene, _ = _shoe()
        planar = scene.v.copy()
        planar[:, 2] = 0.
        for vertices in (planar, np.zeros_like(scene.v)):
            with self.subTest(vertices=vertices[0]):
                with self.assertRaises(ValueError):
                    propose_footwear(_scene(vertices, scene.f, scene.regions.labels), _SHOE)

    def test_open_missing_shoe_quarter_does_not_get_a_whole_sole_split(self):
        scene, _ = _shoe()
        x, y, _ = scene.v[scene.f].mean(axis=1).T
        shallow = (x > 0) & (y > 0)
        scene.regions.labels[shallow] = 199
        with self.assertRaises(ValueError):
            propose_footwear(scene, _SHOE)

    def test_inputs_reject_unnamed_missing_equal_and_bool_labels(self):
        scene, _ = _sandal()
        for args in ((5,), (_SHOE, _SHOE), (_SHOE, _FOOT, _FOOT), (True,), (_SHOE, _FOOT, 5)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                propose_footwear(scene, *args)
        del scene.names[_STRAP]
        with self.assertRaises(ValueError):
            propose_footwear(scene, _SHOE, _FOOT, _STRAP)

    def test_small_selection_budget_and_nonfinite_geometry_raise(self):
        scene, _ = _shoe()
        with patch('cym_footwear._MAX_LOCAL_FACES', 40):
            with self.assertRaisesRegex(ValueError, 'at most'):
                propose_footwear(scene, _SHOE)
        labels = np.zeros_like(scene.regions.labels)
        labels[:4] = _SHOE
        with self.assertRaisesRegex(ValueError, 'Too few'):
            propose_footwear(_scene(scene.v, scene.f, labels), _SHOE)
        scene.v[0, 0] = np.nan
        with self.assertRaisesRegex(ValueError, 'finite'):
            propose_footwear(scene, _SHOE)

    def test_foreign_nonmanifold_incidence_is_not_manifold_support(self):
        scene, _ = _sandal()
        old = scene.regions.labels
        # Every native foot/sole shared edge gets a third incidence, while
        # existing foot and shoe triangles keep their original winding/labels.
        donors = scene.f[old == _FOOT]
        duplicated = _scene(scene.v, np.concatenate((scene.f, donors)),
                            np.r_[old, np.full(len(donors), 199)])
        with self.assertRaisesRegex(ValueError, 'shared boundary'):
            propose_footwear(duplicated, _SHOE, _FOOT, _STRAP)


if __name__ == '__main__':
    unittest.main()
