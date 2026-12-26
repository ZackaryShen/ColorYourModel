"""Verify pre-cut contact bounds with the real OpenSCAD extrusion backend."""

import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from cym_contact import _intersect_silhouettes
from cym_contact_envelope import build_contact_envelope
from cym_export_constraints import _extrusion
from cym_scene import Scene
from cym_solid import solid_profile
from scipy.spatial.transform import Rotation
from test_cym_regions import cube


def plate():
    vertices, faces = cube()
    target = (vertices - 0.5) * [2.0, 0.8, 0.7]
    offsets = [[15, 0, 0], [0, 15, 0]]
    decoys = [vertices - 0.5 + offset for offset in offsets]
    # Its centroid is in the target, yet two original corners reach far beyond it.
    straddler = [[-24, -0.12, 0], [24, -0.12, 0], [0, 0.36, 0.12]]
    return np.r_[target, *decoys, straddler], np.r_[
        faces, faces + 8, faces + 16, [[24, 25, 26]]
    ]


@unittest.skipUnless(
    shutil.which("node")
    and (Path(__file__).resolve().parents[1] / "node_modules/openscad-wasm").is_dir(),
    "Install Node and run npm ci for OpenSCAD solids",
)
class ContactEnvelopeTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "white.json"
        self.vertices, self.faces = plate()
        self.scene = self.new_scene(self.vertices)
        self.cameras = [[0, 15, 1, None], [90, 20, 1, None]]
        self.observations = [
            {"positive": [4], "negative": [16]},
            {"positive": [6], "negative": [30]},
        ]

    def new_scene(self, vertices, faces=None):
        faces = self.faces if faces is None else faces
        self.path.write_text(
            json.dumps(
                {
                    "vertices": vertices.tolist(),
                    "faces": faces.tolist(),
                    "labels": [1] * len(faces),
                }
            )
        )
        return Scene(self.path)

    def test_extrusions_match_real_native_mask_without_clipping_face_corners(self):
        before = self.scene.regions.labels.copy()
        with patch("cym_solid.solid_profile", wraps=solid_profile) as backend:
            cutters, admitted = build_contact_envelope(
                self.scene, self.cameras, self.observations
            )
            self.assertEqual(backend.call_count, 2)
        self.assertEqual(admitted.dtype, bool)
        self.assertEqual(admitted.shape, (len(self.faces),))
        self.assertTrue(admitted[:12].all())
        self.assertFalse(admitted[12:].any())
        for cutter in cutters:
            source = _extrusion(cutter)
            self.assertIn("multmatrix(", source)
            self.assertIn("linear_extrude", source)
            self.assertGreater(np.linalg.det(cutter["basis"]), 0.99)
        direct = _intersect_silhouettes(
            self.scene.v.astype(float), self.scene.f, cutters, [4, 6]
        )
        np.testing.assert_array_equal(direct, admitted)
        np.testing.assert_array_equal(before, self.scene.regions.labels)
        self.assertEqual(self.scene.revision, 0)

    def test_pose_scale_and_off_axis_cameras_keep_a_thin_target(self):
        angle = 37
        rotation = Rotation.from_euler("z", angle, degrees=True).as_matrix()
        for scale in (0.001, 1000.0):
            with self.subTest(scale=scale):
                translated = np.array([25, -13, 7]) * scale
                scene = self.new_scene(self.vertices @ rotation.T * scale + translated)
                cameras = [
                    [angle, 15, 1, None],
                    [angle + 90, 20, 1, None],
                    [angle + 226, -28, 1, translated.tolist()],
                ]
                observations = [
                    *self.observations,
                    {"positive": [10], "negative": [20]},
                ]
                cutters, admitted = build_contact_envelope(scene, cameras, observations)
                self.assertEqual(len(cutters), 3)
                self.assertTrue(admitted[:12].all())
                self.assertFalse(admitted[12:].any())

    def test_four_views_keep_a_curved_open_shell_without_admitting_distant_faces(self):
        count = 16
        angle = np.arange(count) * 2 * np.pi / count
        circle = np.column_stack((np.cos(angle), np.sin(angle), np.zeros(count)))
        low = np.arange(count)
        high = (low + 1) % count
        wall = np.r_[
            np.column_stack((low, high, low + count)),
            np.column_stack((high, high + count, low + count)),
        ]
        far, cube_faces = cube((14, 15, 0))
        scene = self.new_scene(
            np.r_[circle, circle + [0, 0, 0.6], far],
            np.r_[wall, cube_faces + 2 * count],
        )
        cameras = [[az, 15, 1, None] for az in (0, 90, 180, 270)]
        samples = [
            {"positive": [a], "negative": [2 * count + b]}
            for a, b in ((12, 4), (0, 6), (4, 8), (8, 10))
        ]
        cutters, admitted = build_contact_envelope(scene, cameras, samples)
        self.assertEqual(len(cutters), 4)
        self.assertTrue(admitted[: 2 * count].all())
        self.assertFalse(admitted[2 * count :].any())

    def test_nearly_aligned_and_opposing_cameras_fail_before_the_backend(self):
        for angle in (0, 29, 151, 180):
            with self.subTest(angle=angle), patch("cym_solid.solid_profile") as backend:
                cameras = [[0, 0, 1, None], [angle, 0, 1, None]]
                with self.assertRaisesRegex(ValueError, "30–150"):
                    build_contact_envelope(self.scene, cameras, self.observations)
                backend.assert_not_called()

    def test_zoom_changes_do_not_rescale_a_world_space_envelope(self):
        cameras = [[0, 0, 0.0001, None], [90, 0, 0.0001, None]]
        low, admitted = build_contact_envelope(self.scene, cameras, self.observations)
        wide, expected = build_contact_envelope(
            self.scene,
            [[az, el, 1, focus] for az, el, _, focus in cameras],
            self.observations,
        )
        self.assertTrue(admitted[:12].all())
        self.assertFalse(admitted[12:].any())
        np.testing.assert_array_equal(admitted, expected)
        self.assertEqual([c["profile"] for c in low], [c["profile"] for c in wide])

    def test_missing_mismatched_or_conflicting_samples_are_refused(self):
        left, right = self.observations
        invalid = [
            ([self.cameras[0]], self.observations),
            (self.cameras, [left]),
            (self.cameras, [left, {**right, "negative": [4]}]),
            (self.cameras, [left, {**right, "positive": [len(self.faces)]}]),
        ]
        for cameras, observations in invalid:
            with (
                self.subTest(cameras=cameras, observations=observations),
                patch("cym_solid.solid_profile") as backend,
            ):
                with self.assertRaises(ValueError):
                    build_contact_envelope(self.scene, cameras, observations)
                backend.assert_not_called()

    def test_backend_failure_is_propagated(self):
        error = RuntimeError("OpenSCAD profile did not render")
        with patch("cym_solid.solid_profile", side_effect=error) as backend:
            with self.assertRaises(RuntimeError) as caught:
                build_contact_envelope(self.scene, self.cameras, self.observations)
            self.assertIs(caught.exception, error)
            backend.assert_called_once()


if __name__ == "__main__":
    unittest.main()
