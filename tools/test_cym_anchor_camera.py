import json
import unittest

import numpy as np
from PIL import Image
from scipy.spatial.transform import Rotation

from cym_anchor_camera import (
    observe_anchor_camera,
    project_landmarks,
    render_anchor_camera,
    solve_landmarks,
    verify_landmark_visibility,
)
from cym_reference_fit import project_fit, render_fit


SIZE = (960, 720)
POINTS = np.random.default_rng(37).uniform(-1, 1, (12, 3)) * [1.3, 1.2, 0.8]
ROTATION = Rotation.from_euler('xyz', [27.0, -34.0, 17.0], degrees=True).as_matrix()


def orthographic(*, basis=None, offset=(478.0, 362.0), scale=132.0, origin=(0.1, 0.2, -0.3)):
    if basis is None:
        basis = np.diag([1.0, 1.0, -1.0]) @ ROTATION
    return {
        'camera': dict(
            projection='orthographic',
            basis=basis.tolist(),
            origin=list(origin),
            offset=list(offset),
            scale=scale,
        )
    }


def perspective(
    *,
    rotation=ROTATION,
    offset=(480.0, 360.0),
    focal=758.0,
    origin=(0.1, 0.2, -0.3),
    translation=(0.2, -0.17, 4.1),
):
    return {
        'camera': dict(
            projection='perspective',
            rotation=rotation.tolist(),
            origin=list(origin),
            worldScale=1.0,
            translation=list(translation),
            focalPx=focal,
            principalPoint=list(offset),
        )
    }


def fitted(points, marks):
    report = solve_landmarks(points, marks, SIZE)
    json.dumps(report, allow_nan=False)
    return report


class AnchorSolveTests(unittest.TestCase):
    def test_orthographic_with_two_outliers(self):
        truth = project_landmarks(POINTS, orthographic())[:, :2]
        marks = truth + np.random.default_rng(85).normal(0.0, 1.35, truth.shape)
        marks[[3, 9]] += [[105, -57], [-88, 72]]
        result = fitted(POINTS, marks)
        self.assertEqual(result['status'], 'ok')
        camera = result['candidate']
        self.assertEqual(camera['camera']['projection'], 'orthographic')
        self.assertEqual(camera['outliers'], [3, 9])
        self.assertLess(camera['leaveOneOut']['maximumPx'], 5.0)
        self.assertFalse(camera['visibilityVerified'])
        np.testing.assert_allclose(project_landmarks(POINTS, camera)[:, :2], truth, atol=3.0)

    def test_perspective_with_two_outliers_and_extrapolation(self):
        truth = project_landmarks(POINTS, perspective())[:, :2]
        marks = truth + np.random.default_rng(43).normal(0.0, 1.1, truth.shape)
        marks[[3, 9]] += [[105, -57], [-88, 51]]
        result = fitted(POINTS, marks)
        self.assertEqual(result['status'], 'ok')
        candidate = result['candidate']
        camera = candidate['camera']
        self.assertEqual(camera['projection'], 'perspective')
        self.assertEqual(candidate['outliers'], [3, 9])
        self.assertLess(candidate['leaveOneOut']['p90Px'], 5.0)
        self.assertAlmostEqual(np.linalg.det(camera['rotation']), 1.0, places=6)
        checks = np.random.default_rng(89).uniform(-0.7, 0.7, (40, 3))
        expected = project_landmarks(checks, perspective())[:, :2]
        actual = project_landmarks(checks, candidate)[:, :2]
        self.assertLess(np.sqrt(np.square(expected - actual).sum(axis=1).mean()), 3.0)

    def test_six_orthographic_anchors_with_changed_world_units(self):
        original = POINTS[:6]
        marks = project_landmarks(original, orthographic())[:, :2]
        transformed = original * 0.003 + [2500.0, 5200.0, -8000.0]
        result = fitted(transformed, marks)
        self.assertEqual(result['status'], 'ok')
        self.assertLess(result['candidate']['rmsePx'], 1.0e-6)

    def test_unstable_and_corrupt_correspondences_decline(self):
        planar = POINTS * [1.0, 1.0, 0.006]
        line = POINTS * [1.0, 0.003, 0.01]
        duplicate = POINTS.copy()
        duplicate[3] = duplicate[2]
        for points in (planar, line, duplicate):
            marks = project_landmarks(points, orthographic())[:, :2]
            self.assertEqual(fitted(points, marks)['status'], 'abstain')
        marks = project_landmarks(POINTS, perspective())[:, :2]
        self.assertIsNone(fitted(POINTS[:6], marks[:6])['candidate'])
        self.assertEqual(fitted(POINTS, np.roll(marks, 3, axis=0))['status'], 'abstain')

    def test_reflected_perspective_cannot_fall_back_to_a_spurious_orthographic_pose(self):
        world = [
            [-0.176056204, -0.482612708, -0.551548932],
            [0.797135409, -0.596553323, -0.898767617],
            [0.213580039, 0.645575222, 0.750432378],
            [-0.872434342, -0.200810513, -0.0980580611],
            [-0.139478279, 0.839868055, 0.654780892],
            [-1.01164164, 0.486617226, 0.826163578],
            [0.566711366, 0.987298592, -0.682833156],
            [0.075286465, -0.145207008, 0.0113968428],
        ]
        image = [
            [363.41095, 262.054798],
            [458.121731, 122.208095],
            [591.689961, 451.613645],
            [319.481009, 408.653834],
            [539.907936, 490.856109],
            [425.145169, 584.617452],
            [512.293832, 308.914372],
            [464.955, 323.735093],
        ]
        result = fitted(world, image)
        self.assertEqual(result['reason'], 'reflected_perspective_correspondences')
        self.assertIsNone(result['candidate'])

    def test_perspective_reflection_abstains(self):
        marks = project_landmarks(POINTS, perspective())[:, :2]
        mirrored = marks * [-1.0, 1.0] + [SIZE[0], 0.0]
        result = fitted(POINTS, mirrored)
        self.assertEqual(result['reason'], 'reflected_perspective_correspondences')
        self.assertIsNone(result['candidate'])


