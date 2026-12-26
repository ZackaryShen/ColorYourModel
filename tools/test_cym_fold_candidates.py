from io import BytesIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from scipy.spatial.transform import Rotation

import cym_fold_candidates as folds


def sheet(columns, *, flip=False, curve=False):
    rows = np.arange(7.)
    xy = np.stack(np.meshgrid(columns, rows, indexing='ij'), axis=-1)
    x, y = xy.reshape(-1, 2).T
    if curve:
        angle = np.radians(x)
        vertices = np.column_stack((np.cos(angle), y, np.sin(angle)))
    else:
        vertices = np.column_stack((x, y, 3.5 * np.maximum(x, 0)))
    faces = []
    for i in range(len(columns) - 1):
        for j in range(len(rows) - 1):
            a = len(rows) * i + j
            b = a + len(rows)
            if flip:
                faces.extend(((a, b, b + 1), (a, b + 1, a + 1)))
            else:
                faces.extend(((a, b, a + 1), (b, b + 1, a + 1)))
    return vertices, np.asarray(faces)


def subdivide(vertices, faces):
    corners = faces[:, [[0, 1], [1, 2], [2, 0]]]
    new_edges, inverse = np.unique(np.sort(corners, axis=2).reshape(-1, 2),
                                   axis=0, return_inverse=True)
    mids = inverse.reshape(-1, 3) + len(vertices)
    vertices = np.vstack((vertices, vertices[new_edges].mean(axis=1)))
    a, b, c = faces.T
    d, e, f = mids.T
    faces = np.stack([np.column_stack(row) for row in
                      ((a, d, f), (b, e, d), (c, f, e), (d, e, f))], axis=1)
    return vertices, faces.reshape(-1, 3)


