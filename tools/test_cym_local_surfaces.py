"""Fittings and relief must remain parent-scoped, reviewable and replayable."""

import json
import unittest
from base64 import b64encode
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_panel_review import accept_panels, inspect_panels, verify_review
from cym_scene import Scene
from test_cym_fit_geometry import _fixture, _warped_end
from test_cym_relief_geometry import _surface
from test_cym_socket_geometry import _RECTANGLE, _recess


class LocalSurfaceTests(unittest.TestCase):
    def test_warped_end_replays_its_original_revision_instead_of_expanding_old_masks(self):
        from cym_panel_review import _CURRENT_DETAIL

        v, f, cap = _warped_end("warp")
        for version in (None, 2, 3):
            with self.subTest(version=version):
                scene = self.scene(v, f)
                with patch.dict(_CURRENT_DETAIL, {"fittings": version}):
                    inventory, _ = inspect_panels(scene, label=1, feature="fittings")
                    row = inventory["parents"][0]["candidates"][0]
                    views = [scene.render(**cam)[1]["view_id"] for cam in row["suggestedViews"]]
                    report, _ = inspect_panels(scene, 1, views, [row["id"]], feature="fittings")
                    accept_panels(scene, report["proposal"], {"Contact": row["id"]})
                params = scene.steps[-1]["parameters"]
                self.assertEqual(params.get("detail_version"), version)
                other = self.scene(v, f)
                other.modify("panel_cuts", **params)
                np.testing.assert_array_equal(scene.regions.labels, other.regions.labels)
                if version == 3:
                    np.testing.assert_array_equal(scene.regions.labels == 2, cap)
                else:
                    self.assertLess(np.count_nonzero(scene.regions.labels == 2), cap.sum())

    def test_camera_suggestions_respect_actual_raster_limits_and_leave_inputs_intact(self):
        from cym_local_surfaces import reviewable_views

        v, f, _, _ = _recess(_RECTANGLE)
        scene = self.scene(v, f)
        shots = [{"azimuth": 0, "elevation": 85, "zoom": 4, "focus": [0, 0, 0]}]
        with patch("cym_local_surfaces._raster_faces", side_effect=[None, np.array([0, 2])]):
            result = reviewable_views(scene, shots)
        self.assertEqual(len(result), 1)
        self.assertLess(result[0]["zoom"], 4)
        self.assertEqual(shots[0]["zoom"], 4)
        with patch("cym_local_surfaces._raster_faces", return_value=None):
            self.assertEqual(reviewable_views(scene, shots), [])

    def scene(self, v, f):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "mesh.json"
        path.write_text(json.dumps({"vertices": v.tolist(), "faces": f.tolist(), "labels": [1] * len(f)}))
        scene = Scene(path)
        scene.names = {1: "Body"}
        return scene

    def test_positive_fit_requires_solid_and_fails_without_partial_labels(self):
        vertices, faces, role = _fixture("tenon")
        scene = self.scene(vertices, faces)
        options, _ = inspect_panels(scene, label=1, feature="fittings")
        row = next(r for r in options["parents"][0]["candidates"] if r["method"] == "protruding_tenon")
        views = [scene.render(**view)[1]["view_id"] for view in row["suggestedViews"]]
        report, _ = inspect_panels(scene, 1, views, [row["id"]], feature="fittings")
        self.assertTrue(report["candidates"][0]["ready"])
        with patch("cym_fit_geometry.validate_fit_constraint", return_value=False) as reject:
            with self.assertRaisesRegex(ValueError, "constraint"):
                accept_panels(scene, report["proposal"], {"Joint": row["id"]})
            reject.assert_called_once()
        self.assertFalse(scene.steps)
        self.assertEqual(scene.names, {1: "Body"})
        np.testing.assert_array_equal(scene.regions.labels, 1)
        report, _ = inspect_panels(scene, 1, views, [row["id"]], feature="fittings")
        accept_panels(scene, report["proposal"], {"Joint": row["id"]})
        np.testing.assert_array_equal(scene.regions.labels == 2, np.isin(role, [-2, 2]))

    def test_dome_proof_requires_its_native_profile_at_confirmation_and_replay(self):
        from test_cym_domed_geometry import _spherical_cap

        v, f, bands = _spherical_cap()
        scene = self.scene(v, f)
        with patch("cym_domed_geometry.validate_domed_constraint", return_value=False) as reject:
            options, _ = inspect_panels(scene, label=1, feature="domes")
            row = options["parents"][0]["candidates"][0]
            self.assertEqual(row["method"], "domed_detail")
            ids = [scene.render(**c)[1]["view_id"] for c in row["suggestedViews"]]
            report, _ = inspect_panels(scene, 1, ids, [1], feature="domes")
            self.assertTrue(report["candidates"][0]["ready"])
            reject.assert_not_called()
            with self.assertRaisesRegex(ValueError, "constraint"):
                accept_panels(scene, report["proposal"], {"Fastener": 1})
            reject.assert_called_once()
            self.assertFalse(scene.steps)
        report, _ = inspect_panels(scene, 1, ids, [1], feature="domes")
        accept_panels(scene, report["proposal"], {"Fastener": 1})
        self.assertTrue(np.array_equal(scene.regions.labels == 2, bands >= 3))
        params = scene.steps[-1]["parameters"]
        self.assertEqual(params["detail_version"], 3)
        for version in (2, 3.0, 4):
            with self.assertRaises(ValueError):
                self.scene(v, f).modify("panel_cuts", **{**params, "detail_version": version})
        other = self.scene(v, f)
        other.modify("panel_cuts", **params)
        np.testing.assert_array_equal(other.regions.labels, scene.regions.labels)
        with self.assertRaises(ValueError):
            self.scene(v, f).modify("panel_cuts", **{**params, "feature": "fittings"})

    def test_recover_one_unassigned_cap_without_grouping_or_naming_the_leftovers(self):
        from cym_paint_groups import preserved_parts
        from test_cym_domed_geometry import _spherical_cap

        v, f, bands = _spherical_cap()
        labels = np.where(np.isin(bands, [1, 2]), 3, 19)
        scene = self.scene(v, f)
        scene.regions.labels[:] = labels
        scene.views.set_labels(labels)
        scene.names = {3: "Coat"}
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        prior = Path(directory.name) / "prior.json"
        prior.write_text(
            json.dumps({"meshSha256": scene.fingerprint, "labels": labels.tolist(), "names": scene.names})
        )
        summary, _ = inspect_panels(scene, feature="domes")
        item = next(x for x in summary["parents"] if x["label"] == 19)
        self.assertIsNone(item["name"])
        with self.assertRaises(ValueError):
            inspect_panels(scene, 19, feature="fittings")
        views = [scene.render(az, el)[1]["view_id"] for az, el in [(0, 42), (90, 38)]]
        report, _ = inspect_panels(scene, 19, views, feature="domes")
        self.assertTrue(report["candidates"][0]["ready"])
        accept_panels(scene, report["proposal"], {"Button": 1})
        self.assertNotIn(19, scene.names)
        np.testing.assert_array_equal(scene.regions.labels == 20, bands >= 3)
        np.testing.assert_array_equal(scene.regions.labels == 3, labels == 3)
        self.assertEqual(preserved_parts(scene, prior)[0], [])
        scene.regions.labels[np.flatnonzero(bands >= 3)[0]] = 19
        with self.assertRaises(ValueError):
            preserved_parts(scene, prior)

    def test_flat_plaque_review_is_bound_to_its_view_boxes_and_surface_model(self):
        from test_cym_plaque_geometry import _surface as plaque

        v, f, lift = plaque("pad")
        scene = self.scene(v, f)
        ids = [scene.render(az, 0)[1]["view_id"] for az in (-19, 19)]
        boxes = [[152, 152, 615, 615]] * 2
        review, images = inspect_panels(scene, 1, ids, feature="plaque", boxes=boxes)
        self.assertEqual(len(images), 2)
        self.assertTrue(review["candidates"][0]["ready"])
        self.assertEqual(review["candidates"][0]["method"], "raised_plaque")
        accept_panels(scene, review["proposal"], {"Plate": 1})
        selected = scene.regions.labels == 2
        self.assertGreater(selected[lift > 0.95 * lift.max()].mean(), 0.82)
        self.assertLess(selected[lift == 0].mean(), 0.01)
        params = scene.steps[-1]["parameters"]
        other = self.scene(v, f)
        other.modify("panel_cuts", **params)
        np.testing.assert_array_equal(scene.regions.labels, other.regions.labels)
        with self.assertRaises(ValueError):
            self.scene(v, f).modify("panel_cuts", **{**params, "feature": "relief"})

    def test_socket_and_remainder_are_independently_visible_and_replayable(self):
        v, f, _, inside = _recess(_RECTANGLE)
        scene = self.scene(v, f)
        options, _ = inspect_panels(scene, label=1, feature="fittings")
        row = next(r for r in options["parents"][0]["candidates"] if r["family"] == "socket")
        self.assertTrue(row["suggestedViews"])
        views = [scene.render(0, el)[1]["view_id"] for el in (90, 50)]
        report, images = inspect_panels(scene, 1, views, [row["id"]], feature="fittings")
        self.assertTrue(report["candidates"][0]["ready"])
        self.assertEqual(len(images), 2)
        accept_panels(scene, report["proposal"], {"Port": row["id"]})
        np.testing.assert_array_equal(scene.regions.labels == 2, inside)
        params = scene.steps[-1]["parameters"]
        self.assertEqual(params["detail_version"], 3)
        for bad in (None, False, 1, 2, 3.0, 4):
            altered = dict(params, detail_version=bad)
            if bad is None:
                del altered["detail_version"]
            with self.subTest(version=bad), self.assertRaises(ValueError):
                self.scene(v, f).modify("panel_cuts", **altered)
        second = self.scene(v, f)
        second.modify("panel_cuts", **params)
        np.testing.assert_array_equal(second.regions.labels, scene.regions.labels)
        scene.modify("undo")
        np.testing.assert_array_equal(scene.regions.labels, 1)
        with self.assertRaises(ValueError):
            self.scene(v, f).modify("panel_cuts", **{**params, "feature": None})

    def test_relief_boxes_are_evidence_and_never_define_the_mask_themselves(self):
        v, f, signal = _surface("branch")
        scene = self.scene(v, f)
        cameras = [{"azimuth": az, "elevation": 4} for az in (-18, 18)]
        meta = [scene.render(**camera)[1] for camera in cameras]
        ids = [m["view_id"] for m in meta]
        boxes = [[136, 136, 631, 631]] * 2
        args = {"label": 1, "view_ids": ids, "feature": "relief", "boxes": boxes}
        report, images = inspect_panels(scene, **args)
        self.assertTrue(report["candidates"][0]["ready"])
        receipt = {"content": [{"type": "image", "data": b64encode(photo).decode()} for photo in images]}
        views = {m["view_id"]: (scene.revision, np.array(m["camera"]["toward_camera"])) for m in meta}
        observed = dict(zip(ids, cameras, strict=True))
        verify_review(views, args, report, receipt, camera_arguments=observed)
        with self.assertRaises(ValueError):
            verify_review(
                views,
                {**args, "boxes": [[150, 120, 601, 630]] * 2},
                report,
                receipt,
                camera_arguments=observed,
            )
        altered = deepcopy(observed)
        altered[ids[0]]["zoom"] = 3
        with self.assertRaises(ValueError):
            verify_review(views, args, report, receipt, camera_arguments=altered)
        accept_panels(scene, report["proposal"], {"Emblem": 1})
        mask = scene.regions.labels == 2
        self.assertGreater(np.mean(mask[signal > 0.02]), 0.70)
        self.assertLess(np.mean(mask[signal == 0]), 0.005)
        params = scene.steps[-1]["parameters"]
        with self.assertRaises(ValueError):
            self.scene(v, f).modify("panel_cuts", **{**params, "boxes": [[135, 136, 631, 631]] * 2})

    def test_reject_unscoped_invalid_or_unobservable_requests(self):
        v, f, _, _ = _recess(_RECTANGLE)
        scene = self.scene(v, f)
        ids = [scene.render(0, el)[1]["view_id"] for el in (90, 50)]
        bad = [
            {"feature": "plaque", "label": 1, "view_ids": ids},
            {"feature": "domes", "view_ids": ids},
            {"feature": "domes", "label": 1, "view_ids": ids, "boxes": [[9, 12, 50, 60]] * 2},
            {"feature": "relief", "label": 1},
            {"feature": "fittings"},
            {"feature": "arbitrary", "label": 1},
            {"feature": "relief", "label": 1, "view_ids": ids, "boxes": [[8, 0, 799, 450]] * 2},
            {"feature": "relief", "label": 1, "view_ids": ids, "boxes": [[10, 0, 5, 450]] * 2},
            {"feature": "relief", "label": 1, "view_ids": ids, "boxes": [[10, 0, 65, 450]]},
            {"feature": "fittings", "label": 1, "boxes": [[10, 0, 65, 450]] * 2},
            {"label": 1, "view_ids": ids, "boxes": [[10, 0, 65, 450]] * 2},
        ]
        for request in bad:
            with self.subTest(request=request), self.assertRaises(ValueError):
                inspect_panels(scene, **request)
        with patch("cym_socket_geometry.propose_socket_candidates") as discovery:
            inspect_panels(scene, label=1)
            discovery.assert_not_called()
        self.assertFalse(scene.steps)
