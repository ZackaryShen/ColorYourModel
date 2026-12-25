"""Depth-tested native valley and transverse slope regression cases."""

import json
import unittest

import numpy as np

from cym_groove import propose_groove
from cym_regions import Regions
from cym_scene import Scene
from cym_views import Views


_PARENT, _THIRD = 5, 9
_HALF_WIDTH = .14
_NAMES = {_PARENT: 'base surface', _THIRD: 'protected detail'}


def _mesh(*, slope=2., angle=0., split=False, blocker=None, nonmanifold=False,
          upside_down=False, third_wall=False, break_across=False):
    x = np.linspace(-1.4, 1.4, 161)
    y = np.linspace(-1.4, 1.4, 71)
    width = len(x)
    radians = np.deg2rad(angle)
    along = np.array([-np.sin(radians), np.cos(radians), 0.])
    across = np.array([np.cos(radians), np.sin(radians), 0.])
    yy, xx = np.meshgrid(y, x, indexing='ij')
    z = slope * np.minimum(np.abs(xx), _HALF_WIDTH)
    vertices = (xx[..., None] * across + yy[..., None] * along).reshape(-1, 3)
    vertices[:, 2] = z.ravel()
    grid = np.arange(xx.size).reshape(xx.shape)
    a, b = grid[:-1, :-1], grid[:-1, 1:]
    c, d = grid[1:, :-1], grid[1:, 1:]
    faces = np.stack((a, b, d, a, d, c), axis=-1).reshape(-1, 3)
    labels = np.full(len(faces), _PARENT, dtype=np.uint32)
    if third_wall:
        center = (x[:-1] + x[1:]) / 2
        east_wall = (center > 0) & (center < _HALF_WIDTH)
        labels[np.tile(np.repeat(east_wall, 2), len(y) - 1)] = _THIRD
    if break_across:
        removed_rows = np.abs((y[:-1] + y[1:]) / 2) < .11
        kept = np.repeat(~removed_rows, 2 * (width - 1))
        faces, labels = faces[kept], labels[kept]
    center = width // 2
    if split:
        center_vertices = grid[:, center]
        duplicate = np.arange(len(vertices), len(vertices) + len(center_vertices))
        right = np.tile(np.repeat(x[:-1] >= 0, 2), len(y) - 1)
        remap = np.arange(len(vertices))
        remap[center_vertices] = duplicate
        faces[right] = remap[faces[right]]
        vertices = np.vstack((vertices, vertices[center_vertices]))
    if nonmanifold:
        seam = grid[:, center]
        midpoint = (vertices[seam[:-1]] + vertices[seam[1:]]) / 2 + .003 * across
        midpoint[:, 2] = -.10
        lower = np.arange(len(vertices), len(vertices) + len(midpoint))
        vertices = np.vstack((vertices, midpoint))
        faces = np.vstack((faces, np.column_stack((seam[:-1], seam[1:], lower))))
        labels = np.r_[labels, np.full(len(midpoint), _PARENT)]
    if upside_down:
        faces = faces[:, ::-1]
    if blocker is not None:
        left, right, low, high = (-.045, .045, *blocker) if len(blocker) == 2 else blocker
        quad = (np.array([left, right, right, left])[:, None] * across
                + np.array([low, low, high, high])[:, None] * along)
        quad[:, 2] = .8
        first = len(vertices)
        vertices = np.vstack((vertices, quad))
        faces = np.vstack((faces, np.array([[0, 1, 2], [0, 2, 3]]) + first))
        labels = np.r_[labels, np.full(2, _PARENT)]

    # Use the real view metadata, depth and pick implementation without a
    # file-backed project or any externally generated geometry.
    scene = Scene.__new__(Scene)
    scene.v = vertices.astype(np.float32)
    scene.f = faces.astype(np.uint32)
    scene.regions = Regions(scene.v, scene.f, labels)
    scene.views = Views(scene.v, scene.f, labels, history_size=4)
    scene.frames = {}
    scene.revision = 0
    scene.names = _NAMES.copy()
    return scene, across, along


def _pixel(view, x, y, across, along):
    camera = view['camera']
    point = x * across + y * along
    offset = point - camera['origin']
    xy = np.r_[np.dot(offset, camera['right']), np.dot(offset, camera['down'])]
    xy = xy * camera['pixels_per_unit'] + camera['center_pixel']
    return np.rint(xy).astype(int).tolist()


