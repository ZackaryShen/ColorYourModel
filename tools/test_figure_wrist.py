import copy
import unittest

import numpy as np

from figure_wrist import wrist_constraints, wrist_interiors


def hand_and_arm(*, flare=True, contact=False):
    z = np.linspace(0, 18, 109)
    theta = np.arange(36) * np.pi / 18
    base = np.full_like(z, 1.5)
    if flare:
        base += 1.25 * np.clip((7 - z) / 3, 0, 1)
        base += .5 * np.clip((z - 8) / 7, 0, 1)
    xyz = np.stack((base[:, None] * np.cos(theta), base[:, None] * np.sin(theta),
                    np.broadcast_to(z[:, None], (len(z), len(theta)))), axis=-1).reshape(-1, 3)
    faces = []
    for i in range(len(z) - 1):
        for j in range(len(theta)):
            a = len(theta) * i + j
            b = len(theta) * i + (j + 1) % len(theta)
            faces.extend([[a, b, b + len(theta)], [a, b + len(theta), a + len(theta)]])
    faces = np.array(faces)
    parent = np.ones(len(faces), bool)
    if contact:
        centroids = xyz[faces].mean(1)
        # A neighboring label occupies a surface strip from the palm
        # through the wrist. The remaining local parent is still connected.
        parent &= (centroids[:, 2] > 9) | (centroids[:, 0] > -1.35)
    return xyz, faces, parent


def observations():
    return [
        {'view': 'A', 'positive': [72 * 12], 'negative': [72 * 63]},
        {'view': 'B', 'positive': [72 * 18 + 6], 'negative': [72 * 67 + 14]},
        {'view': 'C', 'positive': [72 * 14 + 62], 'negative': [72 * 65 + 58]},
    ]


class WristConstraintsTest(unittest.TestCase):
    def test_reobserve_requires_real_fold_and_straddling_arm(self):
        branch = dict(kind='arm', points=[[0, 0, 22], [0, 0, 16], [0, 0, 7], [0, 0, 3]])
        v, f, parent = hand_and_arm()
        zones = wrist_interiors(v, f, parent, branch)
        self.assertEqual(set(zones), {0, 1, 2})
        self.assertIsNone(wrist_interiors(*hand_and_arm(flare=False), branch))
        self.assertIsNone(wrist_interiors(v, f, parent, dict(branch, kind='leg')))
        branch['points'][3] = [0, 0, 12]
        self.assertIsNone(wrist_interiors(v, f, parent, branch))

    def test_wrist_keeps_the_palm_on_an_oblique_transformed_axis(self):
        v, f, parent = hand_and_arm()
        rows = observations()
        retained, wrist = wrist_constraints(v, f, parent, rows)
        self.assertEqual(retained, rows)
        self.assertIn('constraints', wrist, wrist)
        self.assertTrue(6.5 < wrist['center'][2] < 9)
        z = v[f].mean(1)[:, 2]
        self.assertTrue(all(np.isin(np.flatnonzero(z < 5.5), wrist['constraints']['positive'])))

        axis = np.array([1., 2., 3.]) / np.sqrt(14)
        a = np.cross(axis, [1, 0, 0])
        a /= np.linalg.norm(a)
        rotation = np.array([a, np.cross(axis, a), axis])
        shift = [9, -4, 8]
        _, moved = wrist_constraints(v @ rotation * 2.5 + shift, f, parent, rows)
        self.assertIn('constraints', moved, moved)
        self.assertEqual(wrist['constraints'], moved['constraints'])
        np.testing.assert_allclose(np.asarray(wrist['center']) @ rotation * 2.5 + shift, moved['center'])

    def test_open_contact_retains_hand_and_constrains_only_parent(self):
        v, f, parent = hand_and_arm(contact=True)
        _, wrist = wrist_constraints(v, f, parent, observations())
        self.assertIn('constraints', wrist, wrist)
        self.assertTrue(6.5 < wrist['center'][2] < 9)
        self.assertTrue(all(parent[ids].all() for ids in wrist['constraints'].values()))

    def test_uniform_surface_has_no_distal_flare(self):
        for contact in (False, True):
            rows = observations()
            retained, wrist = wrist_constraints(*hand_and_arm(flare=False, contact=contact), rows)
            self.assertEqual(retained, rows)
            self.assertNotIn('constraints', wrist)

    def test_single_view_and_reused_faces_do_not_establish_roles(self):
        rows = observations()
        _, wrist = wrist_constraints(*hand_and_arm(), rows[:1])
        self.assertNotIn('constraints', wrist)
        for row in rows:
            row['positive'] = rows[0]['positive']
        _, wrist = wrist_constraints(*hand_and_arm(), rows)
        self.assertNotIn('constraints', wrist)

    def test_withdrawal_preserves_original_observations(self):
        rows = observations()
        rows[1]['negative'].append(72 * 16)
        original = copy.deepcopy(rows)
        retained, wrist = wrist_constraints(*hand_and_arm(), rows)
        self.assertIn('constraints', wrist, wrist)
        self.assertEqual(retained, observations())
        self.assertEqual(rows, original)
        self.assertEqual(wrist['withdrawn']['B']['negative'], [72 * 16])


if __name__ == '__main__':
    unittest.main()
