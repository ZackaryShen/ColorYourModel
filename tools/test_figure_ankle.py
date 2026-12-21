import copy
import json
import unittest

import numpy as np

from figure_ankle import ankle_constraints


def limb(*, flare=True, masked=False):
    z = np.linspace(0, 16, 81)
    angles = np.arange(36) * np.pi / 18
    radii = 1.4 + (1.4 * np.clip((6-z)/2, 0, 1) if flare else np.zeros(len(z)))
    vertices = np.stack((radii[:, None] * np.cos(angles),
                         radii[:, None] * np.sin(angles),
                         np.broadcast_to(z[:, None], (len(z), len(angles)))), axis=-1).reshape(-1, 3)
    faces = []
    for i in range(len(z) - 1):
        for j in range(len(angles)):
            a, b = len(angles)*i + j, len(angles)*i + (j+1) % len(angles)
            faces.extend([[a, b, b+len(angles)], [a, b+len(angles), a+len(angles)]])
    faces = np.array(faces)
    center = vertices[faces].mean(1)
    parent = np.ones(len(faces), bool)
    if masked:
        parent &= (center[:, 2] < 5.2) | (center[:, 0] >= 0)
    return vertices, faces, parent


def observations():
    def face(i, j):
        return 72 * i + 2 * j
    return [
        {'view': 'A', 'positive': [face(52, 1)], 'negative': [face(18, 1)]},
        {'view': 'B', 'positive': [face(51, 8)], 'negative': [face(16, 7)]},
        {'view': 'C', 'positive': [face(53, 30)], 'negative': [face(17, 15)]},
    ]


class AnkleConstraintsTest(unittest.TestCase):
    def test_rotation_scale_translation_and_shoe_polarity(self):
        v, f, parent = limb()
        rows = observations()
        retained, diagnostics = ankle_constraints(v, f, parent, rows, shoe_positive=False)
        self.assertEqual(retained, rows)
        self.assertIn('constraints', diagnostics, diagnostics)
        self.assertTrue(5 < diagnostics['center'][2] < 7)
        self.assertGreater(diagnostics['axis'][2], .99)

        along_x = np.array([[0, 0, 1], [1, 0, 0], [0, 1, 0]])
        move = np.array([15, -2, 20])
        reversed_rows = [{'view': r['view'], 'positive': r['negative'], 'negative': r['positive']}
                         for r in rows]
        transformed = v @ along_x.T * 3 + move
        _, flipped = ankle_constraints(transformed, f, parent, reversed_rows, shoe_positive=True)
        self.assertIn('constraints', flipped, flipped)
        for side, other in [('positive', 'negative'), ('negative', 'positive')]:
            self.assertEqual(diagnostics['constraints'][side], flipped['constraints'][other])
        np.testing.assert_allclose(flipped['center'], np.array(diagnostics['center']) @ along_x.T * 3 + move)
        self.assertAlmostEqual(flipped['radius'], diagnostics['radius']*3)
        json.dumps(flipped, allow_nan=False)

    def test_no_ankle_on_constant_width_tube(self):
        rows = observations()
        for masked in (False, True):
            with self.subTest(masked=masked):
                retained, diagnostics = ankle_constraints(
                    *limb(flare=False, masked=masked), rows, shoe_positive=False)
                self.assertEqual(retained, rows)
                self.assertNotIn('constraints', diagnostics)

    def test_shoe_marker_changes_do_not_move_the_section_planes(self):
        mesh = limb()
        rows = observations()
        _, original = ankle_constraints(*mesh, rows, shoe_positive=False)
        self.assertIn('constraints', original, original)

        rows[0]['negative'] = [72 * 21 + 2]
        _, moved = ankle_constraints(*mesh, rows, shoe_positive=False)
        self.assertIn('constraints', moved, moved)
        self.assertEqual(original['center'], moved['center'])
        self.assertEqual(original['constraints'], moved['constraints'])

    def test_missing_surface_does_not_close_with_an_assumed_chord(self):
        v, f, parent = limb()
        center = v[f].mean(1)
        angles = np.arctan2(center[:, 1], center[:, 0])
        keep = (angles < -2.6) | (angles > -2)
        mapping = np.cumsum(keep) - 1
        rows = observations()
        for row in rows:
            for side in ('positive', 'negative'):
                self.assertTrue(keep[row[side]].all())
                row[side] = mapping[row[side]].tolist()
        retained, diagnostics = ankle_constraints(v, f[keep], parent[keep], rows, shoe_positive=False)
        self.assertEqual(retained, rows)
        self.assertNotIn('constraints', diagnostics)

    def test_cross_section_can_use_other_labels_without_constraining_them(self):
        v, f, parent = limb(masked=True)
        rows, diagnostics = ankle_constraints(v, f, parent, observations(), shoe_positive=False)
        self.assertEqual(rows, observations())
        self.assertIn('constraints', diagnostics, diagnostics)
        self.assertLess(diagnostics['parentPerimeter'], diagnostics['perimeter'])
        self.assertTrue(all(parent[diagnostics['constraints'][side]].all()
                            for side in ('positive', 'negative')))

    def test_withdrawal_retains_camera_ids_and_leaves_original_for_holdout(self):
        rows = observations()
        rows[0]['positive'].append(72*15 + 18)
        original = copy.deepcopy(rows)
        retained, diagnostics = ankle_constraints(*limb(), rows, shoe_positive=False)
        self.assertEqual(retained, observations())
        self.assertEqual(rows, original)
        self.assertEqual(diagnostics['withdrawn']['A']['positive'], [72*15 + 18])
        self.assertNotIn('view', diagnostics['constraints'])

    def test_shoe_tongue_marker_cannot_hide_a_supported_ankle(self):
        rows = observations()
        misplaced = 72*20 + 12
        rows[1]['positive'].append(misplaced)
        _, default = ankle_constraints(*limb(), rows, shoe_positive=False)
        self.assertNotIn('constraints', default)
        retained, fitted = ankle_constraints(*limb(), rows, shoe_positive=False, allow_outlier=True)
        self.assertIn('constraints', fitted)
        self.assertNotIn(misplaced, retained[1]['positive'])
        _, flat = ankle_constraints(*limb(flare=False), rows, shoe_positive=False, allow_outlier=True)
        self.assertNotIn('constraints', flat)

    def test_single_distinct_witness_is_insufficient(self):
        rows = observations()
        for row in rows:
            row['positive'] = rows[0]['positive']
        retained, diagnostics = ankle_constraints(*limb(), rows, shoe_positive=False)
        self.assertEqual(retained, rows)
        self.assertNotIn('constraints', diagnostics)


if __name__ == '__main__':
    unittest.main()
