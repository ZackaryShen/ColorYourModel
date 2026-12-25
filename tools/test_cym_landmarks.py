import json
import unittest

import numpy as np

from cym_landmarks import fit_chain
from cym_views import Views


def _cloud(*groups):
    offsets = np.array([[x, y, z] for x in (-.03, 0, .03)
                        for y in (-.03, 0, .03) for z in (-.03, 0, .03)])
    return np.vstack([offsets + center for center in groups])


def _frames(vertices, *angles):
    model = Views(vertices, [[0, 1, 3]], [1])
    return {str(i): model.render(*angle)[1] for i, angle in enumerate(angles)}


def _pixel(frame, point):
    camera = frame["camera"]
    axes = np.array([camera["right"], camera["down"]])
    translated = point - np.asarray(camera["origin"])
    return (axes @ translated * camera["pixels_per_unit"] + camera["center_pixel"] - .5).tolist()


def _rows(frames, *points):
    return {name: [None if p is None else _pixel(frame, p) for p in points]
            for name, frame in frames.items()}


class TestFitChain(unittest.TestCase):
    def setUp(self):
        self.hip = np.array([-.21, .08, .2])
        self.knee = np.array([.13, -.07, -.12])
        self.foot = np.array([.30, -.13, -.46])
        self.vertices = _cloud(*np.linspace(self.hip, self.knee, 17), self.foot,
                               [-.8, -.8, -.6], [.8, .8, .7])
        self.frames = _frames(self.vertices, (0, 8), (75, 12), (138, 35), (246, -20))

    def test_returns_partial_chain_with_missing_points(self):
        rows = _rows(self.frames, self.hip, self.knee, None, self.foot)
        result = fit_chain(self.vertices, self.frames, rows)
        for index, expected in enumerate((self.hip, self.knee, None, self.foot)):
            if expected is None:
                self.assertIsNone(result["points"][index])
            else:
                np.testing.assert_allclose(result["points"][index], expected, atol=1e-12)
        self.assertEqual([(s["start"], s["end"]) for s in result["segments"]], [(0, 1)])
        self.assertLess(result["fits"][1]["rms_error_px"], 1e-10)
        self.assertEqual(result["warnings"][0]["code"], "insufficient_observations")
        json.dumps(result, allow_nan=False)

    def test_uses_camera_focus_and_zoom(self):
        model = Views(self.vertices, [[0, 1, 3]], [1])
        frames = {
            "overview": model.render(0, 8)[1],
            "zoomed": model.render(75, 12, focus=(self.hip + self.knee) / 2, zoom=2.5)[1],
        }
        result = fit_chain(self.vertices, frames, _rows(frames, self.hip, self.knee))
        np.testing.assert_allclose(result["points"], [self.hip, self.knee], atol=1e-12)
        self.assertEqual(len(result["segments"]), 1)

    def test_discards_outlier_with_three_agreeing_directions(self):
        rows = _rows(self.frames, self.hip, self.knee)
        rows["3"][1] = [55, 55]
        result = fit_chain(self.vertices, self.frames, rows)
        np.testing.assert_allclose(result["points"][1], self.knee, atol=1e-12)
        self.assertEqual(result["fits"][1]["views"], ["0", "1", "2"])
        self.assertGreater(result["fits"][1]["residual_px"]["3"], 100)
        self.assertIn({"code": "outlier_observations", "point": 1, "views": ["3"]},
                      result["warnings"])

    def test_rejects_parallel_and_opposite_rays(self):
        parallel = _frames(self.vertices, (0, 0), (7, 0), (180, 0))
        result = fit_chain(self.vertices, parallel, _rows(parallel, self.hip, self.knee))
        self.assertEqual(result["points"], [None, None])
        self.assertEqual(result["segments"], [])
        self.assertTrue(all(w["code"] == "parallel_views" for w in result["warnings"]))

    def test_rejects_floating_point_and_gap_between_parts(self):
        a, b = np.array([-.4, 0, 0]), np.array([.4, 0, 0])
        vertices = _cloud(a, b, [0, -1., -1.], [0, 1., 1.])
        frames = _frames(vertices, (0, 0), (90, 0))
        rows = _rows(frames, a, b, [0, 0, 0])
        result = fit_chain(vertices, frames, rows)
        np.testing.assert_allclose(result["points"][:2], [a, b], atol=1e-12)
        self.assertIsNone(result["points"][2])
        self.assertEqual(result["segments"], [])
        self.assertEqual({w["code"] for w in result["warnings"]},
                         {"too_far_from_mesh", "unsupported_segment"})

    def test_does_not_choose_between_equal_supported_branches(self):
        a, b = np.array([0, -.4, 0]), np.array([0, .4, 0])
        vertices = _cloud(a, b, [-.9, -.9, -.9], [.9, .9, .9])
        frames = _frames(vertices, (0, 0), (90, 0), (60, 20))
        rows = _rows(frames, a, None)
        rows["2"][0] = _pixel(frames["2"], b)
        result = fit_chain(vertices, frames, rows)
        self.assertEqual(result["points"], [None, None])
        self.assertEqual(result["warnings"][0]["code"], "ambiguous_views")

    def test_rejects_unknown_frame_and_out_of_bounds_pixels(self):
        rows = _rows(self.frames, self.hip, self.knee)
        with self.assertRaisesRegex(ValueError, "current frames"):
            fit_chain(self.vertices, {}, rows)
        rows["0"][0] = [-1, 500]
        with self.assertRaisesRegex(ValueError, "in-image"):
            fit_chain(self.vertices, self.frames, rows)


if __name__ == "__main__":
    unittest.main()
