"""Native gap assignment requires a genuine local seam in two audited views."""

import json
import unittest
from base64 import b64encode
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from cym_gap_review import (
    apply_gap_assignment,
    assign_gap,
    inspect_gaps,
    verify_edit,
    verify_review,
)
from cym_scene import Scene, mesh_fingerprint


def _fixture(directory, *, hide_target=False, hide_gap=False):
    # Geometry on one plane makes accepted and obstructed seam visibility explicit.
    v = [[-1, 0, 0], [1, 0, 0], [1, 1, 0], [-1, 1, 0],
         [-1, -1, 0], [1, -1, 0], [-1, 2, 0], [1, 2, 0],
         [2, 0, 0], [3, 0, 0], [2, 1, 0],
         [-3, -1, 0], [-2, -1, 0], [-3, -.5, 0]]
    f = [[0, 1, 2], [0, 2, 3], [1, 0, 4], [1, 4, 5], [3, 2, 6], [6, 2, 7],
         [8, 9, 10], [11, 12, 13]]
    labels = [1, 1, 2, 2, 3, 3, 1, 2]
    names = {2: "Lower", 3: "Upper"}
    if hide_target or hide_gap:
        # Separate overlapping canopy occludes the entire selected surface in both test
        # cameras, but never changes candidate or target native seam ownership.
        y0, y1 = (-1.2, .12) if hide_target else (-.12, 1.12)
        start = len(v)
        v += [[-1.2, y0, .12], [1.2, y0, .12], [1.2, y1, .12], [-1.2, y1, .12]]
        f += [[start, start+1, start+2], [start, start+2, start+3]]
        labels += [4, 4]
        names[4] = "Canopy"
    vertices, faces = np.array(v, "<f4"), np.array(f, "<u4")
    base = np.ones(len(faces), dtype="<u4")
    mesh, prior = Path(directory) / "mesh.json", Path(directory) / "prior.json"
    mesh.write_text(json.dumps({"vertices": v, "faces": f, "labels": base.tolist()}), encoding="utf-8")
    prior.write_text(json.dumps({"meshSha256": mesh_fingerprint(vertices, faces, base),
                                 "labels": labels, "names": names}), encoding="utf-8")
    return mesh, prior


class GapReviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.mesh, self.prior = _fixture(directory.name)
        self.scene = self.fresh()

    def fresh(self):
        return Scene(self.mesh, prior=self.prior)

    def view_ids(self, scene=None, *, cameras=None, **options):
        scene = scene or self.scene
        if cameras is None:
            cameras = [(0, 60), (90, 60)]
        ids, calls, observed = [], {}, {}
        for azimuth, elevation in cameras:
            args = {"azimuth": azimuth, "elevation": elevation, "zoom": .75, **options}
            _, meta = scene.render(**args)
            key = meta["view_id"]
            ids.append(key)
            calls[key] = args
            observed[key] = (scene.revision, np.array(meta["camera"]["toward_camera"]))
        return ids, calls, observed

    def inspect(self, scene=None, **view_options):
        scene = scene or self.scene
        menu, _ = inspect_gaps(scene)
        candidate = menu["candidates"][0]["candidate"]
        ids, calls, observed = self.view_ids(scene, **view_options)
        report, photos = inspect_gaps(scene, candidate, ids)
        args = {"candidate": candidate, "view_ids": ids}
        result = {"content": [{"type": "image", "data": b64encode(photo).decode()} for photo in photos]}
        return report, args, result, calls, observed

    def test_catalog_reports_multiple_native_islands_and_source_fraction(self):
        data, images = inspect_gaps(self.scene)
        self.assertFalse(images)
        self.assertEqual(data["requiredViews"], 2)
        a, b = data["candidates"]
        self.assertNotEqual(a["candidate"], b["candidate"])
        self.assertEqual((a["parent"], b["parent"]), (1, 1))
        self.assertEqual((a["faceCount"], b["faceCount"]), (2, 1))
        self.assertEqual(a["sourceFaceCount"], 3)
        self.assertAlmostEqual(a["sourceArea"], 2.5)
        self.assertAlmostEqual(a["areaFraction"], .8)
        self.assertEqual(a["neighbors"]["2"]["name"], "Lower")
        self.assertEqual(a["neighbors"]["3"]["sharedEdges"], 1)
        self.assertEqual(a["competition"]["continuousNeighbors"], [2, 3])
        self.assertNotIn("nativeFold", a["competition"])
        self.assertEqual(b["competition"]["assessment"], "uncertain_contact")
        self.assertFalse(b["neighbors"])
        self.assertNotIn("faces", a)

    def test_review_assignment_and_native_replay_preserve_other_faces_and_names(self):
        review, args, photos, calls, observed = self.inspect()
        self.assertEqual(review["readyTargets"], [2, 3])
        self.assertIn("nativeFold", review["competition"])
        self.assertTrue(all(n >= 9 for n in review["visibleGapPixels"]))
        audit = verify_review(observed, args, review, photos, camera_arguments=calls)
        original = self.scene.regions.labels.copy()
        names = self.scene.names.copy()
        edit = assign_gap(self.scene, review["proposal"], 2)
        np.testing.assert_array_equal(np.flatnonzero(self.scene.regions.labels != original), [0, 1])
        np.testing.assert_array_equal(self.scene.regions.labels[:2], [2, 2])
        self.assertEqual(self.scene.names, names)
        self.assertEqual(edit["changedFaces"], 2)
        envelope = {"proposal": review["proposal"], "target": "2"}
        step = verify_edit(audit, envelope, edit)
        self.assertEqual(self.scene.steps, [step])
        self.assertEqual(set(step["parameters"]), {"candidate", "proposal", "target",
                                                    "cameras", "image_hashes"})
        replay = self.fresh()
        self.assertFalse(replay.frames)
        self.assertEqual(replay.modify(step["operation"], **step["parameters"]), edit)
        np.testing.assert_array_equal(replay.regions.labels, self.scene.regions.labels)
        self.scene.modify("undo")
        np.testing.assert_array_equal(self.scene.regions.labels, original)
        self.assertEqual(self.scene.names, names)

    def test_filtered_duplicate_close_and_stale_views_do_not_authorize_assignment(self):
        menu, _ = inspect_gaps(self.scene)
        token = menu["candidates"][0]["candidate"]
        filtered, _, _ = self.view_ids(only=[1, 2])
        with self.assertRaisesRegex(ValueError, "without filters"):
            inspect_gaps(self.scene, token, filtered)
        close, _, _ = self.view_ids(cameras=[(0, 60), (2, 60)])
        with self.assertRaisesRegex(ValueError, "30 degrees"):
            inspect_gaps(self.scene, token, close)
        with self.assertRaisesRegex(ValueError, "distinct"):
            inspect_gaps(self.scene, token, [close[0], close[0]])
        review, args, *_ = self.inspect()
        self.scene.modify("rename", names={"Changed": 2})
        with self.assertRaisesRegex(ValueError, "Choose current"):
            assign_gap(self.scene, review["proposal"], 2)
        with self.assertRaisesRegex(ValueError, "Choose current"):
            inspect_gaps(self.scene, token, args["view_ids"])
        new_ids, _, _ = self.view_ids()
        with self.assertRaisesRegex(ValueError, "stale"):
            inspect_gaps(self.scene, token, new_ids)

    def test_occluded_true_seam_cannot_be_replaced_by_a_visible_distant_same_label(self):
        with TemporaryDirectory() as directory:
            mesh, prior = _fixture(directory, hide_target=True)
            scene = Scene(mesh, prior=prior)
            report, _, _, _, _ = self.inspect(scene)
            self.assertGreater(report["neighbors"]["2"]["sharedEdges"], 0)
            self.assertNotIn(2, report["readyTargets"])
            self.assertIn(3, report["readyTargets"])
            self.assertEqual(report["neighbors"]["2"]["visibleSeamPixels"], [0, 0])
            with self.assertRaisesRegex(ValueError, "visible next to"):
                assign_gap(scene, report["proposal"], 2)
            self.assertEqual(scene.revision, 0)

    def test_fully_occluded_candidate_cannot_be_assigned(self):
        with TemporaryDirectory() as directory:
            mesh, prior = _fixture(directory, hide_gap=True)
            scene = Scene(mesh, prior=prior)
            report, _, photos, _, _ = self.inspect(scene)
            self.assertEqual(report["visibleGapPixels"], [0, 0])
            self.assertFalse(report["readyTargets"])
            self.assertIsNone(report["proposal"])
            self.assertEqual(report["reason"], "insufficient_visible_support")
            self.assertEqual(len(photos["content"]), 2)
            with self.assertRaisesRegex(ValueError, "Inspect a gap"):
                assign_gap(scene, "0"*64, 2)

    def test_forged_candidate_image_or_manually_changed_labels_fail_replay(self):
        review, args, photos, calls, observed = self.inspect()
        audit = verify_review(observed, args, review, photos, camera_arguments=calls)
        edit = assign_gap(self.scene, review["proposal"], 2)
        params = verify_edit(audit, {"proposal": review["proposal"], "target": 2}, edit)["parameters"]
        replay = self.fresh()
        for field, replacement in (("candidate", "gap-"+"0"*64), ("image_hashes", ["0"*64]*2),
                                   ("target", 0), ("proposal", "0"*64)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                apply_gap_assignment(replay, **{**params, field: replacement})
        self.assertEqual(replay.revision, 0)
        replay.regions.labels[6] = 2
        with self.assertRaisesRegex(ValueError, "stale"):
            apply_gap_assignment(replay, **params)

    def test_audit_rejects_substitute_images_exact_camera_and_assignment_count(self):
        review, args, photos, calls, observed = self.inspect()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            verify_review(observed, args, review, {"content": photos["content"][::-1]},
                          camera_arguments=calls)
        changed = deepcopy(calls)
        changed[args["view_ids"][0]]["zoom"] = 1.
        with self.assertRaisesRegex(ValueError, "different camera"):
            verify_review(observed, args, review, photos, camera_arguments=changed)
        filtered = deepcopy(calls)
        filtered[args["view_ids"][0]]["only"] = [1, 2]
        with self.assertRaisesRegex(ValueError, "unfiltered recorded cameras"):
            verify_review(observed, args, review, photos, camera_arguments=filtered)
        forged = deepcopy(review)
        forged["neighbors"]["2"]["visibleSeamPixels"] = [0, 0]
        with self.assertRaisesRegex(ValueError, "Invalid gap readiness"):
            verify_review(observed, args, forged, photos, camera_arguments=calls)
        edit = assign_gap(self.scene, review["proposal"], 2)
        with self.assertRaisesRegex(ValueError, "differs"):
            verify_edit(review, {"proposal": review["proposal"], "target": 2},
                        {**edit, "changedFaces": 3})

    def test_failed_inspection_revokes_previous_receipt(self):
        review, args, *_ = self.inspect()
        with self.assertRaisesRegex(ValueError, "stale"):
            inspect_gaps(self.scene, "gap-"+"0"*64, args["view_ids"])
        with self.assertRaisesRegex(ValueError, "Inspect a gap"):
            assign_gap(self.scene, review["proposal"], 2)


if __name__ == "__main__":
    unittest.main()
