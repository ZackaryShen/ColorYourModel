"""Bounded vision actions use the same MCP calls, render checks and native replay as Astra."""

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from cym_pi_review import _assistant, _backend, pi_reviewer
from cym_scene import Scene
from cym_visual_review import (
    Review,
    _angles,
    _oblique,
    _review_zoom,
    explore,
    parse_reply,
    validate,
)
from PIL import Image


def _bends(v, f, labels, *, parent, named):
    if len(named) != 1:
        return [], {"status": "ok"}
    return [
        (
            np.array([i, i + 1], np.uint32),
            {
                "parent": 1,
                "method": "bend_end",
                "family": "turn",
                "normalWorld": [0, 0, z],
                "areaFraction": 1 / 3,
            },
        )
        for i, z in [(0, 1), (4, -1)]
    ], {"status": "ok"}


class VisualReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.mesh = root / "mesh.json"
        self.prior = root / "prior.json"
        self.out = root / "output"
        vertices = [[x, y, 0] for y in (-1, 1) for x in range(4)]
        faces = [pair for i in range(3) for pair in ([i, i + 1, i + 4], [i + 1, i + 5, i + 4])]
        self.mesh.write_text(json.dumps({"vertices": vertices, "faces": faces, "labels": [1] * 6}))
        self.prior.write_text(
            json.dumps(
                {"meshSha256": Scene(self.mesh).fingerprint, "labels": [1] * 6, "names": {"1": "Middle"}}
            )
        )
        self.bends = patch("cym_panel_review._generate", side_effect=_bends)
        self.addCleanup(self.bends.stop)
        self.bends.start()

    @staticmethod
    def _actions(*items):
        items = iter(items)

        def decide(prompt, card):
            if not card.startswith(b"\xff\xd8") or not card.endswith(b"\xff\xd9"):
                raise ValueError("Expected a native review card")
            action = next(items)
            return json.dumps({**action, "why": "Reviewed visible boundaries"})

        return decide

    def review(self, *actions):
        return asyncio.run(
            explore(
                self.mesh, self.prior, self.out, "example/test", self._actions(*actions), turns=len(actions)
            )
        )

    def test_end_checks_never_force_overlapping_or_exhaustive_pairs(self):
        for left, right in [([0, 1, 2], [3, 4, 5]), ([0, 1], [1, 2])]:
            with self.subTest(left=left):
                rows, diag = _bends(None, None, None, parent=1, named={1: "Middle"})
                cuts = [(np.asarray(ids), row[1]) for row, ids in zip(rows, (left, right), strict=True)]
                self.out.mkdir(exist_ok=True)
                review = Review(Scene(self.mesh, prior=self.prior), self.out)
                with patch("cym_panel_review._generate", return_value=(cuts, diag)):
                    asyncio.run(review.overview())
                self.assertNotIn((1, (1, 2)), review.panels)
                self.assertIn("finish", review.allowed(8))
                self.assertEqual(len(review.menu[1]), 2)

    def test_ranked_checks_require_one_inspection_but_never_force_an_edit(self):
        result = self.review(
            {"action": "finish"},
            {"action": "panels", "ids": [1, 2], "label": 1},
            {"action": "skip"},
            {"action": "finish"},
            {"action": "finish"},
            {"action": "finish"},
        )
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["revision"], 0)
        self.assertIn('"label":1,"ids":[1,2]', (self.out / "01.txt").read_text().splitlines()[-1])
        self.assertEqual(len((self.out / "decisions.jsonl").read_text().splitlines()), 4)

    def test_configured_review_requires_a_native_observation_before_finish(self):
        review = Review(
            Scene(self.mesh, prior=self.prior),
            self.out,
            require_initial_inspection=True,
        )
        self.out.mkdir()
        asyncio.run(review.overview())
        self.assertNotIn("finish", review.allowed(8))
        review.history.append({"action": "panels"})
        self.assertIn("finish", review.allowed(8))

    def test_collision_can_be_fixed_without_losing_oblique_proof(self):
        result = self.review(
            {"action": "panels", "ids": [1, 2], "label": 1},
            {"action": "finish"},
            {"action": "apply", "parts": [{"name": "MIDDLE", "ids": [1]}]},
            {"action": "apply", "parts": [{"name": "A", "ids": [1]}, {"name": "B", "ids": [2]}]},
            {"action": "finish"},
        )
        self.assertEqual(result["revision"], 1)
        self.assertEqual(result["errors"], 2)
        self.assertEqual(json.loads((self.out / "verified.json").read_text()), result)
        self.assertEqual(result["output"]["file"], str(self.out.resolve() / "preview.json"))
        preview = json.loads((self.out / "preview.json").read_text())
        self.assertEqual(preview["labels"], [2, 2, 1, 1, 3, 3])
        self.assertEqual(len(preview["steps"][0]["parameters"]["cameras"]), 4)
        self.assertEqual(json.loads(self.prior.read_text())["labels"], [1] * 6)

    def test_rotation_revokes_proposal_and_no_raw_face_or_file_commands(self):
        result = self.review(
            {"action": "panels", "ids": [1, 2], "label": 1},
            {"action": "look", "views": [[10, 50], [45, -60]]},
            {"action": "apply", "parts": [{"name": "Stale", "ids": [1]}]},
            {"action": "finish", "file": "unexpected"},
            {"action": "finish"},
        )
        self.assertEqual((result["revision"], result["errors"]), (0, 2))
        self.assertEqual(json.loads((self.out / "preview.json").read_text())["steps"], [])

    def _rotations(self):
        events = (self.out / "events.jsonl").read_text().splitlines()
        calls = [json.loads(line)["item"] for line in events]
        return [call["arguments"] for call in calls if call["tool"] == "rotate_model"]

    def test_repeated_free_views_can_finish_with_a_fresh_named_partition(self):
        views = [[10, 27], [82, 47], [161, -39], [319, -46]]
        result = self.review(
            *([{"action": "look", "views": views}] * 6), {"action": "finish"}, {"action": "finish"}
        )
        self.assertEqual((result["turns"], result["revision"], result["errors"]), (7, 0, 0))
        latest = self._rotations()[-8:]
        self.assertEqual([row["mode"] for row in latest], ["solid"] * 4 + ["named"] * 4)
        self.assertEqual([[row["azimuth"], row["elevation"]] for row in latest], views * 2)
        self.assertEqual([row["zoom"] for row in latest[:4]], [row["zoom"] for row in latest[4:]])
        with Image.open(self.out / "07.jpg") as card:
            self.assertEqual(card.size, (1280, 2560))

    def test_last_turn_expires_proposal_and_names_its_custom_angles(self):
        views = [[10, 45], [190, -45]]
        result = self.review(
            {"action": "panels", "label": 1, "ids": [1, 2], "views": views},
            {"action": "finish"},
            {"action": "finish"},
        )
        self.assertEqual((result["revision"], result["errors"]), (0, 1))
        latest = self._rotations()[-2:]
        self.assertTrue(all(row["mode"] == "named" for row in latest))
        self.assertEqual([[row["azimuth"], row["elevation"]] for row in latest], views)
        self.assertIn('"expired":true', (self.out / "03.txt").read_text())

    def test_skip_and_undo_leave_native_labels_intact(self):
        result = self.review(
            {"action": "panels", "ids": [1, 2], "label": 1},
            {"action": "skip"},
            {"action": "panels", "ids": [1, 2], "label": 1},
            {"action": "apply", "parts": [{"name": "A", "ids": [2]}]},
            {"action": "undo"},
            {"action": "finish"},
        )
        self.assertEqual((result["revision"], result["leaves"], result["errors"]), (2, 1, 0))
        self.assertEqual(json.loads((self.out / "preview.json").read_text())["labels"], [1] * 6)

    def test_timeout_or_bad_source_cannot_publish_verified_preview(self):
        def replace_source(prompt, card):
            self.prior.write_text("{}")
            return '{"action":"finish","why":"check"}'

        with self.assertRaisesRegex(ValueError, "Input changed"):
            asyncio.run(explore(self.mesh, self.prior, self.out, "example/test", replace_source, turns=2))
        self.assertFalse((self.out / "preview.json").exists())
        self.assertFalse((self.out / "verified.json").exists())
        with self.assertRaises(FileExistsError):
            self.review({"action": "finish"}, {"action": "finish"})

    def test_replay_failure_does_not_publish_the_private_candidate(self):
        def reject(directory, *_args, **_kwargs):
            self.assertNotEqual(directory, self.out)
            self.assertTrue((directory / "preview.json").is_file())
            self.assertTrue((directory / "events.jsonl").samefile(self.out / "events.jsonl"))
            self.assertFalse((self.out / "preview.json").exists())
            raise ValueError("Rejected replay")

        with (
            patch("cym_visual_review._audit_stage", side_effect=reject),
            self.assertRaisesRegex(ValueError, "Rejected replay"),
        ):
            self.review({"action": "finish"}, {"action": "finish"})
        self.assertFalse((self.out / "preview.json").exists())
        self.assertFalse((self.out / "verified.json").exists())
        self.assertEqual(list(self.out.glob(".pending-*")), [])

    def test_json_envelope_has_no_escape_to_tools(self):
        for raw in [
            '{"action":"apply","action":"finish","why":"?"}',
            "[1]",
            "<tool>finish</tool>",
            '{"action":"finish","why":"x","source":123}',
            '{"action":"shell","why":"x"}',
            '{"action":"finish","why":"\\ud801"}',
            '{"action":"finish","why":NaN}',
        ]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate(parse_reply(raw))
        self.assertEqual(validate(parse_reply('```json\n{"action":"finish","why":"ok"}\n```')), "finish")

    def test_recessed_pair_shows_both_faces_in_one_review(self):
        from cym_views import _camera
        from cym_visual_review import _paired_views

        for hint in ([0, 90], [70, 0], [49, -72]):
            views = _angles(_paired_views(hint))
            facing = _camera(*hint)[2]
            scores = [float(_camera(*v)[2] @ facing) for v in views]
            self.assertGreater(max(scores), .99)
            self.assertLess(min(scores), -.99)
            self.assertEqual(sum(abs(x) < .95 for x in scores), 2)

    def test_camera_limits_are_checked_before_rpc(self):
        for views in (
            [[0, 90], [90, 90]],
            [[True, 45], [0, -45]],
            [[0, 0], [0, float("inf")]],
            [[0, 0], [0, 91]],
        ):
            with self.assertRaises(ValueError):
                _angles(views)
        _angles(_oblique([32, 90]))
        with patch("cym_visual_review._raster_faces", side_effect=[None, None, [1]]):
            self.assertEqual(_review_zoom(Scene(self.mesh).views, 15, 15), 0.5)

    def test_sparse_panel_ids_use_exact_suggested_cameras_one_side_at_a_time(self):
        from cym_visual_review import _prompt
        from test_cym_fascia_geometry import _lens

        v, f, labels = _lens()
        self.mesh.write_text(json.dumps({"vertices": v.tolist(), "faces": f.tolist(), "labels": labels.tolist()}))
        scene = Scene(self.mesh)
        scene.names = {7: "Lens"}
        review = Review(scene, self.mesh.parent)

        async def trial():
            state, _ = await review.overview()
            pair = next(c["checkSeparately"] for c in review.catalog["rankedChecks"] if c["label"] == 7)
            self.assertEqual(len(pair), 2)
            target = pair[0]["id"]
            self.assertEqual(pair[1]["oppositeId"], target)
            prompt = _prompt(review, state, 5)
            example = json.loads(prompt.split("Example for the first check ")[-1])
            self.assertEqual(example["ids"], [target])
            # Remove all other rows. The scoped ID must not be used as an array offset.
            selected = next(x for x in review.menu[7] if x["id"] == pair[1]["id"])
            review.menu[7] = [selected]
            state, _ = await review.inspect({"action": "panels", "label": 7, "ids": [selected["id"]]})
            self.assertTrue(state["choices"][0]["ready"])
            self.assertFalse(state["choices"][0]["physicalJoinVerified"])
            shots = [c["arguments"] for c in review.calls if c["tool"] == "rotate_model"]
            for camera, actual in zip(selected["suggestedViews"], shots[-2:], strict=True):
                self.assertEqual(actual, {**camera, "mode": "solid"})
            await review.apply([{"name": "Visible side", "ids": [selected["id"]]}])
            self.assertEqual(scene.revision, 1)
            self.assertIn("Lens", scene.names.values())

        self.bends.stop()
        asyncio.run(trial())


