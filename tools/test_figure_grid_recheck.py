from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from figure_knee_review import _single_grid_miss, check_regions, located_shin


class GridRecheckTest(unittest.TestCase):
    def setUp(self):
        self.visible = {view: dict(teal=['A1'], orange=['C3']) for view in ('V1', 'V2', 'V3')}
        self.rows = [dict(view=view, teal='A1', orange='C3') for view in self.visible]
        self.first = dict(teal='knee', orange='shin', views=self.rows[:2]+[dict(self.rows[2], teal='A2')])
        self.second = dict(teal='shin', orange='knee', views=self.rows)

    def test_only_a_single_mislocated_cell_is_eligible(self):
        self.assertTrue(_single_grid_miss(self.first, self.visible))
        for third in (None, {}, dict(self.rows[2], teal='bad'), dict(self.rows[2], teal='A2', orange='C1'),
                      dict(self.rows[0], teal='A2'), dict(self.rows[2], view='V4')):
            self.assertFalse(_single_grid_miss(dict(self.first, views=self.rows[:2]+[third]), self.visible))
        for change in (dict(teal='mixed'), dict(orange='foot'), dict(views=self.rows), dict(views=self.rows[:2])):
            self.assertFalse(_single_grid_miss(dict(self.first, **change), self.visible))

    def run_review(self, answer, enabled=True):
        args = SimpleNamespace(output=Path('.'), reobserve=enabled)
        infer = Mock(side_effect=[self.first, answer])
        with patch('figure_knee_review.connected', return_value=True), \
                patch('figure_knee_review._joint_views', return_value=([], [], self.visible)) as render:
            result = check_regions(args, [], [0, 1, 2], 30, 'leg', dict(kneeSide=[0], shin=[2]), infer)
        self.assertEqual(infer.call_count, 2 if enabled else 1)
        if enabled:
            self.assertEqual(infer.call_args.args[1], 'recheck-leg')
            np.testing.assert_array_equal(render.call_args.args[3], [2, 0, 1])
            self.assertEqual(render.call_args.args[4], 45)
        # Keep the failed first localization for independent ankle arbitration.
        self.assertFalse(located_shin(result['verdict'], result['visible']))
        return result

    def test_new_cameras_must_confirm_reversed_colors_and_visible_cells(self):
        self.assertEqual(self.run_review(self.second)['status'], 'preview')
        for answer in (dict(self.first, views=self.rows), dict(self.second, views=self.first['views']),
                       dict(self.second, views=self.rows[:1]), {}, ValueError('private payload')):
            result = self.run_review(answer)
            self.assertEqual(result['status'], 'review')
            self.assertNotIn('private payload', str(result))
        self.assertEqual(self.run_review(self.second, enabled=False)['status'], 'review')
