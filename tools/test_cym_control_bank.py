"""Optional local cap groups retain their native components and anchor bank."""

import unittest

import numpy as np
from cym_control_bank import propose_control_bank
from cym_staggered_pieces import propose_staggered_pieces
from scipy.spatial.transform import Rotation
from test_cym_staggered_pieces import _controls


def _merge(*parts):
    vertices, faces, labels = [], [], []
    n = 0
    for v, f, owner in parts:
        vertices.append(v)
        faces.append(f + n)
        labels.append(owner)
        n += len(v)
    return np.vstack(vertices), np.vstack(faces), np.concatenate(labels)


def _bank(offset=0, *, label=1):
    centers = [(offset + x + 0.23 * y, y, 0.0) for y in range(4) for x in range(8)]
    return _controls(centers, extents=(0.72, 0.78, 0.20), label=label)


def _scene():
    labeled = [
        _bank(),
        _controls([(x, 4.02, 0.0) for x in (1, 2, 3)], extents=(0.72, 0.78, 0.20), label=2),
        _controls([(-1.02, 1.0, 0.025), (8.65, 2.0, 0.025)], extents=(1.25, 0.76, 0.15), label=3),
        _controls(
            [(-0.25, 3.84, 0.025), (-1.0, 4.46, 0.025), (-0.25, 4.46, 0.025), (0.5, 4.46, 0.025)],
            extents=(0.53, 0.38, 0.15),
            label=4,
        ),
        _controls([(2, -0.9, 0.0), (3, -0.9, 0.0)], extents=(0.70, 0.62, 0.48), label=5),
        _controls([(4, -0.9, 0.27), (5, -0.9, 0.27)], extents=(0.70, 0.62, 0.20), label=6),
        _controls([(8.85, 4.38, 0.0), (8.85, 3.52, 0.0)], extents=(0.65, 0.68, 0.20), label=7),
    ]
    return _merge(*labeled)


class ControlBankTests(unittest.TestCase):
    def test_anchors_support_modifiers_wide_caps_and_a_small_offset_cross(self):
        mesh = _scene()
        banks, _ = propose_staggered_pieces(*mesh, camera_hints=False)
        groups, stats = propose_control_bank(*mesh, anchor_rows=banks)
        self.assertEqual(stats["banks"], 1)
        by_parent = {row["parent"]: row for row in groups}
        self.assertEqual({p: len(row["members"]) for p, row in by_parent.items()}, {2: 3, 3: 2, 4: 4})
        self.assertTrue(any(m["linksToAnchor"] >= 1 for _, m in by_parent[4]["members"]))
        for label, row in by_parent.items():
            self.assertEqual(row["bankParent"], 1)
            self.assertEqual(row["anchorLanes"], 4)
            self.assertEqual(row["remainderFaces"], 0)
            masks = np.concatenate([ids for ids, _ in row["members"]])
            np.testing.assert_array_equal(np.sort(masks), np.flatnonzero(mesh[2] == label))
            self.assertEqual(masks.dtype, np.uint32)
        scoped, _ = propose_control_bank(*mesh, parent=4, anchor_rows=banks)
        self.assertEqual([row["parent"] for row in scoped], [4])
        np.testing.assert_array_equal(scoped[0]["members"][0][0], by_parent[4]["members"][0][0])

    def test_similarly_shaped_caps_between_two_banks_are_ambiguous(self):
        extras = _controls([(8.50, 2.0, 0.0), (8.68, 3.0, 0.0)], extents=(0.60, 0.75, 0.20), label=2)
        primary, neighboring = _bank(), _bank(10, label=3)
        sole, _ = propose_control_bank(*_merge(primary, extras))
        self.assertEqual({row["parent"] for row in sole}, {2})
        groups, stats = propose_control_bank(*_merge(primary, extras, neighboring))
        self.assertEqual(stats["banks"], 2)
        self.assertEqual(stats["ambiguousPieces"], 2)
        self.assertFalse(groups)

    def test_a_pair_of_mirrored_rails_does_not_authorize_a_control_bank(self):
        rails = _controls([(x, y, 0) for y in (0, 6) for x in range(4)], extents=(0.56, 2.5, 0.45), label=1)
        other = _controls([(1, 2.1, 0), (2, 2.1, 0)], extents=(0.57, 0.66, 0.15), label=2)
        mesh = _merge(rails, other)
        rows, stats = propose_control_bank(*mesh)
        self.assertEqual(stats["banks"], 0)
        self.assertFalse(rows)

    def test_rotation_scale_and_vertex_reordering_keep_exact_native_faces(self):
        v, f, l = _scene()
        order = np.random.default_rng(31).permutation(len(v))
        mapping = np.argsort(order)
        rotation = Rotation.from_rotvec([0.39, -0.71, 0.82])
        baseline, _ = propose_control_bank(v, f, l)

        def membership(groups):
            return {row["parent"]: {tuple(ids) for ids, _ in row["members"]} for row in groups}

        for scale in (0.001, 1000.0):
            with self.subTest(scale=scale):
                rotated = rotation.apply(v[order] * scale) + [1.2, -2.8, 0.4]
                tested, _ = propose_control_bank(rotated, mapping[f], l)
                self.assertEqual(membership(baseline), membership(tested))


if __name__ == "__main__":
    unittest.main()
