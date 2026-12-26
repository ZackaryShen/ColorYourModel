"""Check backend consistency without launching Pi or loading its configuration."""

import json
import unittest

from cym_pi_review import _assistant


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
