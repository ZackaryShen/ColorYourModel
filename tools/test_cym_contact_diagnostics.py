"""Check that rejected contact selections identify the inputs to correct."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_contact import _intersect_silhouettes, contact_faces, contact_samples, silhouette_cutters
from cym_outline_diagnostics import SilhouetteCutters
from cym_scene import Scene
from test_cym_regions import cube


class ContactDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        vertices, faces = cube()
        path = Path(directory.name) / 'plate.json'
        path.write_text(json.dumps(dict(vertices=vertices.tolist(), faces=faces.tolist(),
                                        labels=[1] * len(faces))))
        self.scene = Scene(path)
        self.front, self.side = (self.scene.render(azimuth, 0)[1]['view_id']
                                 for azimuth in (0, 90))

    def test_distinguishes_expired_view_from_bad_sample_count(self):
        with self.assertRaisesRegex(ValueError, f'{self.front}.*received 0'):
            contact_samples(self.scene, {self.front: [], self.side: [[384, 384]]})
        self.scene.modify('reset')
        with self.assertRaisesRegex(ValueError, f'{self.front}.*no longer current.*new view_id'):
            contact_samples(self.scene, {self.front: [[384, 384]], self.side: [[384, 384]]})

    def test_background_identifies_view_and_pixel(self):
        with self.assertRaisesRegex(ValueError, rf'background.*{self.front}.*\[0, 1\]'):
            contact_samples(self.scene, {self.front: [[0, 1]], self.side: [[384, 384]]})

    def test_wrong_parent_reports_actual_label_and_keeps_other_causes_separate(self):
        vertices = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0],
                             [3, 0, 0], [4, 0, 0], [3, 1, 0]], float)
        faces = np.array([[0, 1, 2], [3, 4, 5], [0, 1, 1]])
        labels = np.array([7, 1, 1])
        with self.assertRaises(ValueError) as error:
            contact_faces(vertices, faces, labels, [1], [0, 1, 2], 180, 'box',
                          start=[-1, -1, -1], end=[2, 2, 2], radius=0)
        message = str(error.exception)
        self.assertIn('Outside solid (faces): [1]', message)
        self.assertIn('Degenerate (faces): [2]', message)
        self.assertIn('Wrong parent (face to actual label): {0: 7}', message)
        self.assertIn('Expected parent labels: [1]', message)
        np.testing.assert_array_equal(labels, [7, 1, 1])

    def test_clip_reports_relevant_pixel_bounds_without_editing(self):
        outlines = {view: [[300, 300], [500, 300], [500, 500], [300, 500]]
                    for view in (self.front, self.side)}
        observations = {view: [[384, 384]] for view in outlines}
        shape = silhouette_cutters(self.scene, outlines, observations)
        with self.assertRaises(ValueError) as error:
            self.scene.modify('contact', parents=[1], name='test', angle=180, **shape)
        message = str(error.exception)
        self.assertIn('Outline 1 clips sampled triangles', message)
        self.assertIn('Projected corners (pixels)', message)
        self.assertIn(f'View 1 {self.front!r}', message)
        self.assertIn('picked in view', message)
        self.assertIn('Projection does not verify visibility', message)
        self.assertIn('Outline bounds (pixels): [[300.0, 300.0], [500.0, 500.0]]', message)
        self.assertEqual(self.scene.revision, 0)
        self.assertEqual(self.scene.steps, [])
        np.testing.assert_array_equal(self.scene.regions.labels, self.scene.base)


    def test_cross_view_failure_reports_closest_corner_and_preserves_cut_protocol(self):
        vertices = np.array([[12., 3., 0.], [12., 5., 0.], [8., 4., 0.]])
        faces = np.array([[0, 1, 2]])
        square = [[0, 0], [10, 0], [10, 10], [0, 10]]
        cutters = SilhouetteCutters([('front', 0, 0), ('side', 90, 0)], {0: [(2, 49, 70)]})
        cutters.extend(self._numeric_cutters(square))
        expected = json.dumps(self._numeric_cutters(square), sort_keys=True)
        self.assertEqual(json.dumps(cutters, sort_keys=True), expected)
        with self.assertRaises(ValueError) as error:
            _intersect_silhouettes(vertices, faces, cutters, [0])
        message = str(error.exception)
        self.assertIn("View 1 'front' (azimuth 0°, elevation 0°)", message)
        self.assertIn('face 0 picked in view 2 at [49, 70]: 2/3 corners outside', message)
        self.assertIn('nearest corner [12.0, 3.0] to contour [10.0, 3.0]', message)
        self.assertIn('2.00–2.00 px', message)
        self.assertEqual(json.dumps(cutters, sort_keys=True), expected)

    def test_inside_corners_still_report_concave_edge_crossing(self):
        vertices = np.array([[.2, 3., 0.], [3.8, 3., 0.], [.3, .5, 0.]])
        faces = np.array([[0, 1, 2]])
        notch = [[0, 0], [4, 0], [4, 4], [3, 4], [3, 1], [1, 1], [1, 4], [0, 4]]
        with self.assertRaisesRegex(ValueError, 'corners are inside but a triangle edge crosses a concave'):
            _intersect_silhouettes(vertices, faces, self._numeric_cutters(notch), [0])

    @staticmethod
    def _numeric_cutters(polygon):
        common = dict(origin=[0, 0, 0], span=[-20, 20], pixels_per_unit=1., center_pixel=[0, 0])
        return [dict(common, basis=np.eye(3).tolist(), profile=polygon),
                dict(common, basis=[[0, 1, 0], [0, 0, 1], [1, 0, 0]],
                     profile=[[-2, -2], [20, -2], [20, 2], [-2, 2]])]
