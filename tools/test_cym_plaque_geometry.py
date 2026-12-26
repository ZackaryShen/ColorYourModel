"""Regress broad cap and closed-step evidence on analytic height fields."""

import unittest
from dataclasses import replace

import numpy as np
from cym_plaque_geometry import PlaqueView, propose_plaque_candidate
from cym_relief_geometry import RELIEF_SAMPLE_SCALE, ReliefView
from cym_views import _camera, _rasterize


def _surface(kind, grid=141):
    line = np.linspace(-1.0, 1.0, grid)
    x, y = np.meshgrid(line, line)
    body = -0.17 * x * x - 0.11 * y * y + 0.035 * x * y
    lift = np.zeros_like(body)
    if kind in ("pad", "tilted pad", "thin hollow frame"):
        angle = 0.45 if kind == "tilted pad" else 0.0
        u = x * np.cos(angle) + y * np.sin(angle)
        w = -x * np.sin(angle) + y * np.cos(angle)
        if kind == "thin hollow frame":
            radius = np.hypot(np.maximum(abs(u) - 0.25, 0.0), np.maximum(abs(w) - 0.17, 0.0))
            margin = np.minimum(0.24 - radius, radius - 0.154)
        else:
            radius = np.hypot(np.maximum(abs(u) - 0.24, 0.0), w)
            margin = 0.255 - radius
        ramp = np.clip((margin + 0.03) / 0.06, 0.0, 1.0)
        cap = 0.11 + 0.027 * u - 0.037 * w
        lift = (0.5 - 0.5 * np.cos(np.pi * ramp)) * (cap - body)
    elif kind == "cheek":
        body += 0.15 * np.exp(-((x - 0.10) ** 2 + (y + 0.03) ** 2) / 0.23)
    elif kind == "cloud":
        body += 0.15 * np.exp(-(x * x / 0.09 + y * y / 0.085))
    elif kind == "open step":
        body += 0.10 * np.tanh(80 * x)
    else:
        raise ValueError(kind)
    v = np.stack((x, -body - lift, -y), axis=-1).reshape(-1, 3)
    a = np.arange(grid * grid, dtype=np.uint32).reshape(grid, grid)[:-1, :-1].ravel()
    f = np.concatenate((np.c_[a, a + grid, a + 1], np.c_[a + 1, a + grid, a + grid + 1]))
    averaged_lift = lift.ravel()[f].mean(axis=1)
    return v, f, averaged_lift


def _view(vertices, faces, azimuth, elevation, resolution):
    margin = round(resolution / 6)
    box = margin, margin, resolution - margin - 1, resolution - margin - 1
    basis = _camera(azimuth, elevation)
    scale = resolution / 2.16
    screen = (vertices @ basis.T * scale).astype(np.float32)
    screen[:, :2] += resolution / 2
    indexes = np.arange(len(faces), dtype=np.int32)
    ids, depth = _rasterize(screen, faces, indexes, None, viewport=(resolution, resolution))
    half = resolution - 2 * margin
    samples, _ = _rasterize(
        RELIEF_SAMPLE_SCALE * (screen - np.array([margin, margin, 0.0], np.float32)),
        faces,
        indexes,
        None,
        viewport=(RELIEF_SAMPLE_SCALE * half, RELIEF_SAMPLE_SCALE * half),
    )
    return PlaqueView(ReliefView(ids, depth, samples, box, basis[-1]), basis, scale)


def _views(vertices, faces, resolution=450):
    return tuple(_view(vertices, faces, az, el, resolution) for az, el in ((0.0, 0.0), (19.0, 9.0)))


class PlaqueGeometryTests(unittest.TestCase):
    def test_wide_cap_matches_native_faces_with_a_closed_perimeter(self):
        for kind, resolution in (("pad", 450), ("tilted pad", 720)):
            with self.subTest(kind=kind):
                v, f, lift = _surface(kind)
                result = propose_plaque_candidate(f, _views(v, f, resolution))
                near_zero = lift <= 0.01 * lift.max()
                core = lift >= 0.20 * lift.max()
                self.assertGreater(np.count_nonzero(core[result.face_ids]) / core.sum(), 0.92)
                self.assertLess(np.mean(near_zero[result.face_ids]), 0.02)
                self.assertEqual(result.face_ids.dtype, np.uint32)
                self.assertEqual(sum(result.component_sizes), len(result.face_ids))
                self.assertGreater(len(result.boundary_edges), 0)
                self.assertEqual(len(result.view_pairs), 1)
                self.assertGreaterEqual(result.view_pairs[0]["angleDegrees"], 15.0)
                self.assertLess(result.view_pairs[0]["capNormalDifference"], 2.0)
                self.assertTrue(
                    all(item["caps"][0]["closedStepFraction"] >= 0.85 for item in result.view_stats)
                )
                if resolution > 600:
                    self.assertTrue(all(item["detectorScale"] < 1.0 for item in result.view_stats))

    def test_smooth_anatomy_open_steps_and_thin_frames_are_deferred(self):
        for kind in ("cheek", "cloud", "open step", "thin hollow frame"):
            with self.subTest(kind=kind):
                v, f, _ = _surface(kind)
                result = propose_plaque_candidate(f, _views(v, f))
                self.assertEqual(result.face_ids.size, 0)
                self.assertEqual(result.view_pairs, ())

    def test_close_cameras_and_different_native_faces_cannot_confirm(self):
        v, f, _ = _surface("pad")
        first, second = _views(v, f)
        repeat = propose_plaque_candidate(f, (first, first))
        self.assertEqual(repeat.face_ids.size, 0)
        self.assertGreater(repeat.uncertain_face_ids.size, 0)

        def other_part(ids):
            return np.where(ids >= 0, ids + len(f), ids)

        old = second.relief
        second = replace(
            second,
            relief=replace(
                old, face_ids=other_part(old.face_ids), sample_face_ids=other_part(old.sample_face_ids)
            ),
        )
        combined = np.concatenate((f, f + len(v)))
        independent = propose_plaque_candidate(combined, (first, second))
        self.assertEqual(independent.face_ids.size, 0)
        self.assertGreater(independent.uncertain_face_ids.size, 0)

    def test_parent_and_calibrated_basis_are_validated(self):
        v, f, lift = _surface("pad")
        first, second = _views(v, f)
        scoped = propose_plaque_candidate(f, (first, second), allowed_faces=lift <= 0.01 * lift.max())
        self.assertEqual(scoped.face_ids.size, 0)
        with self.assertRaisesRegex(ValueError, "orthographic"):
            propose_plaque_candidate(f, (replace(first, camera_basis=first.camera_basis[[2, 0, 1]]), second))


if __name__ == "__main__":
    unittest.main()
