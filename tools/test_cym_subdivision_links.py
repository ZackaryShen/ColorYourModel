import unittest

import numpy as np

from cym_subdivision_links import subdivision_links


def seam(interior=(1.,)):
    vertices = [(0., 0., 0.), (2., 0., 0.), (1., 1., 0.), (1., -1., 0.)]
    vertices.extend((x, 0., 0.) for x in interior)
    chain = [1, *range(4, len(vertices)), 0]
    faces = [(0, 1, 2), *((a, b, 3) for a, b in zip(chain, chain[1:]))]
    return vertices, faces


class SubdivisionLinkTests(unittest.TestCase):
    def assert_links(self, vertices, faces, longs, shorts):
        vertices = np.asarray(vertices, dtype=np.float32)
        faces = np.asarray(faces, dtype=np.uint32)
        vertices.setflags(write=False)
        faces.setflags(write=False)
        found_long, found_short = subdivision_links(vertices, faces)
        self.assertIn(found_long.dtype.kind, 'iu')
        self.assertIn(found_short.dtype.kind, 'iu')
        np.testing.assert_array_equal(found_long, longs)
        np.testing.assert_array_equal(found_short, shorts)

    def test_complete_mixed_level_chain_is_returned_in_reverse_edge_order(self):
        vertices, faces = seam((1., .5, .25))
        # Reorder native faces and move their seam edge to other local slots.
        first, second, third, fourth = faces[1:]
        faces = [third[1:] + third[:1], fourth, faces[0][2:] + faces[0][:2], second, first]
        self.assert_links(vertices, faces, [7, 7, 7, 7], [12, 9, 2, 3])

    def test_missing_wrongly_directed_and_off_midpoint_chains_are_closed(self):
        for fault in ('missing', 'backwards', 'not midway', 'one ulp offset'):
            with self.subTest(fault=fault):
                vertices, faces = seam()
                if fault == 'missing':
                    faces.pop()
                elif fault == 'backwards':
                    faces[1] = faces[1][::-1]
                else:
                    x = .75 if fault == 'not midway' else np.nextafter(np.float32(1.), np.float32(2.))
                    vertices[4] = (x, 0., 0.)
                self.assert_links(vertices, faces, [], [])

    def test_identical_coordinates_without_common_indices_do_not_weld(self):
        vertices, faces = seam()
        vertices.extend((vertices[0], vertices[1]))
        faces[1], faces[2] = (6, 4, 3), (4, 5, 3)
        self.assert_links(vertices, faces, [], [])

    def test_parallel_split_routes_with_the_same_indexed_endpoints_are_ambiguous(self):
        vertices, faces = seam()
        vertices.extend([(1., 0., 0.), (1., -2., 0.)])
        faces.extend([(1, 5, 6), (5, 0, 6)])
        self.assert_links(vertices, faces, [], [])

    def test_incomplete_overlapping_route_blocks_otherwise_valid_chain(self):
        vertices, faces = seam()
        vertices.extend([(1.25, 0., 0.), (1., -2., 1.)])
        faces.append((1, 5, 6))
        self.assert_links(vertices, faces, [], [])

    def test_native_nonmanifold_seam_and_degenerate_triangles_are_rejected(self):
        for fault in ('coarse nonmanifold', 'short nonmanifold', 'collinear', 'same plane reversed'):
            with self.subTest(fault=fault):
                vertices, faces = seam()
                if fault.endswith('nonmanifold'):
                    face = faces[0 if fault.startswith('coarse') else 1]
                    faces.extend([face, face[::-1]])
                elif fault == 'collinear':
                    vertices[3] = (0.75, 0., 0.)
                else:
                    vertices[3] = (1., .5, 0.)
                self.assert_links(vertices, faces, [], [])

    def test_a_short_chain_cannot_be_claimed_by_nested_long_edges(self):
        vertices, faces = seam((1., .5))
        faces.append((0, 4, 2))
        self.assert_links(vertices, faces, [], [])

    def test_float32_midpoint_uses_native_precision_at_large_coordinates(self):
        vertices, faces = seam()
        vertices = np.asarray(vertices, dtype=np.float32) * np.float32(.03125)
        vertices += np.array([1234.2501, -214.1234, 88.02221], dtype=np.float32)
        vertices[4] = (vertices[0] + vertices[1]) * np.float32(.5)
        self.assert_links(vertices, faces, [0, 0], [3, 6])

    def test_input_validation_and_empty_result(self):
        self.assert_links(np.empty((0, 3)), np.empty((0, 3)), [], [])
        with self.assertRaises(ValueError):
            subdivision_links(np.zeros((2, 3)), [(0, 1, 2)])
        with self.assertRaises(ValueError):
            subdivision_links(np.full((3, 3), np.inf), [(0, 1, 2)])


if __name__ == '__main__':
    unittest.main()
