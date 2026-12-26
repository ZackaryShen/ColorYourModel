"""Exercise native scope previews without changing the current segmentation."""

import asyncio
import json
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from cym_scene import Scene
from cym_selection_scopes import (
    inspect_selection_scopes,
    load_recovered_scope_source,
    preview_selection_scope,
)
from PIL import Image


def _row(name, *members):
    return {"name": name, "members": list(members)}


def _candidate(*members, cameras=None):
    return {
        "method": "planar_assembly_enclosure",
        "members": list(members),
        "cameras": cameras or [],
    }


class SelectionScopeTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "mesh.json"
        points = [[x, y, 0] for y in (-0.5, 0.5) for x in range(5)]
        faces = [
            [i, i + 1, i + 5] if side == 0 else [i + 1, i + 6, i + 5]
            for i in range(4)
            for side in range(2)
        ]
        self.path.write_text(
            json.dumps(
                {"vertices": points, "faces": faces, "labels": [1, 1, 2, 2, 3, 3, 4, 4]}
            )
        )
        self.scene = self.make_scene()

    def make_scene(self):
        scene = Scene(self.path)
        scene.names = {1: "Single window", 2: "Other window", 3: "Frame", 4: "Stem"}
        scene.kept_parts = [_row("Original two windows", 1, 2)]
        scene.paint_groups = [
            _row("Assembly windows", 2, 1),
            _row("Frame and stem", 3, 4),
        ]
        return scene

    def inspect(self, *, candidates=None, leaf=1):
        if candidates is None:
            candidates = [_candidate(2, 1), _candidate(3, 1, 2)]
        return inspect_selection_scopes(
            self.scene, leaf, assembly_candidates=candidates
        )

    def view(self, **options):
        return self.scene.render(0, 90, **options)[1]["view_id"]

    def preview(self, plan, option=1, view=None):
        return preview_selection_scope(
            self.scene, plan["proposal"], option, view or self.view()
        )

    def test_original_assembly_and_identical_candidate_share_exact_scope(self):
        self.scene.paint_families = [_row("Alternating glass", 1, 4)]
        report = self.inspect()
        leaf, original, family, geometry = report["scopes"]
        self.assertEqual(
            (leaf["kind"], leaf["members"], leaf["faceCount"]), ("leaf", [1], 2)
        )
        self.assertEqual(
            (original["kind"], original["members"], original["faceCount"]),
            ("original", [1, 2], 4),
        )
        self.assertEqual(
            (family["kind"], family["members"], family["faceCount"]),
            ("family", [1, 4], 4),
        )
        self.assertEqual(
            original["sources"],
            [
                {"kind": "original", "name": "Original two windows"},
                {"kind": "assembly", "name": "Assembly windows"},
                {"kind": "geometry", "method": "planar_assembly_enclosure"},
            ],
        )
        self.assertEqual(
            (geometry["kind"], geometry["members"], geometry["faceCount"]),
            ("geometry", [1, 2, 3], 6),
        )
        self.assertEqual(
            {x["name"]: x["relation"] for x in geometry["overlaps"]},
            {
                "Original two windows": "contains",
                "Assembly windows": "contains",
                "Frame and stem": "crossing",
                "Alternating glass": "crossing",
            },
        )
        self.assertEqual(
            geometry["faceIndexSha256"],
            sha256(np.arange(6, dtype="<u4").tobytes()).hexdigest(),
        )
        self.assertTrue(leaf["cameras"])

    def test_use_detector_when_caller_provides_no_candidates(self):
        candidates = [_candidate(1, 2, 3, cameras=[{"azimuth": -20, "elevation": 25}])]
        with patch(
            "cym_selection_scopes.propose_assembly_groups",
            return_value=(candidates, {}),
        ) as propose:
            report = inspect_selection_scopes(self.scene, 1)
        self.assertEqual(propose.call_args.kwargs["named"], (1, 2, 3, 4))
        self.assertEqual(
            report["scopes"][-1]["cameras"], [{"azimuth": 340.0, "elevation": 25.0}]
        )
        with patch("cym_selection_scopes.propose_assembly_groups") as propose:
            self.inspect(candidates=[])
            propose.assert_not_called()

    def test_missing_members_are_never_removed_to_make_smaller_geometry_scope(self):
        for absent in (0, 99, True, -1, 1):
            with self.subTest(absent=absent):
                report = self.inspect(candidates=[_candidate(1, 3, absent)])
                self.assertEqual(
                    [r["members"] for r in report["scopes"]], [[1], [1, 2]]
                )
        self.scene.names[9] = "Named without faces"
        for leaf in (0, 9, 999, True):
            with self.subTest(leaf=leaf), self.assertRaises(ValueError):
                self.inspect(leaf=leaf)

    def test_original_record_uncoupled_by_geometry_edit_is_not_projected(self):
        self.scene.parts_digest = "original geometry provenance"
        self.scene.paint_groups = []
        report = self.inspect(candidates=[])
        self.assertEqual([row["kind"] for row in report["scopes"]], ["leaf"])

    def test_exact_overlay_uses_native_visible_ids_and_preserves_context_and_preview(
        self,
    ):
        plan = self.inspect()
        view_id = self.view()
        scene = self.scene
        before = (
            deepcopy(scene.frames),
            scene.regions.labels.copy(),
            deepcopy(scene.names),
            deepcopy(scene.paint_groups),
            deepcopy(scene.colors),
        )
        frame, _ = scene.views._get_frame(view_id)
        report, jpeg = self.preview(plan, option=3, view=view_id)
        self.assertEqual(report["scope"]["members"], [1, 2, 3])
        self.assertEqual(report["visibleFaceCount"], 6)
        self.assertEqual(report["visibleMembers"], [1, 2, 3])
        self.assertEqual(
            (report["status"], report["hiddenMembers"], report["fallbackCameras"]),
            ("visible", [], []),
        )
        selected = np.isin(frame.ids, np.arange(6))
        self.assertEqual(report["visiblePixels"], int(np.count_nonzero(selected)))
        view_pixels = np.array(Image.open(BytesIO(jpeg)), dtype=np.int32)
        red_minus_blue = view_pixels[..., 0] - view_pixels[..., 2]
        self.assertGreater(float(np.median(red_minus_blue[selected])), 90)
        self.assertLess(float(np.median(red_minus_blue[frame.ids >= 6])), 0)
        self.assertEqual(scene.frames, before[0])
        np.testing.assert_array_equal(scene.regions.labels, before[1])
        self.assertEqual((scene.names, scene.paint_groups, scene.colors), before[2:])
        self.assertEqual(
            (scene.steps, scene.history, scene.revision, scene.exported),
            ([], [], 0, False),
        )
        # Lose only the raster cache. It must replay the retained original view.
        with scene.views._lock:
            scene.views._frames.pop(view_id)
        replay, second = self.preview(plan, option=3, view=view_id)
        self.assertEqual((replay, second), (report, jpeg))

    def test_unfiltered_zoom_is_allowed_and_filtered_views_are_rejected(self):
        plan = self.inspect()
        report, _ = self.preview(plan, view=self.view(focus=(0.5, 0.0, 0.0), zoom=2))
        self.assertGreater(report["visiblePixels"], 0)
        for filtering in ({"only": [1]}, {"hide": [4]}, {"clip": (1.0, 0.0, 0.0, 8.0)}):
            with self.subTest(filtering=filtering):
                view = self.view(**filtering)
                with self.assertRaisesRegex(ValueError, "without filters"):
                    self.preview(plan, view=view)

    def test_latest_proposal_only_no_cross_scene_or_expired_view(self):
        first = self.inspect()
        view = self.view()
        second = self.inspect(leaf=2)
        with self.assertRaisesRegex(ValueError, "current selection proposal"):
            self.preview(first, view=view)
        with self.assertRaisesRegex(ValueError, "current selection proposal"):
            preview_selection_scope(self.make_scene(), second["proposal"], 1, view)
        for bad in (0, -1, True, 999):
            with self.subTest(scope=bad), self.assertRaises(ValueError):
                self.preview(second, option=bad, view=view)
        with self.scene.views._lock:
            self.scene.views._history.pop(view)
        with self.assertRaisesRegex(ValueError, "current view"):
            self.preview(second, view=view)

    def test_slower_inspection_cannot_replace_a_newer_leaf_menu(self):
        newer = []

        def while_detecting(*_args, **_kwargs):
            newer.append(self.inspect(leaf=2, candidates=[]))
            return [_candidate(1, 3)], {}

        with (
            patch(
                "cym_selection_scopes.propose_assembly_groups",
                side_effect=while_detecting,
            ),
            self.assertRaisesRegex(ValueError, "newer leaf inspection"),
        ):
            inspect_selection_scopes(self.scene, 1)
        report, _ = self.preview(newer[0])
        self.assertEqual(report["scope"]["members"], [2])

    def test_new_menu_during_render_invalidates_pending_result(self):
        plan = self.inspect()
        view = self.view()
        render = self.scene.views.render_variant

        def replace_then_render(*args, **kwargs):
            self.inspect(leaf=2, candidates=[])
            return render(*args, **kwargs)

        with (
            patch.object(
                self.scene.views, "render_variant", side_effect=replace_then_render
            ),
            self.assertRaisesRegex(ValueError, "current selection proposal"),
        ):
            self.preview(plan, view=view)

    def test_current_native_labels_and_saved_membership_are_bound(self):
        plan, view = self.inspect(), self.view()
        self.scene.paint_groups[0]["members"] = [1, 3]
        with self.assertRaisesRegex(ValueError, "stale"):
            self.preview(plan, view=view)
        self.scene.paint_groups[0]["members"] = [2, 1]
        self.scene.regions.labels[[0, 2]] = self.scene.regions.labels[[2, 0]]
        with self.assertRaisesRegex(ValueError, "stale"):
            self.preview(plan, view=view)

    def test_revision_change_and_undo_do_not_revive_a_proposal(self):
        plan, view = self.inspect(), self.view()
        self.scene.modify("paint_groups", groups=self.scene.paint_groups)
        with self.assertRaisesRegex(ValueError, "stale"):
            self.preview(plan, view=view)
        self.scene.modify("undo")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.preview(plan, view=self.view())

    def test_mcp_tools_keep_original_assembly_filter_and_stay_read_only(self):
        from cym_mcp import create_server
        from mcp.server.fastmcp.exceptions import ToolError

        async def check(organize_only):
            scene = self.make_scene()
            server = create_server(scene, organize_only=organize_only)
            tools = {tool.name: tool for tool in await server.list_tools()}
            for name in ("inspect_selection_scopes", "preview_selection_scope"):
                self.assertIs(tools[name].annotations.readOnlyHint, True)
            self.assertEqual("set_paint_groups" in tools, organize_only)
            candidates = [_candidate(1, 2, 3)]
            with patch(
                "cym_assembly_geometry.propose_assembly_groups",
                return_value=(candidates, {}),
            ) as detect:
                info = await server.call_tool("describe_model", {})
                self.assertNotIn("assemblySuggestions", json.loads(info[0].text))
                self.assertEqual(detect.call_count, int(organize_only))
                reply = await server.call_tool("inspect_selection_scopes", {"leaf": 1})
                plan = json.loads(reply[0].text)
                geometry = plan["scopes"][-1]
                self.assertEqual(
                    (geometry["kind"], geometry["members"]), ("geometry", [1, 2, 3])
                )
                self.assertEqual(detect.call_count, 1)
                views = await server.call_tool(
                    "rotate_model", {"azimuth": 0.0, "elevation": 90.0}
                )
                view = json.loads(views[0].text)["view_id"]
                args = {
                    "proposal": plan["proposal"],
                    "scope_id": geometry["id"],
                    "view_id": view,
                }
                result = await server.call_tool("preview_selection_scope", args)
                self.assertEqual(result[1].mimeType, "image/jpeg")
                report = json.loads(result[0].text)
                self.assertEqual(
                    (report["scope"]["members"], report["visibleFaceCount"]),
                    ([1, 2, 3], 6),
                )
                self.assertEqual((scene.revision, scene.steps), (0, []))
                if organize_only:
                    await server.call_tool(
                        "set_paint_groups", {"groups": {"Original windows": [1, 2]}}
                    )
                else:
                    scene.modify("rename", names={"Renamed window": 1})
                with self.assertRaisesRegex(ToolError, "stale"):
                    await server.call_tool("preview_selection_scope", args)

        for mode in (False, True):
            with self.subTest(organize_only=mode):
                asyncio.run(check(mode))

    def test_unseen_scope_returns_visibility_evidence_without_leaking_through(self):
        case = Path(self.path.parent) / "covered.json"
        case.write_text(
            json.dumps(
                {
                    "vertices": [
                        [0, 0, 0],
                        [1, 0, 0],
                        [0, 1, 0],
                        [0, 0, 1],
                        [1, 0, 1],
                        [0, 1, 1],
                        [2, 0, 0],
                        [3, 0, 0],
                        [2, 1, 0],
                    ],
                    "faces": [[0, 1, 2], [3, 4, 5], [6, 7, 8]],
                    "labels": [1, 2, 3],
                }
            )
        )
        self.scene = Scene(case)
        self.scene.names = {1: "Covered", 2: "Cover", 3: "Neighbor"}
        plan = self.inspect(candidates=[_candidate(1, 3)])
        metadata = self.view()
        result, _ = self.preview(plan, view=metadata)
        self.assertEqual(
            (
                result["visibleFaceCount"],
                result["visiblePixels"],
                result["visibleMembers"],
            ),
            (0, 0, []),
        )
        self.assertEqual(result["scope"]["faceCount"], 1)

        self.assertEqual(
            (result["status"], result["hiddenMembers"]), ("not_visible", [1])
        )
        self.assertTrue(result["fallbackCameras"])
        partial, _ = self.preview(plan, option=2, view=metadata)
        self.assertEqual(
            (partial["status"], partial["visibleMembers"], partial["hiddenMembers"]),
            ("partial", [3], [1]),
        )
        self.assertTrue(partial["fallbackCameras"])
        statuses = []
        for hint in partial["fallbackCameras"]:
            reply, _ = self.preview(plan, option=2, view=self.view_from_hint(hint))
            statuses.append(reply["status"])
        self.assertIn("visible", statuses)

    def view_from_hint(self, hint):
        return self.scene.render(**hint)[1]["view_id"]

