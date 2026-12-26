"""Camera targets should guide a review without selecting or confirming a surface."""

import asyncio
import json
import unittest

import numpy as np
import test_cym_detail_orbit as orbit_tests
import test_cym_relief_cameras as relief_tests
from cym_detail_sites import inspect_detail_sites
from cym_mcp import create_server
from cym_panel_review import inspect_panels


class DetailSiteTests(unittest.TestCase):
    scene = orbit_tests.DetailOrbitTests.scene
    curved = relief_tests.ReliefCameraTests.scene

    def test_curved_hints_need_a_parent_and_never_grant_a_cut(self):
        for kind in ('turned branch', 'ring'):
            for rotated, zoom in [(False, .55), (True, .9)]:
                with self.subTest(shape=kind, rotated=rotated):
                    scene, az, el, _ = self.curved(kind, rotate=rotated)
                    key = scene.render(az, el, zoom=zoom)[1]['view_id']
                    hints = inspect_detail_sites(scene, key, label=1, curved=True)
                    self.assertEqual(hints['sites'][0]['feature'], 'relief')
                    self.assertNotIn('proposal', hints)
                    self.assertNotIn('ready', hints['sites'][0])
                    with self.assertRaisesRegex(ValueError, 'parent'):
                        inspect_detail_sites(scene, key, curved=True)
                    self.assertEqual(scene.revision, 0)
                    np.testing.assert_array_equal(scene.regions.labels, 1)

    def test_curved_sites_ignore_smooth_support_occlusion_open_edge_and_filtered_views(self):
        for kind, blocked in [('smooth curve', False), ('turned branch', True)]:
            scene, az, el, _ = self.curved(kind, blocked=blocked)
            key = scene.render(az, el)[1]['view_id']
            self.assertEqual(inspect_detail_sites(scene, key, label=1, curved=True)['sites'], [])
            filtered = scene.render(az, el, only=[1])[1]['view_id']
            with self.assertRaises(ValueError):
                inspect_detail_sites(scene, filtered, label=1, curved=True)
        for kind in ('cloud', 'cheek', 'open step'):
            scene = self.scene(kind)
            key = scene.render(0, 0)[1]['view_id']
            self.assertEqual(inspect_detail_sites(scene, key, label=1, curved=True)['sites'], [])

    def test_tilted_cap_plans_an_independent_real_review(self):
        scene = self.scene("tilted pad")
        key = scene.render(22, 20)[1]["view_id"]
        api = create_server(scene, edit_receipts=True)

        async def call(tool, **args):
            content = await api.call_tool(tool, args)
            blocks = content[0] if isinstance(content, tuple) else content
            return json.loads(blocks[0].text)

        data = asyncio.run(call("inspect_detail_sites", view_id=key))
        self.assertEqual(len(data["sites"]), 1)
        site = data["sites"][0]
        self.assertEqual(site["label"], 1)
        self.assertNotIn("proposal", data)
        self.assertNotIn("ready", site)
        self.assertEqual(data, inspect_detail_sites(scene, key, label=1))
        orbit = asyncio.run(call("plan_detail_views", label=site["label"], view_id=key, box=site["box"]))
        fresh = [scene.render(**shot["camera"])[1]["view_id"] for shot in orbit["views"]]
        result, _ = inspect_panels(
            scene, 1, fresh, feature="plaque", boxes=[s["box"] for s in orbit["views"]]
        )
        self.assertTrue(result["candidates"][0]["ready"])
        np.testing.assert_array_equal(scene.regions.labels, 1)
        self.assertEqual(scene.revision, 0)

    def test_open_flat_curved_and_hollow_surfaces_are_inconclusive(self):
        for kind in ("open step", "cloud", "cheek", "thin hollow frame"):
            with self.subTest(kind=kind):
                scene = self.scene(kind)
                key = scene.render(0, 0)[1]["view_id"]
                self.assertEqual(inspect_detail_sites(scene, key)["sites"], [])

    def test_never_uses_hidden_filtered_unknown_or_stale_evidence(self):
        scene = self.scene()
        current = scene.render(22, 20)[1]["view_id"]
        filtered = scene.render(22, 20, only=[1])[1]["view_id"]
        for key, parent in (("unknown", None), (filtered, None), (current, True), (current, 42)):
            with self.subTest(key=key, parent=parent), self.assertRaises(ValueError):
                inspect_detail_sites(scene, key, label=parent)
        scene.names.clear()
        self.assertEqual(inspect_detail_sites(scene, current)["sites"], [])
        scene.frames[current]["revision"] = -1
        with self.assertRaises(ValueError):
            inspect_detail_sites(scene, current)
