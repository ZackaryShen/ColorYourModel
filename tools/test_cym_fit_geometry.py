"""Exercise fit geometry in original face order without reference annotations."""

from copy import deepcopy
from itertools import pairwise
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from cym_fit_geometry import propose_fit_candidates, validate_fit_constraint
from scipy.spatial.transform import Rotation


def _lathe(levels, count=16, *, top="flat", square=False):
    """Closed oriented shell with tagged native walls and end disks."""
    angles = 2 * np.pi * np.arange(count) / count
    unit = np.c_[np.cos(angles), np.sin(angles)]
    if square:
        unit /= np.max(abs(unit), axis=1)[:, None]
    vertices, faces, sources, rings = [], [], [], []
    for height, radius in levels:
        base = len(vertices)
        vertices.extend(np.c_[unit * radius, np.full(count, height)])
        rings.append(np.arange(base, base + count))
    for band, (a, b) in enumerate(pairwise(rings)):
        for i in range(count):
            j = (i + 1) % count
            faces.extend(([a[i], a[j], b[j]], [a[i], b[j], b[i]]))
            sources.extend([band, band])
    for end, z in enumerate((levels[0][0], levels[-1][0])):
        apex = len(vertices)
        if top == "tip" and end:
            z += 0.20
        vertices.append([0.0, 0.0, z])
        ring = rings[0] if not end else rings[-1]
        for i in range(count):
            tri = [apex, ring[i], ring[(i + 1) % count]]
            faces.append(tri if end else tri[::-1])
            sources.append(-1 - end)
    return np.array(vertices), np.array(faces, dtype=np.uint32), np.asarray(sources)


def _fixture(kind, *, count=16, square=False):
    if kind == "planar":
        levels = [(0.0, 1.0), (0.16, 1.11), (0.38, 1.08), (0.65, 0.87), (0.93, 0.48)]
        return _lathe(levels, count, top="tip", square=square)
    if kind == "tenon":
        levels = [(0.0, 1.8), (0.72, 1.8), (0.72, 0.60), (1.19, 0.60)]
    elif kind == "taper":
        levels = [(0.0, 1.8), (0.72, 1.8), (1.0, 1.45), (1.19, 0.60)]
    elif kind == "socket":
        levels = [(0.0, 1.8), (0.96, 1.8), (0.96, 0.60), (0.50, 0.60)]
    elif kind == "prism":
        levels = [(0.0, 0.80), (0.5, 0.80), (0.76, 0.80), (1.19, 0.80)]
    else:
        raise ValueError("Unknown test fixture")
    return _lathe(levels, count, square=square)


def _warped_end(kind, count=64):
    """A cut surface with a gradual bend on one side, or an actual bevel."""
    wall = 1.11 if kind == "weak_rim" else 1.0
    v, f, source = _lathe([(0, 1), (0.16, wall), (0.38, 1.08), (0.65, 0.87), (0.93, 0.48)],
                           count, top="tip")
    points, previous, triangles = v.tolist(), np.arange(count), []
    for radius in np.linspace(0.95, 0.45, 11):
        ring = np.arange(len(points), len(points) + count)
        points.extend((radius * v[:count]).tolist())
        for i in range(count):
            j = (i + 1) % count
            triangles.extend([[previous[i], ring[i], ring[j]], [previous[i], ring[j], previous[j]]])
        previous = ring
    for i in range(count):
        triangles.append([len(v) - 2, previous[(i + 1) % count], previous[i]])
    points = np.asarray(points)
    base = np.unique(triangles)
    x = points[base, 0]
    if kind == "bevel":
        points[base, 2] = np.maximum(x - 0.79, 0) * 0.24
    else:
        points[base, 2] = np.maximum(x - 0.7, 0) ** 2 * (0.70 if kind == "flare" else 0.36)
    faces = np.vstack((f[source != -1], np.asarray(triangles, np.uint32)))
    return points, faces, np.arange(len(faces)) >= np.count_nonzero(source != -1)


def _subdivide(vertices, faces, labels):
    new, edge_ids, output = vertices.tolist(), {}, []
    for a, b, c in faces.tolist():
        mids = []
        for i, j in ((a, b), (b, c), (c, a)):
            key = tuple(sorted((i, j)))
            if key not in edge_ids:
                edge_ids[key] = len(new)
                new.append(((vertices[i] + vertices[j]) / 2).tolist())
            mids.append(edge_ids[key])
        ab, bc, ca = mids
        output.extend(([a, ab, ca], [ab, b, bc], [ca, bc, c], [ab, bc, ca]))
    return np.asarray(new), np.asarray(output, dtype=np.uint32), np.repeat(labels, 4)


