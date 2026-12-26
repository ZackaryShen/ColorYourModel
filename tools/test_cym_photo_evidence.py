"""Projection and occlusion controls independent of camera estimation and palette extraction."""
import unittest

import numpy as np
from PIL import Image

from cym_photo_evidence import observe_camera, common_observations, summarize_regions


def camera():
    return dict(camera=dict(projection='orthographic', basis=np.diag([1., -1., 1.]).tolist(),
                            scale=1., origin=[0., 0., 0.], offset=[0., 0.]))


def sheet(x, y, nx, ny, step=1., z=0.):
    xx, yy = np.meshgrid(x + step * np.arange(nx + 1), y + step * np.arange(ny + 1))
    v = np.column_stack((xx.ravel(), -yy.ravel(), np.full(xx.size, z)))
    j = np.arange(len(v)).reshape(xx.shape)[:-1, :-1].ravel()
    f = np.stack([j, j + nx + 1, j + 1, j + 1, j + nx + 1, j + nx + 2], 1)
    return v, f.reshape(-1, 3).astype(np.uint32)


def stack(*meshes):
    v, f = [], []
    offset = 0
    for vertices, faces in meshes:
        v.append(vertices)
        f.append(faces + offset)
        offset += len(vertices)
    return np.concatenate(v), np.concatenate(f)


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new('RGBA', (64, 64))
        self.colors = np.ones((64, 64), np.uint16)
        self.strength = np.ones((64, 64), np.float32)

    def observe(self, v, f, parents=None, pose=None):
        return observe_camera(v, f, self.image, pose or camera(), self.colors, self.strength,
                              np.ones(len(f), np.uint32) if parents is None else parents)

    def test_dense_facelets_do_not_leak_to_disconnected_hidden_sheet(self):
        a = sheet(8, 8, 72, 72, .24)
        b = sheet(8, 8, 72, 72, .24, -.01)
        v, f = stack(a, b)
        out = self.observe(v, f)
        self.assertGreater(np.mean(out.colors[:len(a[1])] == 1), .9)
        self.assertFalse(np.any(out.colors[len(a[1]):]))
        self.assertLess(out.samples.sum(), len(a[1]) // 10)

    def test_obscured_patch_and_minuscule_visible_corner_do_not_backfill(self):
        v, f = stack(sheet(4, 4, 1, 1, 50), sheet(4, 4, 1, 1, 49, 1))
        out = self.observe(v, f)
        self.assertTrue((out.colors == [0, 0, 1, 1]).all())
        self.assertFalse(np.any(out.samples[:2]))

    def test_mixed_triangles_are_not_given_the_plurality_color(self):
        self.colors[:, 30:] = 2
        v, f = sheet(6, 6, 1, 1, 48)
        self.assertFalse(np.any(self.observe(v, f).colors))

    def test_weak_evidence_and_out_of_frame_are_unknown(self):
        self.strength[:] = .05
        v, f = stack(sheet(5, 5, 4, 4, 6), sheet(-64, -64, 2, 2, 12))
        self.assertFalse(np.any(self.observe(v, f).colors))

    def test_no_borrowing_support_from_adjacent_parent(self):
        v, f = sheet(4, 4, 20, 20, .8)
        parents = np.ones(len(f), np.uint32)
        parents[105] = 8
        out = self.observe(v, f, parents)
        self.assertEqual(out.colors[105], 0)
        self.assertGreater(np.count_nonzero(out.colors), 500)

    def test_face_order_and_camera_units(self):
        self.colors[:, 29:] = 2
        v, f = sheet(8, 8, 16, 16, 3)
        order = np.random.default_rng(42).permutation(len(f))
        pose = camera()
        pose['camera'].update(scale=.25, origin=[20, -3, 6])
        original = self.observe(v, f)
        changed = self.observe(v * 4 + [20, -3, 6], f[order], pose=pose)
        self.assertEqual(set(original.colors), {1, 2})
        np.testing.assert_array_equal(original.colors[order], changed.colors)

    def test_competing_cameras_must_agree_on_face_and_color(self):
        self.colors[:, 32:] = 2
        v, f = sheet(8, 8, 12, 12, 4)
        front = self.observe(v, f)
        rotated = camera()
        rotated['camera'].update(basis=np.diag([-1., 1., 1.]).tolist(), offset=[64., 64.])
        other = self.observe(v, f, pose=rotated)
        self.assertTrue(np.all(front.colors != other.colors))
        self.assertFalse(np.any(common_observations([front, other]).colors))
        confirmed = common_observations([front, front])
        np.testing.assert_array_equal(front.samples, confirmed.samples)

    def test_summary_is_area_weighted_and_ignores_unnamed_leaves(self):
        self.colors[:, 32:] = 2
        v, f = stack(sheet(4, 4, 40, 40, .5), sheet(36, 4, 2, 2, 10), sheet(36, 30, 1, 1, 20))
        parents = np.full(len(f), 123, np.uint32)
        parents[-2:] = 452
        obs = self.observe(v, f, parents)
        rows = summarize_regions(v, f, parents, {123:'shell'}, obs)
        self.assertEqual([r['label'] for r in rows], [123])
        self.assertAlmostEqual(rows[0]['observedAreaFraction'], 1., delta=.05)
        self.assertEqual(len(rows[0]['evidence']), 2)
        for item in rows[0]['evidence']:
            self.assertAlmostEqual(item['areaFraction'], .5, delta=.03)
            self.assertGreater(item['pixels'], 300)

    def test_contracts_and_empty_evidence(self):
        v, f = sheet(1, 1, 3, 3, 4)
        with self.assertRaises(ValueError):
            common_observations([])
        with self.assertRaises(ValueError):
            self.observe(v, f, np.ones(len(f) - 1))
        self.colors.fill(0)
        out = self.observe(v, f)
        self.assertFalse(np.any(out.colors))
        self.strength[0, 0] = np.nan
        with self.assertRaises(ValueError):
            self.observe(v, f)