_SCREEN_SIZE = (64, 64)


def _ortho_screen():
    return orthographic(basis=np.diag([1.0, -1.0, 1.0]), scale=1.0, origin=(0, 0, 0), offset=(20.0, 30.0))


def _persp_screen():
    return perspective(
        rotation=np.eye(3), offset=(20.5, 20.5), focal=36.0, origin=(0, 0, 0), translation=(0, 0, 5)
    )


def _verify(vertices, faces, points, face_ids, camera):
    result = verify_landmark_visibility(
        vertices, np.asarray(faces, dtype=np.uint32), points, face_ids, camera, size=_SCREEN_SIZE
    )
    json.dumps(result, allow_nan=False)
    return result


class NativeVisibilityTests(unittest.TestCase):
    def test_exact_mirrored_orthographic_fit_fails_native_visibility(self):
        triangles = POINTS[:, None, :] + [[-0.1, -0.1, 0.0], [0.2, -0.1, 0.0], [-0.1, 0.2, 0.0]]
        vertices = triangles.reshape(-1, 3)
        faces = np.arange(len(vertices), dtype=np.uint32).reshape(-1, 3)
        reference = orthographic(basis=np.diag([1.0, -1.0, 1.0]))
        marks = project_landmarks(POINTS, reference)[:, :2]
        correct = fitted(POINTS, marks)
        mirrored = fitted(POINTS, marks * [-1.0, 1.0] + [SIZE[0], 0.0])
        self.assertEqual(correct['status'], 'ok')
        self.assertEqual(mirrored['status'], 'ok')
        self.assertLess(mirrored['candidate']['rmsePx'], 1.0e-7)
        for report, visible in ((correct, 12), (mirrored, 0)):
            result = verify_landmark_visibility(
                vertices, faces, POINTS, np.arange(12), report['candidate'], size=SIZE
            )
            self.assertEqual(len(result['visible']), visible)
            self.assertEqual(result['status'], 'ok' if visible else 'abstain')

    def test_only_fitted_inliers_are_visibility_witnesses(self):
        vertices = np.array([[0.0, 0.0, 2.0], [8.0, 0.0, 2.0], [0.0, 8.0, 2.0]])
        pose = dict(_ortho_screen(), inliers=[0])
        result = _verify(vertices, [[0, 1, 2]], [[1.0, 1.0, 2.0], [1.0, 1.0, 1.0]], [0, 0], pose)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['visible'], [0])
        self.assertEqual(len(result['checks']), 1)

    def test_supported_triangle_smaller_than_a_single_pixel(self):
        vertices = np.array([[0.12, 0.08, 2.0], [0.19, 0.08, 2.0], [0.12, 0.16, 2.0]])
        faces = np.array([[0, 1, 2]], dtype=np.uint32)
        candidate = _ortho_screen()
        image = Image.new('RGB', _SCREEN_SIZE)
        ids, _ = render_anchor_camera(vertices, faces, image, candidate)
        self.assertFalse((ids >= 0).any())
        detail = _verify(vertices, faces, [vertices.mean(axis=0)], [0], candidate)
        self.assertEqual(detail['status'], 'ok')
        self.assertEqual(detail['visible'], [0])

    def test_very_near_but_foreign_occluder_still_blocks_owner(self):
        owner = np.array([[0.0, 0.0, 2.0], [8.0, 0.0, 2.0], [0.0, 8.0, 2.0]])
        cover = owner.copy()
        cover[:, 2] += 0.0001
        vertices = np.concatenate((owner, cover))
        faces = [[0, 1, 2], [3, 4, 5]]
        pose = _ortho_screen()
        result = _verify(vertices, faces, [owner.mean(axis=0)], [0], pose)
        self.assertEqual(result['status'], 'abstain')
        self.assertEqual(result['checks'][0]['reason'], 'occluded_by_native_face')
        self.assertEqual(result['checks'][0]['frontFace'], 1)

    def test_back_facing_winding_is_rejected_even_without_occluder(self):
        vertices = np.array([[0.0, 0.0, 2.0], [8.0, 0.0, 2.0], [0.0, 8.0, 2.0]])
        bad = _verify(vertices, [[0, 2, 1]], [vertices.mean(axis=0)], [0], _ortho_screen())
        self.assertEqual(bad['checks'][0]['reason'], 'native_face_back_facing')
        self.assertEqual(bad['visible'], [])

    def test_coincident_duplicates_decline_and_actual_shared_edges_pass(self):
        vertices = np.array([[0.0, 0.0, 2.0], [8.0, 0.0, 2.0], [0.0, 8.0, 2.0], [8.0, 8.0, 2.0]])
        pose = _ortho_screen()
        shared = _verify(vertices, [[0, 1, 2], [1, 3, 2]], [[4.0, 4.0, 2.0]], [0], pose)
        self.assertEqual(shared['status'], 'ok')
        duplicates = np.concatenate((vertices, vertices))
        tied = _verify(duplicates, [[0, 1, 2], [4, 5, 6]], [[2.0, 2.0, 2.0]], [0], pose)
        self.assertEqual(tied['checks'][0]['reason'], 'coincident_native_face')
        self.assertEqual(tied['status'], 'abstain')

    def test_capture_point_must_be_on_reported_face(self):
        vertices = np.array([[0.0, 0.0, 2.0], [8.0, 0.0, 2.0], [0.0, 8.0, 2.0]])
        pose = _ortho_screen()
        wrong_depth = _verify(vertices, [[0, 1, 2]], [[1.0, 1.0, 1.0]], [0], pose)
        self.assertEqual(wrong_depth['checks'][0]['reason'], 'anchor_not_on_native_face')
        wrong_xy = _verify(vertices, [[0, 1, 2]], [[7.0, 7.0, 2.0]], [0], pose)
        self.assertEqual(wrong_xy['checks'][0]['reason'], 'anchor_misses_native_face')

    def test_orthographic_uses_existing_face_order_and_projection(self):
        vertices = np.array([[0.0, 0.0, 2.0], [8.0, 0.0, 2.0], [0.0, 8.0, 2.0]])
        faces = np.array([[0, 1, 2]], dtype=np.uint32)
        image = Image.new('RGB', _SCREEN_SIZE)
        candidate = _ortho_screen()
        ids, depth = render_anchor_camera(vertices, faces, image, candidate)
        baseline_ids, baseline_depth = render_fit(vertices, faces, image, candidate)
        np.testing.assert_array_equal(ids, baseline_ids)
        np.testing.assert_array_equal(depth, baseline_depth)
        np.testing.assert_allclose(
            project_fit(vertices, image, candidate), project_landmarks(vertices, candidate)
        )

    def test_perspective_depth_and_pixels_keep_front_native_face_only(self):
        front = np.array([[0.0, 0.0, -2.0], [1.0, 0.0, -2.0], [0.0, 1.0, -2.0]])
        back = front.copy()
        back[:, :2] *= 5.0 / 3.0
        back[:, 2] = 0.0
        vertices = np.vstack((front, back))
        faces = np.array([[0, 2, 1], [3, 5, 4]], np.uint32)
        image = Image.new('RGB', _SCREEN_SIZE)
        pose = _persp_screen()
        ids, depth = render_anchor_camera(vertices, faces, image, pose)
        self.assertEqual(ids[22, 22], 0)
        self.assertAlmostEqual(float(depth[22, 22]), 1.0 / 3.0)
        result = _verify(vertices, faces, [front.mean(axis=0), back.mean(axis=0)], [0, 1], pose)
        self.assertEqual(result['visible'], [0])
        self.assertEqual(result['checks'][1]['reason'], 'occluded_by_native_face')
        labels = np.ones(ids.shape, np.uint8)
        votes = observe_anchor_camera(
            vertices, faces, image, pose, labels, labels.astype(np.float32), np.ones(2, np.uint32)
        )
        np.testing.assert_array_equal(votes.colors, [1, 0])
        self.assertGreater(votes.samples[0], 6)
        self.assertEqual(votes.samples[1], 0)

    def test_perspective_depth_uses_projective_interpolation(self):
        vertices = np.array([[0.0, 0.0, -2.0], [1.0, 0.0, -1.0], [0.0, 1.0, 0.0]])
        faces = np.array([[0, 2, 1]], np.uint32)
        image = Image.new('RGB', _SCREEN_SIZE)
        pose = _persp_screen()
        ids, depth = render_anchor_camera(vertices, faces, image, pose)
        self.assertEqual(ids[22, 22], 0)
        expected = ((1.0 - 2.0 / 9.0 - 2.0 / 7.2) / 3.0) + (2.0 / 9.0) / 4.0 + (2.0 / 7.2) / 5.0
        self.assertAlmostEqual(float(depth[22, 22]), expected, places=6)



