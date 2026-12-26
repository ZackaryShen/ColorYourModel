import copy
import json
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.spatial.transform import Rotation

from cym_contour_refine import _MAX_RENDERS_PER_CANDIDATE, refine_contours
from cym_reference_fit import render_fit
from cym_reference_landmarks import rank_cameras
from test_cym_reference_fit import _box, _camera


def _shape():
    parts = (
        ((-1.7, -0.55, -0.30), (1.4, 1.07, 0.64)),
        ((-0.90, -0.21, -0.54), (1.4, 0.86, 1.15)),
        ((0.34, -0.35, -0.15), (1.09, 1.02, 0.90)),
        ((-0.22, 0.56, 0.21), (0.62, 0.94, 1.02)),
        ((0.93, 0.33, 0.50), (0.50, 0.57, 0.51)),
    )
    pieces = [_box(origin, sides) for origin, sides in parts]
    return (
        np.concatenate([v for v, _ in pieces]),
        np.concatenate([f + 8 * index for index, (_, f) in enumerate(pieces)]),
    )


def _reference(v, f, camera, size=(254, 221), antialias=2):
    large = Image.new("RGBA", tuple(n * antialias for n in size))
    pose = copy.deepcopy(camera)
    pose["camera"]["scale"] *= antialias
    pose["camera"]["offset"] = [x * antialias for x in pose["camera"]["offset"]]
    ids, _ = render_fit(v, f, large, pose)
    rgba = np.zeros(ids.shape + (4,), dtype=np.uint8)
    rgba[ids >= 0] = [32, 112, 182, 255]
    return Image.fromarray(rgba).resize(size, Image.Resampling.LANCZOS)


def _coarse(*candidates, status="ok"):
    return dict(
        status=status,
        reason="stub_search",
        candidates=[dict(candidate, iou=0.93, coarseIndex=idx) for idx, candidate in enumerate(candidates)],
    )


def _iou(v, f, photo, camera):
    photo_mask = np.asarray(photo.getchannel("A")) >= 128
    ids, _ = render_fit(v, f, photo, camera)
    return float(np.count_nonzero((ids >= 0) & photo_mask) / np.count_nonzero((ids >= 0) | photo_mask))


