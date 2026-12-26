"""Native geometry fixtures for a thin sheet and its two independently selectable ends."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from cym_panel_geometry import _distinct_panels, propose_panel_candidates
from scipy.spatial import ConvexHull
from scipy.spatial.transform import Rotation


def _sheet(*, bent=False, columns=31, rows=9, width=4.0, thickness=0.26):
    station = np.linspace(-7.0, 7.0, columns)
    transverse = np.linspace(-width / 2, width / 2, rows)
    fine = np.linspace(-7.0, 7.0, 2001)
    if bent:
        angle = np.deg2rad(72.0) * (
            np.clip((fine - 2.1) / 1.4, 0, 1) - np.clip((-fine - 2.1) / 1.4, 0, 1)
        )
    else:
        angle = np.zeros_like(fine)
    radians = np.interp(station, fine, angle)
    x = np.interp(
        station, fine, np.r_[0.0, np.cumsum(np.cos(angle[:-1]) * np.diff(fine))]
    )
    z = np.interp(
        station, fine, np.r_[0.0, np.cumsum(np.sin(angle[:-1]) * np.diff(fine))]
    )
    xx, yy = np.meshgrid(x, transverse)
    zz = np.broadcast_to(z, xx.shape)
    center = np.stack((xx, yy, zz), axis=-1)
    normals = np.column_stack((-np.sin(radians), np.zeros(columns), np.cos(radians)))
    vertices = np.vstack(
        (
            (center + thickness / 2 * normals).reshape(-1, 3),
            (center - thickness / 2 * normals).reshape(-1, 3),
        )
    )
    ids = np.arange(columns * rows).reshape(rows, columns)
    a, b, c, d = ids[:-1, :-1], ids[:-1, 1:], ids[1:, 1:], ids[1:, :-1]
    top = np.stack((a, b, c, a, c, d), axis=-1).reshape(-1, 3)
    bottom = top[:, [0, 2, 1]] + ids.size
    rim = np.r_[ids[0, :-1], ids[:-1, -1], ids[-1, 1:][::-1], ids[1:, 0][::-1]]
    i, j = rim, np.roll(rim, -1)
    wall = np.stack(
        (j, i, i + ids.size, j, i + ids.size, j + ids.size), axis=-1
    ).reshape(-1, 3)
    faces = np.vstack((top, bottom, wall)).astype(np.uint32)
    stations = np.tile(station, 2 * rows)
    # The planted shoulders are the native rungs closest to one thickness
    # beyond the middle of each 72-degree bend.
    shoulder = station[np.argmin(abs(station - (2.8 + thickness)))]
    sides = np.digitize(stations[faces].mean(axis=1), [-shoulder, shoulder])
    return vertices, faces, len(top), sides


def _subdivide(vertices, faces):
    segments = np.stack((faces, np.roll(faces, -1, axis=1)), axis=-1).reshape(-1, 2)
    edges, inverse = np.unique(np.sort(segments, axis=1), axis=0, return_inverse=True)
    a, b, c = faces.T
    d, e, g = (len(vertices) + inverse.reshape(-1, 3)).T
    children = np.stack((a, d, g, d, b, e, e, c, g, d, e, g), axis=1).reshape(-1, 3)
    return (
        np.vstack((vertices, vertices[edges].mean(axis=1))),
        children,
        np.repeat(np.arange(len(faces)), 4),
    )


def _union(v, f, a, b):
    triangle = v[f]
    area = np.linalg.norm(
        np.cross(triangle[:, 1] - triangle[:, 0], triangle[:, 2] - triangle[:, 0]),
        axis=1,
    )
    common = np.intersect1d(a, b)
    return float(area[common].sum() / area[np.union1d(a, b)].sum())


class PanelGeometryTests(unittest.TestCase):
    def test_unnamed_large_objects_cannot_consume_the_named_part_budget(self):
        v, f, _, _ = _sheet(columns=11, rows=5)
        points = np.vstack([v * 0.4, v + [22, 0, 0], v + [44, 0, 0]])
        faces = np.vstack([f, f + len(v), f + 2 * len(v)])
        labels = np.repeat([1, 2, 3], len(f))
        direct, _ = propose_panel_candidates(points, faces, labels, parent=1)
        self.assertGreaterEqual(len(direct), 2)
        with patch("cym_panel_geometry.MAX_PROPOSALS_PER_PLATE", 3):
            menu, stats = propose_panel_candidates(points, faces, labels, named={1})
            self.assertEqual(stats["scannedFaces"], len(f))
            self.assertEqual(len(menu), min(3, len(direct)))
            for found, expected in zip(menu, direct[: len(menu)], strict=True):
                np.testing.assert_array_equal(found[0], expected[0])
                self.assertEqual(found[1], expected[1])
            menu, _ = propose_panel_candidates(points, faces, labels, named={1, 2, 3})
            self.assertEqual({row["parent"] for _, row in menu}, {1, 2, 3})
            self.assertFalse(
                propose_panel_candidates(points, faces, labels, named=set())[0]
            )

    def test_small_bevels_do_not_crowd_out_a_closed_native_rim(self):
        mesh = SimpleNamespace(area=np.r_[1.0, np.full(16, 0.004), 1.0, 0.5])
        face = np.arange(len(mesh.area))
        rows = [
            (face <= n, {"geometryScore": 1.0 - n / 100, "method": "slab_facing_layer"})
            for n in range(1, 17)
        ]
        rows.extend(
            (face == n, {"geometryScore": 0.72, "method": "crease_island"})
            for n in (0, 17)
        )
        rows.append(
            (face != 17, {"geometryScore": 0.7, "method": "curved_opposing_sheet"})
        )
        for order in (rows, rows[::-1]):
            picks = _distinct_panels(mesh, order)
            self.assertEqual(len(picks), 3)
            np.testing.assert_array_equal(picks[0][0], face == 0)
            self.assertEqual(picks[0][1]["alternatives"], 16)
            self.assertTrue(any(np.array_equal(mask, face == 17) for mask, _ in picks))

    def _proposals(self, vertices, faces, labels=None, **options):
        if labels is None:
            labels = np.ones(len(faces), dtype=np.uint32)
        answers, report = propose_panel_candidates(vertices, faces, labels, **options)
        json.dumps(report, allow_nan=False)
        json.dumps([evidence for _, evidence in answers], allow_nan=False)
        for ids, facts in answers:
            self.assertEqual(ids.dtype, np.uint32)
            self.assertTrue(np.all(np.diff(ids) > 0))
            self.assertTrue(np.all(labels[ids] == facts["parent"]))
            self.assertIn(facts["representativeFace"], ids)
            point = vertices[faces[facts["representativeFace"]]].mean(axis=0)
            np.testing.assert_allclose(facts["centerWorld"], point)
            self.assertAlmostEqual(np.linalg.norm(facts["normalWorld"]), 1.0)
            self.assertEqual(
                facts["cameraHint"]["viewDirectionWorld"], facts["normalWorld"]
            )
        return answers, report

    def test_opposing_layers_are_distinct_and_outward(self):
        v, f, n, _ = _sheet()
        for face_order, vertices in (
            (f, v),
            (f[:, [0, 2, 1]], v),
            (
                f,
                Rotation.from_rotvec([0.55, -0.68, 0.83]).apply(v) * 0.01
                + [13.0, -2.0, 0.3],
            ),
        ):
            found, _ = self._proposals(vertices, face_order)
            positive = next(
                facts for ids, facts in found if np.array_equal(ids, np.arange(n))
            )
            negative = next(
                facts
                for ids, facts in found
                if np.array_equal(ids, np.arange(n, 2 * n))
            )
            self.assertLess(
                np.dot(positive["normalWorld"], negative["normalWorld"]), -0.999
            )
            separation = np.array(positive["centerWorld"]) - negative["centerWorld"]
            self.assertGreater(separation @ positive["normalWorld"], 0.0)

    def test_independent_bends_survive_rotation_and_subdivision(self):
        v, f, _, sides = _sheet(bent=True)
        refined_v, refined_f, source = _subdivide(v, f)
        rotated = Rotation.from_rotvec([0.67, -0.93, 0.12]).apply(v) * 2.5 + [
            2.0,
            7.0,
            -5.0,
        ]
        perm = np.random.default_rng(849).permutation(len(f))
        scenarios = (
            (v, f, sides),
            (rotated, f[perm], sides[perm]),
            (refined_v, refined_f, sides[source]),
        )
        for vertices, faces, target in scenarios:
            options, _ = self._proposals(vertices, faces)
            bend = [
                (ids, facts)
                for ids, facts in options
                if facts["method"].startswith("bend_")
            ]
            self.assertEqual(
                sorted(r["method"] for _, r in bend),
                ["bend_end", "bend_end", "bend_middle"],
            )
            self.assertEqual(len({r["family"] for _, r in bend}), 1)
            picked = np.concatenate([ids for ids, _ in bend])
            np.testing.assert_array_equal(np.sort(picked), np.arange(len(faces)))
            for side in range(3):
                expected = np.flatnonzero(target == side)
                self.assertAlmostEqual(
                    max(_union(vertices, faces, ids, expected) for ids, _ in bend), 1.0
                )
            for _, report in bend:
                self.assertGreater(
                    report["cuts"][0]["nativeRing"]["hingeAlignedFraction"], 0.9
                )
                self.assertGreater(
                    report["cuts"][0]["nativeRing"]["transverseTurnDegrees"], 5.0
                )

    def test_refined_skewed_shell_snaps_to_both_native_shoulders(self):
        v, f, _, sides = _sheet(bent=True)
        skin_size = len(v) // 2
        centers = ((v[:skin_size] + v[skin_size:]) / 2).reshape(9, 31, 3)
        tangent = np.gradient(centers, axis=1).reshape(-1, 3)
        tangent /= np.linalg.norm(tangent, axis=1)[:, None]
        # Offset the two skins tangentially so the material rungs do not
        # coincide with a plane perpendicular to the centerline tangent.
        v[:skin_size] += 0.32 * 0.13 * tangent
        v[skin_size:] -= 0.32 * 0.13 * tangent
        v, f, source = _subdivide(v, f)
        answers, _ = self._proposals(v, f)
        bent = [(ids, r) for ids, r in answers if r["method"].startswith("bend_")]
        self.assertEqual(len(bent), 3)
        for group in range(3):
            planted = np.flatnonzero(sides[source] == group)
            self.assertTrue(any(np.array_equal(ids, planted) for ids, _ in bent))
        self.assertTrue(
            any(
                abs(cut["nativeRing"]["snapTiltDegrees"]) > 0
                for _, r in bent
                for cut in r["cuts"]
            )
        )

    def test_nearby_support_and_shared_nonmanifold_edge_do_not_leak(self):
        v, f, _, _ = _sheet(bent=True)
        support_v, support_f, _, _ = _sheet(columns=11, rows=5, width=1.0)
        plate = np.vstack((v, support_v + [1.0, 0.0, -0.4], [1.0, -2.5, -1.0]))
        joined = np.vstack((f, support_f + len(v), [f[0, 1], f[0, 0], len(plate) - 1]))
        labels = np.r_[
            np.zeros(len(f), dtype=np.uint32),
            np.ones(len(support_f) + 1, dtype=np.uint32),
        ]
        baseline, _ = self._proposals(v, f, np.zeros(len(f), dtype=np.uint32))
        whole, _ = self._proposals(plate, joined, labels)
        local, _ = self._proposals(plate, joined, labels, parent=0)
        whole = [(ids, facts) for ids, facts in whole if facts["parent"] == 0]
        for a, b in zip(whole, local, strict=True):
            np.testing.assert_array_equal(a[0], b[0])
            self.assertEqual(a[1], b[1])
        expected = [ids for ids, row in baseline if row["method"] == "bend_end"]
        actual = [ids for ids, row in local if row["method"] == "bend_end"]
        self.assertEqual(len(actual), 2)
        for ids in expected:
            self.assertGreater(max(_union(v, f, ids, other) for other in actual), 0.95)

    def test_open_parallel_surfaces_and_round_body_do_not_witness_a_sheet(self):
        v, f, n, _ = _sheet()
        options, _ = self._proposals(v, f[: 2 * n])
        self.assertFalse(options)
        i = np.arange(340)
        z = 1 - (2 * i + 1) / len(i)
        angle = i * np.pi * (3 - np.sqrt(5.0))
        r = np.sqrt(1 - z * z)
        sphere = np.column_stack((r * np.cos(angle), r * np.sin(angle), z))
        hull = ConvexHull(sphere)
        faces = hull.simplices.copy()
        tri = sphere[faces]
        inward = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) < 0
        faces[inward] = faces[inward][:, [0, 2, 1]]
        options, _ = self._proposals(sphere, faces)
        self.assertFalse(options)

    def test_bent_round_tube_and_narrow_ribbon_do_not_yield_bend_panels(self):
        major = np.linspace(-1.25, 1.25, 41)
        minor = np.arange(24) * 2 * np.pi / 24
        xx = (3.0 + 0.25 * np.cos(minor)) * np.cos(major[:, None])
        yy = (3.0 + 0.25 * np.cos(minor)) * np.sin(major[:, None])
        zz = np.broadcast_to(0.25 * np.sin(minor), xx.shape)
        v = np.stack((xx, yy, zz), axis=-1).reshape(-1, 3)
        rings = np.arange(len(v)).reshape(len(major), len(minor))
        a, b = rings[:-1], np.roll(rings[:-1], -1, axis=1)
        c, d = np.roll(rings[1:], -1, axis=1), rings[1:]
        sides = np.stack((a, c, b, a, d, c), axis=-1).reshape(-1, 3)
        first, last = len(v), len(v) + 1
        v = np.vstack((v, v[rings[0]].mean(axis=0), v[rings[-1]].mean(axis=0)))
        cap_a = np.column_stack(
            (np.full(len(minor), first), rings[0], np.roll(rings[0], -1))
        )
        cap_b = np.column_stack(
            (np.full(len(minor), last), np.roll(rings[-1], -1), rings[-1])
        )
        f = np.vstack((sides, cap_a, cap_b))
        ribbon_v, ribbon_f, _, _ = _sheet(bent=True, width=0.42, thickness=0.16)
        plane_v, plane_f, _, _ = _sheet()
        for vertices, faces in ((v, f), (ribbon_v, ribbon_f), (plane_v, plane_f)):
            picks, _ = self._proposals(vertices, faces)
            self.assertFalse(
                [row for _, row in picks if row["method"].startswith("bend_")]
            )

    def test_large_plate_keeps_small_parent(self):
        v, f, _, _ = _sheet(columns=11, rows=5)
        filler = np.broadcast_to([len(v), len(v) + 1, len(v) + 2], (150_001, 3))
        vertices = np.vstack(
            (v, [[20.0, 10.0, 1.0], [21.0, 10.0, 1.0], [21.0, 11.0, 1.0]])
        )
        faces = np.vstack((f, filler))
        labels = np.r_[
            np.full(len(f), 7, dtype=np.uint32),
            np.full(len(filler), 99, dtype=np.uint32),
        ]
        output, diag = self._proposals(vertices, faces, labels)
        local, _ = self._proposals(vertices, faces, labels, parent=7)
        self.assertEqual(diag["budgetedLeaves"], 1)
        self.assertEqual(diag["scannedFaces"], len(f))
        self.assertGreaterEqual(len(output), 2)
        for whole, scoped in zip(output, local, strict=True):
            np.testing.assert_array_equal(whole[0], scoped[0])
            self.assertEqual(whole[1], scoped[1])

    def test_bad_scope_is_rejected(self):
        v, f, _, _ = _sheet(columns=11, rows=5)
        labels = np.zeros(len(f), dtype=np.uint32)
        with self.assertRaises(ValueError):
            propose_panel_candidates(v, f, labels[:-1])
        with self.assertRaises(ValueError):
            propose_panel_candidates(v, f, labels, parent=-1)
        self.assertFalse(propose_panel_candidates(v, f, labels, parent=1)[0])


if __name__ == "__main__":
    unittest.main()