class OrderedReviewTests(unittest.TestCase):
    def test_connected_support_is_reviewed_even_without_any_disconnected_islands(self):
        from cym_scene import mesh_fingerprint
        from test_cym_radial_arms import _brace_fixture

        v, f, labels, _ = _brace_fixture(8, close=False)
        v = v.astype("<f4")
        blank = np.ones(len(f), "<u4")
        with TemporaryDirectory() as folder:
            mesh, prior = Path(folder) / "mesh.json", Path(folder) / "prior.json"
            mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(), labels=blank.tolist())))
            prior.write_text(json.dumps(dict(
                meshSha256=mesh_fingerprint(v, f, blank), labels=labels.tolist(), names={7: "Arms"}
            )))
            scene = Scene(mesh, prior=prior)
            review = Review(scene, Path(folder))

            async def trial():
                await review.overview()
                self.assertFalse(review.repeats)
                row = next(item for item in review.catalog["rows"] if item.get("arms"))
                self.assertEqual(row["arms"]["tipCount"], 8)
                state, _ = await review.inspect_row(row["index"])
                self.assertTrue(state["ready"])
                self.assertEqual(state["arms"], row["arms"])
                await review.number("Strut")
                self.assertEqual(len(scene.names), 8)

            asyncio.run(trial())

    def test_dependency_checks_precede_the_anchor_and_keep_physical_evidence(self):
        from cym_visual_review import _public, _row_context, _row_priority

        anchor = {"series": {"bank": 1, "lane": 1}, "dependentControlRows": ["g1", "g2"]}
        edge = {"arrangement": "control_bank", "controlBankEvidence": {"bankId": "a", "anchorPieces": 30}}
        self.assertLess(_row_priority((2, edge)), _row_priority((1, anchor)))
        self.assertEqual(_row_context(anchor)["dependentGroups"], 2)
        self.assertEqual(_row_context(edge)["anchor"], {"anchorPieces": 30})
        facts = {"footprint": {"widthToLength": 0.14}}
        self.assertEqual(_public({"surfaceContext": facts}), {"surfaceContext": facts})

    def test_review_summarizes_cross_row_threading_and_periodic_spacing(self):
        from cym_visual_review import _row_context

        self.assertEqual(_row_context({"rowId": "ordinary"}), {})
        joint = {"withinRowPairIds": [], "outsideRowPairIds": ["a", "b"], "crossRowIds": ["other"]}
        self.assertEqual(_row_context({"interlock": joint})["threads"],
                         {"inside": 0, "toOtherPieces": 2, "crossesRows": True})
        proof = {"pattern": [0, 0, 1], "completeCycles": 3, "pitchWorld": [1.0, 2.0]}
        self.assertEqual(_row_context({"periodicEvidence": proof}),
                         {"pitchCycle": [0, 0, 1], "completeCycles": 3})

    def test_repacked_arrays_keep_original_lanes_with_unrelated_menu_indices(self):
        from cym_visual_review import _LaneIndex

        lanes = _LaneIndex()

        def lane(parent, native, position, array="old", size=4):
            return {
                "parent": parent,
                "rowId": native,
                "arrayId": array,
                "lane": position,
                "arrayArrangement": "staggered_array",
                "arrayEvidence": {"lineCount": size},
            }

        first = [lane(6, i, i) for i in range(1, 5)]
        lanes.remember(first)
        lanes.remember([lane(6, i, i - 1, "new", 3) for i in (4, 3, 2)])
        self.assertEqual(
            lanes.hint(first[1]),
            {"bank": 1, "lane": 2, "lanes": 4, "layout": "staggered_array"},
        )
        singles = [{"parent": 6, "rowId": i} for i in (3, 4)]
        lanes.remember(singles)
        self.assertEqual(lanes.hint(singles[0]), lanes.hint(first[2]))
        self.assertIsNone(lanes.hint({"parent": 6, "rowId": 5}))
        self.assertIsNone(lanes.hint({"parent": 9, "rowId": 3}))
        lanes.remember([lane(9, 7, 3)])
        self.assertEqual(lanes.hint(lane(9, 7, 3))["bank"], 2)

    def test_series_order_rechecks_controls_before_structural_repetition(self):
        review = Review.__new__(Review)
        review.inspected_rows = {"done"}
        review.rows = {
            1: {"rowId": "slats", "context": {"assessment": "common_support"}},
            2: {"rowId": "rim", "arrangement": "circular_pieces"},
            3: {"rowId": "done", "series": {"bank": 1, "lane": 1}},
            4: {"rowId": "few", "series": {"bank": 1, "lane": 3}},
            5: {"rowId": "more", "series": {"bank": 1, "lane": 2}},
            6: {"rowId": "other"},
        }
        self.assertEqual(review.pending_rows(), [5, 4, 2, 6, 1])

    def test_linear_context_and_native_circle_survive_a_catalog_refresh(self):
        from test_cym_piece_row_review import piece_row_fixture

        with TemporaryDirectory() as tmp:
            mesh, prior = piece_row_fixture(tmp, circle=True)
            scene = Scene(mesh, prior=prior)
            review = Review(scene, Path(tmp))

            async def trial():
                await review.overview()
                rows = review.catalog["rows"]
                linear = next(row for row in rows if row["label"] == 7)
                self.assertIn("assessment", linear["context"])
                circular = next(row for row in rows if row["label"] == 8)
                self.assertEqual(circular["arrangement"], "circular_pieces")
                state, _ = await review.inspect_row(circular["index"])
                self.assertTrue(state["ready"])
                await review.number("Rim ornament")
                self.assertEqual(len(review.catalog["rows"]), 1)
                self.assertEqual(review.pending_rows(), [1])

            asyncio.run(trial())
    def test_inspect_once_and_skip_a_row_without_authorizing_an_edit(self):
        from test_cym_piece_row_review import piece_row_fixture

        with TemporaryDirectory() as tmp:
            mesh, prior = piece_row_fixture(tmp)
            out = Path(tmp) / "out"
            choices = iter(["finish", "row", "skip", "finish"])

            def decide(prompt, frame):
                action = next(choices)
                if action == "row":
                    self.assertIn('"pendingRows":[1]', prompt)
                    return '{"action":"row","index":1,"why":"Check the repeated members"}'
                return json.dumps({"action": action, "why": "No independent detail needed"})

            result = asyncio.run(explore(mesh, prior, out, "example/test", decide, turns=7))
            self.assertEqual(result["revision"], 0)
            self.assertEqual(result["errors"], 1)
            self.assertIn('"pendingRows":[]', (out / "04.txt").read_text())

    def test_pi_replans_occluded_row_with_six_real_images_before_acceptance(self):
        from io import BytesIO

        from test_cym_piece_row_review import piece_row_fixture

        with TemporaryDirectory() as tmp:
            mesh, prior = piece_row_fixture(tmp)
            scene = Scene(mesh, prior=prior)
            review = Review(scene, Path(tmp))
            shots = [
                {"azimuth": az, "elevation": 38.0, "zoom": 1.0, "focus": [0.0, 0.0, 0.0]}
                for az in (0.0, 52.0, 110.0, 170.0, 233.0, 290.0)
            ]

            async def trial():
                await review.overview()
                # End-on looks along the row hide the middle members.
                review.rows[1]["cameras"] = [{"azimuth": az, "elevation": 0.0} for az in (90.0, 270.0)]
                with patch("cym_row_cameras.suggest_row_cameras", return_value=(shots, {"status": "verified"})) as plan:
                    state, image = await review.inspect_row(1)
                self.assertEqual(plan.call_args.kwargs["max_views"], 6)
                self.assertEqual(len(state["views"]), 6)
                self.assertTrue(state["ready"])
                with Image.open(BytesIO(image)) as picture:
                    self.assertEqual(picture.size, (1280, 1920))
                self.assertEqual(scene.revision, 0)
                await review.number("Control")
                self.assertTrue(scene.steps[0]["parameters"]["extended"])
                self.assertEqual(len(scene.names), 12)

            asyncio.run(trial())

    def test_number_a_whole_row_only_after_review(self):
        from test_cym_piece_row_review import piece_row_fixture

        with TemporaryDirectory() as tmp:
            mesh, prior = piece_row_fixture(tmp)
            out = Path(tmp) / "out"
            choices = iter(
                [
                    {"action": "number", "prefix": "Key"},
                    {"action": "row", "index": 1},
                    {"action": "apply", "parts": [{"name": "Lost", "ids": [1]}]},
                    {"action": "number", "prefix": "Key"},
                    {"action": "finish"},
                ]
            )

            def decide(prompt, frame):
                action = next(choices)
                if action["action"] == "row":
                    self.assertIn('"count":12', prompt)
                if action["action"] == "apply":
                    self.assertIn('"stage":"row"', prompt)
                return json.dumps({**action, "why": "Separated keys in visible order"})

            result = asyncio.run(explore(mesh, prior, out, "example/test", decide, turns=5))
            self.assertEqual(result["errors"], 2)
            doc = json.loads((out / "preview.json").read_text())
            self.assertEqual(len(doc["names"]), 12)
            self.assertEqual([s["operation"] for s in doc["steps"]], ["piece_row_split"])


