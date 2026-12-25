"""Adversarial native-mesh cases for wrapping a raised region to its root."""

import json
import unittest
from unittest.mock import patch

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from cym_patch import native_manifold_edges
from cym_regions import Regions
from cym_subdivision_links import subdivision_links
from cym_wrap import wrap_relief


_DONOR, _TARGET, _THIRD = 1, 9, 12
_NAMES = {_DONOR: 'plate', _TARGET: 'raised mark', _THIRD: 'separate overlay'}
_SEGMENTS = 32


def _plate(*, height=.15, angle=80., scale=1., hole=False, narrow_apron=False):
    """A closed plate and two bevel rows, with an optional through-hole."""
    radians = np.arange(_SEGMENTS) * (2 * np.pi / _SEGMENTS)
    circle = np.column_stack((np.cos(radians), np.sin(radians)))
    vertices, triangles, labels, groups = [], [], [], {}

    def ring(radius, z):
        first = len(vertices)
        vertices.extend(np.column_stack((radius * circle, np.full(_SEGMENTS, z))))
        return np.arange(first, first + _SEGMENTS)

    def add(name, faces, label=_DONOR):
        faces = list(faces)
        start = len(triangles)
        triangles.extend(faces)
        labels.extend([label] * len(faces))
        groups[name] = np.arange(start, start + len(faces))

    def annulus(name, a, b, label=_DONOR):
        following = np.roll(np.arange(_SEGMENTS), -1)
        faces = np.column_stack((a, b, b[following], a, b[following], a[following]))
        add(name, faces.reshape(-1, 3), label)

    def fan(name, edge, z, label=_DONOR, inverted=False):
        center = len(vertices)
        vertices.append([0., 0., z])
        following = np.roll(edge, -1)
        a, b = (following, edge) if inverted else (edge, following)
        add(name, np.column_stack((np.full(_SEGMENTS, center), a, b)), label)

    shoulder = ring(1., height)
    slope = .15 / np.tan(np.deg2rad(angle))
    half_wall = ring(1. + slope / 2, height / 2)
    root = ring(1. + slope, 0.)
    plate_mid = ring(1.7, 0.)
    plate_edge = ring(4., 0.)
    underside_edge = ring(4., -.25)
    if hole:
        mouth = ring(.24, height)
        exit_ring = ring(.24, -.25)
        annulus('top', mouth, shoulder, _TARGET)
        annulus('hole', exit_ring, mouth)
        annulus('underside', underside_edge, exit_ring)
    else:
        fan('top', shoulder, height, _TARGET)
        fan('underside', underside_edge, -.25, inverted=True)
    annulus('upper wall', shoulder, half_wall)
    annulus('lower wall', half_wall, root)
    if narrow_apron:
        kerb = ring(1. + slope + .05, 0.)
        annulus('narrow apron', root, kerb)
        root = kerb
    annulus('root apron', root, plate_mid)
    annulus('plate face', plate_mid, plate_edge)
    annulus('plate edge', plate_edge, underside_edge)
    return Regions(np.asarray(vertices) * scale, triangles, labels), groups


