import json
import unittest

import numpy as np
from PIL import Image
from scipy.spatial.transform import Rotation

from cym_reference_fit import fit_reference, project_fit, render_fit


def _box(origin, sides):
    v = np.array([[0,0,0],[1,0,0],[1,1,0],[0,1,0],
                  [0,0,1],[1,0,1],[1,1,1],[0,1,1]],dtype=float)
    f = np.array([[0,1,2],[0,2,3],[4,6,5],[4,7,6],[0,4,5],[0,5,1],
                  [1,5,6],[1,6,2],[2,6,7],[2,7,3],[3,7,4],[3,4,0]],dtype=np.uint32)
    return v*np.asarray(sides)+origin,f


def _camera(angles, origin=(0.,0.,0.), offset=(77.,73.), scale=30.):
    basis = np.diag([1.,-1.,1.]) @ Rotation.from_euler('zyx',angles,degrees=True).as_matrix()
    return {'camera':{'projection':'orthographic','basis':basis.tolist(),
                      'origin':list(origin),'offset':list(offset),'scale':scale}}


def _photo(v,f,candidate,size=(168,151)):
    image=Image.new('RGBA',size)
    ids,_=render_fit(v,f,image,candidate)
    rgba=np.zeros(ids.shape+(4,),dtype=np.uint8)
    rgba[ids>=0]=[210,78,35,255]
    return Image.fromarray(rgba)


class ReferenceFitTests(unittest.TestCase):
    def test_exact_depth_uses_pixel_scale_and_native_ids(self):
        v=np.array([[0,0,0],[1,0,0],[0,1,0],[0,0,2],[1,0,2],[0,1,2]],dtype=np.float64)
        f=np.array([[0,1,2],[3,4,5]],dtype=np.uint32)
        photo=Image.new('RGBA',(47,32))
        camera=_camera([0,0,0],offset=(11.5,21.5),scale=5.)
        screen=project_fit(v,photo,camera)
        np.testing.assert_allclose(screen[0],[11.5,21.5,0])
        np.testing.assert_allclose(screen[4],[16.5,21.5,10.])
        ids,depth=render_fit(v,f,photo,camera)
        self.assertEqual(ids.shape,(32,47))
        self.assertEqual(int(ids[19,12]),1)
        self.assertAlmostEqual(float(depth[19,12]),10.,places=5)
        self.assertEqual(int(ids[0,0]),-1)
        self.assertEqual(depth[0,0],-np.inf)
        inverse=_camera([0,0,180],offset=(11.5,19.5),scale=5.)
        front,depth=render_fit(v,f,photo,inverse)
        self.assertEqual(int(front[20,12]),0)
        self.assertAlmostEqual(float(depth[20,12]),0.)

    def test_insufficient_alpha_abstains(self):
        v,f=_box((0,0,0),(1,1,1))
        for image,reason in (
            (Image.new('RGB',(40,40),'white'),'alpha_missing'),
            (Image.new('RGBA',(40,40),'white'),'no_transparent_background'),
            (Image.new('RGBA',(40,40)),'foreground_too_small'),
        ):
            with self.subTest(reason=reason):
                result=fit_reference(v,f,image)
                self.assertEqual((result['status'],result['reason']),('abstain',reason))
                self.assertFalse(result['candidates'])
        cut=Image.new('RGBA',(40,40))
        cut.paste('red',(0,9,18,30))
        self.assertEqual(fit_reference(v,f,cut)['reason'],'foreground_touches_image_edge')

    def test_fit_arbitrary_angle_asymmetric_mesh_and_replay(self):
        first,fa=_box((-1.8,-.65,-.3),(1.3,1.35,.62))
        second,fb=_box((.0,-.25,.1),(1.1,.8,.42))
        third,fc=_box((.15,.6,-.6),(.55,.5,1.3))
        fourth,fd=_box((-.45,-.7,.55),(.5,.75,.42))
        v=np.concatenate([first,second,third,fourth])
        f=np.concatenate([fa,fb+8,fc+16,fd+24])
        v=v@Rotation.from_euler('xyz',[9,38,-18],degrees=True).as_matrix()
        photo=_photo(v,f,_camera([43,-31,26],offset=(84,74),scale=31.))
        result=fit_reference(v,f,photo)
        json.dumps(result,allow_nan=False)
        self.assertIn(result['status'],('ok','ambiguous'))
        chosen=result['candidates'][0]
        self.assertGreater(chosen['iou'],.92)
        ids,_=render_fit(v,f,photo,chosen)
        mask=np.asarray(photo)[:,:,3]>=128
        score=np.count_nonzero(mask&(ids>=0))/np.count_nonzero(mask|(ids>=0))
        self.assertAlmostEqual(chosen['iou'],score,places=7)

    def test_symmetric_front_and_back_do_not_authorize_a_unique_pose(self):
        v,f=_box((-.8,-.8,-.6),(1.6,1.6,1.2))
        photo=_photo(v,f,_camera([33,30,13],offset=(80,75),scale=42.))
        result=fit_reference(v,f,photo)
        self.assertEqual(result['status'],'ambiguous')
        self.assertGreater(result['candidates'][0]['iou'],.90)
        self.assertGreaterEqual(result['distinctNearTies'],1)


if __name__ == '__main__':
    unittest.main()
