import unittest

import numpy as np
from cym_assembly_geometry import (
    _MAX_FACES,
    _cap_coverage,
    _describe,
    propose_assembly_groups,
)


def _box(height=1.0):
    vertices = np.array(
        [
            [-1.0, -1.0, 0.0],
            [1.0, -1.0, 0.0],
            [1.0, 1.0, 0.0],
            [-1.0, 1.0, 0.0],
            [-1.0, -1.0, height],
            [1.0, -1.0, height],
            [1.0, 1.0, height],
            [-1.0, 1.0, height],
        ]
    )
    faces = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7]]
    for i in range(4):
        j = (i + 1) % 4
        faces.extend([[i, j, j + 4], [i, j + 4, i + 4]])
    return vertices, np.array(faces), np.repeat([8, 8, 10, 30, 20, 40], 2)


def _combine(*parts):
    vertices, faces, labels = [], [], []
    count = 0
    for v, f, y in parts:
        vertices.append(v)
        faces.append(f + count)
        labels.append(y)
        count += len(v)
    return np.concatenate(vertices), np.concatenate(faces), np.concatenate(labels)


def _cylinder(rings, bottom, top, key, *, center=(0.0, 0.0), slices=32):
    angles = 2 * np.pi * np.arange(slices) / slices
    points = np.c_[np.cos(angles), np.sin(angles)]
    vertices = []
    faces = []
    for depth in (bottom, top):
        for radius in rings:
            vertices.extend(np.c_[points * radius + np.asarray(center), np.full(slices, depth)])
    stride = len(rings) * slices
    vertices.extend([(*center, bottom), (*center, top)])
    for i in range(slices):
        j = (i + 1) % slices
        faces.extend([[2 * stride, j, i], [2 * stride + 1, stride + i, stride + j]])
        for ring in range(1, len(rings)):
            a, b = (ring - 1) * slices, ring * slices
            f = [[a + i, b + i, b + j], [a + i, b + j, a + j]]
            faces.extend([triple[::-1] for triple in f])
            faces.extend([[index + stride for index in triple] for triple in f])
        a = (len(rings) - 1) * slices
        faces.extend([[a + i, a + j, a + j + stride], [a + i, a + j + stride, a + i + stride]])
    return np.array(vertices), np.array(faces), np.full(len(faces), key)


def _tapered_cover(*, hollow):
    count = 48
    angle = 2 * np.pi * np.arange(count) / count
    circle = np.c_[np.cos(angle), np.sin(angle)]
    profiles = [(1.0, -2.4), (0.78, 0.0)]
    profiles.extend([(0.60, 0.0), (0.60, -2.2)] if hollow else [])
    vertices = np.concatenate([np.c_[circle * r, np.full(count, z)] for r, z in profiles])
    vertices = np.vstack([vertices, [0.0, 0.0, -2.4], [0.0, 0.0, -2.2 if hollow else 0.0]])
    faces, groups = [], []
    for i in range(count):
        j = (i + 1) % count
        faces.append([len(vertices) - 2, j, i])
        groups.append(1)
        for lower in range(len(profiles) - 1):
            a, b = lower * count, (lower + 1) * count
            faces.extend([[a + i, a + j, b + j], [a + i, b + j, b + i]])
            groups.extend([2 if lower == 1 else 1] * 2)
        edge = (len(profiles) - 1) * count
        faces.append([len(vertices) - 1, edge + i, edge + j])
        groups.append(1 if hollow else 2)
    return vertices, np.asarray(faces), np.asarray(groups)


def _backdrop():
    v, f, labels = _box(3.0)
    v = v * 4 + [15.0, 0.0, 0.0]
    labels[:] = 0
    return v, f, labels


def _proposals(mesh, named=None):
    v, f, labels = mesh
    return propose_assembly_groups(
        v, f, labels, named=np.unique(labels[labels != 0]) if named is None else named
    )


