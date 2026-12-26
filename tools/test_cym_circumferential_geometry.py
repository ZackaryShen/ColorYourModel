"""Explicit circumferential review never changes the existing island-row protocol."""

import asyncio
import itertools
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from cym_circumferential_geometry import propose_circumferential_sections
from cym_mcp import create_server
from cym_piece_row_review import partition_piece_row, verify_edit, verify_review
from cym_scene import Scene, mesh_fingerprint
from mcp.server.fastmcp.exceptions import ToolError
from scipy.spatial.transform import Rotation

_MODE = "circumferential"


def vessel(n=12, *, hoops=True, floors=True, half_pitch=False, gap=0.0):
    v, f, labels = [], [], []
    angle = np.arange(n) * (2 * np.pi) / n
    height = 1.8

    def radius(z):
        return 0.64 + 0.12 * z

    parents = {"wall": 17, "floor": 41, "lower": 22, "upper": 35}

    def ring(z, r, phase=0.0):
        a = angle + phase
        output = np.arange(len(v), len(v) + n)
        v.extend(np.c_[r * np.cos(a), r * np.sin(a), np.full(n, z)])
        return output

    def stack(rings, label, *, spin=0):
        for k, (a, b) in enumerate(itertools.pairwise(rings)):
            for i in range(n):
                j = (i + 1) % n
                if (i + spin + k) % 2:
                    f.extend([[a[i], a[j], b[i]], [a[j], b[j], b[i]]])
                else:
                    f.extend([[a[i], a[j], b[j]], [a[i], b[j], b[i]]])
                labels.extend([label, label])

    def fill(loop, label, facing):
        center = len(v)
        v.append(np.mean(np.asarray(v)[loop], axis=0))
        for i in range(n):
            tri = [center, loop[i], loop[(i + 1) % n]]
            f.append(tri if facing else tri[::-1])
            labels.append(label)

    inner_phase = np.pi / n if half_pitch else 0.0
    axial = np.array([0.044, 0.0, 0.0, height, height, 0.101])
    radial = [
        radius(0) * 0.92,
        radius(0) * 0.92,
        radius(0),
        radius(height),
        radius(height) * 0.92,
        radius(0.101) * 0.92,
    ]
    phase = [0.0, 0.0, 0.0, 0.0, inner_phase, inner_phase]
    rings = [ring(z, r, a) for z, r, a in zip(axial, radial, phase)]
    stack(rings, parents["wall"])
    if floors:
        fill(rings[0], parents["floor"], False)
        fill(rings[-1], parents["floor"], True)
    if hoops:
        for z, label in zip((0.30, 1.26), (parents["lower"], parents["upper"])):
            lower = ring(z, radius(z) * (1.0 + gap))
            exterior = ring(z, radius(z) * (1.07 + gap))
            raised = ring(z + 0.18, radius(z + 0.18) * (1.07 + gap))
            interior = ring(z + 0.18, radius(z + 0.18) * (1.0 + gap))
            stack([lower, exterior, raised, interior, lower], label)
    return np.array(v), np.asarray(f, dtype=np.uint32), np.asarray(labels, dtype=np.uint32)


def subdivide(v, f, lab):
    vertices = v.tolist()
    tris = []
    edge = {}
    for a, b, c in f.tolist():
        corners = []
        for i, j in [(a, b), (b, c), (c, a)]:
            key = tuple(sorted([i, j]))
            if key not in edge:
                edge[key] = len(vertices)
                vertices.append(((v[i] + v[j]) * 0.5).tolist())
            corners.append(edge[key])
        ab, bc, ca = corners
        tris.extend([[a, ab, ca], [ab, b, bc], [ca, bc, c], [ab, bc, ca]])
    return np.array(vertices), np.asarray(tris, dtype=np.uint32), np.repeat(lab, 4)


