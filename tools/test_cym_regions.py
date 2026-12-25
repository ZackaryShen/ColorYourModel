import json
import os
from pathlib import Path
from time import perf_counter
import unittest

import numpy as np

from cym_regions import Regions


def cube(offset=(0, 0, 0), *, triangle_soup=False):
    vertices = np.array([
        [0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
        [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1],
    ], dtype=np.float32) + np.array(offset, dtype=np.float32)
    faces = np.array([
        [0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
    ], dtype=np.uint32)
    if triangle_soup:
        vertices = vertices[faces].reshape(-1, 3)
        faces = np.arange(len(vertices), dtype=np.uint32).reshape(-1, 3)
    return vertices, faces


class RegionsTests(unittest.TestCase):
    def test_describe_sorts_by_area_and_weights_the_center(self):
        v = [[0, 0, 0], [1, 0, 0], [0, 2, 0], [0, 0, 4]]
        regions = Regions(v, [[0, 1, 2], [0, 3, 1], [0, 2, 3]], [25, 3, 3])
        result = regions.describe(limit=1)
        self.assertEqual(result["total"], 2)
        self.assertEqual(len(result["regions"]), 1)
        row = result["regions"][0]
        self.assertEqual((row["label"], row["face_count"], row["area"]), (3, 2, 6))
        np.testing.assert_allclose(row["center"], [1 / 9, 4 / 9, 4 / 3])
        self.assertEqual(row["bounds"], {"min": [0, 0, 0], "max": [1, 2, 4], "size": [1, 2, 4]})
        self.assertEqual(regions.describe([25])["regions"][0]["label"], 25)
        json.dumps(result, allow_nan=False)

    def test_geometric_adjacency_on_unshared_indices(self):
        v, f = cube(triangle_soup=True)
        regions = Regions(v, f, [10] * 4 + [20] * 8)
        relation = {"label": 20, "shared_edges": 8, "shared_length": 8}
        self.assertEqual(regions.neighbors(10), {"label": 10, "neighbors": [relation]})
        regions.labels[4:] = 30
        self.assertEqual(regions.neighbors(10)["neighbors"][0]["label"], 30)

    def test_vertex_only_touch_is_not_adjacent(self):
        v = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [-1, 0, 0], [0, -1, 0]]
        regions = Regions(v, [[0, 1, 2], [0, 3, 4]], [1, 2])
        self.assertEqual(regions.neighbors(1)["neighbors"], [])
        with self.assertRaisesRegex(ValueError, "connected"):
            regions.merge([1, 2])
        np.testing.assert_array_equal(regions.labels, [1, 2])

    def test_nonmanifold_edge_counts_once_per_label_pair(self):
        v = [[0, 0, 0], [2, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, -1], [0, -1, 0]]
        f = [[0, 1, 2], [1, 0, 3], [0, 1, 4], [0, 1, 5]]
        regions = Regions(v, f, [20, 20, 30, 40])
        self.assertEqual(regions.neighbors(20)["neighbors"], [
            {"label": 30, "shared_edges": 1, "shared_length": 2},
            {"label": 40, "shared_edges": 1, "shared_length": 2},
        ])

    def test_edit_is_in_place_and_preserves_input(self):
        v, f = cube()
        labels = np.zeros(len(f), dtype=np.uint32)
        regions = Regions(v, f, labels)
        working = regions.labels
        result = regions.split(0, [0, 0, 2, 1])
        self.assertEqual(result, {"label": 0, "new_label": 1, "face_counts": [6, 6]})
        self.assertIs(regions.labels, working)
        np.testing.assert_array_equal(working, v[f].mean(axis=1)[:, 2] > .5)
        np.testing.assert_array_equal(labels, np.zeros(len(f)))
        self.assertEqual(regions.merge([0, 1]), {"label": 0, "merged_labels": [1], "face_count": 12})
        self.assertIs(regions.labels, working)
        np.testing.assert_array_equal(working, labels)

    def test_merge_can_follow_a_chain_and_respects_selected_order(self):
        v = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [0, 2, 0]]
        f = [[0, 1, 2], [2, 1, 3], [2, 3, 4]]
        regions = Regions(v, f, [100, 200, 300])
        self.assertEqual(regions.merge([300, 100, 200])["label"], 300)
        np.testing.assert_array_equal(regions.labels, [300, 300, 300])

    def test_section_reports_multiple_closed_loops_and_one_open_component(self):
        v, f = cube(triangle_soup=True)
        w, g = cube((3, 0, 0))
        mesh = Regions(np.vstack((v, w)), np.vstack((f, g + len(v))),
                       [1] * 4 + [2] * 8 + [3] * 12)
        result = mesh.section([0, 0, 2, 1])
        self.assertEqual((result["closed_loops"], result["open_components"], result["length"]), (2, 0, 8))
        self.assertEqual([row["area"] for row in result["components"]], [1, 1])
        np.testing.assert_allclose(result["center"], [2, .5, .5])
        np.testing.assert_allclose(result["components"][0]["bounds"]["size"], [1, 1, 0])
        json.dumps(result, allow_nan=False)

        mesh.labels[:12] = 4
        mesh.labels[4:6] = 2
        result = mesh.section([0, 0, 1, .5], label=2)
        self.assertEqual((result["closed_loops"], result["open_components"], result["length"]), (0, 1, 1))
        self.assertIsNone(result["components"][0]["area"])

    def test_section_on_coplanar_patch_and_diagonal_vertex_edges(self):
        v, f = cube()
        regions = Regions(v, f, [1] * len(f))
        result = regions.section([0, 0, 1, 0])
        self.assertEqual((result["closed_loops"], result["length"]), (1, 4))
        self.assertEqual(result["components"][0]["segment_count"], 4)
        self.assertEqual(result["components"][0]["area"], 1)
        diagonal = regions.section([1, -1, 0, 0])
        self.assertEqual(diagonal["closed_loops"], 1)
        self.assertAlmostEqual(diagonal["length"], 2 + 2 * np.sqrt(2))
        self.assertAlmostEqual(diagonal["components"][0]["area"], np.sqrt(2))

    def test_split_tie_and_label_exhaustion_boundary(self):
        v, f = cube()
        label = 2**32 - 1
        regions = Regions(v, f, [label] * len(f))
        result = regions.split(label, [0, 0, 1, 0])
        self.assertEqual(result["face_counts"], [2, 10])
        self.assertEqual(result["new_label"], 1)
        self.assertEqual(regions.labels[:2].tolist(), [label, label])

    def test_oblique_split_keeps_an_exact_centroid_tie(self):
        v = [[-8, -7, -7], [-6, -7, -7], [-7, -4, -7],
             [-8, -7, -6], [-6, -7, -6], [-7, -4, -6]]
        regions = Regions(v, [[0, 1, 2], [3, 4, 5]], [9, 9])
        self.assertEqual(regions.split(9, [-8, -7, 1, 91])["face_counts"], [1, 1])
        np.testing.assert_array_equal(regions.labels, [9, 10])

    def test_invalid_selections_and_failed_edits_are_nonmutating(self):
        v, f = cube()
        regions = Regions(v, f, [22] * len(f))
        for operation in (
            lambda: regions.describe([]),
            lambda: regions.describe([22, 100]),
            lambda: regions.describe(limit=0),
            lambda: regions.neighbors(3),
            lambda: regions.split(22, [0, 0, 1, 2]),
            lambda: regions.split(22, [0, 0, 0, 2]),
            lambda: regions.merge([22, 22]),
            lambda: regions.merge([22, 17]),
            lambda: regions.section([0, 0, 1, 2]),
            lambda: regions.section([1, 1, 1, 0]),
            lambda: regions.section([0, 0, 1, .5], 37),
        ):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                operation()
        np.testing.assert_array_equal(regions.labels, [22] * len(f))