class AssemblyGeometryTests(unittest.TestCase):
    def test_equivalent_side_panels_stay_individually_named(self):
        mesh = _box()
        before = [array.copy() for array in mesh]
        proposals, stats = _proposals(mesh)
        self.assertEqual(
            [(group["method"], group["members"]) for group in proposals],
            [("radial_planar_ring", [10, 20, 30, 40])],
        )
        self.assertEqual(stats["proposed"], 1)
        self.assertEqual(len(proposals[0]["cameras"]), 4)
        for original, stored in zip(before, mesh):
            np.testing.assert_array_equal(original, stored)

    def test_stable_after_rigid_transform_scale_reindex_and_renaming(self):
        rng = np.random.default_rng(802)
        v, f, labels = _box()
        rotation, _ = np.linalg.qr(rng.normal(size=(3, 3)))
        rotation[:, -1] *= np.linalg.det(rotation)
        vertex_order, face_order = rng.permutation(len(v)), rng.permutation(len(f))
        v = (v[vertex_order] @ rotation) * 0.001 + [3.0, -2.0, 8.0]
        f = np.argsort(vertex_order)[f[face_order]]
        new_keys = {8: 601, 10: 373, 20: 5, 30: 122, 40: 444}
        keys = np.array([new_keys[int(key)] for key in labels[face_order]], dtype=np.uint32)
        result, _ = _proposals((v, f, keys))
        self.assertEqual([group["members"] for group in result], [[5, 122, 373, 444]])

    def test_no_group_for_repeated_faces_with_no_native_attachment(self):
        v, f, labels = _box()
        parts = []
        for key in np.unique(labels):
            faces = f[labels == key]
            points, inverse = np.unique(faces.ravel(), return_inverse=True)
            parts.append((v[points], inverse.reshape(-1, 3), np.full(len(faces), key)))
        proposals, _ = _proposals(_combine(*parts))
        self.assertEqual(proposals, [])

    def test_same_size_coaxial_neighbor_is_not_a_nested_stack(self):
        a = _cylinder([0.2, 0.45, 0.65, 1.0], -0.5, 0.0, 1)
        b = _cylinder([0.2, 0.45, 0.65, 1.0], 0.02, 0.16, 2)
        self.assertEqual(_proposals(_combine(a, b, _backdrop()))[0], [])

    def test_nested_stack_and_offset_neighbor(self):
        a = _cylinder([0.2, 0.45, 0.65, 1.0], -0.5, 0.0, 1)
        b = _cylinder([0.2, 0.45, 0.65], 0.02, 0.14, 2)
        result, _ = _proposals(_combine(a, b, _backdrop()))
        self.assertEqual(
            [(group["method"], group["members"]) for group in result], [("aligned_native_stack", [1, 2])]
        )
        shifted = b[0] + [0.50, 0.0, 0.0], b[1], b[2]
        self.assertEqual(_proposals(_combine(a, shifted, _backdrop()))[0], [])

    def test_enclosing_unselected_shell_hides_otherwise_valid_stack(self):
        a = _cylinder([0.2, 0.45, 0.65, 1.0], -0.5, 0.0, 1)
        b = _cylinder([0.2, 0.45, 0.65], 0.02, 0.14, 2)
        v, f, labels = _box()
        enclosure = v * 2 + [0.0, 0.0, -1.0], f, np.zeros_like(labels)
        result, stats = _proposals(_combine(a, b, enclosure, _backdrop()))
        self.assertEqual(result, [])
        self.assertEqual(stats["hiddenStacks"], 1)

    def test_ambiguous_adjacent_stacks_are_left_separate(self):
        a = _cylinder([0.2, 0.45, 0.65, 1.0], -0.25, 0.25, 1)
        b = _cylinder([0.2, 0.45, 0.65], 0.27, 0.39, 2)
        c = _cylinder([0.2, 0.45, 0.65], -0.39, -0.27, 3)
        self.assertEqual(_proposals(_combine(a, b, c, _backdrop()))[0], [])

    def test_rounded_solid_cover_but_not_annular_bevel(self):
        v, f, labels = _backdrop()
        backdrop = v * 0.25, f, labels
        filled, _ = _proposals(_combine(_tapered_cover(hollow=False), backdrop))
        self.assertEqual(
            [(group["method"], group["members"]) for group in filled], [("native_axial_cap", [1, 2])]
        )
        annulus = _combine(_tapered_cover(hollow=True), backdrop)
        self.assertEqual(_proposals(annulus)[0], [])
        caps, _, _, _ = _describe(*annulus, {2})
        evidence = {"axis": [0.0, 0.0, 1.0], "transverse": [1.0, 0.0, 0.0]}
        self.assertLess(_cap_coverage(*annulus, {"evidence": evidence}, caps[2]), 0.05)

    def test_nonnative_and_zero_area_faces_never_add_support(self):
        v, f, labels = _box()
        doubled = np.concatenate([f, f, [[0, 0, 1]]])
        keys = np.concatenate([labels, labels, [10]])
        self.assertEqual(_proposals((v, doubled, keys))[0], [])
        degenerate = np.repeat([[0, 0, 1]], len(labels), axis=0)
        self.assertEqual(_proposals((v, degenerate, labels))[0], [])

    def test_budget_and_named_filter(self):
        mesh = _box()
        self.assertEqual(_proposals(mesh, named=[8, 10, 20])[0], [])
        v, f, labels = mesh
        big_faces = np.broadcast_to(f[0], (_MAX_FACES + 1, 3))
        big_labels = np.broadcast_to(labels[0], (_MAX_FACES + 1,))
        result, stats = _proposals((v, big_faces, big_labels), named=(8, 10))
        self.assertEqual(result, [])
        self.assertEqual(stats["reason"], "geometry_budget")


if __name__ == "__main__":
    unittest.main()
