"""Circular suggestions preserve existing native islands and their identity."""

import unittest

import numpy as np
from cym_circular_pieces import propose_circular_pieces


def _box(center, radius, angle=0.0):
    points = (
        np.array(
            [
                [-1.0, -1.0, -1.0],
                [1.0, -1.0, -1.0],
                [1.0, 1.0, -1.0],
                [-1.0, 1.0, -1.0],
                [-1.0, -1.0, 1.0],
                [1.0, -1.0, 1.0],
                [1.0, 1.0, 1.0],
                [-1.0, 1.0, 1.0],
            ]
        )
        * radius
    )
    c, s = np.cos(angle), np.sin(angle)
    vertices = points @ np.array([[c, s, 0.0], [-s, c, 0.0], [0.0, 0.0, 1.0]]) + center
    faces = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7]]
    for i in range(4):
        j = (i + 1) % 4
        faces.extend([[i, j, j + 4], [i, j + 4, i + 4]])
    return vertices, np.array(faces)


def _combine(*parts):
    v, f, labels = [], [], []
    count = 0
    for vertices, faces, owned in parts:
        v.append(vertices)
        f.append(faces + count)
        labels.append(owned)
        count += len(vertices)
    return np.concatenate(v), np.concatenate(f), np.concatenate(labels)


def _orbit(
    *,
    count=8,
    angles=None,
    height=0.0,
    connected=False,
    outlier=None,
    major=0.16,
    radius=2.0,
):
    parts = []
    angles = (
        np.arange(count) * (2 * np.pi / count) if angles is None else np.asarray(angles)
    )
    for i, angle in enumerate(angles):
        center = [radius * np.cos(angle), radius * np.sin(angle), height]
        scale = np.array([0.08, 0.067, major])
        if i == outlier:
            scale *= 1.9
        vertices, faces = _box(center, scale, angle)
        labels = np.full(len(faces), 7, dtype=np.uint32)
        if connected:
            labels[:2] = 4
        parts.append((vertices, faces, labels))
    return _combine(*parts)


def _stripes():
    count = 16
    a = 2 * np.pi * np.arange(count) / count
    profile = np.c_[np.cos(a), np.sin(a)]
    v = np.vstack(
        [np.c_[profile, np.full(count, h)] for h in (-1.0, 0.0, 1.0)]
        + [np.array([[0.0, 0.0, -1.0], [0.0, 0.0, 1.0]])]
    )
    f, labels = [], []
    for i in range(count):
        j = (i + 1) % count
        for level in (0, 1):
            x, y = level * count, (level + 1) * count
            f.extend([[x + i, x + j, y + j], [x + i, y + j, y + i]])
            labels.extend([7 if i % 2 == 0 else 4] * 2)
        f.extend([[3 * count, j, i], [3 * count + 1, 2 * count + i, 2 * count + j]])
        labels.extend([4, 4])
    return v, np.asarray(f), np.asarray(labels)


def _rows(mesh, **options):
    return propose_circular_pieces(*mesh, parent=7, **options)[0]


