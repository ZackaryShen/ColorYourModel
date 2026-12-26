"""The client can choose visible features, never arbitrary native faces."""

import asyncio
import json
import unittest
from base64 import b64encode
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_panel_review import (
    accept_panels,
    inspect_panels,
    panel_summary,
    verify_edit,
    verify_review,
)
from cym_scene import Scene


def panels(v, f, labels, *, parent=None, named=None):
    options = [([0, 1], "turn"), ([4, 5], "turn"), ([1, 2], "skin")]
    return [
        (
            np.array(indices, np.uint32),
            {
                "parent": 1,
                "method": kind,
                "family": kind,
                "normalWorld": [0, 0, 1],
                "areaFraction": len(indices) / 6,
            },
        )
        for indices, kind in options
        if parent in (None, 1)
    ], {"status": "ok"}


class PanelReviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "plate.json"
        points = [[x, y, 0] for y in (-1, 1) for x in range(4)]
        faces = [
            p for i in range(3) for p in ([i, i + 1, i + 4], [i + 1, i + 5, i + 4])
        ]
        self.path.write_text(
            json.dumps({"vertices": points, "faces": faces, "labels": [1] * 6})
        )
        override = patch("cym_panel_review._generate", side_effect=panels)
        self.addCleanup(override.stop)
        override.start()
        self.scene = self.plate()
        self.ids = self.views()

    def plate(self):
        scene = Scene(self.path)
        scene.names = {1: "Panel"}
        return scene

    def views(self, angles=(45, 90), **kw):
        return [self.scene.render(17, el, **kw)[1]["view_id"] for el in angles]

    def inspect(self, candidates=None):
        return inspect_panels(self.scene, 1, self.ids, candidates)

    def test_menu_only_has_no_edit_rights(self):
        menu = panel_summary(self.scene)
        self.assertEqual(len(menu["parents"]), 1)
        self.assertEqual(len(menu["parents"][0]["candidates"]), 3)
        self.assertNotIn("faces", json.dumps(menu))
        with self.assertRaises(ValueError):
            accept_panels(self.scene, "unsolicited", {"A": 1})
        self.assertFalse(self.scene.steps)

    def test_open_ends_keep_center_and_undo(self):
        report, images = self.inspect()
        self.assertEqual([r["id"] for r in report["candidates"]], [1, 2])
        self.assertTrue(all(r["ready"] for r in report["candidates"]))
        self.assertEqual(len(images), 2)
        result = accept_panels(self.scene, report["proposal"], {"Right": 2, "Left": 1})
        self.assertEqual(result["changedFaces"], 4)
        np.testing.assert_array_equal(self.scene.regions.labels, [2, 2, 1, 1, 3, 3])
        self.assertEqual(self.scene.names, {1: "Panel", 2: "Left", 3: "Right"})
        replay = self.plate()
        replay.modify("panel_cuts", **self.scene.steps[-1]["parameters"])
        self.assertEqual(replay.names, self.scene.names)
        np.testing.assert_array_equal(self.scene.regions.labels, replay.regions.labels)
        self.scene.modify("undo")
        self.assertEqual(self.scene.names, {1: "Panel"})
        with self.assertRaises(ValueError):
            accept_panels(self.scene, report["proposal"], {"Left": 1})

    def test_no_filtered_or_same_camera_or_overlapping_hypotheses(self):
        for ids in [
            self.views(angles=(40, 41)),
            self.views(only=[1]),
            self.ids[:1],
            self.ids * 2,
        ]:
            with self.assertRaises(ValueError):
                inspect_panels(self.scene, 1, ids)
        for selection in ([1, 3], [1, 1], [], [0], [True], [99]):
            with self.assertRaises(ValueError):
                self.inspect(selection)
        data, _ = self.inspect([3])
        for names in ({"Panel": 3}, {"X ": 3}, {"A": 1}, {"A": 3, "B": 3}, {}):
            with self.assertRaises(ValueError):
                accept_panels(self.scene, data["proposal"], names)
        self.assertFalse(self.scene.steps)

    def test_no_cut_if_remainder_not_visible_and_no_stale_proof(self):
        report, _ = self.inspect()
        recent = self.views(focus=(0.5, 0, 0), zoom=12)
        close, _ = inspect_panels(self.scene, 1, recent, [1])
        self.assertFalse(close["candidates"][0]["ready"])
        for key in [report["proposal"], close.get("proposal")]:
            with self.assertRaises(ValueError):
                accept_panels(self.scene, key, {"Left": 1})

    def test_trace_and_replay_bind_camera_masks_and_counts(self):
        q, imgs = self.inspect([2])
        views = {
            i: (0, np.asarray(self.scene.frames[i]["camera"]["toward_camera"]))
            for i in self.ids
        }
        args = {"label": 1, "view_ids": self.ids, "candidates": [2]}
        result = {
            "content": [{"type": "image", "data": b64encode(b).decode()} for b in imgs]
        }
        receipt = verify_review(views, args, q, result)
        spec = {"proposal": q["proposal"], "names": {"Right": 2}}
        data = accept_panels(self.scene, **spec)
        self.assertEqual(verify_edit(receipt, spec, data), self.scene.steps[-1])
        for key, val in [
            ("views", list(reversed(self.ids))),
            ("revision", 1),
            ("parent", 2),
        ]:
            with self.assertRaises(ValueError):
                verify_review(views, args, dict(q, **{key: val}), result)
        with self.assertRaises(ValueError):
            verify_review(
                views, args, q, {"content": list(reversed(result["content"]))}
            )
        with self.assertRaises(ValueError):
            verify_edit(receipt, spec, dict(data, changedFaces=0))
        with self.assertRaises(ValueError):
            verify_edit(None, spec, data)
        p = deepcopy(self.scene.steps[-1]["parameters"])
        p["cameras"][0][0] += 5
        with self.assertRaises(ValueError):
            self.plate().modify("panel_cuts", **p)

    def test_mcp_protocol_and_group_only_restriction(self):
        from cym_mcp import create_server

        server = create_server(self.scene, edit_receipts=True)
        readonly = create_server(self.scene, organize_only=True)
        self.assertFalse(
            {"inspect_panel_cuts", "split_panel_cuts"}
            & {r.name for r in asyncio.run(readonly.list_tools())}
        )

        def call(name, **args):
            blocks = asyncio.run(server.call_tool(name, args))
            return json.loads(blocks[0].text)

        self.assertIn("parents", call("inspect_panel_cuts"))
        data = call("inspect_panel_cuts", label=1, view_ids=self.ids, candidates=[1])
        result = call("split_panel_cuts", proposal=data["proposal"], names={"Left": 1})
        self.assertEqual(result["changedFaces"], 2)
        self.assertIn("editSha256", result)
