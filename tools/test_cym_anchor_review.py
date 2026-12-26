"""End-to-end checks for read-only native picks on cluttered references."""

import asyncio
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from cym_anchor_review import review_pose
from cym_scene import Scene
from cym_mcp import create_server
from test_cym_reference_landmarks import _fixture


class PoseReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.photo = root / "photo.png"
        self.mesh = root / "model.json"
        v, f, *_ = _fixture()
        # This camera looks down onto the ledges. Orient box triangles outwards.
        self.mesh.write_text(
            json.dumps(dict(vertices=v.tolist(), faces=f[:, ::-1].tolist(), labels=[3] * len(f)))
        )
        self.scene = Scene(self.mesh, [self.photo])
        _, meta = self.scene.render(0, 90)
        self.view = meta["view_id"]
        ids = self.scene.views.label_raster(self.view)[0]
        self.image = Image.fromarray(np.where(ids >= 12, 45, 214).astype(np.uint8))
        self.image.save(self.photo)
        points = [
            (170, 185),
            (183, 293),
            (175, 450),
            (251, 564),
            (374, 212),
            (375, 377),
            (457, 300),
            (535, 481),
            (562, 591),
            (619, 214),
            (622, 402),
            (340, 568),
        ]
        self.matches = [(*xy, *xy) for xy in points]

    def review(self, matches):
        report, images = review_pose(self.scene, 0, self.view, matches)
        self.assertEqual(len(images), 3 if report.get("colorStatus") == "observations" else 2)
        json.dumps(report, allow_nan=False)
        self.assertEqual(self.scene.revision, 0)
        np.testing.assert_array_equal(self.scene.regions.labels, 3)
        return report

    def test_depth_features_on_opaque_photo_support_the_pose_without_silhouette(self):
        result = self.review(self.matches)
        self.assertEqual(result["status"], "supported")
        self.assertEqual(result["projection"], "orthographic")
        self.assertEqual(result["colorStatus"], "observations")
        self.assertGreater(result["supportedPixels"], 0)
        self.assertEqual(result["labels"], [3] * 12)
        self.assertLess(result["rmsePx"], 0.01)

    def test_perfect_registration_alone_does_not_certify_blank_or_shifted_photo(self):
        for photo in (
            Image.new("L", self.image.size, 128),
            Image.fromarray(np.roll(np.asarray(self.image), (43, 80), axis=(0, 1))),
        ):
            photo.save(self.photo)
            result = self.review(self.matches)
            self.assertEqual(result["reason"], "insufficient_inner_edges")
            self.assertNotIn("camera", result)

    def test_reversed_native_winding_never_exposes_a_camera(self):
        raw = json.loads(self.mesh.read_text())
        raw["faces"] = [f[::-1] for f in raw["faces"]]
        self.mesh.write_text(json.dumps(raw))
        self.scene = Scene(self.mesh, [self.photo])
        self.view = self.scene.render(0, 90)[1]["view_id"]
        result = self.review(self.matches)
        self.assertNotIn("camera", result)
        self.assertEqual(result["reason"], "unverified_native_landmarks")
        self.assertEqual(len(result["failedOneBased"]), 12)

    def test_incorrect_picks_are_identified_and_never_snapped_to_arbitrary_surfaces(self):
        bad = self.matches.copy()
        bad[5] = (200, 300, 1, 1)
        result = self.review(bad)
        self.assertEqual(result["missesOneBased"], [6])
        self.assertEqual(result["status"], "abstain")
        for rows in ([], bad[:5], bad + bad, [(0, 0, 2.5, 4)] * 6, [(10, 769, 1, 1)] * 6):
            with self.assertRaises(ValueError):
                self.review(rows)

    def test_no_camera_for_filtered_or_stale_frames(self):
        view = self.scene.render(0, 90, only=[3])[1]["view_id"]
        with self.assertRaisesRegex(ValueError, "current"):
            review_pose(self.scene, 0, view)
        self.scene.modify("shells")
        with self.assertRaisesRegex(ValueError, "current"):
            review_pose(self.scene, 0, self.view)

    def test_grid_and_pairs_have_same_dimensions_through_read_only_mcp(self):
        self.image.resize((1000, 750)).save(self.photo)

        async def check():
            for organize in (True, False):
                server = create_server(self.scene, organize_only=organize)
                tool = next(t for t in await server.list_tools() if t.name == "review_reference_pose")
                self.assertTrue(tool.annotations.readOnlyHint)
                values = await server.call_tool(tool.name, dict(index=0, view_id=self.view))
                data = json.loads(values[0].text)
                self.assertEqual(data["photoSize"], [768, 576])
                self.assertEqual(data["modelSize"], [768, 768])
                self.assertEqual([v.mimeType for v in values[1:]], ["image/jpeg"] * 2)
            no_photo = create_server(Scene(self.mesh))
            self.assertNotIn("review_reference_pose", {t.name for t in await no_photo.list_tools()})

        asyncio.run(check())
        _, (photo, model) = review_pose(self.scene, 0, self.view)
        self.assertEqual(Image.open(BytesIO(photo)).size, (768, 576))
        self.assertEqual(Image.open(BytesIO(model)).size, (768, 768))


if __name__ == "__main__":
    unittest.main()