def _world_from_screen(xy, depth, camera):
    c = camera['camera']
    distance = float(c['translation'][2]) + depth
    focal = float(c['focalPx'])
    xy = (np.asarray(xy, dtype=float) - c['principalPoint']) * distance / focal
    return np.column_stack((xy, np.full(len(xy), depth)))


def _dense_grid(*, fringe=False, facing=True):
    pose = _persp_screen()
    x = np.linspace(12.13, 50.16, 110)
    if fringe:
        x = np.r_[x, 50.28]
    y = np.linspace(12.18, 50.19, 109)
    xx, yy = np.meshgrid(x, y)
    verts = _world_from_screen(np.column_stack((xx.ravel(), yy.ravel())), 0., pose)
    row, col = np.meshgrid(np.arange(len(y)-1), np.arange(len(x)-1), indexing='ij')
    start = (row*len(x)+col).ravel()
    lo, hi = start+len(x), start+len(x)+1
    first = np.column_stack((start,lo,start+1))
    second = np.column_stack((start+1,lo,hi))
    faces = np.stack((first,second),axis=1).reshape(-1,3).astype(np.uint32)
    if not facing:
        faces = faces[:, [0,2,1]]
    fringe_faces = np.repeat((col == len(x)-2).ravel(),2)
    return verts,faces,pose,fringe_faces


