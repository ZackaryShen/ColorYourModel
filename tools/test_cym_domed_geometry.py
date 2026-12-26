"""Native dome selection separates raised detail from its backing and from cavities."""

import json
from copy import deepcopy
from itertools import pairwise
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from cym_domed_geometry import propose_domed_candidates, validate_domed_constraint
from scipy.spatial.transform import Rotation


def _radial_shell(profile, count=24, square=False):
    angle = 2 * np.pi * np.arange(count) / count
    section = np.c_[np.cos(angle), np.sin(angle)]
    if square:
        section /= np.max(abs(section), axis=1)[:, None]
    points, rings, faces, bands = [], [], [], []
    for z, r in profile:
        if r > 0:
            rings.append(np.arange(len(points), len(points) + count))
            points.extend(np.c_[r * section, np.full(count, z)])
        else:
            rings.append(np.full(count, len(points)))
            points.append([0.0, 0.0, z])
    for band, (a, b) in enumerate(pairwise(rings)):
        for i in range(count):
            j = (i + 1) % count
            for row in ([a[i], a[j], b[j]], [a[i], b[j], b[i]]):
                if len(set(row)) == 3:
                    faces.append(row)
                    bands.append(band)
    return np.asarray(points), np.asarray(faces, dtype=np.uint32), np.asarray(bands)


def _spherical_cap(height=0.66, *, inward=False, square=False):
    radius = (1 + height * height) / (2 * height)
    z0 = height - radius
    sign = -1 if inward else 1
    base = [(-1.35, 0.0), (-1.35, 8.0), (0.0, 8.0), (0.0, 1.0)]
    for z in np.linspace(0, height, 7)[1:-1]:
        base.append((sign * z, np.sqrt(radius**2 - (z - z0) ** 2)))
    base.append((sign * height, 0.0))
    return _radial_shell(base, square=square)


def _rounded_head():
    return _radial_shell(
        [
            (-1.15, 0.0),
            (-1.15, 8.0),
            (0.0, 8.0),
            (0.0, 0.95),
            (0.12, 0.98),
            (0.24, 0.90),
            (0.26, 0.77),
            (0.26, 0.0),
        ]
    )


def _gradually_raised_skin():
    # A palm- or nose-like mound tapers through several shallow concave
    # turns. There is no discrete basal fold where a piece can be isolated.
    return _radial_shell(
        [
            (-1.13, 0.0),
            (-1.13, 8.0),
            (0.0, 8.0),
            (0.0, 1.32),
            (0.021, 1.11),
            (0.074, 0.91),
            (0.16, 0.70),
            (0.255, 0.47),
            (0.34, 0.27),
            (0.37, 0.0),
        ]
    )


def _subdivide(vertices, faces, labels):
    points, lookup, output = vertices.tolist(), {}, []
    for a, b, c in faces.tolist():
        pairs = ((a, b), (b, c), (c, a))
        targets = []
        for i, j in pairs:
            key = tuple(sorted((i, j)))
            if key not in lookup:
                lookup[key] = len(points)
                points.append(((vertices[i] + vertices[j]) * 0.5).tolist())
            targets.append(lookup[key])
        ab, bc, ca = targets
        output.extend([[a, ab, ca], [ab, b, bc], [ca, bc, c], [ab, bc, ca]])
    return np.array(points), np.asarray(output, dtype=np.uint32), np.repeat(labels, 4)


