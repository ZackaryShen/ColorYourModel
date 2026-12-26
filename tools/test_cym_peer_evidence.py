import base64
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from cym_peer import Inspection
from cym_peer_evidence import verify_peer_evidence
from cym_scene import Scene
from test_cym_regions import cube


def _scene(root, details):
    v, f = cube()
    vertices = np.concatenate([(v - 0.5) * scale + center for center, scale, _, _ in details])
    faces = np.concatenate([f + index * len(v) for index in range(len(details))])
    labels = np.ones(len(faces), dtype=np.uint32)
    current = np.repeat([p[2] for p in details], len(f))
    alternative = np.repeat([p[3] for p in details], len(f))
    model = root / "mesh.json"
    model.write_text(
        json.dumps({"vertices": vertices.tolist(), "faces": faces.tolist(), "labels": labels.tolist()})
    )
    fingerprint = Scene(model).fingerprint
    prior, peer = root / "prior.json", root / "peer.json"
    prior.write_text(
        json.dumps(
            {
                "meshSha256": fingerprint,
                "labels": current.tolist(),
                "names": {int(key): f"Parent {key}" for key in np.unique(current)},
            }
        )
    )
    peer.write_text(
        json.dumps(
            {
                "meshSha256": fingerprint,
                "labels": alternative.tolist(),
                "names": {int(key): f"Detail {key}" for key in np.unique(alternative)},
            }
        )
    )

    def new():
        return Scene(model, prior=prior, peer=peer)

    return new


class StrictPeerEvidenceTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    @staticmethod
    def see(scene, review, angle, **options):
        _, frame = scene.render(angle, 10, mode="named", **options)
        return review.inspect(frame["view_id"], [1], [41])[0]

    def test_hidden_component_cannot_ride_along_an_exposed_component_or_filtered_frame(self):
        new = _scene(
            self.root,
            (
                ((0, 0, 0), 4.0, 3, 43),
                ((0, 0, 0), 0.5, 1, 41),
                ((3, 0, 0), 0.6, 1, 41),
                ((-3, 0, 0), 0.5, 1, 42),
            ),
        )
        scene = new()
        review = Inspection(scene, strict=True)
        self.see(scene, review, 0)
        result = self.see(scene, review, 45)
        self.assertFalse(result["ready"])
        self.assertEqual(result["componentCount"], 2)
        self.assertEqual(result["pendingComponents"], 1)
        self.assertEqual(result["needsAnotherView"][0]["visiblePixels"], 0)
        hidden = self.see(scene, review, 0, hide=[3])
        self.assertFalse(hidden["viewCountsAsEvidence"])
        self.assertGreater(hidden["needsAnotherView"][0]["visiblePixels"], 8)
        self.assertFalse(self.see(scene, review, 45, only=[1])["ready"])
        with self.assertRaisesRegex(ValueError, "two current unfiltered views"):
            review.apply([1], [41], "Cap")

        legacy_scene = new()
        legacy = Inspection(legacy_scene)
        self.see(legacy_scene, legacy, 0)
        self.assertTrue(self.see(legacy_scene, legacy, 45)["ready"])
        self.assertEqual(legacy.apply([1], [41], "Cap")["changedFaces"], 24)

    def test_separate_closeups_can_confirm_two_tiny_components_and_edit_is_revision_bound(self):
        new = _scene(
            self.root,
            (
                ((0, 0, 0), 6.0, 3, 43),
                ((6, 0, 0), 0.028, 1, 41),
                ((-6, 0, 0), 0.029, 1, 41),
                ((0, -6, 0), 1.5, 1, 42),
            ),
        )
        scene = new()
        review = Inspection(scene, strict=True)
        self.see(scene, review, 0)
        self.assertFalse(self.see(scene, review, 45)["ready"])
        seed = self.see(scene, review, 0, zoom=28, focus=(6, 0, 0))
        self.assertGreater(seed["visibleFaces"], 0)
        self.assertFalse(self.see(scene, review, 45, zoom=28, focus=(6, 0, 0))["ready"])
        self.assertFalse(self.see(scene, review, 0, zoom=28, focus=(-6, 0, 0))["ready"])
        self.assertTrue(self.see(scene, review, 45, zoom=28, focus=(-6, 0, 0))["ready"])
        with self.assertRaisesRegex(ValueError, "new name"):
            review.apply([1], [41], "Parent 3")
        self.assertEqual(review.apply([1], [41], "Caps")["changedFaces"], 24)
        scene.modify("undo")
        with self.assertRaisesRegex(ValueError, "two current unfiltered views"):
            review.apply([1], [41], "Caps")

    def test_parent_remainder_cannot_be_only_degenerate_faces(self):
        new = _scene(
            self.root,
            (
                ((0, 0, 0), 1.5, 1, 41),
                ((3, 0, 0), 0.0, 1, 42),
            ),
        )
        scene = new()
        with self.assertRaisesRegex(ValueError, "must retain positive-area faces"):
            self.see(scene, Inspection(scene, strict=True), 0)

    def test_small_parent_remainder_is_reported_per_parent_without_an_area_gate(self):
        new = _scene(
            self.root,
            (
                ((-2, 0, 0), 2.0, 1, 41),
                ((-4, 0, 0), 0.1, 1, 42),
                ((2, 0, 0), 1.0, 3, 41),
                ((4, 0, 0), 0.5, 3, 42),
            ),
        )
        scene = new()
        review = Inspection(scene, strict=True)
        _, frame = scene.render(45, 10, mode="named")
        result, _ = review.inspect(frame["view_id"], [1, 3], [41])
        first, other = result["parentRemainders"]
        self.assertEqual([first["parent"], other["parent"]], [1, 3])
        self.assertAlmostEqual(first["remainderFraction"], 0.1**2 / (2.0**2 + 0.1**2), places=6)
        self.assertAlmostEqual(other["remainderFraction"], 0.2, places=6)
        self.assertEqual(first["remainderFaceCount"], 12)
        for row in (first, other):
            self.assertAlmostEqual(row["parentFraction"] + row["remainderFraction"], 1.0)
        self.assertFalse(self.see(scene, review, 0)["ready"])
        self.assertTrue(self.see(scene, review, 45)["ready"])
        self.assertEqual(review.apply([1], [41], "Detail")["changedFaces"], 12)

    def transcript(self, *, edit=True, final=(0, 60)):
        new = _scene(
            self.root,
            (
                ((0, 0, 0), 1.5, 1, 41),
                ((3, 0, 0), 0.6, 1, 42),
                ((-3, 0, 0), 0.6, 3, 43),
            ),
        )
        scene = new()
        review = Inspection(scene, strict=True)
        events = []

        def record(tool, args, data, image=None):
            blocks = [{"type": "text", "text": json.dumps(data)}]
            if image:
                blocks.append({"type": "image", "data": base64.b64encode(image).decode()})
            events.append(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "mcp_tool_call",
                        "tool": tool,
                        "server": "cym",
                        "arguments": args,
                        "status": "completed",
                        "result": {"content": blocks},
                    },
                }
            )

        def rotate(angle, **options):
            args = dict(azimuth=angle, elevation=10, mode="named", **options)
            image, meta = scene.render(**args)
            record("rotate_model", args, meta, image)
            return meta

        if edit:
            for angle in (0, 45):
                view = rotate(angle)
                data, image = review.inspect(view["view_id"], [1], [41])
                record(
                    "inspect_peer",
                    {"view_id": view["view_id"], "parents": ["1"], "alternatives": ["41"]},
                    data,
                    image,
                )
            result = review.apply([1], [41], "Cap")
            record("use_intersection", {"parents": ["1"], "alternatives": ["41"], "name": "Cap"}, result)
        for angle in final:
            rotate(angle)
        preview = {"revision": scene.revision, "steps": scene.steps, "labels": scene.regions.labels.tolist()}
        return new, events, preview

    def replay(self, scene, events, preview):
        file = self.root / "events.jsonl"
        file.write_text("".join(json.dumps(event) + "\n" for event in events))
        calls = [{k: row["item"][k] for k in ("server", "tool", "arguments", "status")} for row in events]
        verify_peer_evidence(scene, self.root, {"calls": calls}, preview)

    def test_real_views_replay_and_legend_or_changed_camera_cannot_authorize(self):
        new, rows, preview = self.transcript()
        replay = new()
        self.replay(replay, rows, preview)
        self.assertEqual(replay.revision, 1)
        self.assertEqual(replay.regions.labels.tolist(), preview["labels"])
        incomplete = [row for row in rows if row["item"]["tool"] != "inspect_peer"]
        with self.assertRaisesRegex(ValueError, "two current unfiltered views"):
            self.replay(new(), incomplete, preview)
        rows[0]["item"]["arguments"]["azimuth"] += 10
        with self.assertRaisesRegex(ValueError, "camera differs"):
            self.replay(new(), rows, preview)

    def test_final_named_views_required_even_without_edit(self):
        new, rows, preview = self.transcript(edit=False, final=(0, 180))
        self.replay(new(), rows, preview)
        with self.assertRaisesRegex(ValueError, "two full unfiltered named views"):
            self.replay(new(), rows[:1], preview)
        rows[1]["item"]["arguments"]["zoom"] = 1.1
        with self.assertRaisesRegex(ValueError, "two full unfiltered named views"):
            self.replay(new(), rows, preview)

    def test_pre_edit_views_cannot_certify_final_revision(self):
        new, rows, preview = self.transcript(final=(15,))
        with self.assertRaisesRegex(ValueError, "final revision"):
            self.replay(new(), rows, preview)
