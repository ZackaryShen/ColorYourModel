"""Adversarial native-grid tests for local two-label seam snapping."""

import json
import unittest

import numpy as np

from cym_regions import Regions
from cym_snap import snap_seam
from cym_subdivision_links import subdivision_links


class SnapSeamTests(unittest.TestCase):
    names = {1: 'left', 2: 'right'}
    width = 17
    crease = 8

    def mesh(self, heights=None, step=None, x_coordinates=None):
        y, x = np.mgrid[:self.width, :self.width]
        if heights is None:
            heights = 2 * np.maximum(0, x - self.crease)
        world_x = x if x_coordinates is None else x_coordinates[x]
        vertices = np.column_stack([world_x.ravel(), y.ravel(), heights.ravel()])
        v = np.arange(self.width ** 2).reshape(self.width, self.width)[:-1, :-1].ravel()
        faces = np.column_stack([
            v, v + 1, v + self.width + 1, v, v + self.width + 1, v + self.width
        ]).reshape(-1, 3)
        rows, columns = y[:-1, :-1], x[:-1, :-1]
        if step is None:
            step = (2 <= rows) & (rows < 14)
        labels = np.repeat(np.where(columns < self.crease + step, 1, 2).ravel(), 2)
        return Regions(vertices, faces, labels)

    def strip(self, column, first=2, end=14):
        start = 2 * ((self.width - 1) * np.arange(first, end) + column)
        return np.column_stack([start, start + 1]).ravel()

    def snap(self, mesh, faces=None, names=None, **kwargs):
        if faces is None:
            faces = np.arange(len(mesh.labels))
        if names is None:
            names = self.names
        before = mesh.labels.copy()
        result, stats = snap_seam(mesh, names, 1, 2, faces, **kwargs)
        np.testing.assert_array_equal(mesh.labels, before)
        json.dumps(stats, allow_nan=False)
        return result, stats

    def split_crease(self, mesh):
        """Split the right side of each fold edge once, preserving both triangles' winding."""
        vertices = mesh._vertices.tolist()
        faces, labels = [], []
        base_ids = np.empty(len(mesh.labels), dtype=np.intp)
        split = set(self.strip(self.crease, 0, self.width - 1)[1::2])
        for source, (face, label) in enumerate(zip(mesh._faces, mesh.labels)):
            base_ids[source] = len(faces)
            if source in split:
                a, b, c = face
                midpoint = len(vertices)
                vertices.append(((mesh._vertices[a] + mesh._vertices[c]) / 2).tolist())
                faces.extend(((a, b, midpoint), (midpoint, b, c)))
                labels.extend((label, label))
            else:
                faces.append(face)
                labels.append(label)
        return Regions(vertices, faces, labels), base_ids

    def test_snaps_to_sharp_native_fold(self):
        result, stats = self.snap(self.mesh())
        self.assertEqual(result, {2: self.strip(self.crease).tolist()})
        self.assertEqual(stats['changedFaces'], 24)
        self.assertEqual(stats['snappedComponents'], 1)
        self.assertAlmostEqual(stats['boundaryBefore']['foldLength'], 4.)
        self.assertAlmostEqual(stats['boundaryAfter']['foldLength'], 16.)
        self.assertAlmostEqual(stats['changedArea'], 12 * np.sqrt(5))

    def test_subdivided_fold_uses_short_lengths_and_full_slots(self):
        mesh, base_ids = self.split_crease(self.mesh())
        links = subdivision_links(mesh._vertices, mesh._faces)
        self.assertEqual(len(links[0]), 32)
        self.assertEqual(self.snap(mesh)[0], {})
        result, stats = self.snap(mesh, subdivision=links)
        original = self.strip(self.crease)
        expected = np.sort(np.r_[base_ids[original], base_ids[original[1::2]] + 1])
        self.assertEqual(result, {2: expected.tolist()})
        self.assertEqual(stats['subdivisionSegments'], 32)
        self.assertEqual(stats['boundaryAfter']['foldEdges'], 32)
        self.assertAlmostEqual(stats['boundaryAfter']['foldLength'], 16.)

    def test_gap_on_complete_long_edge_can_be_assigned(self):
        mesh, base_ids = self.split_crease(self.mesh(step=0))
        gap = base_ids[self.strip(self.crease - 1, 3, 13)]
        mesh.labels[gap] = 17
        links = subdivision_links(mesh._vertices, mesh._faces)
        result, stats = self.snap(mesh, subdivision=links, allow_unassigned=True)
        self.assertEqual(result, {1: gap.tolist()})
        self.assertEqual(stats['assignedGapFaces'], len(gap))

    def test_partially_visible_subdivision_chain_locks_full_gap(self):
        mesh, base_ids = self.split_crease(self.mesh(step=0))
        gap = base_ids[self.strip(self.crease - 1, 3, 13)]
        mesh.labels[gap] = 17
        links = subdivision_links(mesh._vertices, mesh._faces)
        short = base_ids[self.strip(self.crease, 7, 8)[1]]
        selected = np.setdiff1d(np.arange(len(mesh.labels)), [short])
        result, stats = self.snap(mesh, faces=selected, subdivision=links,
                                  allow_unassigned=True)
        self.assertEqual(result, {})
        self.assertEqual(stats['eligibleGapFaces'], 0)
        self.assertEqual(stats['assignedGapFaces'], 0)

    def test_two_sided_snap_on_uneven_triangles(self):
        y, x = np.mgrid[:self.width, :self.width]
        # The columns at the fold use different widths on each side.
        world_x = np.r_[np.arange(8) - 8.75, 0., np.arange(8) * .75 + .5]
        height = 2 * np.maximum(0., world_x[x])
        step = ((2 <= y[:-1, :-1]) & (y[:-1, :-1] < 8)).astype(int)
        step -= (9 <= y[:-1, :-1]) & (y[:-1, :-1] < 14)
        mesh = self.mesh(heights=height, step=step, x_coordinates=world_x)
        result, stats = self.snap(mesh)
        self.assertEqual(result, {
            1: self.strip(self.crease - 1, 9, 14).tolist(),
            2: self.strip(self.crease, 2, 8).tolist(),
        })
        self.assertEqual(stats['boundaryAfter']['foldEdges'], 16)

    def test_preserves_a_side_with_no_supported_move(self):
        result, stats = self.snap(self.mesh(heights=np.zeros((self.width, self.width))))
        self.assertEqual(result, {})
        self.assertEqual(stats['boundaryBefore'], stats['boundaryAfter'])

    def test_mask_boundary_keeps_its_named_faces(self):
        mesh = self.mesh()
        outside = self.strip(self.crease, 6, 7)
        inside = np.setdiff1d(np.arange(len(mesh.labels)), outside)
        result, stats = self.snap(mesh, faces=inside)
        self.assertGreater(stats['changedFaces'], 0)
        self.assertFalse(np.isin(result.get(2, []), outside).any())
        # This triangle shares a side directly with the excluded quad.
        self.assertNotIn(int(self.strip(self.crease, 7, 8)[0]), result.get(2, []))

    def test_explicit_seed_is_hard_inside_the_mask(self):
        mesh = self.mesh()
        left_seed = int(self.strip(self.crease, 6, 7)[0])
        right_seed = int(self.strip(self.crease, 9, 10)[0])
        result, stats = self.snap(mesh, seeds_left=[left_seed], seeds_right=[right_seed])
        self.assertGreater(stats['changedFaces'], 0)
        self.assertNotIn(left_seed, result.get(2, []))
        self.assertIn(right_seed, result.get(2, []))

    def test_rejects_seeds_conflicting_with_each_other_or_rim(self):
        mesh = self.mesh()
        with self.assertRaisesRegex(ValueError, 'on one side only'):
            self.snap(mesh, seeds_left=[4], seeds_right=[4])
        with self.assertRaisesRegex(ValueError, 'protected edge'):
            self.snap(mesh, seeds_right=[0])
        with self.assertRaisesRegex(ValueError, 'inside the selection'):
            self.snap(mesh, faces=[0, 1], seeds_right=[2])

    def test_seed_cannot_change_a_protected_core(self):
        mesh = self.mesh()
        core = int(self.strip(2, 7, 8)[0])
        with self.assertRaisesRegex(ValueError, 'protected core'):
            self.snap(mesh, seeds_right=[core])

    def test_cut_cannot_erase_a_small_existing_side(self):
        mesh = self.mesh()
        mesh.labels[:] = 2
        retained = int(self.strip(self.crease, 6, 7)[0])
        mesh.labels[retained] = 1
        result, _ = self.snap(mesh)
        self.assertNotIn(retained, result.get(2, []))
        self.assertLess(len(result.get(1, [])), len(mesh.labels) // 2)

    def test_gap_opt_in_treats_the_whole_unnamed_piece(self):
        mesh = self.mesh()
        gap = self.strip(self.crease, 3, 13)
        mesh.labels[gap] = 17
        result, stats = self.snap(mesh)
        self.assertFalse(np.isin(result.get(2, []), gap).any())
        self.assertEqual(stats['eligibleGapFaces'], 0)
        result, stats = self.snap(mesh, allow_unassigned=True)
        self.assertEqual(result, {2: self.strip(self.crease).tolist()})
        self.assertEqual(stats['eligibleGapFaces'], len(gap))
        self.assertEqual(stats['assignedGapFaces'], len(gap))

    def test_whole_gap_is_protected_if_it_touches_zero_or_a_third_name(self):
        for blocker in (0, 3):
            with self.subTest(blocker=blocker):
                mesh = self.mesh()
                gap = self.strip(self.crease, 3, 13)
                mesh.labels[gap] = 17
                mesh.labels[gap[0]] = blocker
                result, stats = self.snap(mesh, names={**self.names, 3: 'third'},
                                          allow_unassigned=True)
                self.assertFalse(any(np.isin(ids, gap).any() for ids in result.values()))
                self.assertEqual(stats['eligibleGapFaces'], 0)
                self.assertEqual(stats['assignedGapFaces'], 0)

    def test_equal_cost_parallel_folds_are_ambiguous(self):
        x = np.broadcast_to(np.arange(self.width), (self.width, self.width))
        height = 2 * np.clip(x - self.crease + 1, 0, 2)
        mesh = self.mesh(heights=height, step=0)
        gap = np.r_[self.strip(self.crease - 1), self.strip(self.crease)]
        mesh.labels[gap] = 17
        result, stats = self.snap(mesh, allow_unassigned=True)
        self.assertEqual(result, {})
        self.assertEqual(stats['eligibleGapFaces'], len(gap))
        self.assertEqual(stats['ambiguousComponents'], 1)

    def test_coincident_unshared_fold_is_not_a_seam(self):
        mesh = self.mesh()
        crease_vertices = np.arange(self.crease, self.width ** 2, self.width)
        new_vertices = np.vstack([mesh._vertices, mesh._vertices[crease_vertices]])
        triangles = mesh._faces.copy()
        right = np.isin(np.arange(len(triangles)) // 2 % (self.width - 1),
                        np.arange(self.crease, self.width - 1))
        lookup = np.arange(self.width ** 2)
        lookup[crease_vertices] = np.arange(self.width ** 2, len(new_vertices))
        triangles[right] = lookup[triangles[right]]
        result, stats = self.snap(Regions(new_vertices, triangles, mesh.labels))
        self.assertEqual(result, {})
        self.assertEqual(stats['boundaryAfter']['foldEdges'], 0)

    def test_degenerate_fold_incidence_does_not_create_a_cut_edge(self):
        mesh = self.mesh()
        crease_faces = self.strip(self.crease, 0, self.width - 1)[1::2]
        apex = mesh._faces[crease_faces, 1]
        vertices = mesh._vertices.copy()
        vertices[apex] = vertices[mesh._faces[crease_faces, 0]]
        result, stats = self.snap(Regions(vertices, mesh._faces, mesh.labels))
        self.assertEqual(result, {})
        self.assertEqual(stats['boundaryAfter']['foldEdges'], 0)

    def test_reversed_winding_does_not_create_a_cut_edge(self):
        mesh = self.mesh()
        right = np.arange(len(mesh.labels)) // 2 % (self.width - 1) >= self.crease
        mesh._faces[right] = mesh._faces[right][:, [0, 2, 1]]
        result, stats = self.snap(mesh)
        self.assertEqual(result, {})
        self.assertEqual(stats['boundaryAfter']['foldEdges'], 0)

    def test_third_incidence_outside_mask_blocks_native_fold(self):
        mesh = self.mesh()
        crease_vertices = np.arange(self.crease, self.width ** 2, self.width)
        outside = np.column_stack([crease_vertices[:-1], crease_vertices[1:],
                                   crease_vertices[:-1] + 1])
        all_faces = np.vstack([mesh._faces, outside])
        all_labels = np.r_[mesh.labels, np.full(len(outside), 3)]
        result, stats = self.snap(Regions(mesh._vertices, all_faces, all_labels),
                                  faces=np.arange(len(mesh.labels)))
        self.assertEqual(result, {})
        self.assertEqual(stats['boundaryAfter']['foldEdges'], 0)


if __name__ == '__main__':
    unittest.main()
