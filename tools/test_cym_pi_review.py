"""Check backend consistency without launching Pi or loading its configuration."""

import json
import unittest
from unittest.mock import patch

from cym_pi_review import _assistant, main


def _event(kind, **fields):
    return json.dumps({"type": kind, **fields}) + "\n"


def _completed():
    return _event(
        "message_end",
        message={
            "role": "assistant",
            "provider": "local",
            "model": "vision",
            "stopReason": "stop",
            "content": [{"type": "text", "text": "answer"}],
        },
    )


class PiBackendConsistencyTests(unittest.TestCase):
    def test_only_explicit_local_mode_selects_detail_pass_and_preserves_turn_budget(
        self,
    ):
        base = [
            "cym_pi_review",
            "white",
            "prior",
            "target",
            "--model",
            "example/vision",
        ]
        for flags, expected in (
            ([], 12),
            (["--local"], 18),
            (["--local", "--turns", "7"], 7),
        ):
            with (
                self.subTest(flags=flags),
                patch("sys.argv", [*base, *flags]),
                patch("cym_pi_review.pi_reviewer") as provider,
                patch("cym_local_vision.explore_local", return_value={}) as detail,
                patch("cym_pi_review.explore", return_value={}) as structure,
                patch("builtins.print"),
            ):
                main()
                selected, unused = (
                    (detail, structure) if "--local" in flags else (structure, detail)
                )
                selected.assert_awaited_once()
                unused.assert_not_awaited()
                self.assertEqual(selected.await_args.kwargs, {"turns": expected})
                self.assertEqual(
                    selected.await_args.args[3:],
                    ("example/vision", provider.return_value),
                )

    def test_contradictory_early_backend_rejects_a_matching_end(self):
        for event in ("message_start", "message_update"):
            for field in ("provider", "model"):
                early = _event(event, message={"role": "assistant", field: "another"})
                with self.subTest(event=event, field=field), self.assertRaisesRegex(ValueError, "switched"):
                    _assistant(early + _completed(), "local", "vision")
        nested = _event(
            "message_update", assistantMessageEvent={"partial": {"role": "assistant", "model": "other"}}
        )
        with self.assertRaisesRegex(ValueError, "switched"):
            _assistant(nested + _completed(), "local", "vision")

    def test_missing_and_matching_early_identity_are_accepted(self):
        prefix = (
            _event("message_start")
            + _event("message_start", message={"role": "user", "model": "unrelated"})
            + _event("message_start", message={"role": "assistant", "provider": None, "model": ""})
            + _event("message_update", message={"role": "assistant", "model": "vision"})
            + _event(
                "message_update",
                assistantMessageEvent={"partial": {"role": "assistant", "provider": "local"}},
            )
        )
        self.assertEqual(_assistant(prefix + _completed(), "local", "vision"), "answer")


if __name__ == "__main__":
    unittest.main()
