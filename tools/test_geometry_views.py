import unittest

import numpy as np

from geometry_views import (cameras, consensus_parent, inspection_view, rasterize, recommend,
                            smooth_edges)


class ViewTest(unittest.TestCase):
    def test_raster_keeps_front_surface_and_ignores_degenerate_faces(self):
        points = np.array([[0, 0, 0], [2, 0, 0], [0, 2, 0]], float)
        xyz = np.vstack([points, points+[0, 0, 1]])
        f = np.array([[0, 1, 2], [3, 4, 5], [3, 3, 3], [3, 4, 5]])
        np.testing.assert_array_equal(rasterize(xyz, f, 2), [[1, 1], [1, -1]])

    def test_near_overhead_main_is_not_counted_twice(self):
        self.assertEqual(len(list(cameras(15, 64))), 6)
        self.assertEqual(len(list(cameras(15, 30))), 7)

    def test_occlusion_abstains_and_consensus_can_reverse_first_view(self):
        labels = np.array([50, 20, 10])
        mask = np.array([True, True, False])
        views = [np.array([0, -1]), np.array([-1, 2]), np.array([1, 2])]
        self.assertIsNone(consensus_parent(views, labels, mask))
        views.append(np.array([1, 1]))
        np.testing.assert_array_equal(consensus_parent(views, labels, mask), [False, True, False])

    def test_inspect_new_disagreement_before_repeating_front(self):
        opts = [np.array([1, 0, 0], bool), np.array([1, 0, 1], bool)]
        views = [np.array([0]), np.array([0, 1]), np.array([0, 2])]
        self.assertEqual(inspection_view(views, opts, np.ones(3)), 2)
        self.assertIsNone(inspection_view([views[0], np.array([-1])], opts, np.ones(3)))

    def test_no_seam_across_an_occluding_layer_or_nonmanifold_edge(self):
        v = np.array([[0.,0,0], [1,0,0], [0,1,0], [1,1,0]])
        f = np.array([[0,1,2], [2,1,3]])
        self.assertEqual(len(smooth_edges(v, f, np.ones(2, bool))[0]), 1)
        for faces in (np.vstack([f, f[0]]), np.vstack([f[0], f[1]+4])):
            self.assertFalse(len(smooth_edges(np.vstack([v,v]), faces, np.ones(len(faces), bool))[0]))

    def test_no_auto_choice_if_only_one_camera_sees_both_sides(self):
        v = np.array([[0.,0,0], [1,0,0], [0,1,0], [1,1,0]])
        f = np.array([[0,1,2], [2,1,3]])
        masks = [np.array([True, False]), np.array([True, True])]
        views = [np.array([0,1]), np.array([1,-1])]
        result = recommend(v, f, views, masks, masks[0], np.ones(2), (0,1), [])
        self.assertIsNone(result['suggestion'])
        self.assertEqual(result['commonViews'], 1)

    def test_joint_veto_can_never_reinstate_old_mask(self):
        masks = [np.array([True,False]), np.array([True,True])]
        result = recommend(None, None, [], masks, masks[0], np.array([4,1]), (0,1), [0])
        self.assertEqual(result['suggestion'], 2)
