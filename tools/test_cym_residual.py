import json
import unittest

import numpy as np

from cym_regions import Regions
from cym_residual import inspect_unassigned
from cym_views import MARGIN, SIZE, Views


def mesh(rows):
    """Each row gives a label, its right triangle's leg lengths and XYZ origin."""
    vertices, faces, labels = [], [], []
    for label, width, height, (x, y, z) in rows:
        index = len(vertices)
        vertices.extend([[x, y, z], [x + width, y, z], [x, y, z + height]])
        faces.append([index, index + 1, index + 2])
        labels.append(label)
    return Regions(vertices, faces, labels)


class ResidualTests(unittest.TestCase):
    def test_ranks_area_not_counts_and_accounts_for_unlisted_surface(self):
        huge = 2**32 - 1
        regions = mesh([
            (huge, 4, 2, (10, 4, 20)),
            (4, 1, 1, (0, 0, 0)),
            (30, 2, 2, (0, 0, 0)),
            (4, 2, 1, (0, 0, 0)),
            (4, 1, 1, (0, 0, 0)),
            (1, 2, 3, (0, 0, 0)),
            (0, 5, 8, (0, 0, 0)),
        ])
        names = {1: "body", 99: "absent"}
        result = inspect_unassigned(regions, names, limit=2)
        self.assertEqual([r["label"] for r in result["regions"]], [huge, 4])
        self.assertEqual(result["named_area"], 3)
        self.assertEqual(result["total_area"], 31)
        self.assertEqual(result["unnamed"], dict(
            label_count=3, face_count=5, area=8, total_area_fraction=8/31,
        ))
        self.assertEqual(result["zero"], dict(face_count=1, area=20, total_area_fraction=20/31))
        self.assertEqual(result["tail"], dict(
            label_count=1, face_count=1, area=2,
            total_area_fraction=2/31, unnamed_area_fraction=.25,
        ))
        first = result["regions"][0]
        self.assertEqual(first["face_count"], 1)
        self.assertEqual(first["area"], 4)
        self.assertEqual(first["total_area_fraction"], 4/31)
        self.assertEqual(first["unnamed_area_fraction"], .5)
        self.assertEqual(first["bounds"], dict(min=[10, 4, 20], max=[14, 4, 22], size=[4, 0, 2]))
        self.assertEqual(first["focus"], [12, 4, 21])
        self.assertEqual(regions.labels.tolist(), [huge, 4, 30, 4, 4, 1, 0])
        self.assertEqual(names, {1: "body", 99: "absent"})
        json.dumps(result, allow_nan=False)

    def test_camera_fits_selected_label_with_view_margin(self):
        regions = mesh([(1, 2, 5, (20, 30, 40)), (2, 1, 2, (25, 31, 41)),
                        (8, 60, 60, (0, 0, 0))])
        # Label 2 also spans the Y axis, so a single face is not enough for its bounds.
        regions.labels[0] = 2
        result = inspect_unassigned(regions, {8: "body"})
        view = Views(regions._vertices, regions._faces, regions.labels)
        row = result["regions"][0]
        screen, _, _, _ = view._project(row["azimuth"], row["elevation"], row["zoom"], row["focus"])
        selected_points = screen[regions._faces[regions.labels == 2], :2]
        self.assertTrue((selected_points >= MARGIN).all())
        self.assertTrue((selected_points <= SIZE - MARGIN).all())
        self.assertGreater(row["zoom"], 1.)

    def test_zero_area_mesh_and_no_residuals(self):
        regions = mesh([(3, 0, 0, (1, 2, 3)), (0, 0, 0, (0, 0, 0)),
                        (2, 0, 0, (2, 3, 4))])
        result = inspect_unassigned(regions, {}, limit=1)
        self.assertEqual(result["regions"][0]["label"], 2)
        self.assertEqual(result["regions"][0]["zoom"], 1.)
        self.assertEqual(result["regions"][0]["unnamed_area_fraction"], 0.)
        self.assertEqual(result["zero"]["face_count"], 1)
        self.assertEqual(result["zero"]["total_area_fraction"], 0.)
        self.assertEqual(result["tail"]["label_count"], 1)
        self.assertEqual(result["tail"]["unnamed_area_fraction"], 0.)
        json.dumps(result, allow_nan=False)
        regions.labels[0] = 2
        self.assertEqual(inspect_unassigned(regions, {})["regions"][0]["face_count"], 2)
        result = inspect_unassigned(regions, {2: "body"})
        self.assertEqual(result["regions"], [])
        self.assertEqual(result["unnamed"]["label_count"], 0)
        self.assertEqual(result["tail"]["face_count"], 0)

    def test_limit_is_bounded(self):
        regions = mesh([(1, 1, 1, (0, 0, 0))])
        for limit in (0, 31, True, 2.0, "2"):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "limit|Limit"):
                inspect_unassigned(regions, {}, limit)
        self.assertEqual(len(inspect_unassigned(regions, {}, 30)["regions"]), 1)


if __name__ == "__main__":
    unittest.main()
