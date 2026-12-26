"""Orbit planning supplies observations, never an edit receipt."""

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_detail_orbit import plan_detail_views
from cym_panel_review import accept_panels, inspect_panels
from cym_scene import Scene
from cym_views import _camera
from test_cym_plaque_geometry import _surface

_BOX = [155, 225, 630, 545]


class DetailOrbitTests(unittest.TestCase):
    def scene(self, kind="pad"):
        v, f, _ = _surface(kind)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "mesh.json"
        path.write_text(json.dumps({"vertices": v.tolist(), "faces": f.tolist(), "labels": [1] * len(f)}))
        scene = Scene(path)
        scene.names = {1: "Base"}
        return scene

    def targets(self, scene):
        seed = scene.render(22, 20)[1]["view_id"]
        plan = plan_detail_views(scene, 1, seed, _BOX)
        self.assertEqual(plan["seed"], seed)
        self.assertNotIn("proposal", plan)
        self.assertEqual(scene.revision, 0)
        self.assertEqual(len(plan["views"]), 3)
        self.assertEqual(scene.steps, [])
        shots = [v["camera"] for v in plan["views"]]
        # Visible cap is raised 0.11 above a parallel backing. The oblique seed
        # contains both and the steep seam between them can be subpixel.
        self.assertAlmostEqual(shots[0]["focus"][1], -0.11, delta=0.01)
        directions = [_camera(cam["azimuth"], cam["elevation"])[2] for cam in shots]
        self.assertLess(float(directions[1] @ directions[2]), np.cos(np.deg2rad(30)))
        ids = [scene.render(**cam)[1]["view_id"] for cam in shots]
        return ids, [v["box"] for v in plan["views"]]

    def test_oblique_seed_needs_real_independent_views_before_splitting(self):
        scene = self.scene()
        ids, boxes = self.targets(scene)
        with self.assertRaises(ValueError):
            inspect_panels(scene, 1, ids[:1], feature="plaque", boxes=boxes[:1])
        with self.assertRaisesRegex(ValueError, "30 degrees"):
            inspect_panels(scene, 1, ids[:2], feature="plaque", boxes=boxes[:2])
        data, images = inspect_panels(scene, 1, ids, feature="plaque", boxes=boxes)
        self.assertEqual(len(images), 3)
        self.assertTrue(data["candidates"][0]["ready"])
        accept_panels(scene, data["proposal"], {"Plaque": 1})
        with self.assertRaises(ValueError):
            plan_detail_views(scene, 1, ids[-1], boxes[-1])

    def test_turning_the_pad_does_not_require_an_axis_aligned_frame(self):
        scene = self.scene("tilted pad")
        ids, boxes = self.targets(scene)
        data, _ = inspect_panels(scene, 1, ids, feature="plaque", boxes=boxes)
        self.assertTrue(data["candidates"][0]["ready"])

    def test_open_frame_cannot_authorize_a_plaque(self):
        scene = self.scene("thin hollow frame")
        seed = scene.render(22, 20)[1]["view_id"]
        shots = plan_detail_views(scene, 1, seed, _BOX)["views"]
        ids = [scene.render(**s["camera"])[1]["view_id"] for s in shots]
        with self.assertRaisesRegex(ValueError, "No shared raised detail"):
            inspect_panels(scene, 1, ids, feature="plaque", boxes=[s["box"] for s in shots])

    def test_refuse_untrusted_inputs_and_do_not_bypass_raster_budget(self):
        scene = self.scene()
        key = scene.render(0, 0)[1]["view_id"]
        hidden = scene.render(0, 0, only=[1])[1]["view_id"]
        for label, seed, box in (
            (1, hidden, _BOX),
            (1, key, [0, 0, 3, 3]),
            (1, key, [-1, 0, 20, 20]),
            (2, key, _BOX),
            (1, "unknown", _BOX),
            (1, key, [True, 0, 100, 100]),
        ):
            with self.subTest(seed=seed, box=box), self.assertRaises(ValueError):
                plan_detail_views(scene, label, seed, box)
        with patch("cym_local_surfaces._raster_faces", return_value=None), self.assertRaises(ValueError):
            plan_detail_views(scene, 1, key, _BOX)

    def test_mcp_tool_reports_a_plan_without_modifying_labels(self):
        from cym_mcp import create_server

        scene = self.scene()
        key = scene.render(0, 0)[1]["view_id"]
        server = create_server(scene, edit_receipts=True)
        args = {"label": 1, "view_id": key, "box": [str(x) for x in _BOX]}
        tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "plan_detail_views")
        self.assertTrue(tool.annotations.readOnlyHint)
        result = asyncio.run(server.call_tool("plan_detail_views", args))
        self.assertEqual(len(json.loads(result[0].text)["views"]), 3)
        self.assertEqual(scene.revision, 0)
        self.assertEqual(scene.steps, [])
