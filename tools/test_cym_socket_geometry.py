import unittest

import numpy as np
from cym_socket_geometry import (
    _depth_candidate,
    _flat_seeds,
    _topology,
    propose_socket_candidates,
)


def _recess(profile, *, depth=1.1, through=False):
    profile = np.array(profile, dtype=float)
    n = len(profile)
    outer = profile * 2.1
    levels = [(outer, 0.0), (profile, 0.0), (profile, -depth), (outer, -depth - 1.0)]
    vertices = np.concatenate([np.c_[xy, np.full(n, z)] for xy, z in levels])
    vertices = np.vstack([vertices, [0.0, 0.0, -depth - 1.0], [0.0, 0.0, -depth]])
    faces, interior = [], []
    for i in range(n):
        j = (i + 1) % n
        faces.extend([[i, j, n + j], [i, n + j, n + i]])
        interior.extend([False, False])
        faces.extend([[n + i, n + j, 2 * n + j], [n + i, 2 * n + j, 2 * n + i]])
        interior.extend([True, True])
        faces.extend([[j, i, 3 * n + i], [j, 3 * n + i, 3 * n + j]])
        interior.extend([False, False])
        if through:
            faces.extend([[3 * n + j, 3 * n + i, 2 * n + i], [3 * n + j, 2 * n + i, 2 * n + j]])
            interior.extend([False, False])
        else:
            faces.extend([[4 * n, 3 * n + j, 3 * n + i], [4 * n + 1, 2 * n + i, 2 * n + j]])
            interior.extend([False, True])
    return vertices, np.asarray(faces), np.full(len(faces), 791, np.uint32), np.asarray(interior)


def _circle(count):
    angle = np.linspace(0, 2 * np.pi, count, endpoint=False)
    return np.c_[np.cos(angle), np.sin(angle)]


_RECTANGLE = [[-1.5, -0.8], [1.5, -0.8], [1.5, 0.8], [-1.5, 0.8]]
_IRREGULAR = [[-1.6, -0.45], [-0.5, -0.85], [0.8, -0.7], [1.5, -0.3], [1.1, 0.6], [0.2, 0.9], [-0.9, 0.65]]


def _propose(mesh):
    return propose_socket_candidates(*mesh[:3], parent=791)


class SocketGeometryTests(unittest.TestCase):
    def test_round_and_nonround_blind_recesses_preserve_all_native_wall_and_floor_faces(self):
        for profile in (_circle(28), _RECTANGLE, _IRREGULAR):
            with self.subTest(profile=len(profile)):
                mesh = _recess(profile)
                proposals, stats = _propose(mesh)
                self.assertEqual(stats["proposed"], 1)
                ids, facts = proposals[0]
                np.testing.assert_array_equal(ids, np.flatnonzero(mesh[3]))
                self.assertEqual(ids.dtype, np.uint32)
                self.assertEqual(facts["parent"], 791)
                np.testing.assert_allclose(facts["normalWorld"], [0, 0, 1], atol=1.0e-12)
                self.assertGreater(facts["evidence"]["visibleFloorFraction"], 0.85)

    def test_depth_basin_alone_recovers_native_irregular_wall_and_floor(self):
        for depth in (1.5, 0.10):
            v, f, _, expected = _recess(_IRREGULAR, depth=depth)
            ids = np.arange(len(f))
            mesh = _topology(v, f, ids)
            references, inverse = np.unique(mesh.faces, return_inverse=True)
            compact = v[references], inverse.reshape(-1, 3)
            candidates = [_depth_candidate(v, f, ids, mesh, seed, compact) for seed in _flat_seeds(v, mesh)]
            accepted = [row for row in candidates if row is not None]
            if depth < 0.2:
                self.assertEqual(accepted, [])
            else:
                self.assertEqual(len(accepted), 1)
                np.testing.assert_array_equal(accepted[0][0], expected)

    def test_through_hole_and_shallow_impression_are_excluded(self):
        for mesh in (_recess(_RECTANGLE, through=True), _recess(_RECTANGLE, depth=0.07)):
            self.assertEqual(_propose(mesh)[0], [])

    def test_hidden_bottom_is_excluded(self):
        v, f, labels, mask = _recess(_RECTANGLE)
        level = np.array([[-2.0, -2.0, 0.3], [2.0, -2.0, 0.3], [2.0, 2.0, 0.3], [-2.0, 2.0, 0.3]])
        f = np.vstack([f, len(v) + np.array([[0, 1, 2], [0, 2, 3]])])
        v = np.concatenate([v, level])
        labels = np.r_[labels, np.uint32(62), np.uint32(62)]
        self.assertEqual(_propose((v, f, labels, mask))[0], [])

    def test_broken_wall_and_unmatched_label_are_excluded(self):
        v, f, labels, mask = _recess(_RECTANGLE)
        keep = np.ones(len(f), dtype=bool)
        keep[2:4] = False
        self.assertEqual(_propose((v, f[keep], labels[keep], mask[keep]))[0], [])
        labels[2:4] = 0
        self.assertEqual(_propose((v, f, labels, mask))[0], [])

    def test_native_order_and_pose_invariance(self):
        v, f, labels, mask = _recess(_IRREGULAR)
        rng = np.random.default_rng(825)
        for scale in (0.001, 1000):
            rotation, _ = np.linalg.qr(rng.normal(size=(3, 3)))
            rotation[:, -1] *= np.linalg.det(rotation)
            vertices, faces = rng.permutation(len(v)), rng.permutation(len(f))
            shifted = (v[vertices] @ rotation) * scale + [12.0, -25.0, 4.0]
            indexed = np.argsort(vertices)[f[faces]]
            proposals, stats = _propose((shifted, indexed, labels[faces], mask[faces]))
            self.assertEqual(stats["proposed"], 1)
            np.testing.assert_array_equal(proposals[0][0], np.flatnonzero(mask[faces]))
            np.testing.assert_allclose(proposals[0][1]["normalWorld"], [0, 0, 1] @ rotation, atol=1.0e-9)

    def test_multiple_blind_recesses_within_same_leaf(self):
        v, f, labels, mask = _recess(_RECTANGLE)
        second_v = v + [14.0, -3.0, 4.0]
        moved = np.vstack([v, second_v]), np.vstack([f, f + len(v)]), np.tile(labels, 2)
        proposals, stats = _propose(moved)
        self.assertEqual(stats["proposed"], 2)
        np.testing.assert_array_equal(
            np.sort(np.concatenate([ids for ids, _ in proposals])), np.flatnonzero(np.tile(mask, 2))
        )


if __name__ == "__main__":
    unittest.main()