class CircularPieceTests(unittest.TestCase):
    def test_exact_detached_components_and_wraparound_spatial_order(self):
        v, f, labels = _orbit()
        rows = _rows((v, f, labels), camera_hints=False)
        self.assertEqual(len(rows), 1)
        ring = rows[0]
        self.assertEqual(ring["arrangement"], "circular_pieces")
        self.assertRegex(ring["rowId"], r"^circle-[0-9a-f]{20}$")
        self.assertEqual([m["pieceId"] for _, m in ring["members"]], list(range(1, 9)))
        np.testing.assert_allclose(ring["angularSpacingDegrees"], [45] * 8)
        for i, (native, evidence) in enumerate(ring["members"]):
            np.testing.assert_array_equal(native, np.arange(i * 12, (i + 1) * 12))
            self.assertEqual(native.dtype, np.uint32)
            self.assertEqual(evidence["attachment"]["topology"], "detached")

    def test_common_compact_attachment_keeps_exact_existing_native_boundaries(self):
        mesh = _orbit(connected=True)
        result = _rows(mesh, camera_hints=False)
        self.assertEqual(len(result), 1)
        for i, (native, evidence) in enumerate(result[0]["members"]):
            np.testing.assert_array_equal(native, np.arange(i * 12 + 2, (i + 1) * 12))
            self.assertEqual(evidence["attachment"]["parentLabel"], 4)
            self.assertEqual(evidence["attachment"]["edges"], 4)

    def test_ring_assembled_of_band_stripes_is_not_a_repeated_part(self):
        v, f, labels = _stripes()
        self.assertEqual(_rows((v, f, labels), camera_hints=False), [])

    def test_close_angular_mates_on_two_height_levels_are_not_mixed(self):
        rings = _combine(_orbit(height=0.12), _orbit(height=0.0))
        rows = _rows(rings, camera_hints=False)
        self.assertEqual(len(rows), 2)
        heights = sorted(round(row["centerWorld"][2], 3) for row in rows)
        self.assertEqual(heights, [0.0, 0.12])
        self.assertTrue(all(len(row["members"]) == 8 for row in rows))
        ambiguous = _combine(_orbit(height=0.015), _orbit(height=0.0))
        self.assertEqual(_rows(ambiguous, camera_hints=False), [])

    def test_partial_or_irregular_or_wrong_role_orbits_are_excluded(self):
        full = np.arange(8) * np.pi / 4
        cases = (
            _orbit(angles=full[:6]),
            _orbit(
                angles=full
                + np.array([0.0, 0.2, -0.19, 0.17, -0.23, 0.03, -0.12, 0.13])
            ),
            _orbit(outlier=2),
            _orbit(count=4),
        )
        for index, mesh in enumerate(cases):
            with self.subTest(example=index):
                self.assertEqual(_rows(mesh, camera_hints=False), [])

    def test_rotation_scaling_and_native_reindexing_preserve_membership(self):
        v, f, labels = _orbit(count=10)
        rng = np.random.default_rng(548)
        permutation = rng.permutation(len(v))
        face_order = rng.permutation(len(f))
        rotation, _ = np.linalg.qr(rng.normal(size=(3, 3)))
        rotation[:, -1] *= np.linalg.det(rotation)
        for scale in (0.001, 1000.0):
            with self.subTest(scale=scale):
                shifted = (v[permutation] @ rotation) * scale + [9.0, -8.0, 3.0]
                shuffled_face = np.argsort(permutation)[f[face_order]]
                rows = _rows(
                    (shifted, shuffled_face, labels[face_order]), camera_hints=False
                )
                self.assertEqual(len(rows), 1)
                ids = [np.sort(face_order[ids]) for ids, _ in rows[0]["members"]]
                self.assertEqual(
                    {tuple(i) for i in ids},
                    {tuple(range(k * 12, (k + 1) * 12)) for k in range(10)},
                )
                numeric = np.array([i[0] // 12 for i in ids])
                steps = (np.roll(numeric, -1) - numeric) % 10
                self.assertTrue(np.all(steps == 1) or np.all(steps == 9))

    def test_unfiltered_visibility_is_measured_not_asserted_for_an_enclosure(self):
        mesh = _orbit()
        rows = _rows(mesh)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["cameraEvidence"]["membersSeenTwice"], 8)
        cover_v, cover_f = _box([0, 0, 0], [4, 4, 4])
        cover = cover_v, cover_f, np.full(len(cover_f), 4)
        hidden = _rows(_combine(mesh, cover))
        self.assertEqual(len(hidden), 1)
        self.assertEqual(
            hidden[0]["cameraEvidence"]["status"], "insufficient_visibility"
        )


if __name__ == "__main__":
    unittest.main()
