"""Regress native raised-relief selection on analytic curved surfaces."""

import unittest
from dataclasses import replace

import numpy as np
from cym_relief_geometry import (
    RELIEF_SAMPLE_SCALE,
    ReliefView,
    propose_relief_candidate,
)
from cym_views import _camera, _rasterize


def _ridge(x, y, start, end, width, height):
    dx, dy = np.subtract(end, start)
    t = np.clip(((x - start[0]) * dx + (y - start[1]) * dy) / (dx * dx + dy * dy), 0.0, 1.0)
    distance = np.hypot(x - start[0] - t * dx, y - start[1] - t * dy)
    return height * np.where(distance < width, np.cos(np.pi * distance / (2 * width)) ** 2, 0.0)


def _surface(kind, grid=167):
    d = np.linspace(-1.0, 1.0, grid)
    x, y = np.meshgrid(d, d)
    base = -0.17 * x * x - 0.13 * y * y + 0.035 * x * y + 0.025 * y**3
    signal = np.zeros_like(base)
    if kind in ("branch", "turned branch"):
        angle = 0.55 if kind == "turned branch" else 0.0
        offset = 0.18 if angle else 0.0
        u = (x - offset) * np.cos(angle) + y * np.sin(angle)
        w = -(x - offset) * np.sin(angle) + y * np.cos(angle)
        segments = (
            ((0.0, 0.37), (0.0, -0.28), 0.065, 0.055),
            ((0.0, 0.18), (-0.27, -0.18), 0.06, 0.055),
            ((0.0, 0.06), (0.26, -0.22), 0.06, 0.056),
            ((0.0, -0.27), (0.07, -0.38), 0.072, 0.060),
        )
        signal = np.maximum.reduce([_ridge(u, w, *part) for part in segments])
    elif kind == "broad bulge":
        base += 0.115 * np.exp(-((x + 0.15) ** 2 + (y - 0.09) ** 2) / 0.30)
    elif kind == "crossing step":
        base += 0.095 * np.tanh(x * 110.0)
    elif kind == "compact boss":
        base += 0.075 * np.exp(-((x - 0.08) ** 2 + (y + 0.05) ** 2) / 0.005)
    elif kind != "smooth curve":
        raise ValueError(kind)
    vertices = np.stack((x, -(base + signal), -y), axis=-1).reshape(-1, 3)
    a = np.arange(grid * grid, dtype=np.uint32).reshape(grid, grid)[:-1, :-1].ravel()
    faces = np.concatenate(
        (np.stack((a, a + grid, a + 1), axis=1), np.stack((a + 1, a + grid, a + grid + 1), axis=1))
    )
    mean_height = signal.ravel()[faces].mean(axis=1)
    return vertices, faces, mean_height


def _view(vertices, faces, azimuth, elevation, size=400):
    margin = round(67 * size / 400)
    box = (margin, margin, size - margin - 1, size - margin - 1)
    basis = _camera(azimuth, elevation)
    projected = (vertices @ basis.T * (size / 2.3)).astype(np.float32)
    projected[:, :2] += size / 2
    all_ids = np.arange(len(faces), dtype=np.int32)
    ids, depth = _rasterize(projected, faces, all_ids, None, viewport=(size, size))
    x0, y0, x1, y1 = box
    crop = RELIEF_SAMPLE_SCALE * (projected - np.array([x0, y0, 0.0], dtype=np.float32))
    samples, _ = _rasterize(
        crop,
        faces,
        all_ids,
        None,
        viewport=(RELIEF_SAMPLE_SCALE * (x1 - x0 + 1), RELIEF_SAMPLE_SCALE * (y1 - y0 + 1)),
    )
    return ReliefView(ids, depth, samples, box, basis[2])


def _views(vertices, faces, size=400):
    return tuple(_view(vertices, faces, az, el, size) for az, el in ((0.0, 0.0), (-19.0, 8.0), (20.0, -8.0)))