def _evidence(v,f,pose,image=None,labels=None,parents=None):
    if image is None:
        image = Image.new('RGBA', (64,64), (190,55,30,255))
    if labels is None:
        labels = np.ones((64,64), np.uint8)
    if parents is None:
        parents = np.ones(len(f), np.uint32)
    return observe_anchor_camera(v,f,image,pose,labels,np.ones(labels.shape,np.float32),parents)


class PerspectiveSubpixelTests(unittest.TestCase):
    def test_dense_plane_reconnects_original_pixels_without_new_votes(self):
        v,f,pose,_ = _dense_grid()
        ids,_ = render_anchor_camera(v,f,Image.new('RGB',(64,64)),pose)
        votes = _evidence(v,f,pose)
        derived = (votes.colors>0)&(votes.samples==0)
        self.assertGreater(np.count_nonzero(derived), 3000)
        self.assertGreater(votes.samples.sum(), 1000)
        self.assertLessEqual(votes.samples.sum(), (ids>=0).sum())
        self.assertFalse(np.isin(np.flatnonzero(derived), ids[ids>=0]).any())

    def test_back_facing_dense_mesh_cannot_borrow(self):
        v,f,pose,_ = _dense_grid(facing=False)
        actual = _evidence(v,f,pose)
        self.assertFalse(((actual.colors>0)&(actual.samples==0)).any())

    def test_visible_fine_layer_never_colors_occluded_layer(self):
        v,f,pose,_ = _dense_grid()
        rear = v.copy()
        z = float(pose['camera']['translation'][2])
        rear[:, :2] *= (z+.030)/z
        rear[:, 2] += .030
        all_vertices = np.r_[v,rear]
        all_faces = np.r_[f,f+len(v)]
        evidence = _evidence(all_vertices,all_faces,pose)
        self.assertGreater(np.count_nonzero(evidence.colors[:len(f)]), 3000)
        self.assertFalse(evidence.colors[len(f):].any())

    def test_surface_with_same_parent_can_still_be_partially_occluded(self):
        v,f,pose,_ = _dense_grid()
        before = _evidence(v,f,pose)
        camera = pose['camera']
        scale = 5
        fine = dict(camera, focalPx=camera['focalPx']*scale,
                    principalPoint=(np.asarray(camera['principalPoint'])*scale).tolist())
        ids,_ = render_anchor_camera(v,f,Image.new('RGB',(320,320)),{'camera':fine})
        count = np.bincount(ids[ids>=0], minlength=len(f))
        usable = np.flatnonzero((count>=2)&(before.colors>0)&(before.samples==0))
        self.assertGreater(len(usable), 20)
        chosen = int(usable[len(usable)//2])
        y,x = np.argwhere(ids==chosen)[0]
        xy = np.array([(x+.5)/scale,(y+.5)/scale])
        cover = _world_from_screen(xy+[[-.06,-.06],[-.06,.09],[.10,-.06]], -.13, pose)
        with_cover = _evidence(np.r_[v,cover], np.r_[f,[[len(v),len(v)+1,len(v)+2]]], pose)
        self.assertEqual(with_cover.colors[chosen], 0)
        self.assertGreater(with_cover.samples.sum(), 1000)

    def test_occluder_between_fine_ray_centers_is_detected(self):
        v,f,pose,_ = _dense_grid()
        before = _evidence(v,f,pose)
        centroids = project_landmarks(v,pose)[f,:2].mean(axis=1)
        grid_distance = np.abs((centroids*5-.5) - np.round(centroids*5-.5))/5
        candidates = np.flatnonzero((before.colors>0)&(before.samples==0)
                                    &(grid_distance.min(axis=1)>.045))
        self.assertGreater(len(candidates), 20)
        chosen = int(candidates[len(candidates)//2])
        cover = _world_from_screen(centroids[chosen]+[[-.018,-.018],[-.018,.020],[.020,-.018]],
                                   -.13, pose)
        with_cover = _evidence(np.r_[v,cover],np.r_[f,[[len(v),len(v)+1,len(v)+2]]],pose)
        self.assertEqual(with_cover.colors[chosen],0)
        self.assertGreater(with_cover.samples.sum(),1000)

    def test_same_color_across_a_native_parent_is_not_a_donor(self):
        v,f,pose,_ = _dense_grid()
        votes = _evidence(v,f,pose)
        chosen = np.flatnonzero((votes.colors>0)&(votes.samples==0))[len(f)//10]
        parents = np.ones(len(f),np.uint32)
        parents[chosen] = 2
        guarded = _evidence(v,f,pose,parents=parents)
        self.assertEqual(guarded.colors[chosen], 0)
        self.assertGreater(np.count_nonzero(guarded.colors), 1000)

    def test_silhouette_fringe_and_transparent_mask_have_no_borrowed_background(self):
        v,f,pose,fringe = _dense_grid(fringe=True)
        image = Image.new('RGBA',(64,64),(189,71,28,255))
        rgba = np.asarray(image).copy()
        rgba[:,32:,3] = 0
        # Even a caller supplying strong palette IDs in the masked half
        # cannot create derived evidence from those original pixels.
        votes = _evidence(v,f,pose,image=Image.fromarray(rgba))
        screen = project_landmarks(v,pose)
        outside = screen[f,0].min(axis=1)>=32.
        derived = (votes.colors>0)&(votes.samples==0)
        self.assertFalse(np.any(derived&outside))
        self.assertFalse(np.any(derived&fringe))
        self.assertGreater(np.count_nonzero(derived), 1000)

    def test_color_boundaries_do_not_sprout_bridges(self):
        v,f,pose,_ = _dense_grid()
        yy,xx = np.indices((64,64))
        labels = ((xx+yy)%2+1).astype(np.uint8)
        evidence = _evidence(v,f,pose,labels=labels)
        self.assertFalse(((evidence.colors>0)&(evidence.samples==0)).any())


if __name__ == '__main__':
    unittest.main()
