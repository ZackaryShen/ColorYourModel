"""Audit exact native ordered-row selection, numbering, replay and undo."""

import asyncio
import json
import unittest
from base64 import b64encode
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_character_evidence import audit_events
from cym_interlock import propose_interlock_evidence
from cym_mcp import create_server
from mcp.server.fastmcp.exceptions import ToolError
from cym_piece_row_review import (
    _add_array_rows,
    _add_periodic_rows,
    _row_interlock,
    accept_piece_row,
    inspect_piece_rows,
    partition_piece_row,
    verify_edit,
    verify_review,
)
from cym_piece_rows import propose_piece_rows
from cym_receipts import VERSION
from cym_row_context import row_context
from cym_scene import Scene, mesh_fingerprint
from test_cym_circular_pieces import _combine, _orbit
from test_cym_control_bank import _scene as _control_bank_scene
from test_cym_interlock import _torus
from test_cym_irregular_controls import _CADENCE
from test_cym_irregular_controls import _row as _periodic_row
from test_cym_piece_rows import _box, _join
from test_cym_radial_arms import _brace_fixture
from test_cym_staggered_pieces import _controls


def piece_row_fixture(path, *, count=12, remainder=False, circle=False, periodic=False):
    """Write a native prior for independent row and MCP integration tests."""
    path = Path(path)
    positions = [(n - (count - 1) / 2) * 1.0 for n in range(count)]
    parts = [(*_box([position, 0.0, 0.0], [0.28, 1.35, 0.25]), 7) for position in positions]
    if remainder:
        parts.append((*_box([0.0, 9.0, 0.0], [3.0, 2.0, 0.75]), 7))
    vertices, faces, labels = _join(parts)
    names = {"7": "Series"}
    if circle:
        cv, cf, cl = _orbit()
        circle_part = cv + [0.0, 0.0, 8.0], cf, np.full_like(cl, 8)
        vertices, faces, labels = _combine((vertices, faces, labels), circle_part)
        names["8"] = "Orbit"
    if periodic:
        pv, pf, pl = _periodic_row(np.tile(_CADENCE, 3))
        periodic_part = pv + [0.0, 8.0, 0.0], pf, np.full_like(pl, 9)
        vertices, faces, labels = _combine((vertices, faces, labels), periodic_part)
        names["9"] = "Periodic controls"
    vertices = vertices.astype("<f4")
    faces = faces.astype("<u4")
    base = np.ones(len(faces), dtype="<u4")
    mesh, prior = path / "mesh.json", path / "prior.json"
    mesh.write_text(
        json.dumps({"vertices": vertices.tolist(), "faces": faces.tolist(), "labels": base.tolist()}),
        encoding="utf-8",
    )
    prior.write_text(
        json.dumps(
            {
                "meshSha256": mesh_fingerprint(vertices, faces, base),
                "labels": labels.tolist(),
                "names": names,
            }
        ),
        encoding="utf-8",
    )
    return mesh, prior


class PieceRowReviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.mesh, self.prior = piece_row_fixture(directory.name)
        self.directory = Path(directory.name)
        self.scene = self.fresh()

    def fresh(self):
        return Scene(self.mesh, prior=self.prior)

    def read(self, scene=None):
        scene = scene if scene is not None else self.scene
        report, images = inspect_piece_rows(scene, 7)
        self.assertFalse(images)
        self.assertEqual(len(report["rows"]), 1)
        return report["rows"][0]

    def inspect(self, scene=None, cameras=None):
        scene = scene if scene is not None else self.scene
        row = self.read(scene)
        cameras = row["cameras"] if cameras is None else cameras
        self.assertEqual(len(cameras), 2)
        views = [
            scene.render(
                cam["azimuth"], cam["elevation"], focus=cam["focus"], zoom=cam["zoom"], mode="labels"
            )[1]["view_id"]
            for cam in cameras
        ]
        report, jpegs = inspect_piece_rows(scene, 7, row["rowId"], views)
        observed = {
            key: (scene.revision, np.array(scene.frames[key]["camera"]["toward_camera"])) for key in views
        }
        return report, jpegs, observed

    def test_single_row_camera_search_is_read_only_and_cannot_replace_visible_review(self):
        scene = self.scene
        server = create_server(scene)
        row = self.read()
        call = {"label": 7, "row": row["rowId"]}
        blocks = asyncio.run(server.call_tool("plan_piece_row_views", call))
        plan = json.loads(blocks[0].text)
        self.assertEqual(plan["revision"], 0)
        self.assertEqual(plan["rowId"], row["rowId"])
        self.assertEqual(plan["cameras"], row["cameras"])
        self.assertEqual(plan["cameraEvidence"]["status"], "verified")
        self.assertNotIn("proposal", plan)
        self.assertFalse(scene.frames)
        self.assertFalse(scene.steps)
        with self.assertRaises(ValueError):
            accept_piece_row(scene, row["rowId"], "Bar")
        check, _, _ = self.inspect(cameras=plan["cameras"])
        accept_piece_row(scene, check["proposal"], "Bar")
        with self.assertRaisesRegex(ToolError, "stale"):
            asyncio.run(server.call_tool("plan_piece_row_views", call))

    def test_suggested_camera_with_tiny_negative_elevation_replays(self):
        rows, diagnostics = propose_piece_rows(
            self.scene.v, self.scene.f, self.scene.regions.labels, parent=7
        )
        rows[0]["cameraHints"] = [
            {"azimuth": az, "elevation": el, "zoom": 1.0, "focus": [0.0, 0.0, 0.0]}
            for az, el in ((0.0, -8.5e-15), (42.0, 0.0))
        ]
        self.assertEqual(rows[0]["cameraHints"][0]["elevation"] % 360.0, 360.0)
        with patch("cym_piece_row_review.propose_piece_rows", return_value=(rows, diagnostics)):
            row = self.read()
        self.assertEqual(row["cameras"][0]["elevation"], 0.0)
        self.assertEqual(row["cameras"][0]["zoom"], 1.0)
        # Also cover a manually requested camera, bypassing hint normalization.
        report, _, _ = self.inspect(cameras=rows[0]["cameraHints"])
        self.assertTrue(report["ready"])
        from cym_review_views import _camera_values, _verify_recorded_cameras

        _verify_recorded_cameras(
            ["view"], [[0.0, 0.0, 1.0, [0.0, 0.0, 0.0]]], {"view": rows[0]["cameraHints"][0]}
        )
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            _camera_values([0, 360, 1, None])
        report, images, _ = self.inspect(cameras=row["cameras"])
        self.assertTrue(report["ready"])
        self.assertEqual(len(images), 2)

    def test_row_menu_widens_expensive_camera_without_advertising_stale_evidence(self):
        rows, diagnostics = propose_piece_rows(
            self.scene.v, self.scene.f, self.scene.regions.labels, parent=7
        )
        rows[0]["cameraHints"] = [
            {"azimuth": az, "elevation": 0.0, "zoom": 2.0, "focus": [0.0, 0.0, 0.0]} for az in (0.0, 42.0)
        ]
        with patch("cym_piece_row_review.propose_piece_rows", return_value=(rows, diagnostics)):
            with patch(
                "cym_local_surfaces._raster_faces",
                side_effect=[None, None, np.array([0]), None, None, np.array([0])],
            ):
                row = self.read()
            self.assertEqual(row["cameraEvidence"], {"status": "budget_reframed"})
            self.assertEqual(row["cameras"], [dict(cam, zoom=1.0) for cam in rows[0]["cameraHints"]])
            with patch("cym_local_surfaces._raster_faces", return_value=None):
                unreviewable = self.read()
            self.assertFalse(unreviewable["cameras"])
            self.assertEqual(unreviewable["cameraEvidence"], {"status": "camera_budget"})
        self.assertEqual(rows[0]["cameraHints"][0]["zoom"], 2.0)
        report, _, _ = self.inspect(cameras=row["cameras"])
        self.assertTrue(report["ready"])

    def test_full_row_keeps_one_original_piece_and_numbers_the_other_eleven(self):
        report, images, observed = self.inspect()
        self.assertTrue(report["ready"])
        self.assertEqual(len(images), 2)
        self.assertFalse(report["hasRemainder"])
        self.assertEqual(len(report["pieces"]), 12)
        accept = {"proposal": report["proposal"], "prefix": "Rail"}
        answer = accept_piece_row(self.scene, **accept)
        self.assertEqual(answer["keptPiece"], report["pieces"][-1]["pieceId"])
        self.assertEqual(len(answer["splits"]), 12)
        self.assertEqual(answer["changedFaces"], 11 * 12)
        self.assertEqual(self.scene.names[7], "Series")
        self.assertEqual(answer["splits"][-1]["name"], "Series")
        self.assertEqual(np.count_nonzero(self.scene.regions.labels == 7), 12)
        self.assertEqual(set(self.scene.names.values()), {"Series", *(f"Rail {i}" for i in range(1, 12))})
        replay = self.fresh()
        step = self.scene.steps[-1]
        with patch("cym_piece_row_review.propose_irregular_controls") as periodic:
            replay.modify(step["operation"], **step["parameters"])
        periodic.assert_not_called()
        np.testing.assert_array_equal(self.scene.regions.labels, replay.regions.labels)
        self.assertEqual(self.scene.names, replay.names)
        review_args = {"label": 7, "row": report["rowId"], "view_ids": report["views"]}
        raw = {"content": [{"type": "image", "data": b64encode(body).decode()} for body in images]}
        receipt = verify_review(observed, review_args, report, raw)
        self.assertEqual(verify_edit(receipt, accept, answer), step)
        self.scene.modify("undo")
        self.assertEqual(self.scene.names, {7: "Series"})
        self.assertTrue(np.all(self.scene.regions.labels == 7))

    def test_matching_array_enriches_the_original_native_row_once(self):
        mask = np.arange(12, dtype=np.uint32)
        legacy = {"parent": 7, "members": [(mask, {"pieceId": 1})], "rowId": "original"}
        array = {
            **legacy,
            "rowId": "new",
            "arrangement": "staggered_array",
            "arrayId": "array-example",
            "lane": 2,
            "laneCenterWorld": [0, 1, 0],
            "arrayEvidence": {"lineCount": 3},
        }
        (merged,) = _add_array_rows([legacy], [array])
        self.assertEqual(merged["rowId"], "original")
        self.assertEqual(merged["arrayArrangement"], "staggered_array")
        self.assertEqual(merged["laneCenterWorld"], [0, 1, 0])
        self.assertNotIn("arrayEvidence", legacy)

    def test_periodic_menu_preserves_previous_rows_and_disjoint_choices(self):
        def make(row_id, parent, pieces):
            return {
                "rowId": row_id,
                "parent": parent,
                "members": [(np.array([i]), {"pieceId": i}) for i in pieces],
            }

        legacy = make("legacy", 7, range(1, 10))
        array = make("array", 8, range(1, 10))
        duplicate = make("duplicate", 7, reversed(range(1, 10)))
        competing = make("overlap", 8, range(2, 13))
        disjoint = make("other", 7, range(10, 20))
        other_parent = make("same ids but other parent", 9, range(1, 10))
        self.assertEqual(
            _add_periodic_rows([legacy, array], [duplicate, competing, disjoint, other_parent]),
            [legacy, array, disjoint, other_parent],
        )

    def test_periodic_catalog_falls_back_to_one_native_edit_and_replay(self):
        mesh, prior = piece_row_fixture(self.directory, periodic=True)
        scene = Scene(mesh, prior=prior)
        old_labels = scene.regions.labels.copy()
        menu, images = inspect_piece_rows(scene)
        self.assertFalse(images)
        ordinary, periodic = menu["rows"]
        self.assertEqual(ordinary["parent"], 7)
        self.assertEqual(periodic["parent"], 9)
        self.assertEqual(periodic["arrangement"], "periodic_pitches")
        self.assertEqual(periodic["periodicEvidence"]["completeCycles"], 3)
        self.assertEqual(menu["diagnostics"]["periodicPieces"]["rows"], 1)
        self.assertEqual(len(periodic["pieces"]), 16)
        self.assertEqual(periodic["remainderFaces"], 0)
        scoped, _ = inspect_piece_rows(scene, 9)
        self.assertEqual([item["rowId"] for item in scoped["rows"]], [periodic["rowId"]])
        cameras = {scene.render(**cam)[1]["view_id"]: cam for cam in periodic["cameras"]}
        args = {"label": 9, "row": periodic["rowId"], "view_ids": list(cameras)}
        from cym_irregular_controls import propose_irregular_controls

        with patch(
            "cym_piece_row_review.propose_irregular_controls", wraps=propose_irregular_controls
        ) as detector:
            report, images = inspect_piece_rows(scene, **args)
            detector.assert_called_once()
            self.assertEqual(detector.call_args.kwargs, {"parent": 9, "camera_hints": False})
        self.assertTrue(report["ready"])
        self.assertTrue(all(part["ready"] for part in report["pieces"]))
        observed = {
            key: (scene.revision, np.array(scene.frames[key]["camera"]["toward_camera"])) for key in cameras
        }
        raw = {"content": [{"type": "image", "data": b64encode(body).decode()} for body in images]}
        receipt = verify_review(observed, args, report, raw)
        edit = {"proposal": report["proposal"], "prefix": "Switch"}
        answer = accept_piece_row(scene, **edit)
        step = verify_edit(receipt, edit, answer)
        self.assertEqual(scene.steps, [step])
        self.assertEqual(answer["changedFaces"], 15 * 12)
        self.assertEqual(scene.names[9], "Periodic controls")
        self.assertNotIn("arrangement", step["parameters"])
        replay = Scene(mesh, prior=prior)
        replay.modify(step["operation"], **step["parameters"])
        self.assertEqual(replay.names, scene.names)
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        np.testing.assert_array_equal(scene.regions.labels[old_labels != 9], old_labels[old_labels != 9])

    def _control_bank_fixture(self):
        vertices, faces, labels = _control_bank_scene()
        mesh = self.directory / "control-bank.json"
        mesh.write_text(
            json.dumps({"vertices": vertices.tolist(), "faces": faces.tolist(), "labels": labels.tolist()})
        )

        def fresh():
            scene = Scene(mesh)
            scene.names = {int(i): f"Part {i}" for i in np.unique(labels)}
            return scene

        return fresh, labels

    def test_radial_surface_sections_require_two_unfiltered_views_and_replay_exactly(self):
        vertices, faces, labels, arms = _brace_fixture(7, lift=0.17)
        source = self.directory / "radial.json"
        source.write_text(
            json.dumps({"vertices": vertices.tolist(), "faces": faces.tolist(), "labels": labels.tolist()})
        )

        def fresh():
            scene = Scene(source)
            scene.names = {7: "Frame", 8: "Hub"}
            return scene

        scene = fresh()
        menu, _ = inspect_piece_rows(scene)
        (row,) = [item for item in menu["rows"] if item["arrangement"] == "radial_arms"]
        self.assertTrue(row["rowId"].startswith("radial-"))
        self.assertEqual(row["radialArmEvidence"]["proximalFoldEdges"], 7)
        self.assertEqual(row["remainderFaces"], 0)
        self.assertEqual(menu["diagnostics"]["radialArms"]["rows"], 1)
        first, second = row["cameras"]
        a = scene.render(**first)[1]["view_id"]
        filtered = scene.render(**second, only=[7])[1]["view_id"]
        for views in ([a], [a, filtered]):
            with self.assertRaises(ValueError):
                inspect_piece_rows(scene, 7, row["rowId"], views)
        with patch(
            "cym_piece_row_review._pieces", side_effect=AssertionError("The original arms are connected")
        ):
            receipt = self._check_row(scene, row)
            self.assertEqual(receipt["arrangement"], "radial_arms")
            self.assertEqual(len(receipt["pieces"]), 7)
            args = {"proposal": receipt["proposal"], "prefix": "Arm"}
            edited = accept_piece_row(scene, **args)
            step = verify_edit(receipt, args, edited)
            self.assertEqual(step, scene.steps[-1])
            self.assertNotIn("arrangement", step["parameters"])
            self.assertEqual(edited["changedFaces"], sum(map(len, arms)) - len(arms[-1]))
            replay = fresh()
            replay.modify(step["operation"], **step["parameters"])
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        np.testing.assert_array_equal(replay.f, faces)
        self.assertEqual(replay.names, scene.names)
        selections = [
            tuple(np.flatnonzero(replay.regions.labels == label)) for label in replay.names if label != 8
        ]
        self.assertEqual(set(selections), set(map(tuple, arms)))
        scene.modify("undo")
        np.testing.assert_array_equal(scene.regions.labels, labels)

    def _check_row(self, scene, row):
        cameras = {scene.render(**camera)[1]["view_id"]: camera for camera in row["cameras"]}
        args = {"label": row["parent"], "row": row["rowId"], "view_ids": list(cameras)}
        report, images = inspect_piece_rows(scene, **args)
        self.assertTrue(report["ready"], report["pieces"])
        raw = {"content": [{"type": "image", "data": b64encode(body).decode()} for body in images]}
        observed = {
            key: (scene.revision, np.array(scene.frames[key]["camera"]["toward_camera"])) for key in cameras
        }
        return verify_review(observed, args, report, raw, camera_arguments=cameras)

    def test_two_control_caps_review_before_array_and_both_edits_replay(self):
        fresh, labels = self._control_bank_fixture()
        scene = fresh()
        menu, _ = inspect_piece_rows(scene)
        groups = [row for row in menu["rows"] if row["arrangement"] == "control_bank"]
        lanes = [row for row in menu["rows"] if row.get("arrayArrangement") == "staggered_array"]
        self.assertEqual({row["parent"] for row in groups}, {3, 4})
        self.assertEqual([row["arrangement"] for row in menu["rows"] if row["parent"] == 2], ["line"])
        self.assertEqual(len(lanes), 4)
        first_lane = menu["rows"].index(lanes[0])
        self.assertTrue(all(menu["rows"].index(row) < first_lane for row in groups))
        self.assertEqual(set(lanes[0]["dependentControlRows"]), {row["rowId"] for row in groups})
        shift = next(row for row in groups if row["parent"] == 3)
        self.assertEqual(len(shift["pieces"]), 2)
        self.assertEqual(shift["controlBankEvidence"]["bankParent"], 1)
        scoped, _ = inspect_piece_rows(scene, 3)
        self.assertEqual(scoped["rows"][0]["rowId"], shift["rowId"])
        self.assertEqual(menu["diagnostics"]["controlBank"]["groups"], 3)
        receipt = self._check_row(scene, shift)
        self.assertEqual(receipt["arrangement"], "control_bank")
        split = {"proposal": receipt["proposal"], "prefix": "Wide control"}
        answer = accept_piece_row(scene, **split)
        self.assertEqual(answer["changedFaces"], 12)
        step = verify_edit(receipt, split, answer)
        self.assertEqual(step, scene.steps[0])
        self.assertNotIn("arrangement", step["parameters"])
        after, _ = inspect_piece_rows(scene)
        arrows = next(row for row in groups if row["parent"] == 4)
        self.assertTrue(any(item["rowId"] == arrows["rowId"] for item in after["rows"]))
        lane = next(row for row in after["rows"] if row["rowId"] == lanes[0]["rowId"])
        lane_receipt = self._check_row(scene, lane)
        accept_piece_row(scene, lane_receipt["proposal"], "Lane")
        replay = fresh()
        for item in scene.steps:
            replay.modify(item["operation"], **item["parameters"])
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        untouched = ~np.isin(labels, [1, 3])
        np.testing.assert_array_equal(replay.regions.labels[untouched], labels[untouched])
        self.assertEqual(scene.names, replay.names)

    def test_array_first_discards_old_bank_ids_and_undo_restores_fresh_review(self):
        fresh, original = self._control_bank_fixture()
        scene = fresh()
        start, _ = inspect_piece_rows(scene)
        shift = next(
            row for row in start["rows"] if row["arrangement"] == "control_bank" and row["parent"] == 3
        )
        original_receipt = self._check_row(scene, shift)
        lanes = [row for row in start["rows"] if row.get("arrayArrangement") == "staggered_array"]
        for i, original_lane in enumerate(lanes[:2], 1):
            menu, _ = inspect_piece_rows(scene)
            lane = next(row for row in menu["rows"] if row["rowId"] == original_lane["rowId"])
            receipt = self._check_row(scene, lane)
            accept_piece_row(scene, receipt["proposal"], f"Lane {i}")
            fresh_ids = [scene.render(**camera)[1]["view_id"] for camera in shift["cameras"]]
            with self.assertRaisesRegex(ValueError, "stale"):
                inspect_piece_rows(scene, 3, shift["rowId"], fresh_ids)
            expired, _ = inspect_piece_rows(scene)
            self.assertFalse(any(row["rowId"] == shift["rowId"] for row in expired["rows"]))
        self.assertFalse(any(row["arrangement"] == "control_bank" for row in expired["rows"]))
        scene.modify("undo")
        scene.modify("undo")
        np.testing.assert_array_equal(scene.regions.labels, original)
        restored, _ = inspect_piece_rows(scene)
        shift = next(row for row in restored["rows"] if row["rowId"] == shift["rowId"])
        new_receipt = self._check_row(scene, shift)
        self.assertNotEqual(new_receipt["proposal"], original_receipt["proposal"])
        with self.assertRaises(ValueError):
            accept_piece_row(scene, original_receipt["proposal"], "Expired control")
        accept_piece_row(scene, new_receipt["proposal"], "Restored control")
        replay = fresh()
        for step in scene.steps:
            replay.modify(step["operation"], **step["parameters"])
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        self.assertEqual(replay.names, scene.names)

    def test_staggered_menu_numbering_switches_to_linear_and_replays_same_row_ids(self):
        centers = [[x + 0.25 * y, y, 0] for y in range(3) for x in range(6)]
        vertices, faces, labels = _controls(centers)
        mesh = self.directory / "array.json"
        mesh.write_text(
            json.dumps({"vertices": vertices.tolist(), "faces": faces.tolist(), "labels": labels.tolist()})
        )

        def fresh():
            scene = Scene(mesh)
            scene.names = {7: "Controls"}
            return scene

        scene = fresh()
        menu, images = inspect_piece_rows(scene)
        self.assertFalse(images)
        original = [row for row in menu["rows"] if row.get("arrayArrangement") == "staggered_array"]
        self.assertEqual([row["lane"] for row in original], [1, 2, 3])
        self.assertEqual(len({row["arrayId"] for row in original}), 1)
        self.assertTrue(all(row["arrayEvidence"]["lineCount"] == 3 for row in original))
        self.assertTrue(all(len(row["laneCenterWorld"]) == 3 for row in original))
        self.assertEqual(menu["diagnostics"]["staggeredPieces"]["arrays"], 1)

        replay = fresh()
        for index, lane in enumerate(original, 1):
            scoped, _ = inspect_piece_rows(scene, 7)
            row = next(row for row in scoped["rows"] if row["rowId"] == lane["rowId"])
            self.assertEqual("arrayArrangement" in row, index == 1)
            cameras = {scene.render(**cam)[1]["view_id"]: cam for cam in row["cameras"]}
            args = {"label": 7, "row": row["rowId"], "view_ids": list(cameras)}
            report, jpegs = inspect_piece_rows(scene, **args)
            self.assertTrue(report["ready"])
            observed = {
                key: (scene.revision, np.array(scene.frames[key]["camera"]["toward_camera"]))
                for key in cameras
            }
            raw = {"content": [{"type": "image", "data": b64encode(body).decode()} for body in jpegs]}
            receipt = verify_review(observed, args, report, raw, camera_arguments=cameras)
            edit = {"proposal": receipt["proposal"], "prefix": f"Control lane {index}"}
            changed = accept_piece_row(scene, **edit)
            step = verify_edit(receipt, edit, changed)
            self.assertEqual(scene.steps[-1], step)
            self.assertNotIn("arrangement", step["parameters"])
            self.assertEqual(changed["changedFaces"], 72 if index < 3 else 60)
            replay.modify(step["operation"], **step["parameters"])
        self.assertEqual(np.count_nonzero(scene.regions.labels == 7), 12)
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        self.assertEqual(replay.names, scene.names)

    def _chain_mesh(self, count):
        parts = [(*_torus((i * 1.28, 0, 0), angle=(i % 2) * np.pi / 2), 7) for i in range(count)]
        vertices, faces, labels = _join(parts)
        path = self.directory / f"chain-{count}.json"
        path.write_text(
            json.dumps({"vertices": vertices.tolist(), "faces": faces.tolist(), "labels": labels.tolist()})
        )
        return path

    def test_interlock_classifies_within_row_and_links_to_another_row(self):
        row = {"rowId": "current", "pieces": [{"pieceId": 1}, {"pieceId": 2}]}
        pairs = [
            {"pairId": "within", "pieceIds": [1, 2]},
            {"pairId": "outside", "pieceIds": [1, 3]},
            {"pairId": "unrelated", "pieceIds": [4, 5]},
        ]
        association, relevant = _row_interlock(row, pairs, {"current": {1, 2}, "other": {3, 4}})
        self.assertEqual(
            association,
            {
                "withinRowPairIds": ["within"],
                "outsideRowPairIds": ["outside"],
                "crossRowIds": ["other"],
            },
        )
        self.assertEqual(relevant, pairs[:2])

    def test_default_independent_row_does_not_activate_interlock_detector(self):
        with patch("cym_piece_row_review.propose_interlock_evidence") as links:
            menu, _ = inspect_piece_rows(self.scene)
        self.assertEqual(len(menu["rows"]), 1)
        self.assertNotIn("interlocks", menu)
        self.assertNotIn("interlock", menu["rows"][0])
        links.assert_not_called()

    def test_scoped_interlock_can_show_links_with_no_ordered_row(self):
        scene = Scene(self._chain_mesh(2))
        scene.names = {7: "Two links"}
        with patch(
            "cym_piece_row_review.propose_interlock_evidence", wraps=propose_interlock_evidence
        ) as links:
            global_menu, _ = inspect_piece_rows(scene)
            self.assertNotIn("interlocks", global_menu)
            links.assert_not_called()
            scoped, _ = inspect_piece_rows(scene, 7)
            self.assertEqual(scoped["rows"], [])
            (advice,) = scoped["interlocks"]
            self.assertEqual(advice["parent"], 7)
            self.assertEqual(advice["pairs"][0]["pieceIds"], [1, 2])
            links.assert_called_once()

    def test_linked_chain_advice_is_cached_advisory_and_legacy_receipt_replays(self):
        mesh = self._chain_mesh(6)

        def fresh():
            scene = Scene(mesh)
            scene.names = {7: "Chain"}
            return scene

        scene = fresh()
        with patch(
            "cym_piece_row_review.propose_interlock_evidence", wraps=propose_interlock_evidence
        ) as links:
            report, _ = inspect_piece_rows(scene)
            self.assertEqual(len(report["rows"]), 2)
            chosen, sibling = report["rows"]
            self.assertEqual(chosen["interlock"]["crossRowIds"], [sibling["rowId"]])
            self.assertEqual(len(chosen["interlock"]["outsideRowPairIds"]), 5)
            self.assertFalse(chosen["interlock"]["withinRowPairIds"])
            (parent,) = report["interlocks"]
            self.assertEqual(len(parent["pairs"]), 5)
            scoped, _ = inspect_piece_rows(scene, 7)
            self.assertEqual(scoped["interlocks"], report["interlocks"])
            cameras = [scene.render(**camera)[1]["view_id"] for camera in chosen["cameras"]]
            review, _ = inspect_piece_rows(scene, 7, chosen["rowId"], cameras)
            self.assertTrue(review["ready"])
            self.assertEqual(review["interlock"]["pairs"], parent["pairs"])
            self.assertEqual(review["interlock"]["crossRowIds"], [sibling["rowId"]])
            links.assert_called_once()

        # Reproduce the old proof with the visual advisory disabled and replay without any advisory calls.
        earlier = fresh()
        camera_ids = [earlier.render(**camera)[1]["view_id"] for camera in chosen["cameras"]]
        with patch("cym_piece_row_review.propose_interlock_evidence", return_value=([], {})):
            archived, _ = inspect_piece_rows(earlier, 7, chosen["rowId"], camera_ids)
        self.assertNotIn("interlock", archived)
        self.assertEqual(review["proposal"], archived["proposal"])
        accept_piece_row(scene, review["proposal"], "Link")
        replay = fresh()
        step = scene.steps[-1]
        with patch(
            "cym_piece_row_review.propose_interlock_evidence", side_effect=AssertionError("advice on replay")
        ):
            replay.modify(step["operation"], **step["parameters"])
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        with patch(
            "cym_piece_row_review.propose_interlock_evidence", wraps=propose_interlock_evidence
        ) as links:
            after, _ = inspect_piece_rows(scene, 7)
            links.assert_called_once()
        self.assertNotIn("interlocks", after)

    def test_default_menu_reviews_and_replays_exact_discrete_circle(self):
        mesh, prior = piece_row_fixture(self.directory, circle=True)
        scene = Scene(mesh, prior=prior)
        budget = {"assessment": "undetermined", "reason": "scene_budget", "evidence": {}}

        with (
            patch("cym_row_context._MAX_FACES", 0),
            patch("cym_piece_row_review.row_context", wraps=row_context) as contexts,
        ):
            menu, images = inspect_piece_rows(scene)
        contexts.assert_called_once()
        vertices, faces, labels, context_rows = contexts.call_args.args
        self.assertIs(vertices, scene.v)
        self.assertIs(faces, scene.f)
        np.testing.assert_array_equal(labels, scene.regions.labels)
        self.assertFalse(images)
        line, circle = menu["rows"]
        self.assertEqual([row["rowId"] for row in context_rows], [line["rowId"]])
        self.assertEqual(line["context"], budget)
        self.assertNotIn("context", circle)
        self.assertEqual(circle["arrangement"], "circular_pieces")
        self.assertTrue(circle["rowId"].startswith("circle-"))
        self.assertEqual(menu["diagnostics"]["circularPieces"]["rows"], 1)
        np.testing.assert_allclose(circle["geometryEvidence"]["angularSpacingDegrees"], 45)
        old = scene.regions.labels.copy()
        raw_inputs = {
            scene.render(**camera, mode="labels")[1]["view_id"]: camera for camera in circle["cameras"]
        }
        views = list(raw_inputs)
        with patch(
            "cym_piece_row_review.row_context", side_effect=AssertionError("context was used for editing")
        ):
            data, jpegs = inspect_piece_rows(scene, 8, circle["rowId"], views)
            self.assertTrue(data["ready"], data)
            args = {"label": 8, "row": circle["rowId"], "view_ids": views}
            observed = {
                key: (scene.revision, np.array(scene.frames[key]["camera"]["toward_camera"])) for key in views
            }
            raw = {"content": [{"type": "image", "data": b64encode(body).decode()} for body in jpegs]}
            receipt = verify_review(observed, args, data, raw, camera_arguments=raw_inputs)
            wrong = dict(raw_inputs)
            wrong[views[0]] = dict(wrong[views[0]], zoom=0.5)
            with self.assertRaisesRegex(ValueError, "different camera"):
                verify_review(observed, args, data, raw, camera_arguments=wrong)
            keep = data["pieces"][2]["pieceId"]
            accept = {"proposal": data["proposal"], "prefix": "Spike", "keep": keep}
            reply = accept_piece_row(scene, **accept)
            with self.assertRaises(ValueError):
                accept_piece_row(scene, **accept)
            step = scene.steps[-1]
            self.assertEqual(verify_edit(receipt, accept, reply), step)
            self.assertNotIn("arrangement", step["parameters"])
            replay = Scene(mesh, prior=prior)
            replay.modify(step["operation"], **step["parameters"])
        self.assertEqual(data["rowId"], reply["rowId"])
        self.assertEqual(reply["arrangement"], "circular_pieces")
        self.assertEqual(reply["changedFaces"], 7 * 12)
        self.assertEqual(reply["keptPiece"], keep)
        self.assertEqual(scene.names[8], "Orbit")
        self.assertEqual(scene.names, replay.names)
        np.testing.assert_array_equal(scene.regions.labels, replay.regions.labels)
        np.testing.assert_array_equal(scene.regions.labels[old != 8], old[old != 8])

    def test_discrete_circles_and_explicit_wall_sections_use_separate_ids(self):
        views = ["one", "two", "three", "four"]
        for row, arrangement in (("circle", "circumferential"), ("row", "circumferential"), ("ring", None)):
            with (
                self.subTest(row=row, arrangement=arrangement),
                self.assertRaisesRegex(ValueError, "requested arrangement"),
            ):
                inspect_piece_rows(self.scene, 7, row + "-" + "0" * 20, views, arrangement)
        with self.assertRaisesRegex(ValueError, "explicitly selected parent"):
            inspect_piece_rows(self.scene, 7, arrangement="circular_pieces")

    def test_the_reviewed_piece_id_can_keep_the_parent_label(self):
        report, _, _ = self.inspect()
        keep = report["pieces"][2]["pieceId"]
        with self.assertRaises(ValueError):
            accept_piece_row(self.scene, report["proposal"], " ", keep)
        with self.assertRaises(ValueError):
            accept_piece_row(self.scene, report["proposal"], "Rail", 99)
        out = accept_piece_row(self.scene, report["proposal"], "Rail", keep)
        self.assertEqual(out["keptPiece"], keep)
        self.assertEqual(self.scene.names[7], "Series")
        self.assertEqual(out["splits"][2]["name"], "Series")
        self.assertNotIn("Rail 3", self.scene.names.values())

    def test_remainder_keeps_its_label_and_requires_visibility(self):
        full = self.directory / "partial"
        full.mkdir()
        mesh, prior = piece_row_fixture(full, count=5, remainder=True)
        scene = Scene(mesh, prior=prior)
        narrow = [
            {"azimuth": az, "elevation": 45.0, "focus": [0.0, 0.0, 0.0], "zoom": 2.0} for az in (10.0, 65.0)
        ]
        report, _, _ = self.inspect(scene, narrow)
        self.assertTrue(report["hasRemainder"])
        self.assertFalse(report["ready"])
        self.assertFalse(report["proposal"])
        with self.assertRaises(ValueError):
            accept_piece_row(scene, "f" * 64, "Rail")
        auto, _, _ = self.inspect(scene)
        self.assertTrue(auto["ready"], auto["remainderVisiblePixels"])
        self.assertTrue(all(n > 0 for n in auto["remainderVisiblePixels"]))
        wide = [
            {"azimuth": az, "elevation": 55.0, "focus": [0.0, 4.0, 0.0], "zoom": 0.68} for az in (10.0, 65.0)
        ]
        report, _, _ = self.inspect(scene, wide)
        self.assertTrue(report["ready"], report["remainderVisiblePixels"])
        with self.assertRaises(ValueError):
            accept_piece_row(scene, report["proposal"], "Rail", report["pieces"][0]["pieceId"])
        result = accept_piece_row(scene, report["proposal"], "Rail")
        self.assertIsNone(result["keptPiece"])
        self.assertEqual(result["remainderFaces"], 12)
        self.assertEqual(scene.names[7], "Series")
        self.assertEqual(np.count_nonzero(scene.regions.labels == 7), 12)

    def test_replay_and_audit_reject_reordered_members_and_tampered_cameras(self):
        report, images, views = self.inspect()
        args = {"label": 7, "row": report["rowId"], "view_ids": report["views"]}
        raw = {"content": [{"type": "image", "data": b64encode(body).decode()} for body in images]}
        for key, value in (
            ("pieces", list(reversed(report["pieces"]))),
            ("remainderVisiblePixels", [True, True]),
            ("rowId", "row-" + "0" * 20),
        ):
            with self.assertRaises(ValueError):
                verify_review(views, args, dict(report, **{key: value}), raw)
        reply = accept_piece_row(self.scene, report["proposal"], "Rail")
        with self.assertRaises(ValueError):
            verify_edit(
                report,
                {"proposal": report["proposal"], "prefix": "Rail"},
                dict(reply, splits=list(reversed(reply["splits"]))),
            )
        for key in ("cameras", "image_hashes"):
            params = deepcopy(self.scene.steps[-1]["parameters"])
            if key == "cameras":
                params[key][0][0] += 4.0
            else:
                params[key][0] = "0" * 64
            with self.assertRaises(ValueError):
                partition_piece_row(self.fresh(), **params)

    def test_registered_mcp_receipt_and_followup_grouping(self):
        saved = self.directory / "structure.json"
        self.scene.output = saved
        server = create_server(self.scene, edit_receipts=True)
        readonly = create_server(self.scene, organize_only=True)
        names = {tool.name for tool in asyncio.run(readonly.list_tools())}
        self.assertFalse({"inspect_piece_rows", "split_piece_row"} & names)

        calls, events = [], []

        def call(tool, **args):
            blocks = asyncio.run(server.call_tool(tool, args))
            record = {"server": "cym", "tool": tool, "arguments": args, "status": "completed"}
            result = {"content": [block.model_dump(by_alias=True) for block in blocks]}
            calls.append(record)
            events.append(
                {"type": "item.completed", "item": {"type": "mcp_tool_call", "result": result, **record}}
            )
            return json.loads(blocks[0].text)

        candidate = call("inspect_piece_rows", label=7)["rows"][0]
        views = [call("rotate_model", **cam, mode="labels")["view_id"] for cam in candidate["cameras"]]
        report = call("inspect_piece_rows", label=7, row=candidate["rowId"], view_ids=views)
        self.assertTrue(report["ready"])
        result = call("split_piece_row", proposal=report["proposal"], prefix="Rail")
        self.assertEqual(len(result["splits"]), 12)
        self.assertIn("editSha256", result)
        self.assertEqual(self.scene.steps[0]["operation"], "piece_row_split")
        call("rotate_model", **candidate["cameras"][0], mode="named")
        submitted = call("submit_preview", revision=1, rationale="All twelve pieces were visible")
        event_path = self.directory / "events.jsonl"
        event_path.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
        preview = json.loads(saved.read_text(encoding="utf-8"))
        audit_events(
            event_path,
            {"calls": calls},
            preview,
            0,
            receipts=VERSION,
            preview_digest=submitted["previewSha256"],
        )

        output = self.directory / "grouping.json"
        grouping = Scene(self.mesh, prior=saved, keep_parts=self.prior, output=output)
        self.assertEqual(grouping.names, self.scene.names)
        self.assertEqual(grouping.kept_parts, [{"name": "Series", "members": sorted(self.scene.names)}])
        readonly = create_server(grouping, organize_only=True)

        def group_call(tool, **args):
            return asyncio.run(readonly.call_tool(tool, args))

        group_call("set_paint_groups", groups={"Series": sorted(grouping.names)})
        for azimuth in (20, 65):
            group_call("rotate_model", azimuth=azimuth, elevation=35, mode="grouped")
        group_call("submit_preview", revision=1, rationale="Verified the whole series in two grouped views")
        grouped = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(grouped["labels"], preview["labels"])
        self.assertEqual(grouped["names"], preview["names"])
        self.assertEqual(grouped["paintGroups"], grouping.kept_parts)

        outside = self.directory / "outside.json"
        outside.write_text(json.dumps(dict(preview, names={**preview["names"], "7": "Different name"})))
        with self.assertRaisesRegex(ValueError, "removed or renamed"):
            Scene(self.mesh, prior=outside, keep_parts=self.prior)