class CircumferentialGeometryTests(unittest.TestCase):
    def test_native_masks_are_not_the_floor_or_the_hoops(self):
        for count in (8, 13):
            v, f, labels = vessel(count)
            # The fit must recover the same floor when it still shares the parent.
            combined = np.where(labels == 41, 17, labels)
            rows, diagnostics = propose_circumferential_sections(v, f, combined, parent=17)
            self.assertEqual(diagnostics["status"], "optional_angular_array")
            (row,) = rows
            self.assertEqual(len(row["members"]), count)
            native = np.concatenate([ids for ids, _ in row["members"]])
            np.testing.assert_array_equal(np.sort(native), np.flatnonzero(labels == 17))
            facts = row["geometryEvidence"]
            self.assertEqual(facts["pairedFloorFaces"], 2 * count)
            self.assertEqual(facts["wallCoverage"], 1.0)
            self.assertFalse(facts["physicalJoinsVerified"])
            self.assertEqual(len(facts["geometricBands"]), 2)
            self.assertEqual(len(row["cameraHints"]), 8)

    def test_low_poly_controls_have_no_optional_sectors(self):
        for alternative, reason in (
            ({"hoops": False}, "bare_faceting"),
            ({"gap": 0.08}, "bare_faceting"),
            ({"floors": False}, "no_unique_paired_floor"),
            ({"half_pitch": True}, "unregistered_wall_corners"),
        ):
            with self.subTest(alternative=alternative):
                core, debug = propose_circumferential_sections(*vessel(**alternative), parent=17)
                self.assertFalse(core)
                self.assertEqual(debug["status"], reason)

    def test_rotation_and_subdivision_preserve_per_sector_membership(self):
        mesh = vessel(13)
        v, f, labels = mesh
        (row,) = propose_circumferential_sections(*mesh, parent=17)[0]
        reference = [tuple(ids.tolist()) for ids, _ in row["members"]]
        rotation = Rotation.from_rotvec([0.87, -1.03, 0.36])
        rotated = rotation.apply(v) * 0.23 + [0.3, 5.2, -3.0]
        (spun,) = propose_circumferential_sections(rotated, f, labels, parent=17)[0]
        self.assertEqual(row["rowId"], spun["rowId"])
        self.assertEqual(reference, [tuple(ids.tolist()) for ids, _ in spun["members"]])
        (divided,) = propose_circumferential_sections(*subdivide(*mesh), parent=17)[0]
        self.assertEqual(reference, [tuple(np.unique(ids // 4).tolist()) for ids, _ in divided["members"]])

    def test_many_unrelated_shells_do_not_hide_a_small_wall(self):
        v, f, labels = vessel(9)
        (expected,) = propose_circumferential_sections(v, f, labels, parent=17)[0]
        unrelated = np.broadcast_to(np.arange(len(v), len(v) + 3), (40, 3))
        v = np.vstack([v, [[90, 90, 90], [91, 90, 90], [90, 91, 90]]])
        f = np.vstack([f, unrelated])
        labels = np.r_[labels, np.full(len(unrelated), 99, dtype=np.uint32)]
        rows, diagnostics = propose_circumferential_sections(v, f, labels, parent=17)
        self.assertEqual(diagnostics["status"], "optional_angular_array")
        self.assertEqual(rows[0]["rowId"], expected["rowId"])

    def test_budget_abstains_before_global_geometry(self):
        v, f, labels = vessel(12)
        over = np.broadcast_to(f[0], (150_001, 3))
        names = np.broadcast_to(labels[0], (len(over),))
        rows, detail = propose_circumferential_sections(v, over, names, parent=17)
        self.assertFalse(rows)
        self.assertEqual(detail["status"], "native_face_budget")


class CircumferentialMCPTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.mesh, self.prior, self.out = root / "mesh.json", root / "prior.json", root / "out.json"
        v, f, self.labels = vessel(9)
        v = v.astype("<f4")
        base = np.ones(len(f), dtype="<u4")
        self.names = {"17": "Wall", "41": "Floor", "22": "Upper band", "35": "Lower band"}
        self.mesh.write_text(
            json.dumps({"vertices": v.tolist(), "faces": f.tolist(), "labels": base.tolist()})
        )
        self.prior.write_text(
            json.dumps(
                {
                    "meshSha256": mesh_fingerprint(v, f, base),
                    "labels": self.labels.tolist(),
                    "names": self.names,
                }
            )
        )
        self.scene = Scene(self.mesh, prior=self.prior, output=self.out)
        self.server = create_server(self.scene, edit_receipts=True)

    def call(self, tool, **arguments):
        blocks = asyncio.run(self.server.call_tool(tool, arguments))
        data = json.loads(blocks[0].text)
        return data, {"content": [block.model_dump(by_alias=True) for block in blocks]}

    def discover(self):
        shelf, _ = self.call("inspect_piece_rows", label=17, arrangement=_MODE)
        return shelf["rows"][0]

    def test_live_mcp_requires_explicit_mode_on_both_tools_and_replays(self):
        basic, _ = self.call("inspect_piece_rows", label=17)
        self.assertFalse(basic["rows"])
        with self.assertRaises(ToolError):
            self.call("inspect_piece_rows", arrangement=_MODE)
        candidate = self.discover()
        camera_args, views = {}, {}
        for camera in candidate["cameras"]:
            options = {**camera, "mode": "labels"}
            meta, _ = self.call("rotate_model", **options)
            key = meta["view_id"]
            camera_args[key] = options
            views[key] = (self.scene.revision, np.asarray(meta["camera"]["toward_camera"]))
        scope = {"label": 17, "row": candidate["rowId"], "arrangement": _MODE}
        with self.assertRaises(ToolError):
            self.call("inspect_piece_rows", view_ids=list(views)[:2], **scope)
        review_args = {**scope, "view_ids": list(views)}
        reviewed, raw = self.call("inspect_piece_rows", **review_args)
        self.assertTrue(reviewed["ready"])
        self.assertTrue(all(piece["ready"] for piece in reviewed["pieces"]))
        self.assertEqual(len(reviewed["views"]), 8)
        receipt = verify_review(views, review_args, reviewed, raw, camera_arguments=camera_args)
        packed = deepcopy(camera_args)
        for camera in packed.values():
            camera["focus"] = [str(x) for x in camera["focus"]]
        self.assertEqual(verify_review(views, review_args, reviewed, raw, camera_arguments=packed), receipt)
        for forged in ({"zoom": 2}, {"focus": [3, 4, 5]}):
            other = deepcopy(camera_args)
            other[reviewed["views"][0]].update(forged)
            with self.assertRaisesRegex(ValueError, "different camera"):
                verify_review(views, review_args, reviewed, raw, camera_arguments=other)
        call = {"proposal": receipt["proposal"], "prefix": "Panel"}
        for alternate in ({}, {"arrangement": _MODE, "label": 22}, {"arrangement": _MODE}):
            with self.assertRaises(ToolError):
                self.call("split_piece_row", **call, **alternate)
        call.update(arrangement=_MODE, label=17)
        result, _ = self.call("split_piece_row", **call)
        self.assertEqual(result["arrangement"], _MODE)
        self.assertTrue(result["editSha256"])
        self.assertEqual(len(result["splits"]), 9)
        self.assertEqual(self.scene.names[17], "Wall")
        np.testing.assert_array_equal(
            self.scene.regions.labels[self.labels != 17], self.labels[self.labels != 17]
        )
        step = verify_edit(receipt, call, result)
        self.assertEqual(step, self.scene.steps[-1])
        replay = Scene(self.mesh, prior=self.prior)
        replay.modify(step["operation"], **step["parameters"])
        np.testing.assert_array_equal(self.scene.regions.labels, replay.regions.labels)
        self.assertEqual(self.scene.names, replay.names)
        for mode in (None, "line"):
            with self.assertRaises(ValueError):
                partition_piece_row(
                    Scene(self.mesh, prior=self.prior), **(step["parameters"] | {"arrangement": mode})
                )
        self.scene.modify("undo")
        np.testing.assert_array_equal(self.scene.regions.labels, self.labels)

    def test_nearby_views_do_not_authorize_one_sided_orbit(self):
        row = self.discover()
        ids = []
        for _ in range(4):
            frame, _ = self.call("rotate_model", **row["cameras"][0], mode="labels")
            ids.append(frame["view_id"])
        with self.assertRaises(ToolError):
            self.call("inspect_piece_rows", label=17, row=row["rowId"], arrangement=_MODE, view_ids=ids)
