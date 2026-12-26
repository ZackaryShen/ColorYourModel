"""Counterexamples for optional staggered and opposed-bank piece discovery."""

import unittest

import numpy as np
from cym_piece_rows import propose_piece_rows
from cym_staggered_pieces import propose_staggered_pieces
from scipy.spatial.transform import Rotation

_CORNERS = np.array(
    [[1, 1, 1], [1, -1, 1], [-1, -1, 1], [-1, 1, 1], [1, 1, -1], [1, -1, -1], [-1, -1, -1], [-1, 1, -1]]
)
_FACES = np.array(
    [
        [0, 3, 2],
        [0, 2, 1],
        [4, 5, 6],
        [4, 6, 7],
        [0, 1, 5],
        [0, 5, 4],
        [1, 2, 6],
        [1, 6, 5],
        [2, 3, 7],
        [2, 7, 6],
        [3, 0, 4],
        [3, 4, 7],
    ],
    dtype=np.uint32,
)


def _controls(centers, extents=(0.53, 0.57, 0.15), *, label=7):
    parts = [_CORNERS * (np.asarray(extents) / 2) + center for center in centers]
    faces = np.vstack([_FACES + len(_CORNERS) * i for i in range(len(parts))])
    return np.vstack(parts), faces, np.full(len(faces), label, dtype=np.uint32)


def _members(rows):
    return [[item["pieceId"] for _, item in row["members"]] for row in rows]


class StaggeredPiecesTests(unittest.TestCase):
    def test_four_staggered_rows_cover_native_pieces_and_preserve_ids_under_rotation(self):
        centers = [
            [x + start, y, 0]
            for y, start, count in [(0, 0, 8), (1, 0.25, 8), (2, 0.50, 7), (3, 0.74, 6)]
            for x in range(count)
        ]
        mesh = _controls(centers)
        rows, stats = propose_staggered_pieces(*mesh, camera_hints=False)
        legacy, _ = propose_piece_rows(*mesh, camera_hints=False)
        self.assertFalse(legacy)
        self.assertEqual(stats["arrays"], 1)
        self.assertEqual([row["arrangement"] for row in rows], ["staggered_array"] * 4)
        self.assertEqual([row["lane"] for row in rows], [1, 2, 3, 4])
        self.assertEqual(
            _members(rows), [list(range(lo, hi)) for lo, hi in [(1, 9), (9, 17), (17, 24), (24, 30)]]
        )
        masks = [face for row in rows for face, _ in row["members"]]
        np.testing.assert_array_equal(np.sort(np.concatenate(masks)), np.arange(len(mesh[1])))
        rotation = Rotation.from_rotvec([0.19, 0.82, -1.17])
        moved = rotation.apply(mesh[0]) * 3.2 + [-0.6, 1.8, 3.0]
        adjusted, _ = propose_staggered_pieces(moved, *mesh[1:], parent=7, camera_hints=False)
        self.assertEqual([r["rowId"] for r in adjusted], [r["rowId"] for r in rows])
        self.assertEqual([r["arrayId"] for r in adjusted], [r["arrayId"] for r in rows])
        self.assertEqual(_members(adjusted), _members(rows))

    def test_graduated_station_spacing_with_stagger(self):
        stations = [0.0, 0.70, 1.53, 2.51, 3.67, 5.05, 6.68]
        centers = [[x + start, y, 0] for y, start in [(0, 0), (1, 0.28), (2, 0.56)] for x in stations]
        rows, _ = propose_staggered_pieces(*_controls(centers), camera_hints=False)
        self.assertEqual([r["spacing"] for r in rows], ["graduated"] * 3)
        self.assertTrue(all(np.all(np.diff(r["spacingWorld"]) > 0) for r in rows))

    def test_far_paired_banks_require_matching_stations_and_crosswise_compact_members(self):
        centers = [[x, y, 0] for y in (-3.75, 3.75) for x in range(3)]
        extents = (0.71, 2.45, 1.56)
        mesh = _controls(centers, extents)
        rows, _ = propose_staggered_pieces(*mesh, camera_hints=False)
        self.assertEqual(_members(rows), [[1, 2, 3], [4, 5, 6]])
        self.assertEqual([r["arrangement"] for r in rows], ["paired_banks"] * 2)
        old, _ = propose_piece_rows(*mesh, camera_hints=False)
        self.assertFalse(old)
        shifted = [*centers[:3], *[[x + 0.42, y, z] for x, y, z in centers[3:]]]
        for negative, shape in [
            (shifted, extents),
            (centers, (0.46, 0.45, 0.69)),
            (centers, (0.83, 10.3, 0.51)),
        ]:
            with self.subTest(shape=shape):
                alternative, _ = propose_staggered_pieces(*_controls(negative, shape), camera_hints=False)
                self.assertFalse(alternative)

    def test_aligned_square_grid_ring_scatter_and_crossed_grille_abstain(self):
        square = [[float(x), float(y), 0] for y in range(5) for x in range(5)]
        circle = [[3 * np.cos(t), 3 * np.sin(t), 0] for t in np.linspace(0, 2 * np.pi, 14, endpoint=False)]
        scattered = [[x, y, 0] for x, y in np.random.default_rng(22).uniform(0, 6, size=(24, 2))]
        a_v, a_f, a_l = _controls([[0, y, 0] for y in range(7)], (6.0, 0.23, 0.13))
        b_v, b_f, b_l = _controls([[x, 0, 0.2] for x in range(7)], (0.23, 6.0, 0.13))
        grille = np.vstack((a_v, b_v)), np.vstack((a_f, b_f + len(a_v))), np.r_[a_l, b_l]
        cases = [_controls(square), _controls(circle), _controls(scattered), grille]
        for mesh in cases:
            with self.subTest(faces=len(mesh[1])):
                rows, _ = propose_staggered_pieces(*mesh, camera_hints=False)
                self.assertFalse(rows)