class ReliefGeometryTests(unittest.TestCase):
    def test_curved_surface_branches_preserve_native_edges(self):
        for kind in ("branch", "turned branch"):
            with self.subTest(kind=kind):
                vertices, faces, height = _surface(kind)
                result = propose_relief_candidate(faces, _views(vertices, faces))
                self.assertGreater(len(result.face_ids), 0)
                self.assertEqual(result.face_ids.dtype, np.uint32)
                np.testing.assert_array_equal(result.face_ids, np.unique(result.face_ids))
                self.assertEqual(sum(result.component_sizes), len(result.face_ids))
                self.assertEqual(len(result.view_pairs), 3)
                self.assertFalse(np.intersect1d(result.face_ids, result.uncertain_face_ids).size)

                core = height >= 0.2 * height.max()
                outside = height <= 0.01 * height.max()
                self.assertGreater(np.count_nonzero(core[result.face_ids]) / core.sum(), 0.70)
                self.assertLess(np.mean(outside[result.face_ids]), 0.01)
                accepted = faces[result.face_ids]
                edges = np.sort(accepted[:, [[0, 1], [1, 2], [2, 0]]], axis=-1).reshape(-1, 2)
                keys, counts = np.unique(edges, axis=0, return_counts=True)
                np.testing.assert_array_equal(result.boundary_edges, keys[counts == 1])

    def test_large_closeup_uses_fixed_detector_scale(self):
        vertices, faces, height = _surface("branch")
        result = propose_relief_candidate(faces, _views(vertices, faces, size=768))
        self.assertTrue(all(stats["detectorScale"] < 1.0 for stats in result.view_stats))
        core = height >= 0.2 * height.max()
        self.assertGreater(np.count_nonzero(core[result.face_ids]) / core.sum(), 0.70)
        self.assertFalse(np.any(height[result.face_ids] <= 0.01 * height.max()))

    def test_smooth_surfaces_and_crossing_step_are_empty(self):
        for kind in ("smooth curve", "broad bulge", "crossing step"):
            with self.subTest(kind=kind):
                vertices, faces, _ = _surface(kind)
                result = propose_relief_candidate(faces, _views(vertices, faces)[:2])
                self.assertEqual(result.face_ids.size, 0)
                self.assertEqual(result.boundary_edges.shape, (0, 2))

    def test_compact_boss_is_a_geometric_candidate(self):
        vertices, faces, _ = _surface("compact boss")
        result = propose_relief_candidate(faces, _views(vertices, faces)[:2])
        self.assertGreater(result.face_ids.size, 0)

    def test_duplicate_direction_and_face_id_conflict_cannot_confirm(self):
        vertices, faces, _ = _surface("branch")
        first, second, _ = _views(vertices, faces)
        with self.assertRaisesRegex(ValueError, "15 degrees"):
            propose_relief_candidate(faces, (first, replace(second, toward_camera=first.toward_camera)))

        def other_part(ids):
            return np.where(ids >= 0, ids + len(faces), ids)

        second = replace(
            second, face_ids=other_part(second.face_ids), sample_face_ids=other_part(second.sample_face_ids)
        )
        both = np.concatenate((faces, faces + len(vertices)))
        result = propose_relief_candidate(both, (first, second))
        self.assertEqual(result.face_ids.size, 0)
        self.assertGreater(result.uncertain_face_ids.size, 0)

    def test_parent_mask_and_malformed_rasters(self):
        vertices, faces, _ = _surface("branch")
        first, second, _ = _views(vertices, faces)
        result = propose_relief_candidate(faces, (first, second), allowed_faces=np.zeros(len(faces), bool))
        self.assertEqual(result.face_ids.size, 0)
        self.assertEqual(result.uncertain_face_ids.size, 0)

        invalid = replace(first, sample_face_ids=first.face_ids)
        with self.assertRaisesRegex(ValueError, "double-resolution"):
            propose_relief_candidate(faces, (invalid, second))

        invalid_ids = first.sample_face_ids.copy()
        invalid_ids[0, 0] = len(faces)
        invalid = replace(first, sample_face_ids=invalid_ids)
        with self.assertRaisesRegex(ValueError, "native face IDs"):
            propose_relief_candidate(faces, (invalid, second))


if __name__ == "__main__":
    unittest.main()