class FoldEvidenceTest(unittest.TestCase):
    def _trim(self, x_limit=.03, *, flip=False, refine=False, scale=1., rotate=False,
              editable_exterior=True):
        columns = np.array([-5., -4., -3., -2., -1., 0., x_limit, 2*x_limit, 1., 2.])
        vertices, faces = sheet(columns, flip=flip)
        if refine:
            vertices, faces = subdivide(vertices, faces)
        vertices *= scale
        centers = vertices[faces].mean(axis=1)
        candidate = (centers[:, 0] <= x_limit * scale)
        parent = np.ones(len(faces), dtype=bool)
        seeds = [int(np.argmin(np.linalg.norm(centers - [-3 * scale, 3 * scale, 0.], axis=1)))]
        if rotate:
            transform = Rotation.from_euler('xyz', [29., 65., 19.], degrees=True).as_matrix()
            vertices = vertices @ transform
        if not editable_exterior:
            parent = candidate.copy()
        result = folds.analyze_fold_trim(vertices, faces, parent, candidate,
                                         seeds, world_pixel=.1 * scale)
        return result

    def test_same_geometric_fold_survives_diagonal_refinement_and_units(self):
        first = self._trim()
        self.assertEqual(first['status'], 'review_candidate', first)
        for settings in ({'flip': True}, {'refine': True}, {'scale': 1e-4}, {'scale': 1000.},
                         {'rotate': True}):
            with self.subTest(**settings):
                result = self._trim(**settings)
                self.assertEqual(result['status'], 'review_candidate', result)
                self.assertAlmostEqual(result['removedAreaFraction'], first['removedAreaFraction'])

    def test_large_contiguous_extension_is_rejected_before_locality(self):
        result = self._trim(x_limit=.4)
        self.assertEqual(result['status'], 'change_too_large')
        self.assertNotIn('removeFaces', result)

    def test_trim_across_a_corner_is_invariant_under_equal_surface_subdivision(self):
        vertices = np.array([[-36., 0., 0.], [0., 0., 0.], [0., 1., 0.], [-36., 1., 0.],
                             [.2, .5, .6], [.5, 0., 1.5], [.5, 1., 1.5]])
        faces = np.array([[0, 1, 2], [0, 2, 3], [1, 4, 2], [1, 5, 4], [4, 6, 2]])
        candidate = np.arange(len(faces)) < 3
        parent = np.ones(len(faces), dtype=bool)
        coarse = folds.analyze_fold_trim(vertices, faces, parent, candidate, [0],
                                         world_pixel=.01)
        points, refined_faces = subdivide(vertices, faces)
        refined = folds.analyze_fold_trim(points, refined_faces, np.repeat(parent, 4),
                                          np.repeat(candidate, 4), list(range(4)),
                                          world_pixel=.01)
        self.assertEqual(coarse['status'], 'review_candidate', coarse)
        self.assertEqual(refined['status'], 'review_candidate', refined)
        self.assertGreater(coarse['boundaryDistance'], coarse['boundaryBandwidth'])
        self.assertAlmostEqual(coarse['boundaryDistance'], refined['boundaryDistance'])
        self.assertAlmostEqual(coarse['removedArea'], refined['removedArea'])
        self.assertEqual(coarse['removeFaces'], [2])
        self.assertEqual(refined['removeFaces'], [8, 9, 10, 11])

    def test_gentle_curved_sheet_discards_repeated_tessellation_turns(self):
        vertices, faces = sheet(np.arange(-120., 121., 30.), curve=True)
        net = folds._fold_network(vertices, faces)
        raw = net.islands(net.angle, 25.)
        adaptive = net.islands(net.prominence, 25.)
        self.assertGreater(len(np.unique(raw)), 1)
        self.assertEqual(len(np.unique(adaptive)), 1)

    def test_touching_disconnected_surfaces_are_never_used_as_editable_contour(self):
        vertices, faces = sheet(np.array([-2., -1., 0., 1., 2.]))
        offset = len(vertices)
        vertices = np.vstack((vertices, vertices + [0., 0., 1e-4]))
        faces = np.vstack((faces, faces + offset))
        multi_surface = np.ones(len(faces), dtype=bool)
        result = folds.analyze_fold_trim(vertices, faces, multi_surface, multi_surface,
                                         [0], world_pixel=.1)
        self.assertEqual(result['status'], 'unseeded_candidate_component')

    def test_protected_exterior_cannot_support_a_trim(self):
        result = self._trim(editable_exterior=False)
        self.assertEqual(result['status'], 'no_adjacent_editable_contour')
        self.assertNotIn('removeFaces', result)

    def test_mesh_budget_applies_before_topology(self):
        vertices, faces = sheet(np.array([-1., 0., 1.]))
        parent = np.ones(len(faces), dtype=bool)
        with patch.object(folds, '_MAX_NATIVE_FACES', 1), patch.object(folds, '_fold_network') as net:
            result = folds.analyze_fold_trim(vertices, faces, parent, parent, [0], world_pixel=.1)
        self.assertEqual(result, {'status': 'mesh_budget_exceeded'})
        net.assert_not_called()

    def test_no_seeds_or_outside_seed_is_rejected(self):
        vertices, faces = sheet(np.array([-2., -1., 0., 1., 2.]))
        parent = np.ones(len(faces), dtype=bool)
        selected = parent.copy()
        selected[0] = False
        for seeds in ([], [0]):
            with self.subTest(seeds=seeds), self.assertRaises(ValueError):
                folds.analyze_fold_trim(vertices, faces, parent, selected, seeds, world_pixel=.1)


class FoldReviewTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scene = SimpleNamespace(
            references=[],
            v=np.array([[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]]),
            f=np.array([[0, 1, 2], [0, 2, 3], [1, 2, 3]]),
            revision=2, exported=False, peer=None, assembly=None, output=None,
            regions=SimpleNamespace(labels=np.array([7, 7, 1])),
            names={7: 'Test surface'}, history=[(np.ones(3, dtype=np.uint32), {})],
            steps=[dict(operation='contact', parameters=dict(
                kind='silhouettes', parents=[1], name='Test surface',
                cutters=[dict(pixels_per_unit=30), dict(pixels_per_unit=20)], seeds=[0]))],
            frames={name: dict(view_id=name, revision=2, filtered=False,
                               camera=dict(toward_camera=direction))
                    for name, direction in [('front', [1, 0, 0]), ('side', [0, 1, 0])]},
        )
        self.ids = np.zeros((120, 120), dtype=np.int32)
        self.ids[54:58, 62:68] = 1
        buffer = BytesIO()
        Image.new('RGB', (120, 120), '#cccccc').save(buffer, format='JPEG')
        self.jpeg = buffer.getvalue()
        self.rendered = []

        def render_variant(name, category, colors):
            self.rendered.append(name)
            np.testing.assert_array_equal(category, [1, 2, 0])
            self.assertEqual(set(colors), {0, 1, 2})
            return self.jpeg, None

        self.scene.views = SimpleNamespace(
            _get_frame=lambda view: (SimpleNamespace(ids=self.ids), None),
            render_variant=render_variant,
        )
        self.suggestion = dict(status='review_candidate', removeFaces=[1],
                               worldBounds=[[0., 0., 0.], [1., 1., 0.]])

    def test_readonly_sheet_uses_current_distinct_views_and_known_scope(self):
        before = self.scene.regions.labels.copy()
        with patch.object(folds, 'analyze_fold_trim', return_value=self.suggestion) as analyze:
            report, image = folds.inspect_last_trim(self.scene)
        expected = analyze.call_args.args
        np.testing.assert_array_equal(expected[2], [True, True, True])
        np.testing.assert_array_equal(expected[3], [True, True, False])
        self.assertEqual(analyze.call_args.kwargs['world_pixel'], .05)
        self.assertEqual(report['status'], 'review_candidate')
        self.assertEqual(report['label'], 7)
        self.assertEqual(set(self.rendered), {'front', 'side'})
        self.assertEqual([row['highlightedPixels'] for row in report['views']], [24, 24])
        self.assertNotIn('removeFaces', report)
        with Image.open(BytesIO(image)) as proof:
            self.assertEqual(proof.size, (512, 280))
        np.testing.assert_array_equal(self.scene.regions.labels, before)
        self.assertEqual(self.scene.revision, 2)

    def test_hidden_candidate_needs_views_and_has_no_image(self):
        self.ids[:] = 0
        with patch.object(folds, 'analyze_fold_trim', return_value=self.suggestion):
            report, image = folds.inspect_last_trim(self.scene)
        self.assertEqual(report['status'], 'need_visible_views')
        self.assertEqual(len(report['cameraHints']), 2)
        self.assertNotIn('removeFaces', report)
        self.assertIsNone(image)

    def test_stale_filtered_or_aligned_views_are_rejected_before_geometry(self):
        side = self.scene.frames['side']
        for changes in ({'revision': 1}, {'filtered': True},
                        {'camera': {'toward_camera': [-1, 0, 0]}}):
            with self.subTest(changes=changes), patch.dict(side, changes):
                with patch.object(folds, 'analyze_fold_trim') as analyze:
                    with self.assertRaisesRegex(ValueError, 'two fresh unfiltered'):
                        folds.inspect_last_trim(self.scene)
                analyze.assert_not_called()

    def test_stale_action_and_inconsistent_scope_are_rejected(self):
        with patch.dict(self.scene.steps[-1], operation='undo'):
            with self.assertRaisesRegex(ValueError, 'latest edit'):
                folds.inspect_last_trim(self.scene)
        self.scene.history[-1][0][0] = 5
        with self.assertRaisesRegex(ValueError, 'editable scope'):
            folds.inspect_last_trim(self.scene)

    async def test_tool_is_read_only_with_no_parameters_and_unavailable_in_organize(self):
        from cym_mcp import create_server
        normal = create_server(self.scene)
        review = next(tool for tool in await normal.list_tools() if tool.name == 'inspect_last_trim')
        self.assertTrue(review.annotations.readOnlyHint)
        self.assertEqual(review.inputSchema['properties'], {})
        with patch.object(folds, 'analyze_fold_trim', return_value=self.suggestion):
            response = await normal.call_tool('inspect_last_trim', {})
        self.assertEqual(json.loads(response[0].text)['status'], 'review_candidate')
        self.assertEqual(response[1].mimeType, 'image/jpeg')
        organize = create_server(self.scene, organize_only=True)
        self.assertNotIn('inspect_last_trim', {tool.name for tool in await organize.list_tools()})
        with self.assertRaisesRegex(ValueError, 'Unavailable CYM tool'):
            await organize.call_tool('inspect_last_trim', {})


if __name__ == '__main__':
    unittest.main()