class DomedGeometryTests(TestCase):
    def test_spherical_protrusion_is_native_and_has_a_sealed_rim(self):
        v, f, bands = _spherical_cap()
        labels = np.full(len(f), 5, dtype=np.uint32)
        result, report = propose_domed_candidates(v, f, labels, parent=5)
        self.assertEqual(report["candidates"], 1)
        ((selected, facts),) = result
        np.testing.assert_array_equal(selected, np.flatnonzero(bands >= 3))
        self.assertEqual(facts["evidence"]["surfaceModel"], "sphericalCap")
        self.assertGreater(facts["evidence"]["concaveRimFraction"], 0.94)
        self.assertTrue(validate_domed_constraint(v, f, selected, facts))
        self.assertEqual(len(facts["cameras"]), 2)

    def test_a_flat_topped_rivet_can_use_the_circular_profile_witness(self):
        v, f, bands = _rounded_head()
        rows, _ = propose_domed_candidates(v, f, np.full(len(f), 8), parent=8)
        ((ids, facts),) = rows
        np.testing.assert_array_equal(ids, np.flatnonzero(bands >= 3))
        self.assertEqual(facts["evidence"]["surfaceModel"], "circularRaisedHead")

    def test_recess_soft_mound_and_square_crest_abstain(self):
        for case in (_spherical_cap(inward=True), _gradually_raised_skin(), _spherical_cap(square=True)):
            with self.subTest(faces=len(case[1])):
                v, f, _ = case
                result, _ = propose_domed_candidates(v, f, np.full(len(f), 12), parent=12)
                self.assertFalse(result)

    def test_exterior_label_can_close_the_rim_without_lending_faces(self):
        v, f, bands = _spherical_cap()
        labels = np.full(len(f), 19, dtype=np.uint32)
        xy = v[f].mean(axis=1)[:, :2]
        support = (bands == 2) & (xy[:, 0] > 1.10) & (xy[:, 1] > 0.20)
        labels[support] = 3
        rows, _ = propose_domed_candidates(v, f, labels, parent=19)
        ((ids, facts),) = rows
        np.testing.assert_array_equal(ids, np.flatnonzero(bands >= 3))
        self.assertTrue(np.all(labels[ids] == 19))
        self.assertEqual(facts["evidence"]["adjacentParents"], [3])
        self.assertGreater(facts["evidence"]["otherParentContactFraction"], 0.07)

    def test_an_already_labeled_complete_dome_uses_its_entire_foreign_base(self):
        v, f, bands = _spherical_cap()
        labels = np.where(np.isin(bands, [1, 2]), 3, 19).astype(np.uint32)
        f = np.vstack([f, np.arange(len(v), len(v) + 3)])
        v = np.vstack([v, [[401, 0, 0], [402, 0, 0], [401, 1, 0]]])
        labels = np.r_[labels, np.uint32(19)]
        rows, _ = propose_domed_candidates(v, f, labels, parent=19)
        ((ids, facts),) = rows
        np.testing.assert_array_equal(ids, np.flatnonzero(bands >= 3))
        self.assertTrue(np.all(labels[ids] == 19))
        self.assertEqual(facts["evidence"]["adjacentParents"], [3])
        self.assertTrue(facts["evidence"]["entireBaseBordersAdjacentParent"])
        self.assertEqual(facts["evidence"]["otherParentContactFraction"], 1.0)
        json.dumps(facts, allow_nan=False)

    def test_rotate_scale_and_subdivide_keep_the_same_native_dome(self):
        v, f, _ = _spherical_cap(height=0.53)
        labels = np.full(len(f), 22, dtype=np.uint32)
        ((ids, facts),) = propose_domed_candidates(v, f, labels, parent=22)[0]
        rotation = Rotation.from_rotvec([0.62, -0.37, 1.27])
        moved = rotation.apply(v) * 0.31 + [4.1, -3.2, 18.0]
        ((moved_ids, moved_facts),) = propose_domed_candidates(moved, f, labels, parent=22)[0]
        ((dense_ids, _),) = propose_domed_candidates(*_subdivide(v, f, labels), parent=22)[0]
        np.testing.assert_array_equal(moved_ids, ids)
        np.testing.assert_array_equal(dense_ids, (4 * ids[:, None] + np.arange(4)).ravel())
        np.testing.assert_allclose(
            moved_facts["normalWorld"], rotation.apply(facts["normalWorld"]), atol=1e-8
        )

    def test_shape_matching_is_support_and_keeps_independent_components(self):
        v, f, bands = _spherical_cap()
        points = np.vstack([v, v + [17.0, 0, 0]])
        faces = np.vstack([f, f + len(v)])
        labels = np.full(len(faces), 4, dtype=np.uint32)
        result, _ = propose_domed_candidates(points, faces, labels, parent=4)
        self.assertEqual(len(result), 2)
        self.assertEqual([facts["evidence"]["similarlyShapedNeighbors"] for _, facts in result], [1, 1])
        np.testing.assert_array_equal(result[0][0], np.flatnonzero(bands >= 3))
        np.testing.assert_array_equal(result[1][0], np.flatnonzero(bands >= 3) + len(f))

    def test_openscad_is_deferred_and_can_reject_a_false_volume(self):
        v, f, _ = _spherical_cap()
        labels = np.full(len(f), 15, dtype=np.uint32)
        with patch("cym_solid.solid_profile", side_effect=AssertionError("No discovery solid")):
            ((ids, facts),) = propose_domed_candidates(v, f, labels, parent=15)[0]
        invalid = deepcopy(facts)
        invalid["constraint"]["bounds"] = [-0.03, 0.05]
        with self.assertRaisesRegex(ValueError, "outside"):
            validate_domed_constraint(v, f, ids, invalid)
        with self.assertRaisesRegex(ValueError, "changed"):
            validate_domed_constraint(v, f, ids[:-1], facts)
