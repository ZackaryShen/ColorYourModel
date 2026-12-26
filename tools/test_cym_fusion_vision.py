"""Drive Pi fusion decisions through native render, edit receipts and independent replay."""

import asyncio
import json
import unittest
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cym_fusion_vision import explore_fusion
from cym_pi_review import main
from PIL import Image
from test_cym_peer_evidence import _scene
from test_cym_piece_row_review import piece_row_fixture

_POSES = [[0, 15], [48, 28]]
_MARKER = "\nCurrent read-only evidence and exact allowed actions\n"


def _reply(action, **args):
    return {"action": action, "why": "Synthetic white-mesh review", **args}


class FusionVisionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.output = self.root / "review"

    def _drive(self, *choices, inputs=None, user_confirmed=False):
        remaining = iter(choices)

        def decide(prompt, jpeg):
            with Image.open(BytesIO(jpeg)) as image:
                self.assertEqual(image.format, "JPEG")
                image.verify()
            context = json.loads(prompt.split(_MARKER, 1)[1])
            choice = next(remaining)
            return json.dumps(choice(context) if callable(choice) else choice)

        if inputs is None:
            inputs = tuple(
                self.root / f"{name}.json" for name in ("mesh", "prior", "peer")
            )
        return asyncio.run(
            explore_fusion(
                *inputs,
                self.output,
                "offline/vision",
                decide,
                turns=len(choices) + 2,
                user_confirmed=user_confirmed,
            )
        )

    def _preview(self):
        return json.loads((self.output / "preview.json").read_text())

    def _trace(self):
        return json.loads((self.output / "trace.json").read_text())["calls"]

    def _positive(self):
        _scene(
            self.root,
            (
                ((0, 0, 0), 0.8, 1, 41),
                ((2.5, 0, 0), 1.5, 1, 42),
                ((-2.5, 0, 0), 1, 3, 43),
            ),
        )

    def test_u30_intersection_requires_actual_inspection_and_final_named_revision(self):
        self._positive()

        def inspect(context):
            self.assertIn("peer", context["actions"])
            self.assertNotIn("accept_peer", context["actions"])
            overlap = context["catalog"]["overlaps"][0]
            self.assertEqual((overlap["parent"], overlap["peer"]), (1, 41))
            return _reply("peer", index=overlap["index"])

        def accept(context):
            self.assertIn("accept_peer", context["actions"])
            shown = context["shown"]
            self.assertTrue(shown["ready"])
            self.assertEqual(shown["componentCount"], 1)
            self.assertEqual(len(shown["observations"]), 2)
            return _reply("accept_peer", name="Cap")

        def finish(context):
            self.assertEqual(context["revision"], 1)
            self.assertIn("named model", context["shown"]["stage"])
            self.assertNotIn("accept_peer", context["actions"])
            return _reply("finish")

        result = self._drive(
            _reply("accept_peer", name="Premature"), inspect, accept, finish
        )
        self.assertEqual(
            (result["turns"], result["errors"], result["revision"]), (4, 1, 1)
        )
        self.assertTrue((self.output / "verified.json").is_file())
        preview = self._preview()
        cap = next(int(key) for key, name in preview["names"].items() if name == "Cap")
        self.assertEqual(preview["labels"], [cap] * 12 + [1] * 12 + [3] * 12)
        trace = self._trace()
        self.assertIn("locate_disagreement", [entry["tool"] for entry in trace])
        edited = next(
            i for i, entry in enumerate(trace) if entry["tool"] == "use_intersection"
        )
        inspections = [
            entry["arguments"]
            for entry in trace[:edited]
            if entry["tool"] == "inspect_peer" and "alternatives" in entry["arguments"]
        ]
        self.assertEqual([row["alternatives"] for row in inspections], [[41], [41]])
        self.assertEqual(len({row["view_id"] for row in inspections}), 2)
        self.assertEqual(trace[edited]["arguments"]["name"], "Cap")
        final_views = [
            entry["arguments"]
            for entry in trace[edited + 1 :]
            if entry["tool"] == "rotate_model"
        ]
        self.assertEqual(len(final_views), 2)
        self.assertTrue(all(view["mode"] == "named" for view in final_views))
        self.assertTrue(
            all(set(view) == {"azimuth", "elevation", "mode"} for view in final_views)
        )

    def test_u01_finish_requires_one_real_inspection_before_submit(self):
        self._positive()

        def inspect(context):
            self.assertIn("pieces", context["actions"])
            return _reply("pieces", label=1, views=_POSES)

        def skip(context):
            self.assertTrue(context["shown"]["pieces"])
            return _reply("skip")

        result = self._drive(_reply("finish"), inspect, skip, _reply("finish"))
        self.assertEqual((result["errors"], result["revision"]), (1, 0))
        self.assertEqual(self._preview()["steps"], [])

    def test_explicit_user_confirmation_allows_finish_without_inspection(self):
        self._positive()
        result = self._drive(_reply("finish"), user_confirmed=True)
        self.assertEqual((result["errors"], result["revision"]), (0, 0))

    def test_hidden_component_stays_pending_after_an_unfiltered_retry(self):
        _scene(
            self.root,
            (
                ((0, 0, 0), 4, 3, 43),
                ((0, 0, 0), 0.5, 1, 41),
                ((4, 0, 0), 0.75, 1, 41),
                ((-4, 0, 0), 1.5, 1, 42),
            ),
        )

        def retry(context):
            self.assertFalse(context["shown"]["ready"])
            self.assertEqual(context["shown"]["pendingComponents"], 1)
            self.assertNotIn("accept_peer", context["actions"])
            return _reply("peer", index=1, views=[[105, 5], [170, 40]])

        def skip(context):
            self.assertFalse(context["shown"]["ready"])
            self.assertEqual(len(context["shown"]["observations"]), 4)
            self.assertEqual(context["shown"]["pendingComponents"], 1)
            self.assertNotIn("accept_peer", context["actions"])
            return _reply("skip")

        def finish(context):
            self.assertNotIn("peer", context["actions"])
            self.assertEqual(context["skipped"], [["peer", 1]])
            self.assertEqual(context["recentDecisions"][-1]["action"], "skip")
            return _reply("finish")

        result = self._drive(_reply("peer", index=1, views=_POSES), retry, skip, finish)
        self.assertEqual((result["errors"], result["revision"]), (0, 0))
        self.assertEqual(self._preview()["steps"], [])
        self.assertNotIn("use_intersection", [call["tool"] for call in self._trace()])

    def test_piece_row_receipt_with_exact_vote_pieces(self):
        mesh, prior = piece_row_fixture(self.root, count=6, remainder=True)
        peer = self.root / "peer.json"
        data = json.loads(prior.read_text())
        data.update(
            labels=[50 + i for i in range(7) for _ in range(12)],
            names={str(50 + i): f"Vote {i}" for i in range(7)},
        )
        peer.write_text(json.dumps(data))

        def inspect(context):
            row = next(row for row in context["catalog"]["rows"] if row["count"] == 6)
            self.assertEqual(
                row["peerAgreement"],
                {"exactPieces": 6, "containedPieces": 6, "totalPieces": 6},
            )
            return _reply("row", index=row["index"])

        def number(context):
            self.assertIn("number", context["actions"])
            self.assertTrue(context["shown"]["hasRemainder"])
            return _reply("number", prefix="Key")

        self._drive(inspect, number, _reply("finish"), inputs=(mesh, prior, peer))
        preview = self._preview()
        self.assertEqual(
            [step["operation"] for step in preview["steps"]], ["piece_row_split"]
        )
        self.assertEqual(preview["labels"][-12:], [7] * 12)
        self.assertEqual(
            set(preview["names"].values()),
            {"Series", *(f"Key {i}" for i in range(1, 7))},
        )

    def test_b16_whole_piece_receipt_and_undo_keep_original_labels(self):
        self._positive()

        def split(context):
            self.assertIn("split_pieces", context["actions"])
            ready = [
                piece["id"] for piece in context["shown"]["pieces"] if piece["ready"]
            ]
            self.assertEqual(len(ready), 2)
            return _reply("split_pieces", parts=[{"name": "Dial", "pieces": ready[:1]}])

        result = self._drive(
            _reply("pieces", label=1, views=_POSES),
            split,
            _reply("undo"),
            _reply("finish"),
        )
        self.assertEqual((result["errors"], result["revision"]), (0, 2))
        preview = self._preview()
        self.assertEqual(
            [step["operation"] for step in preview["steps"]], ["island_split", "undo"]
        )
        self.assertEqual(preview["labels"], [1] * 24 + [3] * 12)

    def test_failing_audit_never_publishes_candidate(self):
        self._positive()
        with (
            patch(
                "cym_fusion_vision.verify_refinement",
                side_effect=ValueError("audit test"),
            ),
            self.assertRaisesRegex(ValueError, "audit test"),
        ):
            self._drive(
                _reply("pieces", label=1, views=_POSES),
                _reply("skip"),
                _reply("finish"),
            )
        self.assertTrue((self.output / "trace.json").is_file())
        self.assertFalse((self.output / "preview.json").exists())
        self.assertFalse((self.output / "verified.json").exists())

    def test_grouped_prior_is_refused_before_asking_for_a_decision(self):
        self._positive()
        prior = self.root / "prior.json"
        data = json.loads(prior.read_text())
        data["paintGroups"] = [{"name": "Parts", "members": [1, 3]}]
        prior.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "ungrouped native prior"):
            self._drive()
        self.assertFalse((self.output / "trace.json").exists())

    def test_cli_fusion_forwards_peer_and_rejects_local_combination(self):
        args = [
            "pi",
            "white",
            "prior",
            "output",
            "--model",
            "offline/vision",
            "--fusion-peer",
            "vote",
        ]
        with (
            patch("sys.argv", args),
            patch("cym_pi_review.pi_reviewer") as provider,
            patch("cym_fusion_vision.explore_fusion", return_value={}) as fusion,
            patch("cym_pi_review.explore") as structure,
            patch("builtins.print"),
        ):
            main()
            fusion.assert_awaited_once_with(
                Path("white"),
                Path("prior"),
                Path("vote"),
                Path("output"),
                "offline/vision",
                provider.return_value,
                turns=18,
            )
            structure.assert_not_awaited()
        with (
            patch("sys.argv", [*args, "--local"]),
            patch("cym_pi_review.pi_reviewer") as provider,
            patch("sys.stderr", StringIO()),
            self.assertRaises(SystemExit),
        ):
            main()
        provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
