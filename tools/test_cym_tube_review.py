"""Review an actual native tube extension with named parts and current raster views."""

import asyncio
import json
import unittest
from base64 import b64encode
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_patch import native_manifold_edges
from cym_scene import Scene, mesh_fingerprint
from cym_tube_review import (
    _closed_exchange,
    accept_tube_extension,
    apply_tube_extension,
    inspect_tube_extensions,
    verify_edit,
    verify_review,
)
from test_cym_tube_geometry import _tube


def tube_review_fixture(directory):
    """Write a native tube with a planted sleeve in the wrong named donor."""
    directory = Path(directory)
    vertices, faces, wall = _tube(attach=True)
    vertices = vertices.astype("<f4")
    faces = faces.astype("<u4")
    original = np.ones(len(faces), dtype="<u4")
    labels = np.where(vertices[faces].mean(axis=1)[:, 0] < 0.21, 11, 7).astype("<u4")
    expected = np.flatnonzero((labels == 11) & (np.arange(len(faces)) < wall))
    mesh, prior = directory / "mesh.json", directory / "prior.json"
    mesh.write_text(
        json.dumps({"vertices": vertices.tolist(), "faces": faces.tolist(), "labels": original.tolist()}),
        encoding="utf-8",
    )
    prior.write_text(
        json.dumps(
            {
                "meshSha256": mesh_fingerprint(vertices, faces, original),
                "labels": labels.tolist(),
                "names": {"7": "Stem", "11": "Mount"},
            }
        ),
        encoding="utf-8",
    )
    cameras = [[35.0, 18.0, 1.5, [0.16, 0.0, 0.0]], [145.0, 18.0, 1.5, [0.16, 0.0, 0.0]]]
    return mesh, prior, expected, cameras


class TubeReviewTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.mesh, self.prior, self.added, self.cameras = tube_review_fixture(temp.name)
        self.scene = self.fresh()
        catalog, images = inspect_tube_extensions(self.scene, 7)
        self.assertFalse(images)
        self.assertEqual(len(catalog["candidates"]), 1)
        self.candidate = catalog["candidates"][0]["candidate"]

    def fresh(self):
        return Scene(self.mesh, prior=self.prior)

    def render(self, cameras=None, **options):
        return [
            self.scene.render(az, el, zoom=zoom, focus=focus, mode="labels", **options)[1]["view_id"]
            for az, el, zoom, focus in (self.cameras if cameras is None else cameras)
        ]

    def inspect(self, ids=None):
        return inspect_tube_extensions(self.scene, 7, self.render() if ids is None else ids, self.candidate)

    def test_catalog_does_not_authorize_an_edit(self):
        self.assertTrue(self.candidate.startswith("tube_end_extension-"))
        with self.assertRaises(ValueError):
            accept_tube_extension(self.scene, "0" * 64)
        with self.assertRaises(ValueError):
            inspect_tube_extensions(self.scene, 7, self.render(), "tube_end_extension-" + "0" * 20)
        self.assertFalse(self.scene.steps)

    def test_native_replay_preserves_both_names_and_existing_receiver_faces(self):
        report, images = self.inspect()
        self.assertTrue(report["ready"], report["visiblePixels"])
        self.assertEqual(len(images), 2)
        self.assertEqual(report["parentName"], "Stem")
        self.assertEqual(report["donorName"], "Mount")
        self.assertGreater(report["introducedRimEdges"], 0)

        snapshot = self.scene.regions.labels.copy()
        names = self.scene.names.copy()
        replay = self.fresh()
        keys = ("parent", "donor", "candidate", "cameras", "proposal")
        params = {key: report[key] for key in keys}
        with patch.object(
            self.scene, "modify", side_effect=lambda op, **values: apply_tube_extension(self.scene, **values)
        ) as dispatch:
            data = accept_tube_extension(self.scene, report["proposal"])
        dispatch.assert_called_once_with("tube_extension", **params)
        expected = snapshot.copy()
        expected[self.added] = 7
        np.testing.assert_array_equal(self.scene.regions.labels, expected)
        self.assertEqual(self.scene.names, names)
        self.assertEqual(apply_tube_extension(replay, **params), data)
        np.testing.assert_array_equal(replay.regions.labels, expected)
        with self.assertRaises(ValueError):
            accept_tube_extension(self.scene, report["proposal"])

    def test_filtered_cameras_missing_donor_and_expired_names_are_not_actionable(self):
        with self.assertRaises(ValueError):
            self.inspect(self.render(only=[7, 11]))
        with self.assertRaises(ValueError):
            self.inspect(
                self.render([[35.0, 18.0, 1.5, [0.16, 0.0, 0.0]], [36.0, 18.0, 1.5, [0.16, 0.0, 0.0]]])
            )
        close = [[az, el, 12.0, [2.2, 0.0, 0.0]] for az, el, _, _ in self.cameras]
        report, _ = self.inspect(self.render(close))
        self.assertFalse(report["ready"])
        with self.assertRaises(ValueError):
            accept_tube_extension(self.scene, report["proposal"])
        fresh, _ = self.inspect()
        self.scene.names[11] = "Changed donor"
        with self.assertRaises(ValueError):
            accept_tube_extension(self.scene, fresh["proposal"])

    def test_native_rim_rejects_narrow_donor_remainder_island(self):
        # Removing one interior triangle from the exact sleeve would leave it
        # behind as a detached island of the donor material.
        donor = self.scene.regions.labels
        a = self.added
        first, second = native_manifold_edges(self.scene.f)
        left, right = first // 3, second // 3
        local = np.isin(left, a) & np.isin(right, a)
        incidence = np.bincount(np.r_[left[local], right[local]], minlength=len(donor))
        interior = a[incidence[a] == 3][0]
        with self.assertRaises(ValueError):
            _closed_exchange(self.scene.f, donor, 7, 11, a[a != interior])
        with self.assertRaises(ValueError):
            _closed_exchange(self.scene.f, donor, 7, 11, np.r_[a, np.flatnonzero(donor == 7)[0]])

    def test_registered_mcp_operation_binds_receipt_and_can_be_undone(self):
        from cym_mcp import create_server

        server = create_server(self.scene, edit_receipts=True)
        observe_only = create_server(self.scene, organize_only=True)
        groups = {tool.name for tool in asyncio.run(observe_only.list_tools())}
        self.assertFalse({"inspect_tube_extensions", "extend_tube"} & groups)

        def call(tool, arguments):
            blocks = asyncio.run(server.call_tool(tool, arguments))
            return json.loads(blocks[0].text), blocks

        views = []
        for az, el, zoom, focus in self.cameras:
            camera, _ = call(
                "rotate_model",
                {"azimuth": az, "elevation": el, "zoom": zoom, "focus": focus, "mode": "labels"},
            )
            views.append(camera["view_id"])
        args = {"label": 7, "view_ids": views, "candidate": self.candidate}
        review, blocks = call("inspect_tube_extensions", args)
        self.assertTrue(review["ready"])
        known = {i: (0, np.asarray(self.scene.frames[i]["camera"]["toward_camera"])) for i in views}
        result = {"content": [block.model_dump(by_alias=True) for block in blocks]}
        verified = verify_review(known, args, review, result)
        original = self.scene.regions.labels.copy()
        names = self.scene.names.copy()
        change_args = {"proposal": review["proposal"]}
        updated, _ = call("extend_tube", change_args)
        self.assertEqual(updated["changedFaces"], len(self.added))
        self.assertIn("editSha256", updated)
        step = verify_edit(verified, change_args, updated)
        self.assertEqual(step, self.scene.steps[-1])
        new = self.fresh()
        new.modify(step["operation"], **step["parameters"])
        np.testing.assert_array_equal(new.regions.labels, self.scene.regions.labels)
        self.assertEqual(new.names, names)
        self.scene.modify("undo")
        np.testing.assert_array_equal(self.scene.regions.labels, original)
        self.assertEqual(self.scene.names, names)

    def test_audit_rejects_tampered_images_counts_and_replayed_cameras(self):
        report, images = self.inspect()
        arguments = {"label": 7, "candidate": self.candidate, "view_ids": report["views"]}
        cameras = {
            key: (0, np.asarray(self.scene.frames[key]["camera"]["toward_camera"])) for key in report["views"]
        }
        result = {"content": [{"type": "image", "data": b64encode(data).decode()} for data in images]}
        receipt = verify_review(cameras, arguments, report, result)
        accept_args = {"proposal": report["proposal"]}
        parameters = {k: report[k] for k in ("parent", "donor", "candidate", "cameras", "proposal")}
        edit = apply_tube_extension(self.fresh(), **parameters)
        edit.update(revision=1, changedFaces=len(self.added))
        expected = {"operation": "tube_extension", "parameters": parameters}
        self.assertEqual(verify_edit(receipt, accept_args, edit), expected)
        for key, value in (
            ("visiblePixels", [[0, 0, 0], [0, 0, 0]]),
            ("views", list(reversed(report["views"]))),
            ("nativeMaskSha256", "untrusted"),
            ("introducedRimEdges", 0),
        ):
            with self.assertRaises(ValueError):
                verify_review(cameras, arguments, dict(report, **{key: value}), result)
        with self.assertRaises(ValueError):
            verify_review(cameras, arguments, report, {"content": list(reversed(result["content"]))})
        for key, value in (("donorName", "Renamed"), ("rasterSha256", ["0" * 64] * 2), ("changedFaces", 0)):
            with self.assertRaises(ValueError):
                verify_edit(receipt, accept_args, dict(edit, **{key: value}))
        for name in ("donor", "proposal", "cameras"):
            wrong = deepcopy(parameters)
            if name == "donor":
                wrong[name] = 7
            elif name == "proposal":
                wrong[name] = "1" * 64
            else:
                wrong[name][0][0] += 5.0
            scene = self.fresh()
            with self.assertRaises(ValueError):
                apply_tube_extension(scene, **wrong)
            np.testing.assert_array_equal(scene.regions.labels, self.scene.regions.labels)


if __name__ == "__main__":
    unittest.main()
