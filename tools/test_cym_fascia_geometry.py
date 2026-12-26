"""Controls for open-front fascia support and independently selectable lens sides."""

import json
from itertools import pairwise
from unittest import TestCase

import numpy as np
from cym_fascia_geometry import propose_fascia_candidates
from scipy.spatial.transform import Rotation


def _prism(profile, length=7.0):
    yz = np.asarray(profile, dtype=float)
    count = len(yz)
    xyz = np.vstack((np.c_[np.full(count, -length / 2), yz], np.c_[np.full(count, length / 2), yz]))
    faces, owners = [], []
    signed = yz[:, 0] @ np.roll(yz[:, 1], -1) - yz[:, 1] @ np.roll(yz[:, 0], -1)
    for i in range(count):
        j = (i + 1) % count
        triangles = ([i, j, j + count], [i, j + count, i + count])
        faces.extend(tri if signed > 0 else tri[::-1] for tri in triangles)
        owners.extend([i, i])
    # A triangulated end cap can follow a concave loop without straddling its edges.
    from scipy.spatial import Delaunay

    def inside(point):
        y, z = point
        a = yz
        b = np.roll(yz, -1, axis=0)
        with np.errstate(divide="ignore", invalid="ignore"):
            crossing_y = a[:, 0] + (b[:, 0] - a[:, 0]) * (z - a[:, 1]) / (b[:, 1] - a[:, 1])
        return np.count_nonzero(((a[:, 1] > z) != (b[:, 1] > z)) & (y <= crossing_y)) % 2

    tips = Delaunay(yz).simplices
    for tri in tips:
        if not inside(yz[tri].mean(axis=0)):
            continue
        p, q, r = yz[tri]
        if (q[0] - p[0]) * (r[1] - p[1]) > (q[1] - p[1]) * (r[0] - p[0]):
            tri = tri[::-1]
        faces.extend((tri, (tri + count)[::-1]))
        owners.extend([-1, -2])
    return xyz, np.asarray(faces, dtype=np.uint32), np.asarray(owners)


def _fascia(upper_overhang=False):
    cap_front = -0.72 if upper_overhang else 1.38
    profile = [(-0.94, 0.0), (-0.94, 0.31), (0.0, 0.31), (0.0, 1.29), (cap_front, 1.29)]
    if upper_overhang:
        profile.extend([(-0.72, 1.50), (1.38, 1.50)])
    profile.append((1.38, 0.0))
    return _prism(profile)


def _lens(kind="lens", count=32, steps=22, depth=0.27):
    # A smooth oblate shell is a positive facing-selection control only.
    angles = 2 * np.pi * np.arange(count) / count
    ring = np.c_[np.cos(angles), np.sin(angles)]
    if kind == "cylinder":
        levels = [(1.0, -depth), (1.0, -depth / 2), (1.0, 0.0), (1.0, depth / 2), (1.0, depth)]
    else:
        unit = np.linspace(-1, 1, steps + 1)[1:-1]
        levels = [(np.sqrt(1 - z * z), depth * z) for z in unit]
    vertices, faces, rings = [], [], []
    for r, z in levels:
        ids = np.arange(len(vertices), len(vertices) + count)
        vertices.extend(np.c_[ring * r, np.full(count, z)])
        rings.append(ids)
    for a, b in pairwise(rings):
        for i in range(count):
            j = (i + 1) % count
            faces.extend(([a[i], a[j], b[j]], [a[i], b[j], b[i]]))
    for facing, edge in zip((-1, 1), (rings[0], rings[-1]), strict=True):
        position = len(vertices)
        vertices.append([0, 0, facing * depth])
        for i in range(count):
            tri = [position, edge[i], edge[(i + 1) % count]]
            faces.append(tri if facing > 0 else tri[::-1])
    f = np.asarray(faces, dtype=np.uint32)
    return np.asarray(vertices), f, np.full(len(f), 7, dtype=np.uint32)


def _subdivide(vertices, faces, labels):
    points, cache, tris = vertices.tolist(), {}, []
    for a, b, c in faces.tolist():
        ids = []
        for i, j in [(a, b), (b, c), (c, a)]:
            key = tuple(sorted([i, j]))
            if key not in cache:
                cache[key] = len(points)
                points.append(((vertices[i] + vertices[j]) / 2).tolist())
            ids.append(cache[key])
        ab, bc, ca = ids
        tris.extend([[a, ab, ca], [ab, b, bc], [ca, bc, c], [ab, bc, ca]])
    return np.asarray(points), np.asarray(tris, dtype=np.uint32), np.repeat(labels, 4)


