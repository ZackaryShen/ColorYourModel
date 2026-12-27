"""CYM runner recognizes trusted environmental failures without logging their payload."""

import json
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from cym_astra import prompt_for, required_backend_failure, run

_NODE_REASON = "OpenSCAD backend blocked by Node filesystem access (EPERM lstat)"
_PRIVATE_FIXTURE = "/redacted-fixture/never-in-trace-summary"
_NODE_ERROR = (
    "Error executing tool split_silhouettes: OpenSCAD solid render failed: node:fs:431\n"
    "Error: EPERM: operation not permitted, lstat '" + _PRIVATE_FIXTURE + "'\n"
    "  code: 'EPERM',\n"
    "  syscall: 'lstat',\n"
    "  path: '" + _PRIVATE_FIXTURE + "'\n"
)


def node_result():
    return {"structured_content": None, "content": [{"type": "text", "text": _NODE_ERROR}]}


def tool_item(tool, status, result, *, arguments=None):
    return {
        "type": "mcp_tool_call",
        "server": "cym",
        "tool": tool,
        "status": status,
        "arguments": arguments or {},
        "result": result,
    }


class BackendFailureTests(unittest.TestCase):
    def test_local_review_without_references_is_conservative(self):
        task = "Inspect the existing named white model for local paint details."
        guarded = prompt_for(task, with_references=False)
        with_reference = prompt_for(task, with_references=True)
        self.assertIn("plain planar end cap", guarded)
        self.assertIn("Leave domes, plaques and relief unchanged", guarded)
        self.assertNotIn("plain planar end cap", with_reference)

    def test_structure_review_without_references_rejects_axial_and_decorative_overcuts(self):
        task = "Review an independent first pass for useful selections within named parts."
        guarded = prompt_for(task, with_references=False)
        with_reference = prompt_for(task, with_references=True)
        self.assertIn("long handle, shaft or grip", guarded)
        self.assertIn("at most two candidates", guarded)
        self.assertNotIn("long handle, shaft or grip", with_reference)

    def test_failed_material_bridge_is_invalid_even_if_a_fallback_preview_exists(self):
        for message in (
            "Node and repository dependencies are required for CYM motorcycle fitting",
            "CYM motorcycle preview failed: Failed to load url " + _PRIVATE_FIXTURE,
            "CYM motorcycle preview timed out",
        ):
            result = node_result()
            result["content"][0]["text"] = "Error executing tool propose_motorcycle: " + message
            call = tool_item("propose_motorcycle", "failed", result)
            self.assertEqual(required_backend_failure(call, result), "CYM motorcycle fitting backend failed")
            self.assertIsNone(required_backend_failure(dict(call, server="untrusted"), result))
        result["content"][0]["text"] = "Error executing tool propose_motorcycle: Identify two wheel parts"
        self.assertIsNone(required_backend_failure(call, result))
        result["structured_content"] = {"status": "withheld", "reason": "No wheel measurement"}
        self.assertIsNone(required_backend_failure(call, result))

    def test_only_cym_error_envelopes_with_matching_node_fields_are_fatal(self):
        call = tool_item("split_silhouettes", "failed", node_result())
        self.assertEqual(required_backend_failure(call, call["result"]), _NODE_REASON)
        self.assertEqual(
            required_backend_failure(dict(call, status="completed"), call["result"]), _NODE_REASON
        )
        self.assertIsNone(required_backend_failure(dict(call, server="untrusted"), call["result"]))
        self.assertIsNone(required_backend_failure(dict(call, tool="outline_detail"), call["result"]))
        self.assertIsNone(required_backend_failure(dict(call, status="in_progress"), call["result"]))
        formed = node_result()
        formed["structured_content"] = {"summary": _NODE_ERROR}
        self.assertIsNone(required_backend_failure(call, formed))
        mismatch = node_result()
        mismatch["content"][0]["text"] = _NODE_ERROR.replace("syscall: 'lstat'", "syscall: 'other'")
        self.assertIsNone(required_backend_failure(call, mismatch))
        embedded = node_result()
        embedded["content"][0]["text"] = json.dumps({"displayName": _NODE_ERROR})
        self.assertIsNone(required_backend_failure(call, embedded))
        success = {"content": [{"type": "text", "text": '{"found":[]}'}], "structured_content": None}
        self.assertIsNone(required_backend_failure(call, success))

    def test_missing_install_is_an_environment_failure_but_geometry_decline_is_not(self):
        call = tool_item("split_contact", "failed", None)
        for text, expected in [
            (
                "Error executing tool split_contact: Install Node and run npm ci for OpenSCAD solids",
                "Node/OpenSCAD dependencies are unavailable",
            ),
            ("Error executing tool split_contact: OpenSCAD did not return a valid OFF solid", None),
            ("Error executing tool split_contact: No connected triangles inside cutters", None),
        ]:
            result = {"content": [{"type": "text", "text": text}], "structured_content": None}
            self.assertEqual(required_backend_failure(call, result), expected)

    def _run(self, items, error=None):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            source = work / "mesh.json"
            source.write_text("{}")
            output = work / "run"
            completed_submission = tool_item("submit_preview", "completed", {}, arguments={"revision": 0})

            def fake_process(*args, **options):
                (output / "preview.json").write_text(json.dumps({"labels": [1], "revision": 0}))
                for item in [*items, completed_submission]:
                    options["stdout"].write(json.dumps({"type": "item.completed", "item": item}) + "\n")
                return SimpleNamespace(returncode=0)

            with patch("cym_astra.subprocess.run", side_effect=fake_process):
                if error is None:
                    return run(source, [], output, "synthetic test")
                with self.assertRaisesRegex(RuntimeError, re.escape(error)) as raised:
                    run(source, [], output, "synthetic test")
                self.assertNotIn(_PRIVATE_FIXTURE, str(raised.exception))
            raw_trace = (output / "trace.json").read_text()
            self.assertNotIn(_PRIVATE_FIXTURE, raw_trace)
            trace = json.loads(raw_trace)
            self.assertTrue((output / "preview.json").is_file())
            return trace

    def test_archive_transcript_retains_raw_status_but_cannot_verify_an_incomplete_run(self):
        for status in ("failed", "completed"):
            with self.subTest(status=status):
                trace = self._run([tool_item("split_silhouettes", status, node_result())], error=_NODE_REASON)
                self.assertEqual(trace["returncode"], 0)
                self.assertEqual(trace["environmentFailure"], _NODE_REASON)
                self.assertEqual(trace["calls"][0]["status"], status)

    def test_ordinary_rejected_attempt_and_model_error_echo_leave_submission_eligible(self):
        ordinary = {
            "content": [
                {"type": "text", "text": "Error executing tool outline_detail: Outline must enclose an area"}
            ],
            "structured_content": None,
        }
        item = tool_item("outline_detail", "failed", ordinary, arguments={"name": _NODE_ERROR})
        trace = self._run([{"type": "agent_message", "text": _NODE_ERROR}, item])
        self.assertNotIn("environmentFailure", trace)
        self.assertEqual(len(trace["calls"]), 2)
        self.assertEqual(trace["calls"][0]["status"], "failed")
