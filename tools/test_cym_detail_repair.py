from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_detail_repair import propose_detail, propose_relief_refit
from cym_scene import Scene
from cym_views import SIZE


class DetailRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mesh = Path(tmp.name) / 'plate.json'

    def plate(self, strip_labels=(2, 2, 1, 1), *, extra=None, reversed_strip=None):
        vertices = [[x, y, 0.] for x in range(5) for y in range(2)]
        faces, labels = [], []
        for i, label in enumerate(strip_labels):
            a, b, c, d = 2*i, 2*i+1, 2*i+2, 2*i+3
            triangles = [(a, c, d), (a, d, b)]
            faces.extend([triangle[::-1] for triangle in triangles] if i == reversed_strip else triangles)
            labels.extend([label, label])
        if extra:
            x0, x1, y0, y1, label = extra
            a = len(vertices)
            vertices.extend([(x0, y0, .02), (x1, y0, .02), (x1, y1, .02), (x0, y1, .02)])
            faces.extend([(a, a+1, a+2), (a, a+2, a+3)])
            labels.extend([label, label])
        self.mesh.write_text(json.dumps(dict(vertices=vertices, faces=faces, labels=labels)))
        scene = Scene(self.mesh)
        scene.names = {1: 'Face', 2: 'Lip', 3: 'Cigarette'}
        return scene

    @staticmethod
    def outline(scene, azimuth, elevation, x1=3., x0=0., **kwargs):
        _, meta = scene.render(azimuth, elevation, **kwargs)
        cam = meta['camera']
        corners = np.array([(x0, -.09, 0), (x1, -.09, 0), (x1, 1.09, 0), (x0, 1.09, 0)])
        axes = np.array([cam['right'], cam['down']])
        uv = (corners - cam['origin']) @ axes.T * cam['pixels_per_unit'] + np.asarray(cam['center_pixel'])
        return meta['view_id'], np.round(uv).astype(int).tolist()

    def pair(self, scene, x1=3.):
        return dict([self.outline(scene, 0, 70, x1), self.outline(scene, 180, 70, x1)])

    def test_repair_only_proposes_supported_native_faces(self):
        scene = self.plate()
        labels = scene.regions.labels.copy()
        names = scene.names.copy()
        outlines = self.pair(scene)
        first, stats = propose_detail(scene, 1, 2, outlines)
        second, _ = propose_detail(scene, 1, 2, dict(reversed(list(outlines.items()))))
        self.assertEqual(first, [4, 5])
        self.assertEqual(first, second)
        self.assertEqual(stats['selectedFaces'], 2)
        self.assertEqual(stats['selectedArea'], 1.)
        self.assertEqual(stats['visibleTargetArea'], 2.)
        json.dumps(stats, allow_nan=False)
        self.assertEqual(scene.names, names)
        self.assertEqual(scene.revision, 0)
        np.testing.assert_array_equal(scene.regions.labels, labels)

    def test_visible_but_outside_the_third_outline_vetoes_the_donor(self):
        scene = self.plate()
        outlines = self.pair(scene)
        view, polygon = self.outline(scene, 90, 70, 1.9)
        outlines[view] = polygon
        selected, stats = propose_detail(scene, 1, 2, outlines)
        self.assertEqual(selected, [])
        self.assertEqual(stats['consensusFaces'], 0)

    def test_exact_half_visible_pixels_are_not_a_majority(self):
        scene = self.plate()
        views = self.pair(scene)
        frames = {}
        target_outline = [(95, 95), (120, 95), (120, 112), (95, 112)]
        for view in views:
            frame, labels = scene.views._get_frame(view)
            ids = np.full((SIZE, SIZE), -1, dtype=np.int32)
            ids[100:108, 100:116] = 0
            ids[105, [118, 119, 122, 123]] = 5
            frames[view] = replace(frame, ids=ids, depth=np.where(ids >= 0, 0., -np.inf)), labels
            views[view] = target_outline
        with patch.object(scene.views, '_get_frame', side_effect=lambda view, **_: frames[view]):
            self.assertEqual(propose_detail(scene, 1, 2, views)[0], [])
            for frame, _ in frames.values():
                frame.ids[105, 120] = 5
            self.assertEqual(propose_detail(scene, 1, 2, views)[0], [5])

    def test_third_label_occludes_donor_and_partial_overlap_does_not_abort(self):
        scene = self.plate(extra=(1.95, 3.05, -.02, 1.02, 3))
        selected, stats = propose_detail(scene, 1, 2, self.pair(scene))
        self.assertEqual(selected, [])
        self.assertTrue(all(view['thirdPartyPixels'] > 0 for view in stats['views']))
        scene = self.plate(extra=(2.8, 3.05, .85, 1.02, 3))
        selected, stats = propose_detail(scene, 1, 2, self.pair(scene))
        self.assertEqual(selected, [4, 5])
        self.assertTrue(all(view['thirdPartyPixels'] > 0 for view in stats['views']))

    def test_rejects_donor_faces_viewed_from_the_back(self):
        scene = self.plate(reversed_strip=2)
        selected, stats = propose_detail(scene, 1, 2, self.pair(scene))
        self.assertEqual(selected, [])
        self.assertEqual(stats['consensusFaces'], 2)
        self.assertEqual(stats['frontFacingFaces'], 0)

    def test_disconnected_donor_faces_do_not_leak_into_the_target(self):
        scene = self.plate(extra=(.15, .6, .35, .65, 1))
        selected, stats = propose_detail(scene, 1, 2, self.pair(scene))
        self.assertEqual(selected, [4, 5])
        self.assertEqual(stats['frontFacingFaces'], 4)

    def test_an_outside_incidence_blocks_nonmanifold_target_adjacency(self):
        original = self.plate()
        raw = json.loads(self.mesh.read_text())
        raw['faces'].append([4, 5, len(raw['vertices'])])
        raw['vertices'].append([2, 0, -.1])
        raw['labels'].append(3)
        self.mesh.write_text(json.dumps(raw))
        scene = Scene(self.mesh)
        scene.names = original.names
        selected, stats = propose_detail(scene, 1, 2, self.pair(scene))
        self.assertEqual(selected, [])
        self.assertEqual(stats['frontFacingFaces'], 2)

    def test_global_pixel_growth_and_physical_area_budget_are_separate(self):
        scene = self.plate(strip_labels=(2, 1, 1, 1))
        with self.assertRaisesRegex(ValueError, 'current target area'):
            propose_detail(scene, 1, 2, self.pair(scene, x1=3.))
        outlines = {view: [(0, 0), (767, 0), (767, 767), (0, 767)] for view in self.pair(scene)}
        with self.assertRaisesRegex(ValueError, 'local to the current target'):
            propose_detail(scene, 1, 2, outlines)

    def test_donor_must_keep_at_least_one_native_face(self):
        scene = self.plate(strip_labels=(2, 2, 1, 3))
        with self.assertRaisesRegex(ValueError, 'remainder'):
            propose_detail(scene, 1, 2, self.pair(scene))

    def test_views_must_be_current_unfiltered_and_have_a_local_target_anchor(self):
        scene = self.plate()
        cases = [
            ([self.outline(scene, 0, 70), self.outline(scene, 1, 70)], '20-160'),
            ([self.outline(scene, 0, 70), self.outline(scene, 180, -70)], 'visibly cover'),
            ([self.outline(scene, 0, 70), self.outline(scene, 180, 70, only=[1, 2])], 'unfiltered'),
            ([self.outline(scene, 0, 70), self.outline(scene, 180, 70, x0=2.1)], 'visibly cover'),
            ([self.outline(scene, 0, 70), self.outline(scene, 180, 70, zoom=.02)], 'visibly cover'),
        ]
        for outlines, pattern in cases:
            with self.subTest(pattern=pattern), self.assertRaisesRegex(ValueError, pattern):
                propose_detail(scene, 1, 2, dict(outlines))
        stale = self.pair(scene)
        scene.modify('rename', names={'Smile': 2})
        with self.assertRaisesRegex(ValueError, 'current unfiltered'):
            propose_detail(scene, 1, 2, stale)


    @staticmethod
    def refit_frames(scene, views):
        frames = {}
        for view in views:
            frame, labels = scene.views._get_frame(view)
            ids = np.full(frame.ids.shape, -1, dtype=np.int32)
            ids[75:190, 75:210] = 6
            ids[110:136, 120:156] = 0
            ids[110:136, 156:164] = 5
            ids[110:136, 165:168] = 8
            frames[view] = replace(frame, ids=ids, depth=np.where(ids >= 0, 0., -np.inf)), labels
        return frames

    def positive_depth_fit(self, depth, allowed, box, **options):
        self.assertEqual(options, dict(polarity='raised', method='local'))
        self.assertEqual(box, [111, 103, 164, 142])
        self.assertTrue(allowed[125, 130])  # Existing detail.
        self.assertTrue(allowed[125, 158])  # Parent adjoining the detail.
        self.assertFalse(allowed[125, 166])  # Foreign material.
        mask = np.zeros_like(allowed)
        mask[110:136, 120:164] = True
        return mask, dict(status='ok', method='local', polarity='raised')

    @staticmethod
    def refit_views(scene, angles=((0, 75), (180, 75)), **kwargs):
        return [scene.render(az, el, **kwargs)[1]['view_id'] for az, el in angles]

    def test_relief_refit_uses_complete_geometry_and_is_nonmutating(self):
        scene = self.plate(extra=(.05, .1, .05, .1, 3))
        view_ids = self.refit_views(scene, zoom=.55)
        frames = self.refit_frames(scene, view_ids)
        prior = scene.regions.labels.copy()
        with (patch.object(scene.views, '_get_frame', side_effect=lambda view, **_: frames[view]),
              patch('cym_detail_repair.relief_mask', side_effect=self.positive_depth_fit)):
            selected, stats = propose_relief_refit(scene, 1, 2, view_ids)
            self.assertEqual(propose_relief_refit(scene, 1, 2, list(reversed(view_ids)))[0], selected)
        self.assertEqual(selected, [5])
        self.assertLessEqual(stats['selectedArea'], stats['visibleTargetArea'])
        self.assertEqual(scene.revision, 0)
        np.testing.assert_array_equal(prior, scene.regions.labels)
        self.assertTrue(np.all(prior[selected] == 1))
        for report in stats['views']:
            self.assertEqual(report['depthEvidence']['status'], 'ok')
            self.assertEqual(report['depthEvidence']['method'], 'local')
            self.assertEqual(report['depthEvidence']['polarity'], 'raised')
            self.assertGreater(report['enclosedTargetPixels'], 64)
        json.dumps(stats, allow_nan=False)

    def test_relief_refit_returns_empty_depth_evidence_on_flat_geometry(self):
        scene = self.plate()
        views = self.refit_views(scene, zoom=.55)
        selected, stats = propose_relief_refit(scene, 1, 2, views)
        self.assertEqual(selected, [])
        self.assertTrue(all(v['depthEvidence']['status'] == 'empty' for v in stats['views']))
        self.assertTrue(all(v['depthEvidence']['reason'] for v in stats['views']))

    def test_relief_refit_rejects_duplicate_same_direction_and_cropped_views(self):
        scene = self.plate()
        views = self.refit_views(scene, zoom=.55)
        with self.assertRaisesRegex(ValueError, 'distinct'):
            propose_relief_refit(scene, 1, 2, [views[0], views[0]])
        same_angle = self.refit_views(scene, ((0, 75), (1, 75)), zoom=.55)
        with self.assertRaisesRegex(ValueError, '20-160'):
            propose_relief_refit(scene, 1, 2, same_angle)
        cropped = self.refit_views(scene)
        with self.assertRaisesRegex(ValueError, 'truncates the refit box'):
            propose_relief_refit(scene, 1, 2, cropped)

    def test_relief_refit_rejects_filtered_or_stale_views(self):
        scene = self.plate()
        views = self.refit_views(scene, zoom=.55)
        filtered = self.refit_views(scene, only=[1, 2], zoom=.55)
        with self.assertRaisesRegex(ValueError, 'current unfiltered'):
            propose_relief_refit(scene, 1, 2, [views[0], filtered[1]])
        scene.modify('rename', names={'New Detail': 2})
        with self.assertRaisesRegex(ValueError, 'current unfiltered'):
            propose_relief_refit(scene, 1, 2, views)

    def test_relief_refit_vetoes_faces_seen_without_depth_support(self):
        scene = self.plate(extra=(.05, .1, .05, .1, 3))
        views = self.refit_views(scene, ((0, 75), (180, 75), (90, 65)), zoom=.55)
        frames = self.refit_frames(scene, views)
        calls = []

        def empty_third(depth, allowed, box, **kwargs):
            calls.append(box)
            if len(calls) == 3:
                return np.zeros_like(allowed), dict(status='empty', reason='no_relief')
            return self.positive_depth_fit(depth, allowed, box, **kwargs)

        with (patch.object(scene.views, '_get_frame', side_effect=lambda view, **_: frames[view]),
              patch('cym_detail_repair.relief_mask', side_effect=empty_third)):
            selected, stats = propose_relief_refit(scene, 1, 2, views)
        self.assertEqual(stats['views'][2]['depthEvidence']['status'], 'empty')
        self.assertEqual(selected, [])
        self.assertEqual(stats['consensusFaces'], 0)


if __name__ == '__main__':
    unittest.main()
