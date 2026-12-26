import json
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from cym_reference_instances import suggest_instance
from test_cym_reference_fit import _box


def _silhouette(draw,x,y,color):
    outline=[(0,13),(8,5),(17,5),(21,0),(28,6),(29,20),(25,28),(0,28)]
    draw.polygon([(x+a,y+b) for a,b in outline],fill=color)
    draw.rectangle((x+9,y+13,x+13,y+18),fill=(170,210,21,255))


def _view(background=(0,0,0,0),contact=False,mixed=False):
    image=Image.new('RGBA',(159,118),background)
    draw=ImageDraw.Draw(image)
    _silhouette(draw,20,42,(51,111,155,255))
    _silhouette(draw,58,42,(51,111,155,255))
    if contact:
        draw.line((47,60,59,60),fill=(51,111,155,255),width=1)
    if mixed:
        draw.ellipse((108,39,136,67),fill=(170,71,13,255))
    return image


def _fit(status,iou,reason=''):
    return {'status':status,'reason':reason,'candidates':[{'iou':iou}]}


class ReferenceInstanceTests(unittest.TestCase):
    def setUp(self):
        self.v,self.f=_box((-.5,-.5,-.5),(1,1,1))

    @patch('cym_reference_instances.rank_cameras')
    @patch('cym_reference_instances.fit_reference')
    def test_mask_preserves_original_source_coordinates(self, fit, rank):
        input_image=_view()
        fit.side_effect=[_fit('abstain',.59,'silhouette_mismatch'),_fit('ok',.95)]
        rank.return_value={'status':'ok','winner':0}
        report, output=suggest_instance(self.v,self.f,input_image)
        json.dumps(report,allow_nan=False)
        self.assertEqual(report['status'],'ok')
        self.assertEqual(report['independentCopies'],2)
        self.assertEqual(output.size,input_image.size)
        a=np.asarray(output)
        original=np.asarray(input_image)
        visible=a[:,:,3]>0
        self.assertTrue(np.array_equal(a[visible],original[visible]))
        self.assertLessEqual(visible.sum(),int((original[:,:,3]>0).sum())//2)
        self.assertEqual(fit.call_count,2)
        self.assertEqual(rank.call_count,1)

    @patch('cym_reference_instances.rank_cameras')
    @patch('cym_reference_instances.fit_reference')
    def test_white_background_and_small_bridge(self,fit,rank):
        input_image=_view('white',contact=True).convert('RGB')
        fit.side_effect=[_fit('abstain',.50,'silhouette_mismatch'),_fit('ambiguous',.96)]
        rank.return_value={'status':'ok','winner':0}
        report,output=suggest_instance(self.v,self.f,input_image)
        self.assertEqual(report['status'],'ok')
        self.assertEqual(report['source'],'uniform_white_background')
        self.assertEqual(report['erosionPixels'],1)
        self.assertEqual(output.size,input_image.size)
        pixels=np.asarray(output)
        self.assertEqual(pixels[0,0,3],0)
        self.assertLess(np.count_nonzero(pixels[:,:,3]),950)

    @patch('cym_reference_instances.fit_reference')
    def test_small_consistent_pair_does_not_rescue_a_mixed_group(self,fit):
        report,output=suggest_instance(self.v,self.f,_view(mixed=True))
        self.assertEqual(report['reason'],'no_complete_repeated_instance_consensus')
        self.assertIsNone(output)
        fit.assert_not_called()

    @patch('cym_reference_instances.fit_reference')
    def test_different_appearance_with_equal_silhouette_is_not_a_duplicate(self,fit):
        image=Image.new('RGBA',(159,118))
        draw=ImageDraw.Draw(image)
        _silhouette(draw,20,42,(51,111,155,255))
        _silhouette(draw,58,42,(211,51,20,255))
        report,output=suggest_instance(self.v,self.f,image)
        self.assertEqual(report['reason'],'no_complete_repeated_instance_consensus')
        self.assertIsNone(output)
        fit.assert_not_called()

    @patch('cym_reference_instances.fit_reference')
    def test_whole_white_mesh_match_takes_priority_over_single_photo_unit(self,fit):
        fit.return_value=_fit('ok',.97)
        report,output=suggest_instance(self.v,self.f,_view())
        self.assertEqual(report['reason'],'whole_geometry_already_fits')
        self.assertIsNone(output)
        self.assertEqual(fit.call_count,1)

    @patch('cym_reference_instances.rank_cameras')
    @patch('cym_reference_instances.fit_reference')
    def test_uncorroborated_instance_camera_never_publishes_mask(self,fit,rank):
        for status in ('ok','ambiguous'):
            with self.subTest(status=status):
                fit.side_effect=[_fit('abstain',.55,'silhouette_mismatch'),_fit(status,.96)]
                rank.return_value={'status':'ambiguous','winner':None}
                report,output=suggest_instance(self.v,self.f,_view())
                self.assertEqual(report['reason'],'instance_camera_uncorroborated')
                self.assertIsNone(output)

    @patch('cym_reference_instances.rank_cameras')
    @patch('cym_reference_instances.fit_reference')
    def test_reuses_callers_original_alpha_fit(self,fit,rank):
        whole=_fit('abstain',.55,'silhouette_mismatch')
        fit.return_value=_fit('ok',.95)
        rank.return_value={'status':'ok','winner':0}
        report,output=suggest_instance(self.v,self.f,_view(),whole_fit=whole)
        self.assertEqual(report['status'],'ok')
        self.assertIsNotNone(output)
        self.assertEqual(fit.call_count,1)


if __name__=='__main__':
    unittest.main()
