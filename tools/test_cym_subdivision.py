import json
import unittest

import numpy as np

from cym_regions import Regions
from cym_subdivision import _compete, subdivision_fill
from cym_subdivision_links import subdivision_links
from test_cym_enclosed import grid


_NAMES = {9: 'coat', 11: 'trim'}
_REFINED = (88, 200)
_EXTENSION = 91
_RIM = 90


def patch_mesh(*, extension=True):
    vertices, faces, _ = grid(10, reserve=False)
    a, b, c = faces[_REFINED[0]]
    midpoint = len(vertices)
    vertices.append(tuple((np.array(vertices[a]) + vertices[c]) / 2))
    faces[_REFINED[0]] = (b, c, midpoint)
    faces.append((b, midpoint, a))
    vertices, faces = np.asarray(vertices), np.asarray(faces)
    labels = np.where(vertices[faces, 0].mean(axis=1) < 5., 9, 11)
    labels[list(_REFINED)] = 80
    if extension:
        labels[_EXTENSION] = 81
    return vertices, faces, labels


def propose(vertices, faces, labels, **options):
    regions = Regions(vertices, faces, labels)
    links = subdivision_links(vertices, faces)
    result, stats = subdivision_fill(regions, _NAMES, links, **options)
    np.testing.assert_array_equal(regions.labels, labels)
    json.dumps(stats, allow_nan=False)
    return result, stats, links


class SubdivisionFillTests(unittest.TestCase):
    def test_t_seam_and_native_extension_vote_for_different_named_sources(self):
        vertices, faces, labels = patch_mesh()
        result, stats, links = propose(vertices, faces, labels)
        np.testing.assert_array_equal(links[0], [267, 267])
        np.testing.assert_array_equal(links[1], [265, 601])
        self.assertEqual(result, {9: list(_REFINED), 11: [_EXTENSION]})
        self.assertEqual((stats['longEdges'], stats['shortEdges'], stats['selectedFaces']), (1, 2, 3))
        self.assertEqual(stats['byTarget'], {9: dict(faces=2, area=.5), 11: dict(faces=1, area=.5)})

    def test_protected_zero_on_perimeter_preserves_connected_patch(self):
        vertices, faces, labels = patch_mesh()
        labels[_RIM] = 0  # Native neighbor of the added trim triangle.
        result, stats, links = propose(vertices, faces, labels)
        self.assertEqual(len(links[0]), 2)
        self.assertEqual((result, stats['selectedFaces']), ({}, 0))

    def test_nonconforming_stitch_does_not_cure_a_separate_physical_crack(self):
        vertices, faces, labels = patch_mesh()
        # Leave coordinates intact but detach the regular neighbor by index.
        detached = faces[_RIM].copy()
        faces[_RIM] = np.arange(len(vertices), len(vertices) + 3)
        vertices = np.concatenate((vertices, vertices[detached]))
        result, stats, links = propose(vertices, faces, labels)
        self.assertEqual(len(links[0]), 2)
        self.assertEqual((result, stats['selectedFaces']), ({}, 0))

    def test_unrelated_closed_patch_sharing_raw_label_is_not_eligible(self):
        vertices, faces, labels = patch_mesh()
        labels[146] = 80  # A fully surrounded triangle far from the T seam.
        result, stats, _ = propose(vertices, faces, labels)
        self.assertEqual(result, {9: list(_REFINED), 11: [_EXTENSION]})
        self.assertEqual((stats['unnamedFaces'], stats['selectedFaces']), (4, 3))

    def test_hard_fold_separates_strip_without_its_own_stitched_edge(self):
        vertices, faces, labels = patch_mesh()
        across = vertices[:, 0] > 5.
        distance = vertices[across, 0] - 5.
        angle = np.deg2rad(80.)
        vertices[across, 0] = 5. + distance * np.cos(angle)
        vertices[across, 2] = distance * np.sin(angle)
        result, stats, links = propose(vertices, faces, labels)
        self.assertEqual(len(links[0]), 2)
        self.assertEqual(result, {9: list(_REFINED)})
        self.assertEqual((stats['unnamedFaces'], stats['selectedFaces']), (3, 2))

    def test_nearby_competing_names_leave_the_ambiguous_triangle_unassigned(self):
        vertices, faces, labels = patch_mesh(extension=False)
        # Stretch X so the midpoint of the regular right edge and the short
        # stitched edge sit at similar distances from the first face center.
        vertices[:, 0] *= 1.75
        result, stats, _ = propose(vertices, faces, labels)
        self.assertEqual(result, {9: [_REFINED[1]]})
        self.assertEqual((stats['unnamedFaces'], stats['selectedFaces']), (2, 1))

    def test_rescaling_preserves_face_votes_and_scales_reported_area(self):
        vertices, faces, labels = patch_mesh()
        baseline, stats, _ = propose(vertices, faces, labels)
        for factor in (0.25, 13.):
            with self.subTest(factor=factor):
                result, scaled_stats, _ = propose(vertices * factor, faces, labels)
                self.assertEqual(result, baseline)
                self.assertEqual(scaled_stats['selectedFaces'], stats['selectedFaces'])
                self.assertAlmostEqual(scaled_stats['selectedArea'], stats['selectedArea'] * factor**2)

    def test_target_filter_does_not_remove_competing_named_sources(self):
        vertices, faces, labels = patch_mesh()
        first, _, _ = propose(vertices, faces, labels, targets=[9])
        second, _, _ = propose(vertices, faces, labels, targets=[11])
        self.assertEqual(first, {9: list(_REFINED)})
        self.assertEqual(second, {11: [_EXTENSION]})

        vertices, faces, labels = patch_mesh(extension=False)
        vertices[:, 0] *= 1.75
        filtered, _, _ = propose(vertices, faces, labels, targets=[9])
        self.assertEqual(filtered, {9: [_REFINED[1]]})

    def test_duplicate_source_arc_uses_shortest_cost(self):
        winner = _compete(np.array([2, 0, 2, 2]), np.array([0, 1, 0, 0]),
                          np.array([4., 1., 1., 2.]), count=2, groups=1, limit=2.1)
        np.testing.assert_array_equal(winner, [0, 0])

    def test_cheaper_indirect_route_beats_direct_competing_source(self):
        # Source 0 enters through either node 0 or 1. Greedily starting from
        # its nearest entry would go via node 0 and lose, contrary to Dijkstra.
        rows = np.array([3, 0, 4, 3, 1])
        cols = np.array([0, 2, 2, 1, 2])
        weights = np.array([1., 8., 5., 2., 1.])
        winner = _compete(rows, cols, weights, count=3, groups=2, limit=10.)
        np.testing.assert_array_equal(winner, [0, 0, 0])

    def test_distinct_sources_inside_the_margin_abstain_in_either_order(self):
        for weights in ([1.14, 1.], [1., 1.14], [1., 1.]):
            with self.subTest(weights=weights):
                winner = _compete(np.array([1, 2]), np.array([0, 0]), np.array(weights),
                                  count=1, groups=2, limit=1.01)
                np.testing.assert_array_equal(winner, [-1])


if __name__ == '__main__':
    unittest.main()