class RecoveredSelectionScopeTests(TestCase):
    def make_recovery(self, *, divided_support=False):
        from test_cym_domed_geometry import _spherical_cap

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        vertices, faces, bands = _spherical_cap()
        original = np.where(np.isin(bands, [1, 2]), 3, 19)
        original_names = {3: "Outer"}
        if divided_support:
            on_other_side = (vertices[faces].mean(axis=1)[:, 0] > 0) & (original == 3)
            original[on_other_side] = 7
            original_names[7] = "Other"
        mesh = directory / "mesh.json"
        mesh.write_text(
            json.dumps({"vertices": vertices.tolist(), "faces": faces.tolist(), "labels": original.tolist()})
        )
        blank = Scene(mesh)
        source = directory / "before.json"
        source.write_text(
            json.dumps({"meshSha256": blank.fingerprint, "labels": original.tolist(), "names": original_names})
        )
        current = np.where(bands >= 3, 20, original)
        current[np.flatnonzero(original == 3)[0]] = 21
        target = directory / "after.json"
        groups = [_row("Original scope", 3, 21)]
        target.write_text(
            json.dumps({
                "meshSha256": blank.fingerprint,
                "labels": current.tolist(),
                "names": {**original_names, 20: "New detail", 21: "Host section"},
                "paintGroups": groups,
            })
        )
        return mesh, source, target, current

    def inspect_recovered(self, scene, prior, leaf):
        return inspect_selection_scopes(scene, leaf, assembly_candidates=[], recovered_source=prior)

    def test_mcp_whole_part_source_can_restore_the_original_or_include_a_recovered_detail(self):
        from cym_mcp import create_server

        mesh, source, target, _ = self.make_recovery()
        doc = json.loads(target.read_text())
        del doc["paintGroups"]
        target.write_text(json.dumps(doc))
        scene = Scene(mesh, prior=target, keep_parts=source)
        saved = deepcopy(scene.paint_groups)
        server = create_server(scene, organize_only=True)

        async def inspect():
            _, view = scene.render(0, 55, mode="named")
            found = []
            for leaf in (3, 20):
                reply = await server.call_tool("inspect_selection_scopes", {"leaf": leaf})
                plan = json.loads(reply[0].text)
                by_members = {tuple(s["members"]): s for s in plan["scopes"]}
                self.assertEqual((3, 21) in by_members, leaf == 3)
                option = by_members[3, 20, 21]
                self.assertEqual(option["kind"], "backed_detail")
                self.assertEqual(option["sources"][0]["sourceSha256"], scene.parts_digest)
                result = await server.call_tool("preview_selection_scope", {
                    "proposal": plan["proposal"], "scope_id": option["id"], "view_id": view["view_id"],
                })
                found.append(json.loads(result[0].text)["scope"]["faceIndexSha256"])
            self.assertEqual(found[0], found[1])
            self.assertEqual((scene.revision, scene.steps, scene.paint_groups), (0, [], saved))

        asyncio.run(inspect())

    def test_changed_whole_part_source_is_rejected_before_first_inspection(self):
        mesh, source, target, _ = self.make_recovery()
        doc = json.loads(target.read_text())
        del doc["paintGroups"]
        target.write_text(json.dumps(doc))
        scene = Scene(mesh, prior=target, keep_parts=source)
        source.write_text(source.read_text() + " ")
        with self.assertRaisesRegex(ValueError, "pinned"):
            _ = scene.recovered_scope_source

    def test_exact_scope_and_backed_scope_coexist_and_reopen_with_the_same_sha(self):
        from cym_local_surfaces import _domes

        mesh, source, target, current = self.make_recovery()
        scene = Scene(mesh, prior=target)
        original_groups = deepcopy(scene.paint_groups)
        source_sha = sha256(source.read_bytes()).hexdigest()
        pinned = load_recovered_scope_source(scene, source, expected_sha256=source_sha)
        with patch("cym_local_surfaces._domes", wraps=_domes) as domes:
            host_plan = self.inspect_recovered(scene, pinned, 3)
            scene.views.set_labels(scene.regions.labels)
            detail_plan = self.inspect_recovered(scene, pinned, 20)
            self.assertEqual(domes.call_count, 1)
        exact = next(s for s in host_plan["scopes"] if s["kind"] == "assembly")
        self.assertEqual(exact["members"], [3, 21])
        recovered = detail_plan["scopes"][-1]
        self.assertEqual(recovered["kind"], "backed_detail")
        self.assertEqual(recovered["members"], [3, 20, 21])
        self.assertEqual(
            recovered["sources"],
            [{"kind": "backed_detail", "backingLabel": 3,
              "recoveredMembers": [20], "sourceSha256": source_sha}],
        )
        self.assertEqual(recovered["faceIndexSha256"], host_plan["scopes"][-1]["faceIndexSha256"])
        self.assertEqual(recovered["overlaps"][0]["relation"], "contains")
        _, view = scene.render(0, 55, mode="named")
        shown, _ = preview_selection_scope(scene, detail_plan["proposal"], recovered["id"], view["view_id"])
        self.assertEqual(shown["scope"]["faceIndexSha256"], recovered["faceIndexSha256"])
        self.assertEqual(scene.paint_groups, original_groups)
        np.testing.assert_array_equal(scene.regions.labels, current)
        blank = Scene(mesh, prior=target)
        pinned_again = load_recovered_scope_source(blank, source, expected_sha256=source_sha)
        reopened = self.inspect_recovered(blank, pinned_again, 20)["scopes"][-1]
        self.assertEqual(reopened["faceIndexSha256"], recovered["faceIndexSha256"])

    def test_wrong_hash_ambiguous_support_and_missing_faces_yield_no_derived_scope(self):
        mesh, source, target, current = self.make_recovery(divided_support=True)
        scene = Scene(mesh, prior=target)
        with self.assertRaisesRegex(ValueError, "pinned pre-refinement preview"):
            load_recovered_scope_source(scene, source, expected_sha256="0" * 64)
        pinned = load_recovered_scope_source(scene, source, expected_sha256=sha256(source.read_bytes()).hexdigest())
        self.assertEqual(len(self.inspect_recovered(scene, pinned, 20)["scopes"]), 1)
        mesh, source, target, current = self.make_recovery()
        scene = Scene(mesh, prior=target)
        pinned = load_recovered_scope_source(scene, source, expected_sha256=sha256(source.read_bytes()).hexdigest())
        it = np.flatnonzero(current == 20)[0]
        scene.regions.labels[it] = 19
        scene.views.set_labels(scene.regions.labels)
        self.assertEqual(len(self.inspect_recovered(scene, pinned, 20)["scopes"]), 1)

    def test_merging_original_ownership_cannot_produce_a_scope(self):
        mesh, source, target, current = self.make_recovery()
        scene = Scene(mesh, prior=target)
        pin = load_recovered_scope_source(scene, source, expected_sha256=sha256(source.read_bytes()).hexdigest())
        self.assertEqual(len(self.inspect_recovered(scene, pin, 20)["scopes"]), 2)
        scene.regions.labels[np.flatnonzero(current == 20)[0]] = 3
        scene.views.set_labels(scene.regions.labels)
        self.assertEqual(len(self.inspect_recovered(scene, pin, 20)["scopes"]), 1)
