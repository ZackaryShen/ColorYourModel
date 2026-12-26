"""Periodic pitch proposals preserve whole native pieces along one coherent line."""

import unittest

import numpy as np
from cym_irregular_controls import propose_irregular_controls
from cym_piece_rows import propose_piece_rows
from scipy.spatial.transform import Rotation
from test_cym_staggered_pieces import _controls

_CADENCE = [1.0, 1.9, 1.0, 1.0, 1.9]
_EXTENTS = (0.74, 2.1, 0.42)


def _row(gaps, *, extents=_EXTENTS):
    x = np.r_[0.0, np.cumsum(gaps)]
    return _controls(np.c_[x, np.zeros_like(x), np.zeros_like(x)], extents=extents)


def _propose(mesh):
    return propose_irregular_controls(*mesh, camera_hints=False)[0]


class IrregularControlTests(unittest.TestCase):
    def test_repeating_two_pitch_line_keeps_all_native_faces_and_roles(self):
        rng = np.random.default_rng(71)
        gaps = np.tile(_CADENCE, 4) * rng.uniform(0.93, 1.07, 20)
        mesh = _row(gaps)
        (row,) = _propose(mesh)
        self.assertEqual(row["parent"], 7)
        self.assertEqual(row["arrangement"], "periodic_pitches")
        self.assertEqual(row["spacing"], "periodic")
        self.assertEqual(
            row["periodicEvidence"]["pattern"],
            ["short", "long", "short", "short", "long"],
        )
        self.assertEqual(row["periodicEvidence"]["completeCycles"], 4)
        self.assertEqual(
            [data["pieceId"] for _, data in row["members"]], list(range(1, 22))
        )
        self.assertEqual(
            [data["rank"] for _, data in row["members"]], list(range(1, 22))
        )
        for j, (ids, data) in enumerate(row["members"]):
            np.testing.assert_array_equal(ids, np.arange(12 * j, 12 * (j + 1)))
            self.assertEqual(ids.dtype, np.uint32)
            self.assertEqual(data["faces"], 12)
        self.assertNotIn(
            row["rowId"],
            {r["rowId"] for r in propose_piece_rows(*mesh, camera_hints=False)[0]},
        )

    def test_rotation_scale_and_vertex_order_preserve_native_ids(self):
        mesh = _row(np.tile(_CADENCE, 3))
        (base,) = _propose(mesh)
        v, f, labels = mesh
        rotate = Rotation.from_rotvec([0.85, 0.7, -1.1])
        order = np.random.default_rng(23).permutation(len(v))
        back = np.argsort(order)
        for scale in (0.001, 1, 1000):
            with self.subTest(scale=scale):
                transformed = rotate.apply(v[order] * scale) + [0.3, -0.1, 2.0]
                (row,) = _propose((transformed, back[f], labels))
                self.assertEqual(base["rowId"], row["rowId"])
                np.testing.assert_allclose(
                    row["periodicEvidence"]["pitchWorld"],
                    scale * np.array(base["periodicEvidence"]["pitchWorld"]),
                    rtol=1.0e-10,
                )

    def test_nonperiodic_or_overlapping_layouts_abstain(self):
        rng = np.random.default_rng(57)
        choices = {
            "regular": _row(np.ones(18)),
            "graduated": _row(np.linspace(0.85, 1.9, 18)),
            "random two pitches": _row(rng.permutation(np.tile(_CADENCE, 4))),
            "sparse alternating pieces": _row(
                np.tile(_CADENCE, 3), extents=(0.32, 2.1, 0.42)
            ),
            "overlapping footprints": _row(
                np.tile(_CADENCE, 3), extents=(1.21, 2.1, 0.42)
            ),
            "axial rods": _row(np.tile(_CADENCE, 3), extents=(0.74, 0.16, 0.16)),
        }
        for title, mesh in choices.items():
            with self.subTest(title=title):
                self.assertFalse(_propose(mesh))

    def test_cannot_convert_a_staggered_grid_or_multiple_levels_to_a_periodic_line(
        self,
    ):
        x = np.r_[0.0, np.cumsum(np.tile(_CADENCE, 3))]
        centers = np.vstack(
            [
                np.c_[x + y * 0.21, np.full_like(x, y), np.zeros_like(x)]
                for y in range(3)
            ]
        )
        self.assertFalse(_propose(_controls(centers)))
        cap_array = np.vstack(
            [np.c_[x, np.zeros_like(x), np.full_like(x, z)] for z in (0, 0.19)]
        )
        self.assertFalse(_propose(_controls(cap_array)))

    def test_parent_scoping_keeps_each_geometry_instance_separate(self):
        v, f, a = _row(np.tile(_CADENCE, 3))

        def separate():
            return (
                np.vstack((v, v + [0, 9, 0])),
                np.vstack((f, f + len(v))),
                np.r_[a, a * 2],
            )

        mesh = separate()
        rows = _propose(mesh)
        self.assertEqual({row["parent"] for row in rows}, {7, 14})
        (one,) = propose_irregular_controls(*mesh, parent=14, camera_hints=False)[0]
        other = next(row for row in rows if row["parent"] == 14)
        self.assertEqual(one["rowId"], other["rowId"])
        for row in rows:
            self.assertTrue(
                all(np.all(mesh[2][ids] == row["parent"]) for ids, _ in row["members"])
            )


if __name__ == "__main__":
    unittest.main()
