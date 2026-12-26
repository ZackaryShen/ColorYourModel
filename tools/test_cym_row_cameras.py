"""Single-row hints still need an exact native, unfiltered receipt."""

import json
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from cym_piece_row_review import (
    accept_piece_row,
    inspect_piece_rows,
    plan_piece_row_views,
    verify_edit,
    verify_review,
)
from cym_piece_rows import propose_piece_rows
from cym_row_cameras import _extended_plan, _Observation, _plan, suggest_row_cameras
from cym_scene import Scene
from test_cym_piece_rows import _box, _join


class RowCameraTests(TestCase):
    def scene(self, obscured=False, *, lid=False):
        bars = [(*_box([x, 0.0, 0.0], [0.16, 2.4, 0.18]), 7) for x in (-1.8, -0.6, 0.6, 1.8)]
        if obscured:
            walls = [
                ([0, -1.45, 0.65], [6.0, 0.25, 2.2]),
                ([0, 1.45, 0.65], [6.0, 0.25, 2.2]),
                ([-2.90, 0, 0.65], [0.25, 3.1, 2.2]),
                ([2.90, 0, 0.65], [0.25, 3.1, 2.2]),
                ([0, 0, -0.50], [6.0, 3.2, 0.50]),
            ]
            if lid:
                walls.append(([0, 0, 1.80], [6.0, 3.2, 0.25]))
            bars.extend((*_box(center, span), 8) for center, span in walls)
        v, f, labels = _join(bars)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "mesh.json"
        path.write_text(json.dumps({"vertices": v.tolist(), "faces": f.tolist(), "labels": labels.tolist()}))
        scene = Scene(path)
        scene.names = {7: "Array", 8: "Shell"} if obscured else {7: "Array"}
        options, _ = propose_piece_rows(scene.v, scene.f, scene.regions.labels, parent=7, camera_hints=False)
        self.assertEqual(len(options), 1)
        return scene, options[0]

    def test_preserves_working_hints_without_running_fallback(self):
        scene, row = self.scene()
        summary, _ = inspect_piece_rows(scene, 7)
        existing = summary["rows"][0]["cameras"]
        with patch("cym_row_cameras._probe", side_effect=AssertionError("already visible")):
            cameras, evidence = suggest_row_cameras(scene, row, existing=existing)
        self.assertEqual(cameras, existing)
        self.assertTrue(evidence["preservedExisting"])
        self.assertEqual(evidence["rasterSize"], 768)
        self.assertEqual(evidence["membersSeenTwice"], 4)

    def test_recess_cameras_pass_the_existing_inspect_accept_and_replay(self):
        scene, row = self.scene(obscured=True)
        empty = [
            {"azimuth": azimuth, "elevation": 0.0, "zoom": 1.0, "focus": [0.0, 0.0, 0.0]}
            for azimuth in (0.0, 180.0)
        ]
        original = scene.regions.labels.copy()
        old_views = [scene.render(**camera)[1]["view_id"] for camera in empty]
        blocked, _ = inspect_piece_rows(scene, 7, row["rowId"], old_views)
        self.assertFalse(blocked["ready"])
        cameras, evidence = suggest_row_cameras(scene, row, existing=empty)
        self.assertEqual(evidence["status"], "verified")
        self.assertFalse(evidence["preservedExisting"])
        np.testing.assert_array_equal(scene.regions.labels, original)
        renderer = scene.views
        self.assertEqual(len(renderer._history), 2)
        ids = [scene.render(**camera)[1]["view_id"] for camera in cameras]
        current, _ = inspect_piece_rows(scene, 7, row["rowId"], ids)
        self.assertTrue(current["ready"])
        self.assertEqual(evidence["memberPixels"], [piece["visiblePixels"] for piece in current["pieces"]])
        accept_piece_row(scene, current["proposal"], "Rod")
        replay, _ = self.scene(obscured=True)
        replay.modify("piece_row_split", **scene.steps[-1]["parameters"])
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)

    def test_opaque_shell_cannot_generate_visibility_and_wrong_row_stays_invalid(self):
        scene, row = self.scene(obscured=True, lid=True)
        with (
            patch("cym_row_cameras._SLOPES", ((0.0, 0.0), (0.67, 0.0))),
            patch("cym_row_cameras._oblique_directions", side_effect=lambda frame: iter(frame)),
        ):
            for limit in (4, 6):
                cameras, evidence = suggest_row_cameras(scene, row, max_views=limit)
                self.assertEqual(cameras, [])
                self.assertEqual(evidence["status"], "insufficient_views")
        with self.assertRaisesRegex(ValueError, "Unknown or stale"):
            suggest_row_cameras(scene, {**row, "rowId": "row-invalid"})

    def test_four_views_can_support_disjoint_regions_and_remainder(self):
        def view(y, z, pixels):
            toward = np.array([0.0, y, z])
            return _Observation({}, toward, np.array(pixels))

        observed = [
            view(1, 0, [9, 9, 0, 0]),
            view(0, 1, [13, 9, 0, 0]),
            view(-1, 0, [0, 0, 10, 11]),
            view(0, -1, [0, 0, 9, 9]),
        ]
        self.assertEqual(_plan(observed, 9, 4), (0, 1, 2, 3))
        observed[-1].counts[-1] = 8
        self.assertFalse(_plan(observed, 9, 4))
        observed[-1] = view(-1, 0, [0, 0, 9, 9])
        self.assertFalse(_plan(observed, 9, 4))

    def test_four_views_can_need_three_different_pairs(self):
        observations = [
            _Observation({}, np.array([1, 0, 0]), np.array([9, 9, 9])),
            _Observation({}, np.array([0, 1, 0]), np.array([9, 0, 0])),
            _Observation({}, np.array([0, 0, 1]), np.array([0, 9, 0])),
            _Observation({}, np.array([0, -1, 0]), np.array([0, 0, 9])),
        ]
        self.assertEqual(_plan(observations, 9, 3), (0, 1, 2, 3))

    def test_extended_plan_can_need_six_views_for_members_and_remainder(self):
        directions = np.vstack((np.eye(3), -np.eye(3)))
        observations = [
            _Observation({}, toward, pixels)
            for toward, pixels in zip(directions, np.vstack((np.eye(3), np.eye(3))) * 9, strict=True)
        ]
        self.assertFalse(_plan(observations, 9, 3))
        self.assertEqual(_extended_plan(observations, 9, 3), tuple(range(6)))
        observations[-1].counts[-1] = 8
        self.assertFalse(_extended_plan(observations, 9, 3))

    def test_opt_in_extended_review_keeps_all_cameras_and_audits_before_edit(self):
        scene, row = self.scene()
        shots = [
            {"azimuth": az, "elevation": 38.0, "zoom": 1.0, "focus": [0.0, 0.0, 0.0]}
            for az in (0.0, 52.0, 110.0, 170.0, 233.0, 290.0)
        ]
        views = [scene.render(**camera)[1]["view_id"] for camera in shots]
        with self.assertRaises(ValueError):
            inspect_piece_rows(scene, 7, row["rowId"], views)
        with self.assertRaises(ValueError):
            inspect_piece_rows(scene, 7, row["rowId"], views[:4], extended=True)
        data, photos = inspect_piece_rows(scene, 7, row["rowId"], views, extended=True)
        self.assertTrue(data["ready"])
        self.assertTrue(data["extended"])
        self.assertEqual(len(photos), 6)
        camera_calls = dict(zip(views, shots, strict=True))
        observed = {
            key: (scene.revision, np.array(scene.frames[key]["camera"]["toward_camera"])) for key in views
        }
        args = {"label": 7, "row": row["rowId"], "view_ids": views, "extended": True}
        result = {"content": [{"type": "image", "data": b64encode(image).decode()} for image in photos]}
        review = verify_review(observed, args, data, result, camera_arguments=camera_calls)
        calls = {**camera_calls, views[-1]: {**shots[-1], "clip": [1, 0, 0, 1]}}
        with self.assertRaisesRegex(ValueError, "unfiltered"):
            verify_review(observed, args, data, result, camera_arguments=calls)
        calls = {**camera_calls, views[-1]: {**shots[-1], "zoom": 1.2}}
        with self.assertRaisesRegex(ValueError, "different camera"):
            verify_review(observed, args, data, result, camera_arguments=calls)
        with self.assertRaises(ValueError):
            verify_review(observed, {**args, "extended": False}, data, result, camera_arguments=camera_calls)
        edit = accept_piece_row(scene, review["proposal"], "Strip")
        step = verify_edit(review, {"proposal": review["proposal"], "prefix": "Strip"}, edit)
        self.assertEqual(scene.steps[-1], step)
        self.assertIs(step["parameters"]["extended"], True)
        replay, _ = self.scene()
        replay.modify("piece_row_split", **step["parameters"])
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        wrong, _ = self.scene()
        with self.assertRaises(ValueError):
            wrong.modify("piece_row_split", **{**step["parameters"], "extended": False})

    def test_extended_planning_preserves_ordinary_visible_receipt(self):
        scene, row = self.scene()
        normal = plan_piece_row_views(scene, 7, row["rowId"])
        expanded = plan_piece_row_views(scene, 7, row["rowId"], extended=True)
        self.assertEqual(normal, expanded)
        self.assertNotIn("extended", expanded)

    def test_dense_row_only_skips_fallback_after_all_six_native_views_agree(self):
        scene, row = self.scene()
        row = {**row, "spacingWorld": [0.2, 0.2, 0.2]}
        directions = np.vstack((np.eye(3), -np.eye(3)))
        support = np.vstack((np.array([[1, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]),) * 2)
        observations = [
            _Observation({"azimuth": float(index * 52), "elevation": 25.0}, axis, pixels * 9)
            for index, (axis, pixels) in enumerate(zip(directions, support, strict=True))
        ]

        def native(_scene, camera, _overlay, _regions):
            return observations[int(camera["azimuth"] // 52)]

        with (
            patch("cym_row_cameras._oblique_probe", return_value=[(observations, 6)]),
            patch("cym_row_cameras._observation", side_effect=native),
            patch("cym_row_cameras._probe") as fallback,
        ):
            selected, evidence = suggest_row_cameras(scene, row, max_views=6)
            self.assertEqual(len(selected), 6)
            self.assertEqual(evidence["membersSeenTwice"], 4)
            fallback.assert_not_called()
            observations[-1].counts[-1] = 8
            selected, evidence = suggest_row_cameras(scene, row, max_views=6)
            self.assertEqual(selected, [])
            self.assertEqual(evidence["status"], "insufficient_views")
            fallback.assert_called_once()