def _painted_components(regions, labels):
    painted = labels == _TARGET
    a, b = (slots // 3 for slots in native_manifold_edges(regions._faces))
    joined = painted[a] & painted[b]
    graph = coo_matrix((np.ones(np.count_nonzero(joined), dtype=np.uint8),
                        (a[joined], b[joined])), shape=(len(labels), len(labels))).tocsr()
    _, component = connected_components(graph, directed=False)
    return len(np.unique(component[painted]))


def _refine_apron(regions, apron):
    """Insert concentric rows without changing the indexed edges of the apron."""
    vertices = list(regions._vertices)
    faces = regions._faces.tolist()
    inside = regions._faces[apron[::2], 0]
    outside = regions._faces[apron[::2], 1]
    rings = [inside]
    for t in (.06, .12, .18, .24, .30, .40, .60, .80):
        rings.append(np.arange(len(vertices), len(vertices) + len(inside)))
        vertices.extend((1 - t) * regions._vertices[inside] + t * regions._vertices[outside])
    rings.append(outside)
    rows = []
    for k, (a, b) in enumerate(zip(rings, rings[1:])):
        row = np.column_stack((a, b, np.roll(b, -1), a, np.roll(b, -1), np.roll(a, -1)))
        triangles = row.reshape(-1, 3).tolist()
        if k == 0:
            faces[apron[0]:apron[-1] + 1] = triangles
            rows.append(apron.reshape(-1, 2))
        else:
            rows.append(np.arange(len(faces), len(faces) + len(triangles)).reshape(-1, 2))
            faces.extend(triangles)
    labels = np.r_[regions.labels, np.full(len(faces) - len(regions.labels), _DONOR)]
    return Regions(vertices, faces, labels), np.asarray(rows)


class WrapReliefTests(unittest.TestCase):
    def wrap(self, regions, targets=(_TARGET,), subdivision=None):
        labels = regions.labels.copy()
        for array in (regions.labels, regions._vertices, regions._faces):
            array.setflags(write=False)
        result, stats = wrap_relief(regions, _NAMES, _DONOR, targets, subdivision=subdivision)
        json.dumps(stats, allow_nan=False)
        np.testing.assert_array_equal(regions.labels, labels)
        self.assertEqual(stats['selectedFaces'], sum(map(len, result.values())))
        all_faces = []
        for target, faces in result.items():
            self.assertIn(target, {_DONOR, *targets})
            self.assertEqual(faces, sorted(set(faces)))
            self.assertTrue(all(0 <= face < len(labels) for face in faces))
            source = _DONOR if target != _DONOR else None
            if source is not None:
                np.testing.assert_array_equal(labels[faces], source)
            else:
                self.assertTrue(np.isin(labels[faces], targets).all())
            all_faces.extend(faces)
        self.assertEqual(len(all_faces), len(set(all_faces)))
        return result, stats

    def assert_only_wall(self, result, groups):
        wall = set(np.r_[groups['upper wall'], groups['lower wall']].tolist())
        self.assertTrue(set(result.get(_TARGET, [])).issubset(wall))

    def test_flat_plate_has_no_relief_root(self):
        regions, _ = _plate(height=0.)
        result, _ = self.wrap(regions)
        self.assertEqual(result, {})

    def test_two_row_wall_reaches_the_concave_root(self):
        regions, groups = _plate()
        result, stats = self.wrap(regions)
        self.assert_only_wall(result, groups)
        selected = set(result.get(_TARGET, []))
        self.assertEqual(selected.intersection(groups['upper wall']), set(groups['upper wall']))
        self.assertGreaterEqual(len(selected.intersection(groups['lower wall'])), 60)
        self.assertIn(_TARGET, stats['byTarget'])

    def test_a_missing_lower_wall_is_recovered_from_painted_upper_wall(self):
        regions, groups = _plate()
        regions.labels[groups['upper wall']] = _TARGET
        result, _ = self.wrap(regions)
        selected = set(result.get(_TARGET, []))
        self.assertTrue(selected.issubset(set(groups['lower wall'])))
        self.assertGreaterEqual(len(selected), 60)

    def test_virtual_crown_subdivision_does_not_shorten_search(self):
        regions, groups = _plate()
        vertices = list(regions._vertices.astype(np.float32))
        faces = regions._faces.tolist()
        labels = regions.labels.tolist()

        def segments(a, b, depth):
            if depth == 0:
                return [(a, b)]
            midpoint = len(vertices)
            vertices.append((vertices[a] + vertices[b]) * np.float32(.5))
            return segments(a, midpoint, depth - 1) + segments(midpoint, b, depth - 1)

        for face in groups['top']:
            center, a, b = faces[face]
            leaves = segments(a, b, 4)
            faces[face] = (center, *leaves[0])
            faces.extend((center, *endpoints) for endpoints in leaves[1:])
            labels.extend([_TARGET] * (len(leaves) - 1))
        split = Regions(vertices, faces, labels)
        links = subdivision_links(split._vertices, split._faces)
        self.assertEqual(len(links[0]), _SEGMENTS * 16)

        result, _ = self.wrap(split, subdivision=links)
        self.assertEqual(result, {_TARGET: np.r_[groups['upper wall'], groups['lower wall']].tolist()})

    def test_recessed_floor_does_not_expand_to_the_convex_rim(self):
        regions, _ = _plate(height=-.15)
        result, _ = self.wrap(regions)
        self.assertEqual(result, {})

    def test_third_label_or_zero_cannot_be_crossed_to_reach_root(self):
        for blocker in (_THIRD, 0):
            with self.subTest(blocker=blocker):
                regions, groups = _plate()
                regions.labels[groups['upper wall']] = blocker
                result, _ = self.wrap(regions)
                self.assertEqual(result, {})

    def test_open_wall_has_no_retained_closed_root(self):
        regions, groups = _plate()
        missing = np.zeros(len(regions.labels), dtype=bool)
        missing[groups['lower wall']] = True
        opened = Regions(regions._vertices, regions._faces[~missing], regions.labels[~missing])
        result, _ = self.wrap(opened)
        self.assertEqual(result, {})

    def test_nonmanifold_shoulder_cannot_supply_an_expansion(self):
        regions, groups = _plate()
        cap = regions._faces[groups['top']]
        start = len(regions._vertices)
        apex = np.repeat([[0., 0., .35]], len(cap), axis=0)
        extra = np.column_stack((cap[:, 1], cap[:, 2], start + np.arange(len(cap))))
        mesh = Regions(np.vstack((regions._vertices, apex)), np.vstack((regions._faces, extra)),
                       np.r_[regions.labels, np.full(len(cap), _DONOR)])
        result, _ = self.wrap(mesh)
        self.assertEqual(result, {})

    def test_a_through_hole_is_not_a_relief_root(self):
        regions, groups = _plate(hole=True)
        result, _ = self.wrap(regions)
        self.assert_only_wall(result, groups)
        self.assertGreaterEqual(len(set(result.get(_TARGET, [])).intersection(groups['lower wall'])), 60)
        self.assertFalse(np.isin(result.get(_TARGET, []), groups['hole']).any())

    def test_two_disjoint_details_extend_only_their_own_walls(self):
        first, groups = _plate()
        second, _ = _plate(scale=.5)
        second.labels[second.labels == _TARGET] = _THIRD
        vertices = np.vstack((first._vertices, second._vertices + [12., 0., 0.]))
        faces = np.vstack((first._faces, second._faces + len(first._vertices)))
        regions = Regions(vertices, faces, np.r_[first.labels, second.labels])
        want = np.r_[groups['upper wall'], groups['lower wall']]
        result, _ = self.wrap(regions, targets=(_THIRD, _TARGET))
        self.assertEqual(result, {
            _TARGET: want.tolist(),
            _THIRD: (want + len(first.labels)).tolist(),
        })

    def test_competing_targets_do_not_partially_apply_either_proposal(self):
        regions, groups = _plate()
        third_face, target_face = groups['top'][:2]
        regions.labels[third_face] = _THIRD
        shared, a, b = groups['lower wall'][:3]
        proposals = {
            _TARGET: (np.array([shared, a]), np.array([target_face])),
            _THIRD: (np.array([shared, b]), np.array([third_face])),
        }

        def proposal(regions, donor, target, subdivision):
            return proposals[target], dict(selectedFaces=3, addedArea=.2, returnedArea=.1)

        with patch('cym_wrap._wrap_one', side_effect=proposal):
            result, stats = self.wrap(regions, targets=(_THIRD, _TARGET))
        self.assertEqual(result, {})
        for target in (_TARGET, _THIRD):
            self.assertEqual(stats['byTarget'][target]['reason'], 'competing_details')
            self.assertEqual(stats['byTarget'][target]['selectedFaces'], 0)

    def test_tiny_detached_paint_on_the_apron_is_returned(self):
        regions, groups = _plate(narrow_apron=True)
        regions.labels[groups['upper wall']] = _TARGET
        fragment = int(groups['narrow apron'][0])
        regions.labels[fragment] = _TARGET
        result, _ = self.wrap(regions)
        self.assert_only_wall(result, groups)
        self.assertIn(fragment, result.get(_DONOR, []))
        self.assertGreaterEqual(len(result.get(_TARGET, [])), 60)

    def test_a_supported_relief_cannot_delete_a_mote_on_a_separate_plate(self):
        raised, groups = _plate()
        raised.labels[groups['upper wall']] = _TARGET
        flat, flat_groups = _plate(height=0., narrow_apron=True, scale=.5)
        flat.labels[:] = _DONOR
        mote = int(flat_groups['narrow apron'][0])
        flat.labels[mote] = _TARGET
        vertices = np.vstack((raised._vertices, flat._vertices + [12., 0., 0.]))
        faces = np.vstack((raised._faces, flat._faces + len(raised._vertices)))
        regions = Regions(vertices, faces, np.r_[raised.labels, flat.labels])

        result, _ = self.wrap(regions)
        self.assertEqual(result, {_TARGET: groups['lower wall'].tolist()})

    def test_a_distant_mote_on_the_same_plate_is_outside_the_local_wrap(self):
        plate, groups = _plate()
        plate.labels[groups['upper wall']] = _TARGET

        # Inlay a very small triangle at radius ~3.64 far beyond the relief's
        # radius of 1. The original shared edges of the host stay unchanged.
        host = groups['plate face'][0]
        corners = plate._faces[host]
        triangle = plate._vertices[corners]
        center = np.array([.15, .425, .425]) @ triangle
        mote_vertices = center + .015 * (triangle - center)
        mote = np.arange(len(plate._vertices), len(plate._vertices) + 3)
        surround = []
        for i in range(3):
            j = (i + 1) % 3
            surround.extend(((corners[i], corners[j], mote[j]), (corners[i], mote[j], mote[i])))
        faces = plate._faces.copy()
        faces[host] = surround[0]
        regions = Regions(np.vstack((plate._vertices, mote_vertices)),
                          np.vstack((faces, surround[1:], mote)),
                          np.r_[plate.labels, np.full(5, _DONOR), _TARGET])

        result, _ = self.wrap(regions)
        self.assertEqual(result, {_TARGET: groups['lower wall'].tolist()})

    def test_trimming_a_connected_spill_does_not_leave_a_detached_tip(self):
        regions, groups = _plate(narrow_apron=True)
        regions.labels[np.r_[groups['upper wall'], groups['lower wall'][:4],
                             groups['narrow apron'][:4]]] = _TARGET
        result, _ = self.wrap(regions)
        self.assertTrue(result.get(_DONOR))
        proposal = regions.labels.copy()
        for target, faces in result.items():
            proposal[faces] = target
        self.assertEqual(_painted_components(regions, proposal), 1)

    def test_trimming_cannot_detach_a_tip_pinned_by_a_third_label(self):
        coarse, groups = _plate()
        regions, rows = _refine_apron(coarse, groups['root apron'])
        regions.labels[np.r_[groups['upper wall'], groups['lower wall']]] = _TARGET
        regions.labels[rows[:6, 0].ravel()] = _TARGET
        regions.labels[rows[6, 0, 1]] = _THIRD
        self.assertEqual(_painted_components(regions, regions.labels), 1)

        result, _ = self.wrap(regions)
        proposal = regions.labels.copy()
        for target, faces in result.items():
            proposal[faces] = target
        self.assertEqual(_painted_components(regions, proposal), 1)

    def test_uniform_scale_does_not_change_native_face_selection(self):
        reference, _ = self.wrap(_plate()[0])
        self.assertTrue(reference)
        for scale in (.125, 128.):
            with self.subTest(scale=scale):
                result, _ = self.wrap(_plate(scale=scale)[0])
                self.assertEqual(result, reference)


if __name__ == '__main__':
    unittest.main()
