"""Fascia evidence shares the existing panel protocol and native numbering."""

import json
import unittest
from base64 import b64encode
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_panel_review import (
    _generate,
    _options,
    _overlay,
    accept_panels,
    inspect_panels,
    panel_summary,
    verify_edit,
    verify_review,
)
from cym_scene import Scene
from test_cym_fascia_geometry import _lens
from test_cym_panel_review import panels


def _option(indices, parent=1):
    return np.array(indices, dtype=np.uint32), {
        "parent": parent,
        "method": "crease_island",
        "family": "component",
        "normalWorld": [0, 0, 1],
        "areaFraction": 0.25,
    }


def _fascia(indices, number, opposite=None):
    ids, facts = _option(indices)
    faces = {
        **facts,
        "id": number,
        "method": "recessed_fascia" if opposite is None else "paired_rim_skin",
        "geometryEvidence": {"testSignal": 0.9},
        "suggestedViews": [[0, 40, 1, [0, 0, 0]], [0, 80, 1, [0, 0, 0]]],
    }
    if opposite is not None:
        faces.update(family="opposed_skin:1:fixture", oppositeId=opposite)
    return ids, faces


class FasciaPanelTests(unittest.TestCase):
    def _mesh(self, vertices, faces, labels, name="Surface"):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "mesh.json"
        path.write_text(json.dumps({"vertices": vertices, "faces": faces, "labels": labels}))
        scene = Scene(path)
        scene.names = {labels[0]: name}
        return path, scene

    def test_clipped_global_rows_keep_scoped_ids_and_do_not_emit_half_a_pair(self):
        legacy = [_option([0, 1]), _option([2, 3]), _option([4, 5])]
        global_prefix = [legacy[0], _option([12, 13], 2), _option([22, 23], 3)]
        matches = [_fascia([6, 7], 1, 2), _fascia([8, 9], 2, 1), _fascia([4, 5], 3)]

        def old(v, f, l, *, parent, named):
            if parent is None:
                return global_prefix, {"candidatesBeforeCap": 5}
            self.assertEqual(parent, 1)
            return legacy, {"candidatesBeforeCap": 3}

        overlays = {"status": "ok"}
        labels = np.repeat([1, 2, 3], 10)

        def generate(parent):
            return _generate(None, None, labels, parent=parent, named=[1, 2, 3])

        with (
            patch("cym_panel_geometry.propose_panel_candidates", side_effect=old),
            patch("cym_fascia_geometry.propose_fascia_candidates", return_value=(matches, overlays)),
        ):
            scope, _ = generate(1)
            with patch("cym_panel_geometry.MAX_PROPOSALS_PER_PLATE", 4):
                whole, diagnostics = generate(None)
            with patch("cym_panel_geometry.MAX_PROPOSALS_PER_PLATE", 1):
                clipped, _ = generate(None)
        scoped = {row["id"]: row for _, row in scope}
        self.assertEqual(list(scoped), [1, 2, 3, 4, 5])
        self.assertEqual(scoped[3]["method"], "crease_island")
        self.assertEqual(scoped[3]["family"], "component")
        self.assertFalse(scoped[3]["fasciaNew"])
        self.assertEqual(scoped[3]["fasciaMethod"], "recessed_fascia")
        self.assertEqual(scoped[4]["oppositeId"], 5)
        self.assertEqual(scoped[5]["oppositeId"], 4)
        self.assertTrue(scoped[4]["fasciaNew"])
        self.assertEqual([row["id"] for _, row in whole], [4, 5, 3, 1])
        self.assertEqual([row["id"] for _, row in clipped], [3])
        self.assertEqual(diagnostics["fasciaScopedLookups"], 1)
        self.assertTrue(all(row == scoped[row["id"]] for _, row in whole))
        self.assertTrue(all("id" not in facts and "fasciaMethod" not in facts for _, facts in legacy))

    def test_reused_pair_side_and_overlapping_legacy_alternative(self):
        from types import SimpleNamespace

        legacy = [_option([0, 1]), _option([1, 2])]
        matches = [_fascia([0, 1], 1, 2), _fascia([4, 5], 2, 1)]
        labels = np.ones(8, dtype=np.uint32)
        with (
            patch("cym_panel_geometry.propose_panel_candidates", return_value=(legacy, {})),
            patch("cym_fascia_geometry.propose_fascia_candidates", return_value=(matches, {"status": "ok"})),
        ):
            rows, _ = _generate(None, None, labels, parent=1, named=[1])
        self.assertEqual([(r["id"], r.get("oppositeId")) for _, r in rows], [(1, 3), (2, None), (3, 1)])
        scene = SimpleNamespace(regions=SimpleNamespace(labels=labels))
        with self.assertRaisesRegex(ValueError, "Alternatives overlap"):
            _overlay(scene, 1, [1, 2], rows)
        with self.assertRaisesRegex(ValueError, "opposite fascia sides separately"):
            _overlay(scene, 1, [1, 3], rows)
        overlay, selected = _overlay(scene, 1, None, rows)
        self.assertEqual([r["id"] for r in selected], [1])
        self.assertEqual(np.count_nonzero(overlay == 1), 6)

    def test_synthetic_lens_requires_independent_visible_review_and_exact_replay(self):
        v, f, labels = _lens()
        path, scene = self._mesh(v.tolist(), f.tolist(), labels.tolist())
        whole = panel_summary(scene)["parents"][0]["candidates"]
        local = panel_summary(scene, 7)["parents"][0]["candidates"]
        skins = [row for row in local if row.get("fasciaMethod") == "paired_rim_skin"]
        self.assertEqual(len(skins), 2)
        self.assertEqual([row["id"] for row in skins], [row["id"] for row in whole if "oppositeId" in row])
        first, second = skins
        camera_arguments = {
            scene.render(**camera)[1]["view_id"]: camera for camera in first["suggestedViews"]
        }
        ids = list(camera_arguments)
        with self.assertRaisesRegex(ValueError, "opposite fascia sides separately"):
            inspect_panels(scene, 7, ids, [first["id"], second["id"]])

        choices = _options(scene, 7)[0][7]
        expected = next(native for native, facts in choices if facts["id"] == first["id"])
        report, images = inspect_panels(scene, 7, ids, [first["id"]])
        self.assertTrue(report["candidates"][0]["ready"])
        views = {i: (0, np.asarray(scene.frames[i]["camera"]["toward_camera"])) for i in ids}
        args = {"label": 7, "view_ids": ids, "candidates": [first["id"]]}
        result = {"content": [{"type": "image", "data": b64encode(im).decode()} for im in images]}
        receipt = verify_review(views, args, report, result, camera_arguments=camera_arguments)
        with self.assertRaisesRegex(ValueError, "Missing exact review cameras"):
            verify_review(views, args, report, result)
        forged = deepcopy(report)
        forged["candidates"][0]["fasciaEvidence"]["projectedOverlap"] = 0.75
        with self.assertRaisesRegex(ValueError, "different fascia geometry evidence"):
            verify_review(views, args, forged, result, camera_arguments=camera_arguments)
        bad_cameras = deepcopy(camera_arguments)
        bad_cameras[ids[0]]["zoom"] += 0.1
        with self.assertRaisesRegex(ValueError, "different camera settings"):
            verify_review(views, args, report, result, camera_arguments=bad_cameras)

        edit = {"proposal": report["proposal"], "names": {"Outer skin": first["id"]}}
        change = accept_panels(scene, **edit)
        params = verify_edit(receipt, edit, change)["parameters"]
        self.assertEqual(params["fascia_digest"], report["fasciaSha256"])
        replay = Scene(path)
        replay.names = {7: "Surface"}
        self.assertEqual(np.count_nonzero(scene.regions.labels == 7), len(f) // 2)
        np.testing.assert_array_equal(np.flatnonzero(scene.regions.labels == 8), expected)
        for key in ("different", None):
            with self.assertRaises(ValueError):
                replay.modify("panel_cuts", **{**params, "fascia_digest": key})
        replay.modify("panel_cuts", **params)
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        self.assertEqual(change["changedFaces"], len(expected))

    def test_archived_legacy_proposal_still_replays_when_both_ids_are_enriched(self):
        vertices = [[x, y, 0] for y in (-1, 1) for x in range(4)]
        faces = [p for i in range(3) for p in ([i, i + 1, i + 4], [i + 1, i + 5, i + 4])]
        path, scene = self._mesh(vertices, faces, [1] * 6)
        ids = [scene.render(17, el)[1]["view_id"] for el in (45, 90)]
        with patch("cym_panel_review._generate", side_effect=panels):
            report, _ = inspect_panels(scene, 1, ids, [1, 2])
            accept_panels(scene, report["proposal"], {"Old left": 1, "Old right": 2})
        params = scene.steps[-1]["parameters"]
        self.assertNotIn("fascia_digest", params)
        replay = Scene(path)
        replay.names = {1: "Surface"}
        matches = [_fascia([0, 1], 1, 2), _fascia([4, 5], 2, 1)]
        with (
            patch("cym_panel_geometry.propose_panel_candidates", side_effect=panels),
            patch("cym_fascia_geometry.propose_fascia_candidates", return_value=(matches, {"status": "ok"})),
        ):
            replay.modify("panel_cuts", **params)
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