class GrooveTests(unittest.TestCase):
    def view(self, scene, **options):
        return scene.render(0, 90, **options)[1]

    def guide(self, view, across, along, lateral=0.):
        return [_pixel(view, lateral, y, across, along) for y in np.linspace(-.94, .94, 7)]

    def propose(self, scene, view, path, side):
        labels = scene.regions.labels.copy()
        for array in (scene.v, scene.f, scene.regions.labels):
            array.setflags(write=False)
        result, stats = propose_groove(scene, view['view_id'], _PARENT, path, side)
        json.dumps(stats, allow_nan=False)
        self.assertEqual(result, sorted(set(result)))
        self.assertEqual(stats['selectedFaces'], len(result))
        self.assertEqual(set(scene.frames), {view['view_id']})
        np.testing.assert_array_equal(scene.regions.labels, labels)
        if result:
            np.testing.assert_array_equal(labels[result], _PARENT)
            self.assertTrue(np.isin(result, scene.views.visible_faces(view['view_id'])).all())
        return result

    def assert_slope(self, scene, result, across, along, sign):
        self.assertGreater(len(result), 24)
        xyz = scene.v[scene.f[result]].astype(float)
        centers = xyz.mean(axis=1)
        transverse = sign * (centers @ across)
        self.assertTrue((transverse > 0).all())
        self.assertTrue((transverse < _HALF_WIDTH + 1e-6).all())
        self.assertGreater(np.ptp(centers @ along), 1.)
        normals = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0])
        self.assertTrue((normals[:, 2] > 0).all())
        rise = -sign * (normals @ across) / normals[:, 2]
        self.assertTrue((rise > 1.).all())

    def assert_no_selection(self, scene, view, path, side, invalid_pattern=None):
        try:
            self.assertEqual(self.propose(scene, view, path, side), [])
        except ValueError as error:
            if invalid_pattern is None:
                raise
            self.assertRegex(str(error).lower(), invalid_pattern)

    def test_true_oblique_valley_can_select_each_wall(self):
        scene, across, along = _mesh(angle=31.)
        view = self.view(scene)
        guide = self.guide(view, across, along)
        east = self.propose(scene, view, guide, _pixel(view, .11, 0., across, along))
        west = self.propose(scene, view, guide, _pixel(view, -.11, 0., across, along))
        self.assert_slope(scene, east, across, along, +1)
        self.assert_slope(scene, west, across, along, -1)
        self.assertFalse(np.isin(east, west).any())

    def test_reversing_the_guide_does_not_reverse_the_side_click(self):
        scene, across, along = _mesh(angle=-23.)
        view = self.view(scene)
        guide = self.guide(view, across, along)
        side = _pixel(view, .11, .04, across, along)
        forward = self.propose(scene, view, guide, side)
        backward = self.propose(scene, view, guide[::-1], side)
        self.assert_slope(scene, forward, across, along, +1)
        self.assertEqual(forward, backward)

    def test_flat_convex_shallow_and_downward_surfaces_are_not_selected(self):
        for slope, flipped in ((0., False), (-2., False), (.65, False), (2., True)):
            with self.subTest(slope=slope, flipped=flipped):
                scene, across, along = _mesh(slope=slope, upside_down=flipped)
                view = self.view(scene)
                self.assert_no_selection(scene, view, self.guide(view, across, along),
                                         _pixel(view, .11, 0., across, along))

    def test_path_offset_from_valley_has_insufficient_fold_coverage(self):
        scene, across, along = _mesh(angle=12.)
        view = self.view(scene)
        self.assert_no_selection(scene, view, self.guide(view, across, along, lateral=.08),
                                 _pixel(view, .24, 0., across, along))

    def test_a_small_supported_part_cannot_validate_the_entire_guide(self):
        scene, across, along = _mesh()
        view = self.view(scene)
        guide = [_pixel(view, x, y, across, along)
                 for x, y in [(0., -.94), (0., -.50), (.26, -.41), (.26, .94)]]
        self.assert_no_selection(scene, view, guide, _pixel(view, .38, 0., across, along))

    def test_an_offset_guide_cannot_invert_the_clicked_physical_wall(self):
        scene, across, along = _mesh()
        view = self.view(scene)
        guide = self.guide(view, across, along, lateral=.04)
        side = _pixel(view, .02, 0., across, along)
        clicked = scene.views.pick(view['view_id'], *side)
        self.assertGreater(np.dot(clicked['point'], across), 0.)
        try:
            result = self.propose(scene, view, guide, side)
        except ValueError as error:
            self.assertRegex(str(error).lower(), 'side|wall|guide|valley|crease')
            return
        if result:
            centers = scene.v[scene.f[result]].mean(axis=1)
            self.assertTrue((centers @ across > 0).all())

    def test_two_independently_indexed_walls_do_not_form_a_native_valley(self):
        scene, across, along = _mesh(split=True)
        view = self.view(scene)
        self.assert_no_selection(scene, view, self.guide(view, across, along),
                                 _pixel(view, .11, 0., across, along))

    def test_two_aligned_separate_grooves_do_not_pool_guide_coverage(self):
        scene, across, along = _mesh(break_across=True)
        view = self.view(scene)
        self.assert_no_selection(scene, view, self.guide(view, across, along),
                                 _pixel(view, .11, .4, across, along))

    def test_third_incidence_hidden_below_the_visible_sides_blocks_the_valley(self):
        scene, across, along = _mesh(nonmanifold=True)
        view = self.view(scene)
        self.assert_no_selection(scene, view, self.guide(view, across, along),
                                 _pixel(view, .11, 0., across, along))

    def test_distinct_named_slope_is_protected(self):
        scene, across, along = _mesh(third_wall=True)
        view = self.view(scene)
        self.assert_no_selection(scene, view, self.guide(view, across, along),
                                 _pixel(view, .22, 0., across, along))

    def test_foreground_plate_hides_the_valley_even_if_the_wall_is_visible(self):
        scene, across, along = _mesh(blocker=(-1.2, 1.2))
        view = self.view(scene)
        guide = self.guide(view, across, along)
        side = _pixel(view, .11, 0., across, along)
        self.assertLess(scene.views.pick(view['view_id'], *side)['face'], len(scene.f) - 2)
        self.assert_no_selection(scene, view, guide, side)

    def test_an_unoccluded_valley_does_not_select_the_hidden_wall_behind_a_plate(self):
        scene, across, along = _mesh(blocker=(.028, .090, -.72, .72))
        view = self.view(scene)
        guide = self.guide(view, across, along)
        valley = scene.views.pick(view['view_id'], *_pixel(view, .0, 0., across, along))
        occluder = scene.views.pick(view['view_id'], *_pixel(view, .06, 0., across, along))
        self.assertLess(valley['face'], len(scene.f) - 2)
        self.assertGreaterEqual(occluder['face'], len(scene.f) - 2)

        result = self.propose(scene, view, guide, _pixel(view, .12, 0., across, along))
        self.assert_slope(scene, result, across, along, +1)

    def test_a_double_back_is_invalid_even_when_it_reuses_a_real_valley(self):
        scene, across, along = _mesh()
        view = self.view(scene)
        a = [384, 184]
        b = [384, 584]
        self.assert_no_selection(scene, view, [a, b, a], _pixel(view, .11, 0., across, along),
                                 invalid_pattern='doubl|back|once')

    def test_side_on_the_line_and_too_short_path_are_invalid(self):
        for short in (False, True):
            with self.subTest(short=short):
                scene, across, along = _mesh()
                view = self.view(scene)
                guide = ([_pixel(view, 0., y, across, along) for y in [-.03, .03]]
                         if short else self.guide(view, across, along))
                side = _pixel(view, .11 if short else 0., 0., across, along)
                self.assert_no_selection(scene, view, guide, side,
                                         invalid_pattern='length|short|pixel' if short else 'side|line|guide')

    def test_filtered_first_view_is_invalid_even_if_the_clip_changes_no_pixels(self):
        scene, across, along = _mesh()
        view = self.view(scene, clip=[0., 0., 1., 10.])
        self.assert_no_selection(scene, view, self.guide(view, across, along),
                                 _pixel(view, .11, 0., across, along),
                                 invalid_pattern='filter|unfiltered|clip')


if __name__ == '__main__':
    unittest.main()
