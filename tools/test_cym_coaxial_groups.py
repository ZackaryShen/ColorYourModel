import unittest

import numpy as np
from cym_coaxial_groups import propose_coaxial_groups


def band(lo, hi, outer=1.0, inner=0.94, *, sides=48, shift=(0.0, 0.0)):
    angle = np.arange(sides) * 2 * np.pi / sides
    xy = np.column_stack((np.cos(angle), np.sin(angle)))
    vertices = np.vstack(
        [
            np.column_stack((radius * xy + shift, np.full(sides, depth)))
            for radius in (outer, inner)
            for depth in (lo, hi)
        ]
    )
    faces = []
    for start, end in ((0, 1), (3, 2), (2, 0), (1, 3)):
        for i in range(sides):
            j = (i + 1) % sides
            a, b, c, d = i + start * sides, j + start * sides, i + end * sides, j + end * sides
            faces.extend(((a, b, c), (b, d, c)))
    return vertices, np.asarray(faces, dtype=np.uint32)


def disk(depth, radius, *, sides=48):
    angle = np.arange(sides) * 2 * np.pi / sides
    vertices = np.column_stack((radius * np.cos(angle), radius * np.sin(angle), np.full(sides, depth)))
    return vertices, np.asarray([(0, i, i + 1) for i in range(1, sides - 1)], dtype=np.uint32)


def solid_cap(lo, hi, radius, *, sides=48):
    bottom, bottom_faces = disk(lo, radius, sides=sides)
    top, top_faces = disk(hi, radius, sides=sides)
    wall_faces = []
    for i in range(sides):
        j = (i + 1) % sides
        wall_faces.extend(((i, j, i + sides), (j, j + sides, i + sides)))
    return np.vstack((bottom, top)), np.vstack((bottom_faces[:, ::-1], top_faces + sides, wall_faces))


def fixture(meshes):
    vertices, faces, labels = [], [], []
    shift = 0
    for i, (v, f) in enumerate(meshes, 1):
        vertices.append(v)
        faces.append(f + shift)
        labels.extend([i] * len(f))
        shift += len(v)
    return np.vstack(vertices), np.vstack(faces), np.asarray(labels, dtype=np.uint32)


class CoaxialGroupTests(unittest.TestCase):
    host = band(-0.66, 0.66, inner=0.97)
    lower = band(-0.70, -0.62, 1.018, 0.958)
    upper = band(0.62, 0.70, 1.016, 0.960)

    def groups(self, *meshes, named=None):
        v, f, labels = fixture(meshes)
        rows, _ = propose_coaxial_groups(v, f, labels, named=np.unique(labels) if named is None else named)
        return rows

    def test_two_opposite_open_rims_give_one_complete_group(self):
        rows = self.groups(self.host, self.lower, self.upper)
        self.assertEqual([row["members"] for row in rows], [[1, 2, 3]])
        self.assertEqual(rows[0]["method"], "paired_coaxial_rims")
        self.assertGreaterEqual(len(rows[0]["cameras"]), 2)

    def test_assembly_menu_preserves_each_paint_leaf(self):
        from cym_assembly_geometry import propose_assembly_groups

        v, f, labels = fixture((self.host, self.lower, self.upper, disk(0.0, 0.64)))
        original = labels.copy()
        rows, stats = propose_assembly_groups(v, f, labels, named=[1, 2, 3, 4])
        self.assertEqual([(r["method"], r["members"]) for r in rows], [("paired_coaxial_rims", [1, 2, 3])])
        self.assertEqual(stats["proposed"], 1)
        np.testing.assert_array_equal(original, labels)

    def test_keeps_single_rim_and_two_solid_end_disks_as_separate_leaves(self):
        self.assertEqual(self.groups(self.host, self.lower, disk(0.66, 1.02)), [])
        self.assertEqual(self.groups(self.host, disk(-0.66, 1.02), disk(0.66, 1.02)), [])

    def test_thick_solid_caps_without_center_vertices_do_not_pass_open_bore(self):
        plug_bottom = solid_cap(-0.70, -0.62, 1.018)
        plug_top = solid_cap(0.62, 0.70, 1.016)
        self.assertEqual(self.groups(self.host, plug_bottom, plug_top), [])
        self.assertEqual(self.groups(self.host, self.lower, plug_top), [])

    def test_two_rims_on_one_end_do_not_form_a_group(self):
        self.assertEqual(self.groups(self.host, self.lower, band(-0.74, -0.63)), [])

    def test_does_not_bridge_a_gap_or_treat_a_shifted_rim_as_coaxial(self):
        separated = band(0.705, 0.785, 1.016, 0.960)
        shifted = band(0.62, 0.70, 1.016, 0.960, shift=(0.10, 0.0))
        for name, rim in (("separated", separated), ("shifted", shifted)):
            with self.subTest(case=name):
                self.assertEqual(self.groups(self.host, self.lower, rim), [])

    def test_multiple_plausible_rims_on_one_end_are_ambiguous(self):
        competitor = band(0.64, 0.72, 0.997, 0.948)
        self.assertEqual(self.groups(self.host, self.lower, self.upper, competitor), [])

    def test_ballast_or_optical_insert_remains_separately_selectable(self):
        rows = self.groups(self.host, self.lower, self.upper, disk(0.1, 0.68), band(-0.09, 0.09, 0.73, 0.70))
        self.assertEqual([row["members"] for row in rows], [[1, 2, 3]])
        self.assertEqual(self.groups(self.host, self.lower, self.upper, named=[1, 2]), [])

    def test_disconnected_parts_inside_one_leaf_do_not_supply_a_whole_rim(self):
        _, cap = self.upper
        half = cap.shape[0] // 2
        points, indices = self.upper
        # The rendered shape is identical but two halves have distinct native indices.
        pieces = np.vstack((points, points)), np.vstack((indices[:half], indices[half:] + len(points)))
        self.assertEqual(self.groups(self.host, self.lower, pieces), [])

    def test_rotation_translation_uniform_scale_and_reindexing_preserve_membership(self):
        v, f, labels = fixture((self.host, self.lower, self.upper))
        q, _ = np.linalg.qr(np.array([[1.0, 2.0, 3.0], [2.0, -3.0, 1.0], [3.0, 1.0, -2.0]]))
        permutation = np.random.default_rng(165).permutation(len(v))
        inverse = np.argsort(permutation)
        transformed = (v[permutation] @ q) * 3.4 + [7.0, -6.0, 4.0]
        ids = inverse[f[::-1]]
        rows, _ = propose_coaxial_groups(transformed, ids, labels[::-1], named=[3, 1, 2])
        self.assertEqual([row["members"] for row in rows], [[1, 2, 3]])
        self.assertEqual({x["leaf"] for x in rows[0]["evidence"]["rims"]}, {2, 3})

    def test_two_tube_assemblies_cannot_share_members(self):
        items = (self.host, self.lower, self.upper)
        shift = [2.6, 0.0, 0.0]
        second = tuple((v + shift, f) for v, f in items)
        self.assertEqual([row["members"] for row in self.groups(*items, *second)], [[1, 2, 3], [4, 5, 6]])


if __name__ == "__main__":
    unittest.main()
