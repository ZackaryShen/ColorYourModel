import json
import unittest

import numpy as np

from figure_knee_chain import _ambiguous_sections, _shaft_sections, chain_evidence


def fixture(*, fold=False):
    hip, knee, ankle = [(-2, 0, 8), (0, 0, 4), (0, 0, 0)]
    toe = (1.5, 0, 2) if fold else (1.5, 0, 0)
    points = np.asarray([hip, knee, ankle, toe], float)
    samples = [knee, (0, 0, 2.5), (0, 0, 1.75), (0, 0, .75),
               (-1.5, 0, 7), np.mean([ankle, toe], axis=0), toe]
    patch = np.array([[.6, 0, 0], [-.3, .4, 0], [-.3, -.4, 0]])
    vertices = (np.asarray(samples)[:, None] + patch).reshape(-1, 3)
    faces = np.arange(len(vertices)).reshape(-1, 3)
    fits = [dict(views='ABC', points=points.tolist()),
            dict(views='BD', points=(points + [.04, 0, 0]).tolist())]
    skeleton = dict(trunk=[[0, 0, 13], [0, 0, 8]], branches=[dict(kind='leg', index=2, fits=fits)])
    regions = dict(branch=2, center=knee, kneeSide=[0], shin=[1, 2, 3])
    return vertices, faces, skeleton, regions


def premature_ankles(*, terminal=True):
    angles = np.linspace(0, 2*np.pi, 20, endpoint=False)
    ring = np.column_stack((np.cos(angles), np.sin(angles), np.zeros_like(angles)))
    vertices, faces = [], []
    for level, z in enumerate(np.arange(4.25, -1.26, -.125)):
        terminal_depth = max(0., .5-z) if terminal else 0.
        radius = .65 + .03*z + .6*terminal_depth
        vertices.extend(radius*ring + [0, 1.2*terminal_depth, z])
        if level:
            prev, current = (level-1)*len(ring), level*len(ring)
            for i in range(len(ring)):
                j = (i+1) % len(ring)
                faces.extend([(prev+i, prev+j, current+i), (prev+j, current+j, current+i)])
    v, f = np.array(vertices), np.array(faces)
    z = v[f].mean(axis=1)[:, 2]
    fits = []
    for views, ankle in [('ABC', 1.35), ('AB', 1.40), ('AC', 1.30)]:
        fits.append(dict(views=views, points=[[-2, 0, 8], [0, 0, 4], [0, 0, ankle], [0, 1.6, -1.]]))
    skeleton = dict(trunk=[[0, 0, 13], [0, 0, 8]], branches=[dict(kind='leg', index=2, fits=fits)])
    regions = dict(branch=2, center=[0, 0, 4], kneeSide=np.flatnonzero(z > 3.5).tolist(),
                   shin=np.flatnonzero((z >= .6) & (z < 2.7)).tolist())
    return v, f, skeleton, regions


