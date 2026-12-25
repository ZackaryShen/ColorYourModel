"""Native winding, partial subdivision and visibility tests for fold overlays."""

from io import BytesIO
import json
import unittest

import numpy as np
from PIL import Image

from cym_folds import render_folds
from cym_views import SIZE, Views


class _Mesh:
    def __init__(self, vertices, faces):
        self.v = np.asarray(vertices, dtype=np.float32)
        self.f = np.asarray(faces, dtype=np.uint32)
        self.labels = np.arange(len(faces), dtype=np.uint32) + 1
        self.views = Views(self.v, self.f, self.labels, history_size=4)

    def top_view(self, **kwargs):
        return self.views.render(0, 90, **kwargs)[1]['view_id']


def _fold(height, split=False):
    points = [(-1., -1., height), (0., -1., 0.), (1., -1., height),
              (-1., 1., height), (0., 1., 0.), (1., 1., height)]
    faces = [(0, 1, 4), (0, 4, 3), (1, 2, 5), (1, 5, 4)]
    if split:
        points.append((0., 0., 0.))
        faces[3:] = [(1, 5, 6), (6, 5, 4)]
    return points, faces


class FoldTests(unittest.TestCase):
    def inspect(self, mesh, view=None):
        if view is None:
            view = mesh.top_view()
        original_frame, _ = mesh.views._get_frame(view)
        before = mesh.views.pick(view, SIZE // 2, SIZE // 2)
        jpeg, stats = render_folds(mesh, view)
        json.dumps(stats, allow_nan=False)
        image = Image.open(BytesIO(jpeg))
        self.assertEqual(image.size, (SIZE, SIZE))
        self.assertEqual(image.format, 'JPEG')
        self.assertEqual(stats['view_id'], view)
        self.assertEqual(len(mesh.views._history), 1)
        self.assertIs(mesh.views._get_frame(view)[0], original_frame)
        after = mesh.views.pick(view, SIZE // 2, SIZE // 2)
        self.assertEqual(before, after)
        return np.asarray(image), stats

    def test_native_convex_ridge_and_concave_valley_have_opposite_signs(self):
        for height, expected, wrong in ((-.8, 'convex', 'concave'), (.8, 'concave', 'convex')):
            with self.subTest(height=height):
                image, stats = self.inspect(_Mesh(*_fold(height)))
                self.assertEqual(stats[expected + 'Edges'], 1)
                self.assertEqual(stats[wrong + 'Edges'], 0)
                red, _, blue = image[SIZE // 2, SIZE // 2].astype(int)
                self.assertGreater(red - blue if expected == 'convex' else blue - red, 75)
                self.assertEqual(stats['legend'][0]['label'], 'Convex ridge')
                self.assertEqual(stats['legend'][1]['label'], 'Concave valley')

    def test_gentle_coplanar_and_open_mesh_edges_stay_gray(self):
        for height in (0., .03):
            with self.subTest(height=height):
                image, stats = self.inspect(_Mesh(*_fold(height)))
                self.assertEqual(stats['convexEdges'] + stats['concaveEdges'], 0)
                red, _, blue = image[SIZE // 2, SIZE // 2].astype(int)
                self.assertLess(abs(red - blue), 12)

    def test_nonmanifold_edge_does_not_show_a_fold(self):
        points, faces = _fold(-.8)
        points.append((0., 0., .5))
        faces.append((4, 1, 6))
        _, stats = self.inspect(_Mesh(points, faces))
        self.assertEqual(stats['convexEdges'] + stats['concaveEdges'], 0)

    def test_wrongly_wound_adjacency_and_opposite_coplanar_faces_stay_gray(self):
        points, faces = _fold(-.8)
        faces[2:] = [face[::-1] for face in faces[2:]]
        _, stats = self.inspect(_Mesh(points, faces))
        self.assertEqual(stats['convexEdges'] + stats['concaveEdges'], 0)
        _, stats = self.inspect(_Mesh([(-1, -1, 0), (1, -1, 0), (0, 1, 0)],
                                     [(0, 1, 2), (1, 0, 2)]))
        self.assertEqual(stats['convexEdges'] + stats['concaveEdges'], 0)

    def test_higher_surface_hides_both_incident_faces(self):
        points, faces = _fold(-.8)
        points.extend([(-1., -1., 1.), (1., -1., 1.), (1., 1., 1.), (-1., 1., 1.)])
        faces.extend([(6, 7, 8), (6, 8, 9)])
        _, stats = self.inspect(_Mesh(points, faces))
        self.assertEqual(stats['visibleFaces'], 2)
        self.assertEqual(stats['convexPixels'] + stats['concavePixels'], 0)

    def test_partial_depth_occlusion_does_not_extend_a_fold(self):
        points, faces = _fold(-.8)
        points.extend([(-1., 0., 1.), (1., 0., 1.), (1., 1., 1.), (-1., 1., 1.)])
        faces.extend([(6, 7, 8), (6, 8, 9)])
        image, stats = self.inspect(_Mesh(points, faces))
        self.assertEqual(stats['convexEdges'], 1)
        upper = image[SIZE // 4, SIZE // 2].astype(int)
        lower = image[3 * SIZE // 4, SIZE // 2].astype(int)
        self.assertLess(abs(upper[0] - upper[2]), 12)
        self.assertGreater(lower[0] - lower[2], 70)

    def test_a_clipped_fold_leaves_no_line_on_the_remaining_face(self):
        mesh = _Mesh(*_fold(-.8))
        view = mesh.top_view(clip=[1., 0., 0., -.25])
        _, stats = self.inspect(mesh, view)
        self.assertGreater(stats['visibleFaces'], 0)
        self.assertEqual(stats['convexPixels'] + stats['concavePixels'], 0)

    def test_valid_subdivision_is_rendered_as_two_short_segments(self):
        mesh = _Mesh(*_fold(-.8, split=True))
        _, stats = self.inspect(mesh)
        self.assertEqual(stats['subdivisionEdges'], 2)
        self.assertEqual(stats['convexEdges'], 2)
        self.assertEqual(stats['concaveEdges'], 0)

    def test_one_folded_short_edge_does_not_color_the_full_long_edge(self):
        points, _ = _fold(0.)
        points[2] = (1., -1., -.8)
        points.append((0., 0., 0.))
        faces = [(0, 1, 4), (0, 4, 3), (1, 2, 6), (2, 5, 6), (6, 5, 4)]
        image, stats = self.inspect(_Mesh(points, faces))
        self.assertEqual(stats['subdivisionEdges'], 1)
        upper = image[SIZE // 4, SIZE // 2].astype(int)
        lower = image[3 * SIZE // 4, SIZE // 2].astype(int)
        self.assertLess(abs(upper[0] - upper[2]), 12)
        self.assertGreater(lower[0] - lower[2], 70)

    def test_stale_view_is_rejected(self):
        mesh = _Mesh(*_fold(-.8))
        view = mesh.top_view()
        mesh.views.set_labels(mesh.labels)
        with self.assertRaisesRegex(ValueError, 'current view'):
            render_folds(mesh, view)


if __name__ == '__main__':
    unittest.main()
