import io
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from cym_views import CACHE_SIZE, Views


class TestViews(unittest.TestCase):
    def setUp(self):
        # Two overlapping triangles in XZ. Face 1 is nearer to camera zero.
        self.vertices = np.array([
            [-1, 1, -1], [1, 1, -1], [0, 1, 1],
            [-1, -1, -1], [1, -1, -1], [0, -1, 1],
        ], dtype=np.float32)
        self.faces = np.arange(6, dtype=np.uint32).reshape(2, 3)
        self.views = Views(self.vertices, self.faces, np.array([37, 920], dtype=np.uint32))

    @staticmethod
    def _project(meta, point):
        camera = meta["camera"]
        axes = np.array([camera["right"], camera["down"]])
        return (
            axes @ (point - np.asarray(camera["origin"]))
            * camera["pixels_per_unit"] + camera["center_pixel"]
        )

    def test_jpeg_and_production_face_ids(self):
        solid, front = self.views.render(0, 0)
        colored, labels = self.views.render(0, 0, mode="labels")
        with Image.open(io.BytesIO(solid)) as decoded:
            self.assertEqual(decoded.format, "JPEG")
            self.assertEqual(decoded.size, (front["width"], front["height"]))
        self.assertNotEqual(solid, colored)
        for meta in (front, labels):
            center = self.views.pick(meta["view_id"], 383, 383)
            self.assertEqual((center["face"], center["label"]), (1, 920))
            self.assertEqual(center["point"][1], -1.)
            self.assertIsNone(self.views.pick(meta["view_id"], 0, 0))
        _, rear = self.views.render(180, 0)
        self.assertEqual(self.views.pick(rear["view_id"], 383, 383)["face"], 0)

    def test_material_colors_override_sparse_labels_without_changing_picks(self):
        sparse = 2**32 - 3
        self.views.set_labels(np.array([37, sparse], dtype=np.uint32))

        pseudo, old = self.views.render(0, 0, mode="labels")
        actual, new = self.views.render(0, 0, mode="labels", colors={sparse: "#abcdef"})
        white, _ = self.views.render(0, 0, mode="labels", colors={sparse: "#ffffff"})

        self.assertNotEqual(pseudo, actual)
        with Image.open(io.BytesIO(actual)) as image, Image.open(io.BytesIO(white)) as control:
            measured = image.getpixel((383, 383))
            expected = np.array(control.getpixel((383, 383))) * np.array([171, 205, 239]) / 255
            np.testing.assert_allclose(measured, expected, atol=3)
        before = self.views.pick(old["view_id"], 383, 383)
        self.assertEqual(before, self.views.pick(new["view_id"], 383, 383))
        self.assertEqual((before["face"], before["label"]), (1, sparse))

    def test_material_colors_leave_unmapped_labels_and_solid_unchanged(self):
        colors = {37: "#abcdef", 2**32 - 3: "#ffffff"}
        pseudo, _ = self.views.render(0, 0, mode="labels")
        fallback, _ = self.views.render(0, 0, mode="labels", colors=colors)
        self.assertEqual(pseudo, fallback)

        solid, _ = self.views.render(180, 0)
        with_colors, _ = self.views.render(180, 0, colors=colors)
        self.assertEqual(solid, with_colors)

    def test_only_hide_and_empty_selection(self):
        for options in ({"only": [37]}, {"hide": [920]}, {"only": [37, 920], "hide": [920]}):
            _, meta = self.views.render(0, 0, **options)
            self.assertEqual(self.views.pick(meta["view_id"], 383, 383)["face"], 0)
        _, emptied = self.views.render(0, 0, only=[])
        self.assertIsNone(emptied["content_bounds"])
        self.assertIsNone(self.views.pick(emptied["view_id"], 383, 383))
        np.testing.assert_array_equal(self.views.visible_faces(emptied["view_id"]), [])

    def test_visibility_uses_frontmost_production_face_ids(self):
        for azimuth, elevation, expected in ((0, 0, [1]), (180, 0, [0]), (33, 36, [0, 1])):
            with self.subTest(azimuth=azimuth, elevation=elevation):
                _, meta = self.views.render(azimuth, elevation)
                cached = self.views.visible_faces(meta["view_id"])
                overview = self.views.visible_from(azimuth, elevation)
                self.assertEqual(cached.dtype, np.dtype(np.int32))
                self.assertEqual(overview.dtype, np.dtype(np.int32))
                np.testing.assert_array_equal(cached, expected)
                np.testing.assert_array_equal(overview, cached)

    def test_overview_visibility_does_not_create_images_or_change_cache(self):
        _, first = self.views.render(0, 0)
        for azimuth in range(CACHE_SIZE - 1):
            self.views.render(azimuth, 0, only=[])
        with patch("cym_views._image") as image:
            np.testing.assert_array_equal(self.views.visible_from(180, 0), [0])
            image.assert_not_called()
        np.testing.assert_array_equal(self.views.visible_faces(first["view_id"]), [1])
        self.views.render(0, 0, only=[])
        with self.assertRaises(KeyError):
            self.views.visible_faces(first["view_id"])

    def test_overview_visibility_rejects_nonfinite_angles(self):
        for azimuth, elevation in ((np.nan, 0), (0, np.inf)):
            with self.subTest(azimuth=azimuth, elevation=elevation), self.assertRaises(ValueError):
                self.views.visible_from(azimuth, elevation)

    def test_clip_partial_triangles_and_show_surface_behind(self):
        # X-Y <= 1 crosses the nearer triangle and retains the entire farther triangle.
        plane = np.array([2., -2., 0., 2.])
        plane.setflags(write=False)
        _, meta = self.views.render(0, 0, clip=plane)
        left = self.views.pick(meta["view_id"], 275, 383)
        right = self.views.pick(meta["view_id"], 480, 383)
        self.assertEqual(left["face"], 1)
        self.assertEqual(right["face"], 0)
        np.testing.assert_array_equal(self.views.visible_faces(meta["view_id"]), [0, 1])
        self.assertLessEqual(np.dot(plane[:3], left["point"]), plane[3])
        self.assertLessEqual(np.dot(plane[:3], right["point"]), plane[3])

    def test_focus_zoom_and_camera_reprojection(self):
        focus = np.array([.12, -1., .4])
        _, meta = self.views.render(33, 36, focus=focus, zoom=2.5)
        np.testing.assert_allclose(self._project(meta, focus), meta["camera"]["center_pixel"])
        point = self.views.pick(meta["view_id"], 391, 374)
        self.assertEqual(point["face"], 1)
        self.assertAlmostEqual(point["point"][1], -1., places=5)
        np.testing.assert_allclose(self._project(meta, point["point"]), [391.5, 374.5])
        _, overview = self.views.render(33, 36)
        self.assertAlmostEqual(meta["camera"]["pixels_per_unit"],
                               overview["camera"]["pixels_per_unit"] * 2.5)

    def test_labels_refresh_without_reordering_face_ids(self):
        _, before = self.views.render(0, 0)
        labels = np.array([1, 2], dtype=np.uint32)
        self.views.set_labels(labels)
        labels[1] = 40
        with self.assertRaises(KeyError):
            self.views.pick(before["view_id"], 383, 383)
        _, changed = self.views.render(0, 0, only=[2])
        result = self.views.pick(changed["view_id"], 383, 383)
        self.assertEqual((result["face"], result["label"]), (1, 2))

    def test_ties_expiration_and_invalid_pixels(self):
        shared = Views(self.vertices, np.array([self.faces[0], self.faces[0]]), [91, 90])
        _, initial = shared.render(0, 0)
        self.assertEqual(shared.pick(initial["view_id"], 383, 383)["face"], 0)
        with self.assertRaises(ValueError):
            shared.pick(initial["view_id"], initial["width"], 10)
        with self.assertRaises(ValueError):
            shared.pick(initial["view_id"], False, 10)
        for az in range(CACHE_SIZE):
            shared.render(az, 0, only=[])
        with self.assertRaises(KeyError):
            shared.pick(initial["view_id"], 383, 383)


if __name__ == "__main__":
    unittest.main()
