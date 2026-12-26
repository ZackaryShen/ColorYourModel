"""Adversarial native-detail reviews from camera picks through offline replay."""

import asyncio
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_detail_review import accept_detail, inspect_detail, verify_edit, verify_review
from cym_mcp import create_server
from cym_scene import Scene
from test_cym_bores import _sleeve
from test_cym_shell_band import stepped_footprint


class DetailReviewTests(unittest.TestCase):
    def test_magenta_contribution_must_be_reviewed_in_two_views_and_replays(self):
        s, expected = self.scene()
        s.regions.labels[s.v[s.f].mean(axis=1)[:, 0] > 1.5] = 4
        s.names[4] = "End"
        original = s.regions.labels.copy()
        key = s.render(0, -90)[1]["view_id"]
        xy = (384, 384)
        for invalid in (3, 5):
            with self.assertRaises(ValueError):
                inspect_detail(s, "outer_band", 3, key, xy, invalid)
        with self.assertRaises(ValueError):
            inspect_detail(s, "bore", 3, neighbor=4)
        data, cards = inspect_detail(s, "outer_band", 3, key, xy, 4)
        self.assertTrue(data["ready"], data)
        self.assertEqual(data["faceCount"], len(expected))
        args = dict(kind="outer_band", parent=3, view_id=key, pixel=xy, neighbor="4")
        result = dict(content=[dict(type="image", data="encoded") for _ in cards])
        camera = s.frames[key]["camera"]
        views = {key: (0, camera["toward_camera"])}
        verify_review(args, data, result, views, camera)
        with self.assertRaises(ValueError):
            verify_review(dict(args, neighbor="7"), data, result, views, camera)
        other = deepcopy(data)
        for item in other["checks"][1:]:
            item["fromNeighbor"] = 0
        with self.assertRaises(ValueError):
            verify_review(args, other, result, views, camera)
        out = accept_detail(s, data["proposal"], "Sole")
        wanted = original.copy()
        wanted[expected] = out["label"]
        np.testing.assert_array_equal(s.regions.labels, wanted)
        clone, _ = self.scene()
        clone.regions.labels[:] = original
        clone.names[4] = "End"
        clone.modify("surface_detail", **s.steps[0]["parameters"])
        np.testing.assert_array_equal(clone.regions.labels, wanted)
        s.modify("undo")
        np.testing.assert_array_equal(s.regions.labels, original)

    def scene(self, spec="band"):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mesh = Path(tmp.name) / "shape.json"
        v, f, expected, *_ = stepped_footprint() if spec == "band" else _sleeve(spec)
        mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(), labels=[3] * len(f))))
        s = Scene(mesh)
        s.names = {3: "original"}
        return s, expected

    def test_band_unfiltered_center_pick_replay_undo_and_stale_confirmation(self):
        s, expected = self.scene()
        source = s.render(0, -90)[1]["view_id"]
        params = ("outer_band", 3, source, (384, 384))
        data, cards = inspect_detail(s, *params)
        self.assertTrue(data["ready"], data)
        self.assertEqual(len(cards), 3)
        self.assertEqual(set(s.frames), {source})
        self.assertEqual(s.views.pick(source, 384, 384)["label"], 3)
        args = dict(kind="outer_band", parent=3, view_id=source, pixel=["384", 384])
        result = dict(content=[dict(type="image", data="encoded") for _ in cards])
        camera = s.frames[source]["camera"]
        views = {source: (0, camera["toward_camera"])}
        self.assertEqual(verify_review(args, data, result, views, camera), data)
        with self.assertRaises(ValueError):
            verify_review(dict(args, pixel=[384, 394]), data, result, views, camera)
        with self.assertRaises(ValueError):
            verify_review(dict(args, view_id=None), data, result, views, camera)
        np.testing.assert_array_equal(s.regions.labels, 3)
        json.dumps(data, allow_nan=False)
        with self.assertRaises(ValueError):
            accept_detail(s, data["proposal"], "original")
        out = accept_detail(s, data["proposal"], "Plinth")
        np.testing.assert_array_equal(np.flatnonzero(s.regions.labels == out["label"]), expected)
        self.assertEqual(s.names[3], "original")
        clone, _ = self.scene()
        step = s.steps[0]
        clone.modify(step["operation"], **json.loads(json.dumps(step["parameters"])))
        np.testing.assert_array_equal(clone.regions.labels, s.regions.labels)
        s.modify("undo")
        np.testing.assert_array_equal(s.regions.labels, 3)
        self.assertEqual(s.names, {3: "original"})
        with self.assertRaises(ValueError):
            accept_detail(s, data["proposal"], "Retry")
        with self.assertRaises(ValueError):
            s.modify(step["operation"], **step["parameters"])

    def test_assembly_occlusion_blocks_a_perfect_isolated_band_even_with_a_valid_pick(self):
        # Two neighbours hide the cap except for a narrow slit through its centre.
        v, f, _ = stepped_footprint()
        plates = np.array(
            [
                [x, y, -0.1]
                for l, r in ((-3.4, -0.15), (0.15, 3.4))
                for x, y in ((l, -1.6), (l, 1.6), (r, 1.6), (r, -1.6))
            ]
        )
        blockers = len(v) + np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]])
        with TemporaryDirectory() as folder:
            mesh = Path(folder) / "assembly.json"
            mesh.write_text(
                json.dumps(
                    dict(
                        vertices=np.vstack((v, plates)).tolist(),
                        faces=np.vstack((f, blockers)).tolist(),
                        labels=[3] * len(f) + [4] * 4,
                    )
                )
            )
            s = Scene(mesh)
            s.names = {3: "Stepped cap", 4: "Cover"}
            source = s.render(0, -90)[1]["view_id"]
            self.assertEqual(s.views.pick(source, 384, 384)["label"], 3)
            data, cards = inspect_detail(s, "outer_band", 3, source, (384, 384))
            self.assertFalse(data["ready"], data)
            self.assertEqual(data["reason"], "occluded_in_assembly")
            self.assertIsNone(data["proposal"])
            self.assertEqual(len(cards), 3)
            from cym_detail_review import _proposal

            _, _, candidate = _proposal(s, data["query"])
            with self.assertRaisesRegex(ValueError, "assembly visibility"):
                s.modify("surface_detail", proposal=candidate, name="Hidden", query=data["query"])
            np.testing.assert_array_equal(s.regions.labels, [3] * len(f) + [4] * 4)

    def test_closed_hole_auto_mcp_both_mouths_and_verified_evidence(self):
        s, expected = self.scene("through")

        async def check():
            server = create_server(s)
            args = dict(kind="bore", parent=3)
            blocks = await server.call_tool("inspect_surface_detail", args)
            data = json.loads(blocks[0].text)
            self.assertTrue(data["ready"], data)
            self.assertTrue(data["query"]["extendMouth"])
            self.assertEqual(data["proof"]["wallExtension"]["added"], 0)
            result = dict(content=[x.model_dump() for x in blocks])
            receipt = verify_review(args, data, result, {})
            with self.assertRaises(ValueError):
                verify_review(args, data, dict(content=result["content"][:-1]), {})
            duplicate = deepcopy(data)
            duplicate["checks"] = [duplicate["checks"][0]] * 3
            with self.assertRaises(ValueError):
                verify_review(args, duplicate, result, {})
            edit = dict(proposal=data["proposal"], name="Axle tunnel")
            response = await server.call_tool("split_surface_detail", edit)
            outcome = json.loads(response[0].text)
            self.assertEqual(verify_edit(receipt, edit, outcome), s.steps[-1])
            self.assertEqual(outcome["changedFaces"], len(expected))
            np.testing.assert_array_equal(np.flatnonzero(s.regions.labels == outcome["label"]), expected)
            with self.assertRaises(ValueError):
                verify_edit(receipt, edit, dict(outcome, changedFaces=1))
            other = create_server(s, organize_only=True)
            self.assertFalse(
                {"split_surface_detail", "inspect_surface_detail"}
                & {t.name for t in await other.list_tools()}
            )

        asyncio.run(check())

    def test_legacy_bore_replay_does_not_silently_change_the_extent(self):
        from cym_detail_review import _proposal

        s, expected = self.scene("through")
        query = dict(kind="bore", parent=3)
        with patch("cym_bore_extension.extend_bore", side_effect=AssertionError):
            _, _, old_token = _proposal(s, query)
            out = s.modify("surface_detail", query=query, proposal=old_token, name="Bore")
        np.testing.assert_array_equal(np.flatnonzero(s.regions.labels == out["label"]), expected)

    def test_axis_uncertainty_low_pixels_and_budget_are_preview_only(self):
        s, expected = self.scene("through")
        from cym_bores import BoreResult

        uncertain = BoreResult(
            {"status": "verified", "axisWorld": [0, 0, 1], "adjacentRay": {"status": "inconclusive"}},
            expected,
        )
        with patch("cym_bores.inspect_bore", return_value=uncertain):
            data, cards = inspect_detail(s, "bore", 3)
        self.assertEqual(len(cards), 3)
        self.assertFalse(data["ready"])
        self.assertEqual(data["reason"], "uncertain_under_axis_change")
        with self.assertRaises(ValueError):
            accept_detail(s, data["proposal"], "Uncertain")
        with self.assertRaises(ValueError):
            s.modify("surface_detail", proposal=data["proposal"], name="Uncertain", query=data["query"])
        s, _ = self.scene()
        view = s.render(0, -90)[1]["view_id"]
        with patch.object(s.views, "detail_card", return_value=(b"jpeg", np.array([100, 95, 8]), 8)):
            data, _ = inspect_detail(s, "outer_band", 3, view, (384, 384))
        self.assertFalse(data["ready"])
        self.assertEqual(data["reason"], "insufficient_visible_support")
        with patch.object(s.views, "detail_card", side_effect=ValueError("raster budget")):
            data, imgs = inspect_detail(s, "outer_band", 3, view, (384, 384))
        self.assertEqual(data["reason"], "detail_raster_budget")
        self.assertEqual(imgs, [])
        np.testing.assert_array_equal(s.regions.labels, 3)

    def test_background_guide_is_valid_for_a_hole_not_an_outer_band(self):
        s, expected = self.scene("through")
        view = s.render(0, -90)[1]["view_id"]
        self.assertIsNone(s.views.pick(view, 384, 384))
        with self.assertRaises(ValueError):
            inspect_detail(s, "outer_band", 3, view, (384, 384))
        data, _ = inspect_detail(s, "bore", 3, view, (384, 384))
        self.assertTrue(data["ready"], data)
        self.assertEqual(data["faceCount"], len(expected))

    def test_bad_pick_and_filtered_review_clear_the_previous_receipt(self):
        s, _ = self.scene()
        view = s.render(0, -90)[1]["view_id"]
        data, _ = inspect_detail(s, "outer_band", 3, view, (384, 384))
        bad = s.render(0, -90, only=[3])[1]["view_id"]
        for key, pixel in ((bad, (384, 384)), (view, (0, 0)), (view, None)):
            with self.assertRaises(ValueError):
                inspect_detail(s, "outer_band", 3, key, pixel)
        with self.assertRaises(ValueError):
            accept_detail(s, data["proposal"], "Expired")


if __name__ == "__main__":
    unittest.main()