class PiReviewerTests(unittest.TestCase):
    @staticmethod
    def event(**overrides):
        msg = {
            "role": "assistant",
            "stopReason": "stop",
            "model": "vision",
            "provider": "test",
            "content": [{"type": "text", "text": "result"}],
            **overrides,
        }
        return json.dumps({"type": "message_end", "message": msg}) + "\n"

    def test_rejects_tool_invocation_and_provider_change(self):
        self.assertEqual(_assistant(self.event(), "test", "vision"), "result")
        for raw in [
            self.event(provider="other"),
            self.event(stopReason="error"),
            self.event() * 2,
            self.event(model="fallback"),
            self.event(content=[{"type": "toolCall"}]),
            '{"type":"tool_execution_start"}\n' + self.event(),
        ]:
            with self.assertRaises(ValueError):
                _assistant(raw, "test", "vision")
        for name in ["--model/name", "provider/../x", "example/name\n", "name", "provider/a --tools"]:
            with self.assertRaises(ValueError):
                _backend(name)

    @patch("cym_pi_review.shutil.which", return_value="/tools/pi")
    def test_pi_disposable_profile_and_no_raw_credentials(self, _which):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = Path(tmp.name)
        (source / "models.json").write_text("do-not-share")
        paths = []

        def run(args, **kw):
            self.assertIn("--no-tools", args)
            self.assertIn("--no-mcp", args)
            self.assertIn("--no-context-files", args)
            self.assertNotIn("do-not-share", " ".join(args))
            paths.append(kw["cwd"])
            self.assertEqual((kw["cwd"] / "card.jpg").read_bytes(), b"card")
            return SimpleNamespace(returncode=0, stdout=self.event())

        with (
            patch.dict("os.environ", PI_CODING_AGENT_DIR=str(source)),
            patch("cym_pi_review.subprocess.run", side_effect=run),
        ):
            self.assertEqual(pi_reviewer("test/vision")("prompt", b"card"), "result")
        self.assertFalse(paths[0].exists())
        self.assertEqual((source / "models.json").read_text(), "do-not-share")