class ContourRefineTests(unittest.TestCase):
    def setUp(self):
        self.v, self.f = _shape()
        self.truth = _camera([42.0, -21.0, 27.0], offset=(127.3, 111.8), scale=54.0)
        self.seed = _camera([39.0, -17.0, 26.0], offset=(128.3, 110.2), scale=52.9)
        self.photo = _reference(self.v, self.f, self.truth)

    def test_converges_with_subpixel_alpha_and_preserves_protocol(self):
        fit = _coarse(self.seed)
        before = copy.deepcopy(fit)
        result = refine_contours(self.v, self.f, self.photo, fit)
        json.dumps(result, allow_nan=False)
        self.assertEqual(fit, before)
        self.assertEqual(result["status"], fit["status"])
        updated = result["candidates"][0]
        self.assertEqual(updated["coarseIndex"], 0)
        self.assertGreater(updated["iou"], 0.985)
        self.assertAlmostEqual(_iou(self.v, self.f, self.photo, updated), updated["iou"])
        self.assertGreater(updated["iou"], _iou(self.v, self.f, self.photo, self.seed) + 0.04)
        remaining = np.asarray(updated["camera"]["basis"]) @ np.asarray(self.truth["camera"]["basis"]).T
        self.assertLess(np.rad2deg(Rotation.from_matrix(remaining).magnitude()), 1.1)

    def test_outer_alpha_has_no_access_to_rgb_or_other_photos(self):
        cp = np.asarray(self.photo).copy()
        rng = np.random.default_rng(7)
        cp[:, :, :3] = rng.integers(0, 256, size=cp[:, :, :3].shape, dtype=np.uint8)
        fit = _coarse(self.seed)
        first = refine_contours(self.v, self.f, self.photo, fit)
        second = refine_contours(self.v, self.f, Image.fromarray(cp), fit)
        self.assertEqual(first, second)
        other_view = _reference(
            self.v, self.f, _camera([62.0, -31.0, 19.0], offset=(122.0, 112.0), scale=49.0)
        )
        result_other = refine_contours(self.v, self.f, other_view, fit)
        self.assertNotEqual(first, result_other)
        self.assertEqual(first, refine_contours(self.v, self.f, self.photo, fit))

    def test_reverse_camera_is_still_a_distinct_hypothesis(self):
        v, f = _box((-1.0, -0.8, -0.25), (2.0, 1.6, 0.5))
        truth = _camera([14.0, 0.0, 0.0], offset=(127.1, 113.8), scale=55.0)
        front = _camera([16.0, 0.0, 0.0], offset=(128.1, 112.8), scale=53.0)
        back = dict(camera=copy.deepcopy(front["camera"]))
        # A world-space half turn produces the same projected rectangle.
        back["camera"]["basis"] = (np.asarray(front["camera"]["basis"]) @ np.diag([1.0, -1.0, -1.0])).tolist()
        photo = _reference(v, f, truth)
        fit = _coarse(front, back, status="ambiguous")
        outcome = refine_contours(v, f, photo, fit)
        self.assertEqual(outcome["status"], "ambiguous")
        self.assertEqual([q["coarseIndex"] for q in outcome["candidates"]], [0, 1])
        orientations = [np.asarray(q["camera"]["basis"])[2] for q in outcome["candidates"]]
        self.assertLess(np.dot(*orientations), -0.9)
        self.assertTrue(all(q["iou"] > 0.98 for q in outcome["candidates"]))
        self.assertNotEqual(rank_cameras(v, f, photo, outcome)["status"], "ok")

    def test_small_area_central_hole_and_missing_piece_reject_pose_change(self):
        cp = np.asarray(self.photo).copy()
        a = cp[:, :, 3] >= 128
        row, col = np.unravel_index(np.argmax(ndimage.distance_transform_edt(a)), a.shape)
        cp[row - 7 : row + 8, col - 7 : col + 8] = 0
        holed = refine_contours(self.v, self.f, Image.fromarray(cp), _coarse(self.seed))
        self.assertEqual(holed["candidates"][0]["camera"], self.seed["camera"])
        self.assertEqual(holed["contourRefinement"]["candidates"][0]["reason"], "unexplained_silhouette_gap")
        _, x = np.nonzero(a)
        cp[:, int(np.quantile(x, 0.8)) :] = 0
        missing = refine_contours(self.v, self.f, Image.fromarray(cp), _coarse(self.seed))
        self.assertEqual(missing["candidates"][0]["camera"], self.seed["camera"])

    def test_different_transparent_object_and_no_alpha_retain_initial_pose(self):
        v, f = _box((-1.4, -1.3, -0.4), (2.8, 2.6, 0.8))
        sample = _reference(v, f, self.truth)
        fit = _coarse(self.seed)
        mismatch = refine_contours(self.v, self.f, sample, fit)
        self.assertEqual(
            mismatch["contourRefinement"]["candidates"][0]["reason"], "coarse_silhouette_mismatch"
        )
        opaque = refine_contours(self.v, self.f, self.photo.convert("RGB"), fit)
        self.assertEqual(opaque["contourRefinement"]["reason"], "alpha_missing")
        self.assertEqual(opaque["candidates"], fit["candidates"])

    def test_world_translation_and_units_do_not_change_pose_evidence(self):
        baseline = refine_contours(self.v, self.f, self.photo, _coarse(self.seed))
        origin = np.array([11.2, -18.4, 9.3])
        factor = 7.0
        shifted = copy.deepcopy(self.seed)
        shifted["camera"]["origin"] = origin.tolist()
        shifted["camera"]["scale"] /= factor
        candidate = refine_contours(self.v * factor + origin, self.f, self.photo, _coarse(shifted))
        self.assertAlmostEqual(candidate["candidates"][0]["iou"], baseline["candidates"][0]["iou"], places=5)
        np.testing.assert_allclose(
            candidate["candidates"][0]["camera"]["basis"],
            baseline["candidates"][0]["camera"]["basis"],
            atol=1.0e-5,
        )

    def test_prior_abstention_stays_and_images_over_budget_skip(self):
        refused = _coarse(self.seed, status="abstain")
        unchanged = refine_contours(self.v, self.f, self.photo, refused)
        self.assertEqual(unchanged["status"], "abstain")
        self.assertEqual(unchanged["candidates"], refused["candidates"])
        too_large = Image.new("RGBA", (1025, 1025))
        limited = refine_contours(self.v, self.f, too_large, _coarse(self.seed))
        self.assertEqual(limited["contourRefinement"]["reason"], "refinement_budget")

    def test_resource_gate_and_independent_failures_preserve_other_candidates(self):
        fit = _coarse(*[self.seed] * 5)
        skipped = refine_contours(self.v, self.f, self.photo, fit)
        self.assertEqual(skipped["contourRefinement"]["reason"], "refinement_budget")
        broken = copy.deepcopy(self.seed)
        broken["camera"]["scale"] = 0.0
        two = _coarse(broken, self.seed)
        with patch("cym_contour_refine.render_fit", wraps=render_fit) as raster:
            revised = refine_contours(self.v, self.f, self.photo, two)
        self.assertLessEqual(raster.call_count, 1 + _MAX_RENDERS_PER_CANDIDATE)
        self.assertEqual(revised["contourRefinement"]["candidates"][0]["reason"], "candidate_not_renderable")
        self.assertEqual(revised["contourRefinement"]["candidates"][1]["reason"], "refined_alpha_boundary")


if __name__ == "__main__":
    unittest.main()