_REAL_MESH = os.environ.get("CYM_REGIONS_TEST_MESH")


@unittest.skipUnless(_REAL_MESH, "Set CYM_REGIONS_TEST_MESH to a directory containing v, f, labels")
class RealMeshTests(unittest.TestCase):
    def test_region_queries_and_round_trip_on_real_mesh(self):
        root = Path(_REAL_MESH)
        v = np.fromfile(root / "v", dtype="<f4").reshape(-1, 3)
        f = np.fromfile(root / "f", dtype="<u4").reshape(-1, 3)
        original = np.fromfile(root / "labels", dtype="<u4")

        def observe(name, operation, *args):
            start = perf_counter()
            result = operation(*args)
            print(f"{name}: {perf_counter() - start:.3f} s")
            return result

        print(f"Real mesh: {len(v):,} vertices, {len(f):,} faces")
        regions = observe("construct", Regions, v, f, original)
        rows = observe("describe (cold)", regions.describe, None, 5)["regions"]
        largest = rows[0]
        label = largest["label"]
        self.assertEqual(largest["face_count"], int((original == label).sum()))
        self.assertGreater(largest["area"], 0)
        neighbors = observe("neighbors", regions.neighbors, label)["neighbors"]
        self.assertEqual(neighbors, largest["neighbors"])
        self.assertGreater(len(neighbors), 0)
        height = float(largest["center"][2])
        cut = observe("section", regions.section, [0, 0, 1, height])
        self.assertGreater(cut["closed_loops"], 0)
        self.assertGreater(cut["length"], 0)
        np.testing.assert_allclose(cut["center"][2], height)
        result = observe("split", regions.split, label, [0, 0, 1, height])
        self.assertEqual(sum(result["face_counts"]), largest["face_count"])
        new_label = result["new_label"]
        observe("merge", regions.merge, [label, new_label])
        np.testing.assert_array_equal(regions.labels, original)


if __name__ == "__main__":
    unittest.main()
