"""Unfiltered contact observations, auditable overlays, OpenSCAD and native replay."""

import asyncio
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_contact_review import (
    _sample_ids,
    accept_contact_seam,
    inspect_contact_seam,
    verify_edit,
    verify_review,
)
from cym_export_constraints import scad
from cym_mcp import create_server
from cym_receipts import check_edit
from cym_scene import Scene
from test_cym_contact_seams import cylinder


class ContactReviewTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.mesh = Path(temp.name)
        v, f = cylinder()
        self.labels = 1 + (v[f].mean(1)[:, 1] > 0).astype("<u4")
        v.astype("<f4").tofile(self.mesh / "v")
        f.astype("<u4").tofile(self.mesh / "f")
        self.labels.tofile(self.mesh / "labels")
        self.scene = self.blank()

    def blank(self):
        scene = Scene(self.mesh)
        scene.names = {1: "Front", 2: "Back"}
        return scene

    def picks(self, angles=(0, 90), **kwargs):
        self.cameras, self.views = {}, {}
        args = {"parents": [1, 2], "positive": {}, "negative": {}}
        for az in angles:
            camera = {"azimuth": az, "elevation": 0, **kwargs}
            _, data = self.scene.render(**camera)
            key = data["view_id"]
            self.views[key] = self.scene.revision, data["camera"]["toward_camera"]
            self.cameras[key] = camera
            args["positive"][key] = [[376, 335], [390, 430]]
            args["negative"][key] = [[384, 180], [384, 595]]
        return args

    def test_real_mcp_two_parent_seam_export_offline_replay_and_undo(self):
        scene = self.scene
        server = create_server(scene, edit_receipts=True)
        args = self.picks()

        async def run():
            response = await server.call_tool("inspect_contact_seam", args)
            report = json.loads(response[0].text)
            self.assertTrue(report["ready"], report)
            self.assertEqual(scene.revision, 0)
            self.assertEqual(len(report["cutters"]), 2)
            self.assertEqual(report["sourceLabels"], [1, 2])
            result = {"content": [part.model_dump() for part in response]}
            receipt = verify_review(args, report, result, self.views, self.cameras)
            with self.assertRaises(ValueError):
                verify_review(args, report, {"content": result["content"][:-1]}, self.views, self.cameras)
            with self.assertRaises(ValueError):
                verify_review(args, report, result, {}, self.cameras)
            wrong = deepcopy(self.cameras)
            wrong[next(iter(wrong))]["zoom"] = 2
            with self.assertRaises(ValueError):
                verify_review(args, report, result, self.views, wrong)
            proposal = report["proposal"]
            edit = {"proposal": proposal, "name": "Waist band"}
            raw = await server.call_tool("split_contact_seam", edit)
            actual = json.loads(raw[0].text)
            self.assertEqual(verify_edit(receipt, edit, actual), scene.steps[0])
            check_edit(scene.steps, scene.revision, "split_contact_seam", edit, actual, required=True)
            with self.assertRaises(ValueError):
                verify_edit(receipt, edit, dict(actual, changedFaces=1))
            with self.assertRaises(ValueError):
                verify_edit(None, edit, actual)
            self.assertEqual(scad(scene.steps).count("linear_extrude"), 2)
            return proposal

        proposal = asyncio.run(run())
        saved = json.loads(json.dumps(scene.steps[0]))
        replay = self.blank()
        replay.modify(saved["operation"], **saved["parameters"])
        np.testing.assert_array_equal(scene.regions.labels, replay.regions.labels)
        self.assertEqual(replay.names, {1: "Front", 2: "Back", 3: "Waist band"})
        scene.modify("undo")
        np.testing.assert_array_equal(self.labels, scene.regions.labels)
        self.assertIsNone(scad(scene.steps, allow_empty=True))
        with self.assertRaises(ValueError):
            accept_contact_seam(scene, proposal, "Old candidate")

    def test_sample_replay_matches_original_hits_and_keeps_occluders(self):
        args = self.picks(angles=(33, 283))
        for key, camera in self.cameras.items():
            frame = self.scene.views._get_frame(key)[0]
            sample = {side: args[side][key] for side in ("positive", "negative")}
            sample["negative"] += [[0, 767], [767, 0], [226, 335]]
            params = [camera["azimuth"], 0, 1, None]
            live = _sample_ids(self.scene, params, sample, frame)
            replay = _sample_ids(self.scene, params, sample, None)
            np.testing.assert_array_equal(live, replay)
            self.assertTrue(np.any(live >= 0))
            with (
                patch("cym_disagreement_views._MAX_PIXEL_TESTS", 1),
                self.assertRaisesRegex(ValueError, "budget"),
            ):
                _sample_ids(self.scene, params, sample, None)

    def test_unsupported_observations_cannot_authorize_a_change(self):
        args = self.picks()
        report, _ = inspect_contact_seam(self.scene, **args)
        self.assertTrue(report["ready"])
        for invalid in (self.picks(angles=(0, 180)), self.picks(angles=(0, 10)), self.picks(only=[1, 2])):
            with self.assertRaises(ValueError):
                inspect_contact_seam(self.scene, **invalid)
        with self.assertRaises(ValueError):
            accept_contact_seam(self.scene, report["proposal"], "Retry")
        for point in ([0, 0], [768, 0], [True, 200]):
            invalid = self.picks()
            invalid["positive"][next(iter(invalid["positive"]))] = [point]
            with self.assertRaises(ValueError):
                inspect_contact_seam(self.scene, **invalid)
        no_scope, images = inspect_contact_seam(self.scene, **dict(self.picks(), parents=[1]))
        self.assertFalse(no_scope["ready"])
        self.assertFalse(images)
        self.assertNotIn("proposal", no_scope)
        np.testing.assert_array_equal(self.labels, self.scene.regions.labels)

    def test_no_clipping_leaks_or_edited_evidence(self):
        scene = self.scene
        args = self.picks()
        with patch(
            "cym_contact_envelope.build_contact_envelope", return_value=([], np.zeros(len(scene.f), bool))
        ):
            outcome, _ = inspect_contact_seam(scene, **args)
            self.assertEqual(outcome["reason"], "outside_envelope")
        report, _ = inspect_contact_seam(scene, **args)
        with self.assertRaises(ValueError):
            accept_contact_seam(scene, report["proposal"], "FRONT")
        for key in ("cutters", "proposal", "query"):
            params = {k: deepcopy(report[k]) for k in ("cutters", "proposal", "query")}
            if key == "query":
                params[key]["points"][0]["positive"][0][0] += 1
            elif key == "cutters":
                params[key][0]["span"][0] -= 0.05
            else:
                params[key] = "modified"
            with self.assertRaises(ValueError):
                scene.modify("contact_seam", name="Test", **params)
            self.assertEqual(scene.revision, 0)
            np.testing.assert_array_equal(self.labels, scene.regions.labels)
