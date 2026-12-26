"""Targeted gap cameras preserve native occlusion and the ordinary review gate."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from cym_gap_cameras import suggest_gap_seam_views
from cym_gap_review import inspect_gaps
from cym_review_views import _separated
from cym_scene import Scene, mesh_fingerprint
from scipy.spatial.transform import Rotation
from test_cym_gap_review import _fixture


def _scene(directory, *, sheets=0, rotate=False):
    mesh, prior = _fixture(directory)
    if not sheets and not rotate:
        return Scene(mesh, prior=prior)
    model, evidence = json.loads(mesh.read_text()), json.loads(prior.read_text())
    v, f = model["vertices"], model["faces"]
    for i in range(sheets):
        z = .2 if i % 2 else -.2
        start = len(v)
        v += [[-4, -4, z], [4, -4, z], [4, 4, z], [-4, 4, z]]
        f += [[start, start+1, start+2], [start, start+2, start+3]]
    model["labels"] += [1] * (2 * sheets)
    evidence["labels"] += [0] * (2 * sheets)
    if rotate:
        model["vertices"] = Rotation.from_rotvec([.37, 1.66, -.34]).apply(v).tolist()
    evidence["meshSha256"] = mesh_fingerprint(
        np.asarray(model["vertices"], dtype="<f4"), np.asarray(f, dtype="<u4"),
        np.asarray(model["labels"], dtype="<u4"),
    )
    mesh.write_text(json.dumps(model), encoding="utf-8")
    prior.write_text(json.dumps(evidence), encoding="utf-8")
    return Scene(mesh, prior=prior)


def _candidate(scene):
    return inspect_gaps(scene)[0]["candidates"][0]["candidate"]


class GapCameraTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def test_suggested_pair_matches_exact_full_native_review_at_arbitrary_pose(self):
        for rotate in (False, True):
            with self.subTest(rotate=rotate):
                scene = _scene(self.directory, rotate=rotate)
                candidate = _candidate(scene)
                labels = scene.regions.labels.copy()
                planned = suggest_gap_seam_views(scene, candidate, 2)
                cameras = planned["suggestedViews"]
                hints = planned["visibilityEstimates"]
                self.assertEqual(planned["status"], "pair_found")
                self.assertTrue(planned["ready"])
                self.assertEqual(planned["targetName"], "Lower")
                self.assertTrue(2 <= len(cameras) <= 4)
                self.assertTrue(_separated([np.array(h["directionWorld"]) for h in hints[:2]]))
                self.assertEqual(scene.revision, 0)
                self.assertFalse(scene.frames)
                np.testing.assert_array_equal(scene.regions.labels, labels)
                captured = [scene.render(**camera)[1]["view_id"] for camera in cameras]
                reviewed, _ = inspect_gaps(scene, candidate, captured)
                self.assertIn(2, reviewed["readyTargets"])
                for estimate, gap, seam in zip(hints, reviewed["visibleGapPixels"],
                                               reviewed["neighbors"]["2"]["visibleSeamPixels"],
                                               strict=True):
                    self.assertGreaterEqual(estimate["gapPixelsLowerBound"], 9)
                    self.assertGreaterEqual(estimate["seamPixels"], 9)
                    self.assertLessEqual(estimate["gapPixelsLowerBound"], gap)
                    self.assertLessEqual(estimate["seamPixels"], seam)
                    self.assertEqual(len(estimate["residualSeamCrop"]), 4)

    def test_independently_indexed_foreground_layers_occlude_both_sides(self):
        scene = _scene(self.directory, sheets=2)
        candidate = _candidate(scene)
        result = suggest_gap_seam_views(scene, candidate, 2, limit=2)
        self.assertFalse(result["ready"])
        self.assertEqual(result["status"], "insufficient_visible_support")
        self.assertEqual(result["suggestedViews"], [])
        self.assertGreater(result["testedViews"], 0)
        self.assertEqual(result["rasterBudgetSkips"], 0)

    def test_dense_overdraw_returns_budget_status_without_proposing_a_view(self):
        scene = _scene(self.directory, sheets=300)
        result = suggest_gap_seam_views(scene, _candidate(scene), 2, limit=2)
        self.assertFalse(result["ready"])
        self.assertEqual(result["status"], "raster_budget")
        self.assertEqual(result["suggestedViews"], [])
        self.assertGreater(result["rasterBudgetSkips"], 0)
        self.assertLessEqual(result["testedViews"], 18)

    def test_rejects_unnamed_target_nonadjacency_and_expired_candidate(self):
        scene = _scene(self.directory)
        candidates = inspect_gaps(scene)[0]["candidates"]
        with self.assertRaisesRegex(ValueError, "existing named"):
            suggest_gap_seam_views(scene, candidates[0]["candidate"], 1)
        with self.assertRaisesRegex(ValueError, "no native seam"):
            suggest_gap_seam_views(scene, candidates[1]["candidate"], 2)
        with self.assertRaisesRegex(ValueError, "between two and four"):
            suggest_gap_seam_views(scene, candidates[0]["candidate"], 2, limit=1)
        scene.modify("rename", names={"Former lower": 2})
        with self.assertRaisesRegex(ValueError, "stale"):
            suggest_gap_seam_views(scene, candidates[0]["candidate"], 2)
        self.assertEqual(scene.revision, 1)
        self.assertFalse(scene.frames)


if __name__ == "__main__":
    unittest.main()
