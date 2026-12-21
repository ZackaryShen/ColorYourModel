import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from figure_knee import knee_review
from figure_knee_review import check_regions, connected, corroborated, leg_regions, review_leg
from test_figure_ankle import limb


class KneeAuditTest(unittest.TestCase):
    def test_votes_must_identify_both_surfaces_at_visible_coordinates(self):
        visibility = {key: dict(teal=['A1'], orange=['C3']) for key in ('V1', 'V2')}
        a, b = [dict(view=name, teal='A1', orange='C3') for name in visibility]
        valid = dict(teal='knee', orange='shin', views=[a, b])
        self.assertTrue(corroborated(valid, visibility))
        for views in ([a], [a, a], [a, dict(b, orange='B1')], [a, None], [a, dict(b, view='V4')]):
            self.assertFalse(corroborated(dict(valid, views=views), visibility))
        self.assertFalse(corroborated(dict(valid, teal='mixed'), visibility))
        self.assertFalse(corroborated(dict(valid, teal='shin', orange='knee'), visibility))

    def test_unresolved_shaft_can_still_use_neighbor_sections(self):
        partial = dict(status='truncated', kneeSide=[])
        recovered = dict(status='review', kneeSide=[1])
        with patch('figure_knee_review.knee_review', return_value=partial), \
                patch('figure_knee_review.partial_knee_review', side_effect=[recovered, None]):
            self.assertIs(leg_regions(None, None, None, {}), recovered)
            self.assertIs(leg_regions(None, None, None, {}), partial)

    def test_no_request_for_disconnected_surface(self):
        v, f, _ = limb(flare=False)
        ids = np.arange(len(f))
        self.assertFalse(connected(f, (ids < 72) | (ids >= 144), len(v)))
        infer = Mock()
        result = check_regions(None, v, f, 0, 1, dict(kneeSide=[0, 144], shin=[1]), infer)
        self.assertEqual(result['status'], 'review')
        infer.assert_not_called()

    def test_optional_evidence_failure_keeps_the_limb_and_omits_the_payload(self):
        v, f, _ = limb(flare=False)
        regions = dict(kneeSide=list(range(72)), shin=list(range(72, len(f))))
        cells = {'C': dict(foreign_shape=['A1'], target_left_behind=['C3'])}
        with tempfile.TemporaryDirectory() as directory, \
                patch('figure_knee_review.contact_angles', return_value=[(0, 0), (90, 0)]), \
                patch('figure_knee_review._panels', return_value=({}, cells)), \
                patch('figure_knee_review._graph_sheet'):
            args = SimpleNamespace(output=Path(directory))
            for error in (subprocess.TimeoutExpired('payload', 1), FileNotFoundError(), ValueError('payload')):
                result = check_regions(args, v, f, 0, 1, regions, Mock(side_effect=error))
                self.assertEqual(result['status'], 'review')
                self.assertNotIn('payload', str(result))

    def test_competing_or_enclosed_neighbor_stays_out_of_the_review(self):
        import json

        v, f, _ = limb(flare=False)
        proposal = dict(kneeSide=[1], shin=[2], additionalKnee=[100], additionalShin=[101])
        with tempfile.TemporaryDirectory() as directory:
            args = SimpleNamespace(output=Path(directory))
            (args.output/'faces.json').write_text(json.dumps(list(range(72))))
            for blocked, enclosed in ((True, False), (False, True), (False, False)):
                reserved = np.zeros(len(f), bool)
                reserved[100] = blocked
                visible = np.ones(len(f), bool)
                visible[101] = not enclosed
                decision = dict(kind='leg', status='retained', selectedNode='leg',
                                distal='foot', paintable=dict(faces='faces.json'))
                with patch('figure_knee_review.leg_regions', return_value=proposal.copy()), \
                        patch('figure_exposure.classify_exposed_faces', return_value=visible), \
                        patch('figure_knee_review.check_regions', return_value={'status': 'preview'}):
                    review_leg(args, v, f, 0, 'leg', decision, dict(ankleFrame=True), Mock(), reserved)
                path = args.output/decision['kneeReview']['regions']
                result = json.loads(path.read_text())
                for key in ('additionalKnee', 'additionalShin'):
                    if blocked or enclosed:
                        self.assertNotIn(key, result)
                    else:
                        self.assertEqual(result[key], proposal[key])
                        self.assertEqual(result['additionalStatus'], 'review')
                self.assertEqual(decision['paintable'], {'faces': 'faces.json'})

    def test_open_cap_needs_convex_turn_in_both_windings(self):
        v, f, _ = limb(flare=False)
        height = v[:, 2]
        support = (v[f].mean(1)[:, 2] < 10) | (v[f].mean(1)[:, 0] > 0)
        ankle = dict(axis=[0, 0, 1], center=[0, 0, 0], radius=1.4, terminals={'positive': 1})
        for sign in (1, -1):
            bent = v.copy()
            profile = np.maximum(0, 3 - np.abs(height - 13))
            bent[:, :2] *= 1 + sign * .22 * profile[:, None]
            for faces in (f, f[:, ::-1]):
                result = knee_review(bent, faces, support, ankle)
                self.assertEqual(result['status'], 'tentative' if sign > 0 else 'truncated')
                self.assertEqual(bool(result['kneeSide']), sign > 0)
