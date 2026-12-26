"""Gap continuity should guide scrutiny without choosing a material owner."""

from itertools import product
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from cym_gap_competition import summarize_gap_competition
from cym_gap_geometry import _contact_evidence, _named_contacts
from cym_surface import _face_geometry


def _histogram(lengths):
    return {
        "foldAngleHistogram": {
            "boundsDegrees": [0, 10, 25, 45, 70, 110, 180],
            "lengthWorld": lengths,
        }
    }


def _strip(angle):
    x, y = np.meshgrid(np.linspace(-3, 3, 13), np.linspace(-2, 2, 9))
    height = abs(x) * np.tan(np.deg2rad(angle / 2)) + 0.06 * np.cos(2 * y)
    vertices = np.stack((x, y, height), axis=-1).reshape(-1, 3)
    faces, labels = [], []
    for row, column in product(range(8), range(12)):
        j = row * 13 + column
        faces.extend(([j, j + 1, j + 14], [j, j + 14, j + 13]))
        label = 1 if column == 0 else 2 if column == 11 else 3
        labels.extend([label] * 2)
    return vertices, np.array(faces, dtype=np.uint32), np.array(labels, dtype=np.uint32)


def _facts(vertices, faces, labels, ids):
    normals, area = _face_geometry(vertices, faces[ids])
    contacts = _named_contacts(vertices, faces, labels, labels != 3, ids)
    return {
        "area": area.sum() * 0.5,
        "neighbors": _contact_evidence(vertices, labels, ids, normals, contacts),
    }


class GapCompetitionTests(TestCase):
    def test_continuous_length_identifies_clear_owner_hint_with_two_contacts(self):
        facts = {
            "area": 9.29,
            "neighbors": {
                "32": _histogram([0, 0, 1.41, 9.37, 0, 0]),
                "38": _histogram([4.67, 3.91, 1.27, 0, 0, 0]),
            },
        }
        report = summarize_gap_competition(facts)
        self.assertEqual(report["assessment"], "one_continuous_support")
        self.assertEqual(report["continuousNeighbors"], [38])
        self.assertEqual(report["neighborContinuity"]["32"]["sharpContactLengthWorld"], 10.78)
        self.assertAlmostEqual(report["neighborContinuity"]["38"]["smoothContactFraction"], 0.8711, 4)

    def test_tiny_third_contact_does_not_disguise_two_continuous_competitors(self):
        facts = {
            "area": 366.32,
            "neighbors": {
                5: _histogram([69.87, 5.48, 0, 0, 0, 0]),
                7: _histogram([0.50, 0.60, 0, 0, 0, 0]),
                17: _histogram([54.7, 3.4, 0, 0, 0, 0]),
            },
        }
        report = summarize_gap_competition(facts)
        self.assertEqual(report["assessment"], "competing_continuous_support")
        self.assertEqual(report["continuousNeighbors"], [5, 17])
        self.assertEqual(report["neighborContinuity"]["7"]["smoothContactLengthWorld"], 1.10)
        self.assertNotIn("nativeFold", report)

    def test_smooth_and_shallow_cuts_keep_both_supports_in_the_same_island(self):
        for angle in (0, 16):
            v, f, labels = _strip(angle)
            ids = np.flatnonzero(labels == 3)
            report = summarize_gap_competition(
                _facts(v, f, labels, ids), vertices=v, faces=f, labels=labels, ids=ids
            )
            self.assertEqual(report["continuousNeighbors"], [1, 2])
            native = report["nativeFold"]
            self.assertFalse(native["separatesContinuousSupport"])
            self.assertEqual(native["maxSharedComponentAreaFraction"], 1.0)

    def test_stable_fold_stays_an_advisory_result_under_rotation_and_permutation(self):
        v, f, labels = _strip(50)
        rng = np.random.default_rng(5219)
        order = rng.permutation(len(f))
        rotation = np.linalg.qr(rng.normal(size=(3, 3)))[0]
        for xyz, native, current in (
            (v, f, labels),
            ((v @ rotation) * 0.35 + [5.0, -4.2, 0.7], f[order], labels[order]),
        ):
            ids = np.flatnonzero(current == 3)
            report = summarize_gap_competition(
                _facts(xyz, native, current, ids), vertices=xyz, faces=native, labels=current, ids=ids
            )
            self.assertEqual(report["assessment"], "competing_continuous_support")
            self.assertTrue(report["nativeFold"]["separatesContinuousSupport"])
            self.assertEqual(report["nativeFold"]["maxSharedComponentAreaFraction"], 0.0)

    def test_large_island_limit_preserves_contact_evidence(self):
        v, f, labels = _strip(50)
        ids = np.flatnonzero(labels == 3)
        facts = _facts(v, f, labels, ids)
        with patch("cym_gap_competition._MAX_ISLAND_FACES", 10):
            report = summarize_gap_competition(facts, vertices=v, faces=f, labels=labels, ids=ids)
        self.assertEqual(report.pop("nativeFold"), {"status": "geometry_budget"})
        self.assertEqual(report, summarize_gap_competition(facts))
