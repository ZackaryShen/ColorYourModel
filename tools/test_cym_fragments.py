from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from cym_fragments import absorb, visible_unassigned
from cym_regions import Regions
from cym_views import CACHE_SIZE, SIZE, Views


_FULL_FRAME = [(0, 0), (SIZE - 1, 0), (SIZE - 1, SIZE - 1), (0, SIZE - 1)]


class FragmentTest(unittest.TestCase):
    def setUp(self):
        origins = [(0, 1), (0, -1), (2, -1), (4, -1), (6, -1), (8, -1), (10, -1)]
        vertices = [(x + dx, y, z) for x, y in origins
                    for dx, z in ((0, 0), (1, 0), (0, 1))]
        faces = np.arange(len(vertices), dtype=np.uint32).reshape(-1, 3)
        self.before = [11, 11, 11, 12, 7, 0, 21]
        self.regions = Regions(vertices, faces, self.before)
        self.views = Views(vertices, faces, self.regions.labels, history_size=24)
        self.names = {7: 'lace', 21: 'shoe'}
        self.scene = SimpleNamespace(regions=self.regions, views=self.views, names=self.names)
        image = patch('cym_views._image', return_value=b'')
        image.start()
        self.addCleanup(image.stop)

    def test_unassigned_uses_only_majority_of_frontmost_pixels_and_positive_labels(self):
        _, front = self.views.render(0, 0)
        self.assertEqual(self.views.outline_faces(front['view_id'], _FULL_FRAME, None), [1, 2, 3, 4, 5, 6])
        self.assertEqual(visible_unassigned(self.scene, front['view_id'], _FULL_FRAME), [1, 2, 3])
        _, back = self.views.render(180, 0)
        self.assertEqual(visible_unassigned(self.scene, back['view_id'], _FULL_FRAME), [0, 2, 3])

        # Isolate the first triangle. A strip on its left side covers less than half.
        frame, _ = self.views._get_frame(front['view_id'])
        y, x = np.nonzero(frame.ids == 1)
        cut = int(x.min()) + 2
        narrow = [(0, 0), (cut, 0), (cut, SIZE - 1), (0, SIZE - 1)]
        self.assertEqual(visible_unassigned(self.scene, front['view_id'], narrow), [])
        edge = int(x.max())
        left_only = [(0, int(y.min())), (edge, int(y.min())),
                     (edge, int(y.max())), (0, int(y.max()))]
        self.assertEqual(visible_unassigned(self.scene, front['view_id'], left_only), [1])

    def test_explicit_parent_filter_and_history_replay_keep_original_camera(self):
        _, meta = self.views.render(0, 0, only=[11, 12], hide=[12])
        view = meta['view_id']
        self.assertEqual(self.views.outline_faces(view, _FULL_FRAME, [11]), [1, 2])
        self.assertEqual(self.views.outline_faces(view, _FULL_FRAME, [12]), [])
        self.assertEqual(self.views.outline_faces(view, _FULL_FRAME, []), [])
        for _ in range(CACHE_SIZE):
            self.views.render(0, 0, only=[])
        self.assertNotIn(view, self.views._frames)
        self.assertEqual(self.views.outline_faces(view, _FULL_FRAME, None), [1, 2])

    def test_invalid_outline_and_invalidated_view_fail(self):
        _, meta = self.views.render(0, 0)
        view = meta['view_id']
        for polygon in ([(0, 0)], [(0, 0), (1, 1), (2, 2)],
                        [(0, 0), (1, 1), (SIZE, 2)], [(0, 0), (1, 1), (2., 0)],
                        [(0, 0, 0), (1, 1, 0), (2, 0, 0)]):
            with self.subTest(polygon=polygon), self.assertRaises(ValueError):
                visible_unassigned(self.scene, view, polygon)
        self.views.set_labels(self.before)
        with self.assertRaisesRegex(ValueError, 'current close-up'):
            visible_unassigned(self.scene, view, _FULL_FRAME)

    def test_absorb_replay_changes_exact_faces_and_allows_a_complete_fragment(self):
        faces = [1, 3]
        expected = [11, 7, 11, 7, 7, 0, 21]
        for _ in range(2):
            self.regions.labels[:] = self.before
            self.assertEqual(absorb(self.regions, self.names, faces, 7),
                             {'selectedFaces': 2, 'sourceLabels': 2})
            np.testing.assert_array_equal(self.regions.labels, expected)
            self.assertEqual(self.names, {7: 'lace', 21: 'shoe'})
        with self.assertRaisesRegex(ValueError, 'positive unnamed'):
            absorb(self.regions, self.names, faces, 7)
        np.testing.assert_array_equal(self.regions.labels, expected)

    def test_absorb_counts_distinct_source_labels(self):
        self.assertEqual(absorb(self.regions, self.names, [np.int64(0), 2], np.uint32(7)),
                         {'selectedFaces': 2, 'sourceLabels': 1})

    def test_absorb_rejects_invalid_input_before_mutating_any_face(self):
        for faces, target in (([1, 6], 7), ([1, 4], 7), ([1, 5], 7), ([1, 1], 7),
                              ([1, -1], 7), ([1, 7], 7), ([1, 2**64], 7),
                              ([1, False], 7), ([1, 3.0], 7), ([1, '3'], 7),
                              ([[1], [3]], 7), ([], 7), (None, 7),
                              ([1], 0), ([1], 12), ([1], -1), ([1], True), ([1], 7.0)):
            with self.subTest(faces=faces, target=target), self.assertRaises(ValueError):
                absorb(self.regions, self.names, faces, target)
            np.testing.assert_array_equal(self.regions.labels, self.before)
        with self.assertRaisesRegex(ValueError, 'existing positive named'):
            absorb(self.regions, {99: 'miss'}, [1], 99)
        np.testing.assert_array_equal(self.regions.labels, self.before)


if __name__ == '__main__':
    unittest.main()