class FitGeometryTests(TestCase):
    def test_gentle_warp_ends_on_the_same_native_rim_after_rotation_and_scaling(self):
        v, f, cap = _warped_end("warp")
        labels = np.ones(len(f), np.uint32)
        for scale in (0.25, 45):
            points = np.roll(v, 1, axis=1) * scale + [2, -1, 7]
            before, _ = propose_fit_candidates(points, f, labels, parent=1, complete=True)
            after, _ = propose_fit_candidates(points, f, labels, parent=1, complete=True, refine=True)
            self.assertLess(len(before[0][0]), cap.sum())
            ((ids, facts),) = after
            np.testing.assert_array_equal(ids, np.flatnonzero(cap))
            self.assertEqual(facts["evidence"]["rimExtensionFaces"], len(ids) - len(before[0][0]))
            self.assertTrue(validate_fit_constraint(points, f, ids, facts))

    def test_rim_never_claims_a_bevel_a_flare_an_unstable_fold_or_another_label(self):
        for kind in ("bevel", "flare", "weak_rim", "different_parent"):
            with self.subTest(kind=kind):
                v, f, cap = _warped_end(kind)
                labels = np.ones(len(f), np.uint32)
                if kind == "different_parent":
                    labels[cap & (v[f, 0].mean(axis=1) > 0.97)] = 2
                before, _ = propose_fit_candidates(v, f, labels, parent=1, complete=True)
                after, _ = propose_fit_candidates(v, f, labels, parent=1, complete=True, refine=True)
                self.assertEqual(len(before), 1)
                self.assertLess(len(before[0][0]), cap.sum())
                np.testing.assert_array_equal(after[0][0], before[0][0])

    def test_trimmed_curved_body_has_one_supported_end_plane(self):
        v, f, source = _fixture("planar")
        labels = np.full(len(f), 9, dtype=np.uint32)
        rows, counts = propose_fit_candidates(v, f, labels, parent=9)
        self.assertEqual(counts["candidates"], 1)
        ((ids, facts),) = rows
        np.testing.assert_array_equal(ids, np.flatnonzero(source == -1))
        self.assertEqual(facts["method"], "planar_fit")
        np.testing.assert_allclose(facts["normalWorld"], [0, 0, -1], atol=1e-10)
        self.assertTrue(validate_fit_constraint(v, f, ids, facts))
        self.assertEqual(len(facts["cameras"]), 2)
        self.assertTrue(all(len(view) == 4 for view in facts["cameras"]))

    def test_native_tenon_includes_side_wall_and_excludes_its_shoulder(self):
        for count, square in ((13, False), (16, True)):
            with self.subTest(count=count, square=square):
                v, f, source = _fixture("tenon", count=count, square=square)
                labels = np.full(len(f), 14, dtype=np.uint32)
                rows, _ = propose_fit_candidates(v, f, labels, parent=14)
                ((ids, facts),) = rows
                np.testing.assert_array_equal(ids, np.flatnonzero(np.isin(source, [-2, 2])))
                self.assertEqual(facts["method"], "protruding_tenon")
                self.assertGreater(facts["evidence"]["concaveShoulderFraction"], 0.80)
                self.assertTrue(validate_fit_constraint(v, f, ids, facts))

    def test_oblique_walls_transport_the_cap_profile_to_the_shoulder(self):
        rotation = Rotation.from_euler("xyz", [39, 158, 70], degrees=True)
        for square, slope, refined in [(True, (0.42, -0.14), False), (False, (-0.65, 0.35), True)]:
            with self.subTest(square=square):
                v, f, source = _fixture("tenon", count=48, square=square)
                v[:, :2] += np.maximum(v[:, 2:] - 0.72, 0) * slope
                if refined:
                    v, f, source = _subdivide(v, f, source)
                v = rotation.apply(v) * 2.1 + [2, 13, -6]
                rows, _ = propose_fit_candidates(v, f, np.full(len(f), 7), parent=7)
                ((ids, facts),) = rows
                np.testing.assert_array_equal(ids, np.flatnonzero(np.isin(source, [-2, 2])))
                self.assertEqual(facts["method"], "protruding_tenon")
                self.assertGreater(facts["evidence"]["sharpConcaveShoulderFraction"], 0.98)
                constraint = facts["constraint"]
                inward = np.array(constraint["basisWorld"]) @ [*constraint["inwardSlope"], -1]
                np.testing.assert_allclose(inward, rotation.apply([-slope[0], -slope[1], -1]), atol=1e-8)
                self.assertTrue(validate_fit_constraint(v, f, ids, facts))
                for bad in ([0, 0], [np.nan, 0], [0, 1, 0]):
                    invalid = deepcopy(facts)
                    invalid["constraint"]["inwardSlope"] = bad
                    with self.assertRaises(ValueError):
                        validate_fit_constraint(v, f, ids, invalid)

    def test_slanted_prism_and_cavity_cannot_borrow_a_shoulder(self):
        for kind in ("prism", "socket", "taper"):
            with self.subTest(kind=kind):
                v, f, _ = _fixture(kind, count=48)
                v[:, :2] += v[:, 2:] * [-0.45, 0.26]
                rows, _ = propose_fit_candidates(v, f, np.full(len(f), 5), parent=5)
                self.assertNotIn("protruding_tenon", [facts["method"] for _, facts in rows])

    def test_prism_socket_and_unshouldered_flare_do_not_make_tenons(self):
        for kind in ("prism", "socket", "taper"):
            with self.subTest(kind=kind):
                v, f, _ = _fixture(kind, square=True)
                rows, _ = propose_fit_candidates(v, f, np.full(len(f), 5), parent=5)
                self.assertNotIn("protruding_tenon", [facts["method"] for _, facts in rows])
                if kind in {"prism", "socket"}:
                    self.assertFalse(rows)

    def test_small_facets_on_a_low_poly_round_body_do_not_count_as_fit_planes(self):
        v, f, _ = _lathe(
            [(0.0, 0.85), (0.16, 1.21), (0.45, 1.23), (0.69, 0.95)], count=8, top="tip", square=True
        )
        rows, _ = propose_fit_candidates(v, f, np.full(len(f), 5), parent=5)
        self.assertFalse(rows)

    def test_detached_peg_does_not_use_a_neighboring_shoulder(self):
        a, f, _ = _fixture("prism", square=True)
        b, h, _ = _lathe([(1.23, 0.55), (1.68, 0.55)], square=True)
        v = np.vstack([a, b])
        face = np.vstack([f, h + len(a)])
        rows, _ = propose_fit_candidates(v, face, np.full(len(face), 19), parent=19)
        self.assertFalse(rows)

    def test_bracket_faces_from_other_parent_remain_outside(self):
        v, f, source = _fixture("tenon")
        parts = np.full(len(f), 2, dtype=np.uint32)
        parts[source == 1] = 6
        rows, _ = propose_fit_candidates(v, f, parts, parent=2)
        self.assertNotIn("protruding_tenon", [p["method"] for _, p in rows])

    def test_rotation_scale_and_subdivision_keep_the_native_peg(self):
        v, f, _ = _fixture("tenon", count=13)
        labels = np.full(len(f), 11, dtype=np.uint32)
        base, _ = propose_fit_candidates(v, f, labels, parent=11)
        ids, facts = base[0]
        rotate = Rotation.from_rotvec([0.77, -0.51, 1.34])
        moved = rotate.apply(v) * 1.7 + [8.0, -7.0, 17.0]
        after, _ = propose_fit_candidates(moved, f, labels, parent=11)
        np.testing.assert_array_equal(after[0][0], ids)
        np.testing.assert_allclose(after[0][1]["normalWorld"], rotate.apply(facts["normalWorld"]), atol=1e-8)
        dense, _ = propose_fit_candidates(*_subdivide(v, f, labels), parent=11)
        np.testing.assert_array_equal(dense[0][0], (ids[:, None] * 4 + np.arange(4)).ravel())

    def test_expensive_solid_is_deferred_and_rejects_altered_extent_or_faces(self):
        v, f, _ = _fixture("tenon")
        labels = np.full(len(f), 13, dtype=np.uint32)
        with patch(
            "cym_solid.solid_profile", side_effect=AssertionError("Discovery must remain offline geometry")
        ):
            rows, _ = propose_fit_candidates(v, f, labels, parent=13)
        ids, facts = rows[0]
        small = deepcopy(facts)
        small["constraint"]["bounds"] = [-0.02, 0.02]
        with self.assertRaisesRegex(ValueError, "outside"):
            validate_fit_constraint(v, f, ids, small)
        with self.assertRaisesRegex(ValueError, "changed"):
            validate_fit_constraint(v, f, ids[:-1], facts)
        warped = v.copy()
        warped[f[ids[0], 0]] += np.array([2.0, 0.0, 0.0])
        with self.assertRaisesRegex(ValueError, "outside"):
            validate_fit_constraint(warped, f, ids, facts)