class KneeChainTests(unittest.TestCase):
    def test_shin_when_foot_folds_back(self):
        for fold in (False, True):
            with self.subTest(fold=fold):
                result = chain_evidence(*fixture(fold=fold))
                self.assertTrue(result['strong'])
                json.dumps(result, allow_nan=False)

    def test_closed_shaft_continuing_to_a_measured_ankle_refines_the_chain(self):
        result = chain_evidence(*premature_ankles())
        self.assertTrue(result['strong'], result)
        corrected = [row['refinedAnkle'] for row in result['fits'] if 'refinedAnkle' in row]
        self.assertGreaterEqual(len(corrected), 2)
        for ankle in corrected:
            self.assertLess(abs(ankle[2] - .5), .30)

    def test_displacement_is_bounded_relative_to_the_measured_shaft(self):
        v, f, skeleton, proposal = premature_ankles()
        for height, accepted in ((1.75, True), (2.3, False)):
            for fit in skeleton['branches'][0]['fits']:
                fit['points'][2][2] = height
            self.assertEqual(chain_evidence(v, f, skeleton, proposal)['strong'], accepted)

    def test_shaft_without_a_distal_transition_cannot_refine_the_chain(self):
        result = chain_evidence(*premature_ankles(terminal=False))
        self.assertFalse(result['strong'], result)

    def test_disconnected_distal_sections_cannot_refine_the_chain(self):
        v, f, skeleton, proposal = premature_ankles()
        split = np.flatnonzero(v[:, 2] == .75)
        distal = v[f].mean(axis=1)[:, 2] < .75
        for offset, old in enumerate(split):
            f[distal[:, None] & (f == old)] = len(v) + offset
        result = chain_evidence(np.vstack([v, v[split]]), f, skeleton, proposal)
        self.assertFalse(result['strong'], result)

    def test_distal_transition_cannot_certify_foot_surface_as_shin(self):
        v, f, skeleton, proposal = premature_ankles()
        z = v[f].mean(axis=1)[:, 2]
        proposal['shin'] = np.flatnonzero((z < .6) & (z > -.9)).tolist()
        result = chain_evidence(v, f, skeleton, proposal)
        self.assertFalse(result['strong'], result)

    def test_single_fit_and_repeated_views_are_weak(self):
        v, f, skeleton, proposal = fixture()
        fits = skeleton['branches'][0]['fits']
        for rows in (fits[:1], [fits[0], fits[0]]):
            skeleton['branches'][0]['fits'] = rows
            result = chain_evidence(v, f, skeleton, proposal)
            self.assertFalse(result['strong'])
            self.assertFalse(result.get('conflict'))

    def test_wrong_direction_and_terminal_foot_conflict(self):
        for shin in ([4], [5, 6]):
            with self.subTest(shin=shin):
                v, f, skeleton, proposal = fixture(fold=True)
                result = chain_evidence(v, f, skeleton, dict(proposal, shin=shin))
                self.assertFalse(result['strong'])
                self.assertTrue(result['conflict'])

    def test_swapped_colors_conflict(self):
        v, f, skeleton, proposal = fixture()
        proposal['kneeSide'], proposal['shin'] = proposal['shin'], proposal['kneeSide']
        result = chain_evidence(v, f, skeleton, proposal)
        self.assertFalse(result['strong'])
        self.assertTrue(result['conflict'])

    def test_nearby_competing_arm_or_leg_conflicts(self):
        for kind in ('arm', 'leg'):
            with self.subTest(kind=kind):
                v, f, skeleton, proposal = fixture()
                original = skeleton['branches'][0]
                skeleton['branches'].append(dict(original, index=3, kind=kind))
                result = chain_evidence(v, f, skeleton, proposal)
                self.assertFalse(result['strong'])
                self.assertTrue(result['conflict'])
                self.assertEqual(result['competingBranch'], 3)

    def test_missing_trunk_is_weak(self):
        v, f, skeleton, proposal = fixture()
        del skeleton['trunk']
        self.assertFalse(chain_evidence(v, f, skeleton, proposal)['strong'])

    def test_shin_needs_axial_coverage_and_alignment(self):
        v, f, skeleton, proposal = fixture()
        for vertices, region in ((v, dict(proposal, shin=[1])),
                                 (v, dict(proposal, shin=[2])),
                                 (v + np.where(np.isin(np.arange(len(v))//3, [1, 2, 3]),
                                               1.2, 0)[:, None]*[0, 1, 0], proposal)):
            with self.subTest(shin=region['shin']):
                self.assertFalse(chain_evidence(vertices, f, skeleton, region)['strong'])

    def test_unrefined_axis_must_distinguish_parallel_shafts(self):
        angles = np.linspace(0, 2*np.pi, 12, endpoint=False)
        ring = .45*np.column_stack((np.cos(angles), np.sin(angles), np.zeros(12)))
        vertices = np.vstack([ring, ring + [0, 0, 4]])
        faces = []
        for i in range(len(ring)):
            j = (i+1) % len(ring)
            faces.extend([[i, j, i+len(ring)], [j, j+len(ring), i+len(ring)]])
        faces = np.array(faces)
        mesh = _shaft_sections(np.vstack([vertices, vertices + [1.5, 0, 0]]),
                               np.vstack([faces, faces + len(vertices)]), np.arange(len(faces)), 4)
        points = np.array([[0, 0, 8], [0, 0, 4], [0, 0, 0], [1, 0, 0]], float)
        self.assertEqual(_ambiguous_sections(mesh, points[1], points), 0)
        self.assertGreaterEqual(_ambiguous_sections(mesh, points[1], points + [.75, 0, 0]), 2)

    def test_unmeasured_proposal_and_duplicate_faces_are_weak(self):
        v, f, skeleton, proposal = fixture()
        for regions in (dict(kneeSide=[0], shin=[1]), dict(proposal, shin=[0, 1])):
            result = chain_evidence(v, f, skeleton, regions)
            self.assertFalse(result['strong'])
            self.assertFalse(result.get('conflict'))


if __name__ == '__main__':
    unittest.main()
