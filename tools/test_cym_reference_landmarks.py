import copy
import json
import unittest

import numpy as np
from PIL import Image

from cym_reference_fit import render_fit
from cym_reference_landmarks import rank_cameras
from test_cym_reference_fit import _box, _camera


def _fixture():
    base,fa=_box((-1.9,-1.7,-.4),(3.8,3.4,.7))
    ledge,fb=_box((-1.4,-1.38,.27),(1.13,2.52,.55))
    bar,fc=_box((-.4,.32,.27),(1.92,.74,.55))
    small,fd=_box((.58,-1.23,.28),(.51,.51,.62))
    v=np.concatenate((base,ledge,bar,small))
    f=np.concatenate((fa,fb+8,fc+16,fd+24))
    front=dict(_camera([0,0,0],offset=(110,110),scale=44.),iou=1.)
    back=dict(_camera([0,0,180],offset=(110,110),scale=44.),iou=1.)
    photo=Image.new('RGBA',(220,220))
    ids,depth=render_fit(v,f,photo,front)
    photo=np.zeros(ids.shape+(4,),dtype=np.uint8)
    photo[ids>=0]=[136,122,103,255]
    photo[depth>22]=[226,235,113,255]
    return v,f,front,back,Image.fromarray(photo)


class ReferenceLandmarksTests(unittest.TestCase):
    def test_visible_ledge_disambiguates_identical_outlines(self):
        v,f,front,back,photo=_fixture()
        fit={'status':'ambiguous','candidates':[back,front]}
        original=copy.deepcopy(fit)
        rankings=rank_cameras(v,f,photo,fit)
        json.dumps(rankings,allow_nan=False)
        self.assertEqual(fit,original)
        self.assertEqual([row['index'] for row in rankings['scores']],[0,1])
        self.assertEqual(rankings['status'],'ok')
        self.assertEqual(rankings['winner'],1)
        self.assertGreater(rankings['scores'][1]['depth']['matchedCells'],2)

    def test_missing_correct_camera_does_not_force_a_winner(self):
        v,f,_,back,photo=_fixture()
        opposite=dict(_camera([180,0,180],offset=(110,110),scale=44.),iou=1.)
        fit={'status':'ambiguous','candidates':[back,opposite]}
        rankings=rank_cameras(v,f,photo,fit)
        self.assertIsNone(rankings['winner'])
        self.assertEqual(rankings['status'],'ambiguous')

    def test_repeatable_equal_cues_keep_tie(self):
        v,f,front,_,photo=_fixture()
        fit={'status':'ambiguous','candidates':[front,copy.deepcopy(front)]}
        rankings=rank_cameras(v,f,photo,fit)
        self.assertIsNone(rankings['winner'])
        self.assertEqual(rankings['reason'],'inner_landmarks_tied')

    def test_failed_outline_is_not_rescued_by_landmarks(self):
        v,f,front,_,photo=_fixture()
        fit={'status':'abstain','candidates':[front]}
        ranking=rank_cameras(v,f,photo,fit)
        self.assertIsNone(ranking['winner'])
        self.assertEqual(ranking['status'],'abstain')
        self.assertIsNone(ranking['scores'][0]['score'])


if __name__ == '__main__':
    unittest.main()
