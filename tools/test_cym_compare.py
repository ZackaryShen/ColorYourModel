import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_compare import compare, measure
from cym_scene import Scene


class CompareTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.mesh = self.folder / "mesh.json"
        self.mesh_data = {"vertices": [], "faces": [], "labels": [0] * 5}
        for area in range(1, 6):
            offset = len(self.mesh_data["vertices"])
            self.mesh_data["vertices"].extend([[0, 0, 0], [2 * area, 0, 0], [0, 1, 0]])
            self.mesh_data["faces"].append([offset, offset + 1, offset + 2])
        self.mesh.write_text(json.dumps(self.mesh_data))
        self.fingerprint = Scene(self.mesh).fingerprint

    def preview(self, name, labels, names, fingerprint=None):
        path = self.folder / name
        path.write_text(json.dumps({
            "meshSha256": self.fingerprint if fingerprint is None else fingerprint,
            "labels": labels,
            "names": names,
        }))
        return path

    def test_surface_area_categories_and_name_normalization(self):
        a = self.preview("a", [3, 3, 3, 0, 4], {3: "  LEFT   Hand "})
        b = self.preview("b", [22, 23, 0, 23, 4], {22: "left hand", 23: "glove"})
        result = compare(self.mesh, a, b)
        fractions = result["surfaceAreaFractions"]
        n = 15
        expected = {
            "bothNamed": 3, "sameName": 1, "contradictoryNames": 2,
            "oneUnnamed": 7, "aNamedOnly": 3, "bNamedOnly": 4, "bothUnnamed": 5,
        }
        self.assertEqual(fractions, {key: area / n for key, area in expected.items()})
        self.assertEqual(result["namedCoverage"], {"a": 6 / n, "b": 7 / n})
        self.assertEqual(result["strictNameStability"]["meanIou"], (1 / 6) / 2)

    def test_geometry_matches_renamed_regions_and_penalizes_unmatched(self):
        a = self.preview("a", [1, 2, 3, 0, 0], {1: "Helmet", 2: "Cape", 3: "Base"})
        b = self.preview("b", [2, 1, 8, 0, 0], {1: "Helmet", 2: "Cape"})
        result = compare(self.mesh, a, b)
        geometry = result["geometricStability"]
        self.assertAlmostEqual(geometry["meanIou"], 2 / 3)
        self.assertEqual(len(geometry["matchedWithDifferentNames"]), 2)
        self.assertEqual(geometry["unmatchedA"][0]["a"]["name"], "Base")
        self.assertEqual(geometry["unmatchedA"][0]["iou"], 0)
        self.assertEqual(result["strictNameStability"]["meanIou"], 0)
        self.assertEqual(result["surfaceAreaFractions"]["contradictoryNames"], 3 / 15)

    def test_global_assignment_beats_greedy_pairing(self):
        def regions(names):
            return [{"label": i, "name": name, "normalizedName": name}
                    for i, name in enumerate(names, 1)]

        report = measure(np.array([9., 5., 5.]),
                         np.array([1, 1, 2]), regions(["a1", "a2"]),
                         np.array([1, 2, 1]), regions(["b1", "b2"]))
        matches = report["geometricStability"]["matches"]
        self.assertEqual([(m["a"]["name"], m["b"]["name"]) for m in matches],
                         [("a1", "b2"), ("a2", "b1")])
        self.assertAlmostEqual(report["geometricStability"]["meanIou"], 5 / 14)

    def test_many_unnamed_ids_are_not_matching_candidates(self):
        labels = list(range(1, 18_001))
        a = self.preview("a", labels[:5], {})
        b = self.preview("b", labels[:5], {3: "base"})
        result = compare(self.mesh, a, b)
        self.assertEqual(result["geometricStability"]["meanIou"], 0)
        self.assertEqual(result["strictNameStability"]["meanIou"], 0)

        self.mesh_data["faces"] = [self.mesh_data["faces"][0]] * len(labels)
        self.mesh_data["labels"] = [0] * len(labels)
        self.mesh.write_text(json.dumps(self.mesh_data))
        self.fingerprint = Scene(self.mesh).fingerprint
        a = self.preview("a", labels, {})
        b = self.preview("b", list(reversed(labels)), {})
        result = compare(self.mesh, a, b)
        self.assertEqual(result["namedCoverage"], {"a": 0, "b": 0})
        self.assertIsNone(result["geometricStability"]["meanIou"])
        self.assertIsNone(result["strictNameStability"]["meanIou"])
        self.assertEqual(result["surfaceAreaFractions"]["bothUnnamed"], 1)

        b = self.preview("b", labels, {1: "base"})
        a = self.preview("a", labels, {1: "base"})
        result = compare(self.mesh, a, b)
        self.assertEqual(result["strictNameStability"]["meanIou"], 1)
        self.assertEqual(result["geometricStability"]["meanIou"], 1)
        self.assertAlmostEqual(result["namedCoverage"]["a"], 1 / len(labels))

    def test_rejects_invalid_empty_or_conflicting_preview_payloads(self):
        valid = self.preview("a", [1, 2, 3, 0, 0], {1: "Helmet"})
        for labels, names, error in [
            ([], {}, "one uint32 label"),
            ([True, 2, 3, 0, 0], {}, "one uint32 label"),
            ([1, 2, 3, 0, 0], {0: "Background"}, "invalid named label"),
            ([1, 2, 3, 0, 0], {1: "Helmet", 2: " HELMET "}, "conflicting named label"),
            ([1, 2, 3, 0, 0], {1: "Helmet", "01": "Eye"}, "conflicting named label"),
            ([1, 2, 3, 0, 0], {4: "Helmet"}, "names contains labels with no faces"),
        ]:
            with self.subTest(labels=labels, names=names):
                invalid = self.preview("b", labels, names)
                with self.assertRaisesRegex(ValueError, error):
                    compare(self.mesh, valid, invalid)

    def test_each_fingerprint_is_checked_against_ordered_mesh(self):
        a = self.preview("a", [1, 2, 3, 0, 0], {1: "Helmet"})
        b = self.preview("b", [1, 2, 3, 0, 0], {1: "Helmet"}, "a" * 64)
        with self.assertRaisesRegex(ValueError, "b: meshSha256"):
            compare(self.mesh, a, b)
        with self.assertRaisesRegex(ValueError, "b: meshSha256"):
            compare(self.mesh, b, a)
        self.mesh_data["faces"].reverse()
        self.mesh.write_text(json.dumps(self.mesh_data))
        with self.assertRaisesRegex(ValueError, "a: meshSha256"):
            compare(self.mesh, a, a)

    def test_rejects_zero_surface_area(self):
        self.mesh_data["vertices"] = [[0, 0, 0]] * len(self.mesh_data["vertices"])
        self.mesh.write_text(json.dumps(self.mesh_data))
        self.fingerprint = Scene(self.mesh).fingerprint
        a = self.preview("a", [1, 2, 3, 0, 0], {1: "Helmet"})
        with self.assertRaisesRegex(ValueError, "positive total surface area"):
            compare(self.mesh, a, a)


if __name__ == "__main__":
    unittest.main()
