"""Relief close-ups keep native support, avoid spill, and leave edits to review."""

import unittest
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_local_surfaces import relief_options
from cym_relief_cameras import plan_relief_views
from cym_review_views import _separated
from cym_scene import Scene
from cym_views import _camera
from scipy.spatial.transform import Rotation
from test_cym_relief_geometry import _surface

_BOX = [161, 158, 606, 609]


class ReliefCameraTests(unittest.TestCase):
    def scene(self, kind, *, rotate=False, blocked=False):
        v, f, signal = _surface("smooth curve" if kind == "ring" else kind, grid=132)
        if kind == "ring":
            distance = abs(np.hypot(v[:, 0], v[:, 2]) - .30)
            height = .105 * (1. - (distance / .052)**2).clip(min=0)**2
            v[:, 1] -= height
            signal = height[f].mean(axis=1)
        normals = np.array([0., -1., 0.])
        if rotate:
            rotation = Rotation.from_rotvec([-.21, .29, .57])
            v, normals = rotation.apply(v), rotation.apply(normals)
        labels = np.ones(len(f), dtype=np.uint32)
        if blocked:
            v = np.vstack((v, [[-1.1,-.5,-1.1], [1.1,-.5,-1.1], [1.1,-.5,1.1], [-1.1,-.5,1.1]]))
            f = np.vstack((f, [len(v)-4,len(v)-3,len(v)-2], [len(v)-4,len(v)-2,len(v)-1]))
            labels = np.r_[labels, 2, 2].astype(np.uint32)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mesh = Path(tmp.name)
        for key, a, dtype in (("v", v, "<f4"), ("f", f, "<u4"), ("labels", labels, "<u4")):
            a.astype(dtype).tofile(mesh / key)
        scene = Scene(mesh)
        scene.names = {1: "Support", **({2: "Cover"} if blocked else {})}
        az = float(np.rad2deg(np.arctan2(normals[0], -normals[1])))
        el = float(np.rad2deg(np.arctan2(normals[2], np.hypot(*normals[:2]))))
        return scene, az, el, signal

    def test_independently_visible_views_for_rotated_curved_branches(self):
        for rotate in (False, True):
            with self.subTest(rotate=rotate):
                scene, az, el, signal = self.scene("turned branch", rotate=rotate)
                seed = scene.render(az, el, zoom=.90)[1]["view_id"]
                plan = plan_relief_views(scene, 1, seed, _BOX)
                self.assertEqual(plan["status"], "ready", plan)
                self.assertEqual(plan["parent"], 1)
                self.assertEqual(plan["seed"], seed)
                self.assertEqual(len(plan["views"]), 3)
                self.assertEqual(set(scene.frames), {seed})
                self.assertEqual(scene.revision, 0)
                self.assertEqual(scene.steps, [])
                self.assertNotIn("proposal", plan)
                directions = [_camera(cam["azimuth"], cam["elevation"])[2]
                              for cam in (row["camera"] for row in plan["views"])]
                self.assertTrue(_separated(directions))
                self.assertTrue(all(a @ b < np.cos(np.deg2rad(15)) for a, b in combinations(directions, 2)))
                cameras = [list(row["camera"].values()) for row in plan["views"]]
                boxes = [row["box"] for row in plan["views"]]
                ((ids, row),), _ = relief_options(scene, 1, cameras, boxes, None)
                self.assertEqual(row["faceCount"], plan["evidence"]["sharedNativeFaces"])
                self.assertGreater(np.count_nonzero(signal[ids] >= .2 * signal.max()),
                                   np.count_nonzero(signal >= .2 * signal.max()) * .70)
                self.assertLess(np.mean(signal[ids] <= .01 * signal.max()), .01)

    def test_curved_annulus_preserves_its_interior(self):
        scene, az, el, _ = self.scene("ring")
        seed = scene.render(az, el, zoom=.75)[1]["view_id"]
        plan = plan_relief_views(scene, 1, seed, _BOX)
        self.assertEqual(plan["status"], "ready", plan)
        cameras = [list(row["camera"].values()) for row in plan["views"]]
        boxes = [row["box"] for row in plan["views"]]
        ((ids, _),), _ = relief_options(scene, 1, cameras, boxes, None)
        points = scene.v[scene.f[ids]].mean(axis=1)
        self.assertTrue((np.hypot(points[:, 0], points[:, 2]) > .23).all())

    def test_refuses_smooth_surface_open_step_and_opaque_foreground(self):
        for kind, blocked in (("smooth curve", False), ("crossing step", False), ("branch", True)):
            with self.subTest(kind=kind, blocked=blocked):
                scene, az, el, _ = self.scene(kind, blocked=blocked)
                seed = scene.render(az, el, zoom=.90)[1]["view_id"]
                plan = plan_relief_views(scene, 1, seed, _BOX)
                self.assertEqual(plan["status"], "undetermined", plan)
                self.assertFalse(plan["views"])

    def test_rejects_filtered_or_stale_view_and_raster_budget(self):
        scene, az, el, _ = self.scene("branch")
        visible = scene.render(az, el, zoom=.90)[1]["view_id"]
        filtered = scene.render(az, el, zoom=.90, only=[1])[1]["view_id"]
        with self.assertRaisesRegex(ValueError, "without filters"):
            plan_relief_views(scene, 1, filtered, _BOX)
        with patch("cym_relief_cameras._detail_samples", side_effect=ValueError("Raster budget")):
            self.assertEqual(plan_relief_views(scene, 1, visible, _BOX)["reason"], "seed_raster_budget")
        scene.modify("rename", names={"Renamed support": 1})
        with self.assertRaisesRegex(ValueError, "Choose current"):
            plan_relief_views(scene, 1, visible, _BOX)


if __name__ == "__main__":
    unittest.main()