class FasciaGeometryTests(TestCase):
    def test_fascia_needs_opposite_fold_signs_on_both_long_edges(self):
        v, f, surface = _fascia()
        l = np.full(len(f), 11, dtype=np.uint32)
        rows, _ = propose_fascia_candidates(v, f, l, parent=11)
        expected = np.flatnonzero(surface == 2)
        ((faces, facts),) = [(ids, row) for ids, row in rows if np.array_equal(ids, expected)]
        np.testing.assert_array_equal(faces, expected)
        self.assertEqual(facts["method"], "recessed_fascia")
        self.assertTrue(facts["nativeBoundaryClosed"])
        self.assertGreater(facts["geometryEvidence"]["opposedLongFoldCoverage"], 0.95)
        self.assertGreater(facts["geometryEvidence"]["longSpan"], 4 * facts["geometryEvidence"]["shortSpan"])
        v, f, surfaces = _fascia(True)
        found, _ = propose_fascia_candidates(v, f, np.full(len(f), 11), parent=11)
        self.assertTrue(all((surfaces[ids] != 2).all() for ids, _ in found))
        v, f, _ = _prism([(0, 0), (0, 1), (2, 1), (2, 0)], length=7.0)
        found, _ = propose_fascia_candidates(v, f, np.full(len(f), 11), parent=11)
        self.assertFalse(found)

    def test_a_thin_lens_can_offer_two_complementary_selections(self):
        v, f, l = _lens()
        found, _ = propose_fascia_candidates(v, f, l, parent=7)
        self.assertEqual(len(found), 2)
        (a, first), (b, second) = found
        self.assertFalse(np.intersect1d(a, b).size)
        np.testing.assert_array_equal(np.union1d(a, b), np.arange(len(f), dtype=np.uint32))
        self.assertGreater(np.dot(first["normalWorld"], -np.asarray(second["normalWorld"])), 0.99)
        self.assertEqual(first["family"], second["family"])
        self.assertEqual(first["oppositeId"], second["id"])
        self.assertEqual(second["oppositeId"], first["id"])
        self.assertGreater(first["geometryEvidence"]["projectedOverlap"], 0.96)
        self.assertFalse(first["physicalJoinVerified"])
        self.assertEqual(len(first["suggestedViews"]), 2)

    def test_tessellation_only_or_thickness_can_rule_out_a_native_pair(self):
        for mesh in (_lens(kind="cylinder"), _lens(depth=1.0), _lens(steps=9)):
            with self.subTest(faces=len(mesh[1])):
                found, _ = propose_fascia_candidates(*mesh, parent=7)
                self.assertFalse(found)

    def test_rotation_and_subdivision_preserve_each_native_pair(self):
        v, f, l = _lens()
        expected, _ = propose_fascia_candidates(v, f, l)
        axis = Rotation.from_rotvec([0.71, -1.38, 0.52])
        moved = axis.apply(v) * 0.45 + [1.8, 3.8, -4.1]
        transformed, _ = propose_fascia_candidates(moved, f, l, parent=7)
        dense, _ = propose_fascia_candidates(*_subdivide(v, f, l), parent=7)
        self.assertEqual(len(expected), len(transformed))
        self.assertEqual(len(expected), len(dense))
        for (a, facts), (b, rotated), (expanded, _) in zip(expected, transformed, dense, strict=True):
            np.testing.assert_array_equal(a, b)
            np.testing.assert_array_equal((a[:, None] * 4 + np.arange(4)).ravel(), expanded)
            self.assertEqual(facts["family"], rotated["family"])
            np.testing.assert_allclose(axis.apply(facts["normalWorld"]), rotated["normalWorld"], atol=1e-7)

    def test_local_and_batch_numbers_are_identical_with_small_active_leaves(self):
        base = _lens()
        v, f, l = base
        vertices = np.vstack([v, v + [3, 0, 0], v + [6, 0, 0]])
        faces = np.vstack([f, f + len(v), f + 2 * len(v)])
        labels = np.r_[l, l + 1, l + 2]
        outside = np.broadcast_to(np.arange(len(vertices), len(vertices) + 3), (80_000, 3))
        vertices = np.vstack([vertices, [[134, 0, 0], [135, 0, 0], [134, 1, 0]]])
        faces = np.vstack([faces, outside])
        labels = np.r_[labels, np.full(len(outside), 90, dtype=np.uint32)]
        whole, diag = propose_fascia_candidates(vertices, faces, labels, named=[7, 8, 9, 90])
        self.assertEqual(diag["scannedParents"], 3)
        self.assertEqual(diag["skippedParents"], 1)
        local, _ = propose_fascia_candidates(vertices, faces, labels, parent=8)
        expected = [(item[0].tolist(), item[1]) for item in whole if item[1]["parent"] == 8]
        actual = [(item[0].tolist(), item[1]) for item in local]
        self.assertEqual(json.dumps(expected, allow_nan=False), json.dumps(actual, allow_nan=False))
