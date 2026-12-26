"""Offline vision decisions on real local MCP renders and saved native replays."""

import asyncio
import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_local_vision import _checks, _focus_cameras, explore_local
from cym_scene import Scene, mesh_fingerprint
from PIL import Image
from test_cym_domed_geometry import _spherical_cap
from test_cym_plaque_geometry import _surface
from test_cym_socket_geometry import _RECTANGLE, _recess


class LocalVisionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.mesh, self.prior, self.out = (root / name for name in ("mesh.json", "prior.json", "output"))

    def fixture(self, vertices, faces, labels=None, names=None):
        v, f = np.asarray(vertices, "<f4"), np.asarray(faces, "<u4")
        native = np.ones(len(f), "<u4")
        self.mesh.write_text(
            json.dumps({"vertices": v.tolist(), "faces": f.tolist(), "labels": native.tolist()})
        )
        self.prior.write_text(
            json.dumps(
                {
                    "meshSha256": mesh_fingerprint(v, f, native),
                    "labels": (native if labels is None else labels).tolist(),
                    "names": names or {1: "Body"},
                }
            )
        )

    def sockets(self):
        v, f, _, inside = _recess(_RECTANGLE)
        self.fixture(np.vstack((v + [-5, 0, 0], v + [5, 0, 0])), np.vstack((f, f + len(v))))
        return np.r_[inside, inside]

    @staticmethod
    def choice(action, **fields):
        return {"action": action, "why": "Inspect local paint boundaries", **fields}

    def run_local(self, decide, *, turns):
        def adapter(prompt, card):
            with Image.open(BytesIO(card)) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertEqual(image.width, 840)
                self.assertLessEqual(image.height, 1772)
            self.assertNotIn(str(self.mesh), prompt)
            data = json.loads(prompt.splitlines()[-1])
            examples = [
                json.loads(line)["action"]
                for line in prompt.splitlines()[:-1]
                if line.startswith('{"action"')
            ]
            self.assertEqual(set(examples), set(data["allowed"]))
            return json.dumps(decide(data))

        return asyncio.run(
            explore_local(self.mesh, self.prior, self.out, "offline-test", adapter, turns=turns)
        )

    def scripted(self, *steps):
        agenda = iter(steps)

        def decide(data):
            entry = next(agenda)
            return entry(data) if callable(entry) else entry

        return self.run_local(decide, turns=len(steps))

    def calls(self, tool):
        trace = json.loads((self.out / "trace.json").read_text())
        return [row["arguments"] for row in trace["calls"] if row["tool"] == tool]

    def output_replays(self):
        saved = json.loads((self.out / "preview.json").read_text())
        scene = Scene(self.mesh, prior=self.prior)
        for step in saved["steps"]:
            scene.modify(step["operation"], **step["parameters"])
        np.testing.assert_array_equal(scene.regions.labels, saved["labels"])
        self.assertEqual(scene.names, {int(k): name for k, name in saved["names"].items()})
        return saved, scene

    def inspect_sockets(self, data, **fields):
        check = next(
            row
            for row in data["checks"]
            if row["feature"] == "fittings" and row["candidates"][0]["method"] == "native_blind_socket"
        )
        self.assertEqual(len(check["candidates"]), 2)
        return self.choice("inspect", index=check["index"], **fields)

    def test_multiple_sockets_share_one_real_review_and_one_exact_edit(self):
        inside = self.sockets()

        def accept(data):
            self.assertIn("Body", data["occupiedNames"])
            self.assertEqual(data["current"]["stage"], "proposal")
            rows = data["current"]["choices"]
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(row["ready"] for row in rows), rows)
            return self.choice(
                "accept",
                parts=[{"id": row["id"], "name": f"Port {i}"} for i, row in enumerate(rows, 1)],
            )

        def finish(data):
            self.assertEqual(data["current"]["stage"], "overview")
            self.assertEqual(len(data["current"]["applied"]), 2)
            self.assertTrue(
                any(p["name"] == "Port 1" for group in data["current"]["atlas"] for p in group["positions"])
            )
            return self.choice("finish")

        result = self.scripted(
            self.choice("accept", parts=[{"id": 1, "name": "Premature"}]),
            self.inspect_sockets,
            accept,
            finish,
        )
        self.assertEqual((result["errors"], result["revision"]), (1, 1))
        self.assertEqual(result, json.loads((self.out / "verified.json").read_text()))
        self.assertEqual(result["output"]["file"], str((self.out / "preview.json").resolve()))
        saved, replay = self.output_replays()
        self.assertEqual(len(self.calls("split_panel_cuts")), 1)
        proposals = [call for call in self.calls("inspect_panel_cuts") if "view_ids" in call]
        self.assertEqual(len(proposals), 1)
        count = len(proposals[0]["view_ids"])
        self.assertGreaterEqual(count, 2)
        self.assertEqual(saved["steps"][0]["parameters"]["feature"], "fittings")
        latest_views = [call for call in self.calls("rotate_model") if call["mode"] == "named"][-count:]
        expected = saved["steps"][0]["parameters"]["cameras"]
        self.assertEqual(
            [[r["azimuth"] % 360, r["elevation"] % 360, r["zoom"], r["focus"]] for r in latest_views],
            expected,
        )
        np.testing.assert_array_equal(replay.regions.labels != 1, inside)
        self.assertEqual(replay.names, {1: "Body", 2: "Port 1", 3: "Port 2"})

    def test_occluded_choices_and_proposals_expired_by_a_look_cannot_edit(self):
        self.sockets()

        def hidden(data):
            check = self.inspect_sockets(data)
            return {**check, "views": [[0, -75], [142, -46]]}

        def reject_hidden(data):
            self.assertEqual(data["current"]["stage"], "proposal")
            self.assertFalse(any(row["ready"] for row in data["current"]["choices"]))
            self.assertNotIn("accept", data["allowed"])
            return self.choice("accept", parts=[{"id": 1, "name": "Hidden"}])

        def after_free_view(data):
            self.assertEqual(data["current"]["views"], [[20, 30], [100, 60]])
            self.assertEqual(data["current"]["stage"], "overview")
            return self.choice("accept", parts=[{"id": 1, "name": "Stale"}])

        result = self.scripted(
            hidden,
            reject_hidden,
            self.inspect_sockets,
            self.choice("look", views=[[20, 30], [100, 60]]),
            after_free_view,
            self.choice("finish"),
        )
        self.assertEqual((result["errors"], result["revision"]), (2, 0))
        self.assertFalse(self.calls("split_panel_cuts"))
        self.assertFalse(self.output_replays()[0]["steps"])

    def _broken_turns_after_edit(self, last):
        self.sockets()
        replies = iter([
            lambda data: json.dumps(self.inspect_sockets(data)),
            lambda data: json.dumps(self.choice("accept", parts=[
                {"id": item, "name": f"Port {item}"} for item in data["readyIDs"]
            ])),
            "not valid JSON", "{", "[] trailing prose", last,
            json.dumps(self.choice("finish")),
        ])

        def provider(prompt, card):
            data = json.loads(prompt.splitlines()[-1])
            reply = next(replies)
            return reply(data) if callable(reply) else reply

        return asyncio.run(explore_local(self.mesh, self.prior, self.out, "broken/text", provider, turns=12))

    def test_repeated_parse_errors_offer_a_checked_named_result_with_an_undo(self):
        def reconsider(data):
            self.assertTrue(data["current"]["finalCheck"])
            self.assertEqual(data["current"]["stage"], "overview")
            self.assertEqual(set(data["allowed"]), {"finish", "undo"})
            return json.dumps(self.choice("undo"))

        result = self._broken_turns_after_edit(reconsider)
        self.assertEqual((result["errors"], result["revision"], result["turns"]), (3, 2, 7))
        self.assertEqual(self.output_replays()[1].names, {1: "Body"})
        self.assertEqual(len(self.calls("submit_preview")), 1)

    def test_repeated_parse_errors_cannot_publish_without_a_fresh_decision(self):
        with self.assertRaisesRegex(ValueError, "Too many invalid"):
            self._broken_turns_after_edit("bad again")
        self.assertFalse((self.out / "preview.json").exists())
        self.assertNotIn("submit_preview", (self.out / "events.jsonl").read_text())

    def test_last_turn_expires_unaccepted_overlay_and_shows_named_view(self):
        self.sockets()

        def confirm_final(data):
            self.assertEqual(data["allowed"], ["finish"])
            self.assertTrue(data["current"]["expired"])
            self.assertEqual(data["current"]["stage"], "overview")
            return self.choice("finish")

        result = self.scripted(self.inspect_sockets, self.choice("finish"), confirm_final)
        self.assertEqual((result["errors"], result["revision"]), (1, 0))
        self.assertEqual(self.calls("rotate_model")[-1]["mode"], "named")

    def test_residual_dome_preserves_existing_backing_and_undo_reverts(self):
        v, f, bands = _spherical_cap()
        labels = np.where(np.isin(bands, [1, 2]), 3, 19)
        self.fixture(v, f, labels, {3: "Coat"})

        def check(data):
            row = next(r for r in data["checks"] if r["feature"] == "domes" and r["label"] == 19)
            self.assertIsNone(row["name"])
            self.assertEqual(row["candidates"][0]["backingLabel"], 3)
            return self.choice("inspect", index=row["index"], views=[[0, 42], [90, 38]])

        def accept(data):
            self.assertTrue(data["current"]["choices"][0]["ready"])
            return self.choice("accept", parts=[{"id": 1, "name": "Button"}])

        def undo(data):
            self.assertEqual(data["current"]["applied"][0]["name"], "Button")
            return self.choice("undo")

        result = self.scripted(check, accept, undo, self.choice("finish"))
        self.assertEqual((result["errors"], result["revision"]), (0, 2))
        saved, replay = self.output_replays()
        self.assertEqual(saved["steps"][0]["parameters"]["feature"], "domes")
        self.assertEqual(saved["steps"][1]["operation"], "undo")
        np.testing.assert_array_equal(labels, replay.regions.labels)
        self.assertEqual(replay.names, {3: "Coat"})

    def test_focus_uses_current_geometry_instead_of_provider_coordinates(self):
        self.fixture(*_surface("pad")[:2])

        def aim(data):
            self.assertIn("focus", data["allowed"])
            site = data["current"]["targets"][0]
            self.assertEqual(site["label"], 1)
            self.assertNotIn("accept", data["allowed"])
            return self.choice("focus", target=site["target"])

        result = self.scripted(
            self.choice("look", views=[[22, 20], [180, 12]]),
            aim,
            self.choice("plaque_check"),
            self.choice("accept", parts=[{"id": 1, "name": "Pad"}]),
            self.choice("finish"),
        )
        self.assertEqual((result["errors"], result["revision"]), (0, 1))
        self.assertEqual(len(self.calls("plan_detail_views")), 1)
        self.output_replays()

    def test_hollow_orbit_is_geometric_abstention_and_does_not_offer_accept(self):
        self.fixture(*_surface("thin hollow frame")[:2])

        def reject(data):
            self.assertNotIn("accept", data["allowed"])
            self.assertIn("inconclusive", data["current"])
            return self.choice("skip")

        result = self.scripted(
            self.choice("look", views=[[22, 20], [180, 12]]),
            self.choice("plaque", label=1, view=1, box=[155, 225, 630, 545]),
            self.choice("plaque_check"),
            reject,
            self.choice("finish"),
        )
        self.assertEqual((result["errors"], result["revision"]), (0, 0))
        self.assertFalse(self.calls("split_panel_cuts"))

    def test_plaque_seed_only_plans_views_and_real_check_authorizes_the_edit(self):
        v, f, lift = _surface("pad")
        self.fixture(v, f)

        def plan_check(data):
            self.assertEqual(data["current"]["stage"], "plaque orbit")
            self.assertEqual(len(data["current"]["boxes"]), 3)
            self.assertNotIn("accept", data["allowed"])
            return self.choice("plaque_check")

        def accept(data):
            self.assertEqual(data["current"]["feature"], "plaque")
            self.assertTrue(data["current"]["choices"][0]["ready"])
            return self.choice("accept", parts=[{"id": 1, "name": "Raised plaque"}])

        result = self.scripted(
            self.choice("look", views=[[22, 20], [180, 12]]),
            self.choice("plaque", label=1, view=1, box=[155, 225, 630, 545]),
            plan_check,
            accept,
            self.choice("finish"),
        )
        self.assertEqual((result["errors"], result["revision"]), (0, 1))
        (plan,) = self.calls("plan_detail_views")
        (check,) = [c for c in self.calls("inspect_panel_cuts") if c["feature"] == "plaque"]
        self.assertNotIn(plan["view_id"], check["view_ids"])
        self.assertEqual(len(check["view_ids"]), 3)
        self.assertEqual(len(check["boxes"]), 3)
        saved, replay = self.output_replays()
        self.assertEqual(saved["steps"][0]["parameters"]["boxes"], check["boxes"])
        self.assertGreater((replay.regions.labels[lift > 0.95 * lift.max()] == 2).mean(), 0.82)

    def test_bad_trace_never_publishes_even_after_a_real_edit(self):
        self.sockets()

        def accept(data):
            row = data["current"]["choices"][0]
            self.assertTrue(row["ready"])
            return self.choice("accept", parts=[{"id": row["id"], "name": "Port"}])

        def corrupt(data):
            self.assertEqual(data["current"]["stage"], "overview")
            log = self.out / "events.jsonl"
            lines = log.read_text().splitlines()
            record = json.loads(lines[0])
            record["item"]["arguments"] = {"unexpected": "tampered"}
            log.write_text("\n".join([json.dumps(record), *lines[1:]]) + "\n")
            return self.choice("finish")

        with self.assertRaisesRegex(ValueError, "trace calls differ"):
            self.scripted(self.inspect_sockets, accept, corrupt)
        self.assertFalse((self.out / "preview.json").exists())
        self.assertFalse((self.out / "verified.json").exists())

    def test_opposite_sockets_get_distinct_reviews_but_same_side_repeats_share_one(self):
        rows = [
            (
                np.array([i]),
                {
                    "id": i,
                    "method": "socket",
                    "suggestedViews": [{"azimuth": az, "elevation": el} for el in (-20, 20)],
                },
            )
            for i, az in enumerate((355, 180, 5, 185))
        ]
        options = _checks("fittings", {1: rows}, {1: 5})
        self.assertEqual([[r["id"] for _, r in o.members] for o in options], [[0, 2], [1, 3]])

    def test_single_detail_also_obeys_the_native_raster_budget(self):
        hints = [{"azimuth": az, "elevation": 0, "zoom": 3.5} for az in (0, 40)]
        affordable = [{**cam, "zoom": 1.5} for cam in hints]
        scene = object()
        with patch("cym_local_vision.reviewable_views", return_value=affordable) as budget:
            shots = _focus_cameras(scene, [(np.array([0]), {"suggestedViews": hints})], None)
        budget.assert_called_once_with(scene, hints)
        self.assertEqual(shots, affordable)

    def test_overlaps_and_exhaustive_native_masks_never_share_a_check(self):
        rows = [
            (np.array(ids), {"id": i, "method": "socket", "family": "socket"})
            for i, ids in enumerate(([0, 1], [1, 2], [2, 3], [4]), 1)
        ]
        options = _checks("fittings", {1: rows}, {1: 5})
        self.assertEqual(
            [[row["id"] for _, row in option.members] for option in options],
            [[1, 3], [2, 4]],
        )


if __name__ == "__main__":
    unittest.main()
