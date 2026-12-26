"""Exact large-parent adjacency and seed competition controls."""

from dataclasses import asdict
from functools import partial
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import cym_dome_topology as topology
import cym_domed_geometry as domes
import numpy as np
from cym_fit_geometry import _components, _topology
from test_cym_domed_geometry import _spherical_cap


class LargeDomeTopologyTests(TestCase):
    def test_native_components_rejoin_through_multiple_interleaved_blocks(self):
        n = 193
        a = np.arange(n - 7)
        b = a + 7
        rng = np.random.default_rng(913)
        order = rng.permutation(n)
        a, b = order[a], order[b]
        expected = _components(n, a, b)
        for block_size in (1, 9, 32):
            with self.subTest(block_size=block_size):
                np.testing.assert_array_equal(topology.connected_blocks(n, a, b, block_size), expected)

    def test_unordered_foreign_edges_prove_only_true_manifold_joins(self):
        v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1]], dtype=float)
        a, b, c = [0, 1, 2], [1, 0, 3], [1, 0, 4]
        for faces in ((a, b), (b, a), (a, b, c), (a, b[::-1])):
            with self.subTest(faces=faces):
                f = np.array(faces, dtype=np.uint32)
                own = np.flatnonzero(np.all(f == a, axis=1)).astype(np.uint32)
                labels = np.full(len(f), 12, dtype=np.uint32)
                labels[own] = 6
                legacy = domes._Scope(v, f, labels, own, 6).outside
                compact = topology.foreign_seams(v, f, labels, own, 6)
                for key, values in asdict(legacy).items():
                    np.testing.assert_array_equal(values, getattr(compact, key))

    def test_compact_geometry_preserves_all_native_fields(self):
        v, f, bands = _spherical_cap()
        include = (bands != 1) & (bands != 2)
        expected = _topology(v, f, include)
        compact = topology.compact_topology(v, f, include)
        for attr in (
            "faces",
            "centers",
            "normals",
            "area",
            "a",
            "b",
            "edges",
            "lengths",
            "folds",
            "cosine",
            "open_lengths",
            "shell",
            "shell_area",
            "size",
        ):
            np.testing.assert_array_equal(getattr(compact, attr), getattr(expected, attr))
        sample = np.arange(len(compact.faces)) % 3 == 0
        np.testing.assert_array_equal(compact.triangles[sample], expected.triangles[sample])

    def test_index_shares_geometry_across_current_backing_labels_and_repair_versions(self):
        v, f, bands = _spherical_cap()
        order = np.random.default_rng(761).permutation(len(f))
        f, bands = f[order], bands[order]
        labels = np.where(np.isin(bands, [1, 2]), 3, 19).astype(np.uint32)
        cache = topology.dome_topology_for(SimpleNamespace())
        index = cache.for_faces(f)

        with patch.object(domes, "_MIN_INDEX_FACES", 0):
            for backing in (3, 9, None):
                if backing is not None:
                    labels[labels != 19] = backing
                else:
                    flank = np.flatnonzero(labels != 19)
                    labels[flank[::2]] = 11
                for repair in (False, True):
                    with self.subTest(backing=backing, repair=repair):
                        expected, diagnostics = domes.propose_domed_candidates(
                            v, f, labels, parent=19, repair_boundaries=repair
                        )
                        with (
                            patch.object(domes, "_topology", side_effect=AssertionError("legacy topology")),
                            patch.object(
                                topology, "_block_outside_edges", side_effect=AssertionError("full scan")
                            ),
                        ):
                            actual, stats = domes.propose_domed_candidates(
                                v, f, labels, parent=19, repair_boundaries=repair, topology_index=cache
                            )
                        self.assertEqual(stats, diagnostics)
                        self.assertEqual(len(actual), 0 if backing is None else 1)
                        for (left, facts), (right, proof) in zip(actual, expected, strict=True):
                            np.testing.assert_array_equal(left, right)
                            self.assertEqual(facts, proof)
                            self.assertEqual(proof["evidence"]["adjacentParents"], [backing])
                        self.assertIs(cache.for_faces(f), index)

    def test_index_keeps_parallel_edge_slots_and_invalidates_native_face_edits(self):
        v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, -1, 1]], dtype=float)
        f = np.array([[0, 1, 2], [2, 1, 0], [0, 0, 3]], dtype=np.uint32)
        # The opposite pair shares three edges. A third same-direction
        # incidence contaminates only its shared slot, even across parents.
        ids = np.array([0, 1], dtype=np.uint32)
        scope = np.array([True, True, False])
        cache = topology.DomeTopologyIndex()
        first = cache.for_faces(f)
        left, right = first.within(ids, scope)
        self.assertEqual(len(left), 3)
        self.assertEqual(len(set(zip(left // 3, right // 3))), 1)
        f[2] = [0, 1, 3]
        updated = cache.for_faces(f)
        self.assertIsNot(updated, first)
        self.assertFalse(updated.faces.flags.writeable)
        self.assertFalse(updated.partner.flags.writeable)
        self.assertEqual(len(updated.within(ids, scope)[0]), 2)
        original = _topology(v, f, scope)
        indexed = topology.compact_topology(v, f, scope, indexed=updated)
        for key in ("a", "b", "edges", "lengths", "folds", "cosine", "open_lengths", "shell"):
            np.testing.assert_array_equal(getattr(original, key), getattr(indexed, key))

        labels = np.array([7, 8, 8], dtype=np.uint32)
        legacy = domes._Scope(v, f, labels, ids[:1], 7).outside
        cached = updated.outside(v, labels, ids[:1], 7)
        self.assertEqual(len(cached.edges), 2)
        for key, values in asdict(legacy).items():
            np.testing.assert_array_equal(values, getattr(cached, key))

    def test_index_defers_work_for_small_and_out_of_budget_parents(self):
        v, f, bands = _spherical_cap()
        labels = np.where(np.isin(bands, [1, 2]), 3, 19).astype(np.uint32)
        scene = SimpleNamespace()
        index = topology.dome_topology_for(scene)
        self.assertIs(topology.dome_topology_for(scene), index)
        with patch.object(index, "for_faces", side_effect=AssertionError("index should stay lazy")):
            self.assertTrue(domes.propose_domed_candidates(v, f, labels, parent=19, topology_index=index)[0])
            with (
                patch.object(domes, "_MIN_INDEX_FACES", 0),
                patch.object(domes, "_MAX_LARGE_PARENT_FACES", 1),
            ):
                rows, stats = domes.propose_domed_candidates(v, f, labels, parent=19, topology_index=index)
                self.assertFalse(rows)
                self.assertEqual(stats["status"], "parent_face_budget_or_empty")
        with (
            patch.object(domes, "_MIN_INDEX_FACES", 0),
            patch.object(topology, "_IndexedFaces", side_effect=AssertionError("tiny cold scope")),
        ):
            self.assertTrue(domes.propose_domed_candidates(v, f, labels, parent=19, topology_index=index)[0])

    def test_large_path_keeps_every_seed_and_proof_across_native_blocks(self):
        v, f, bands = _spherical_cap()
        owner = np.where(np.isin(bands, [1, 2]), 3, 19).astype(np.uint32)
        order = np.random.default_rng(513).permutation(len(f))
        f, owner = f[order], owner[order]
        m = _topology(v, f, owner == 19)
        signed = np.degrees(np.arctan2(m.folds, m.cosine))
        ordinary = list(domes._competitive_seeds(m, signed))
        with patch.object(topology, "connected_blocks", partial(topology.connected_blocks, block_size=34)):
            reduced = list(domes._competitive_seeds(m, signed, large=True))
            self.assertGreater(len(ordinary), 0)
            self.assertEqual(len(reduced), len(ordinary))
            for a, b in zip(ordinary, reduced, strict=True):
                np.testing.assert_array_equal(a, b)

            expected, expected_stats = domes.propose_domed_candidates(v, f, owner, parent=19)
            with patch.object(domes, "_MAX_PARENT_FACES", 50):
                actual, stats = domes.propose_domed_candidates(v, f, owner, parent=19)
        self.assertEqual(stats, expected_stats)
        self.assertEqual(len(actual), 1)
        np.testing.assert_array_equal(actual[0][0], expected[0][0])
        self.assertEqual(actual[0][1], expected[0][1])
        self.assertTrue(actual[0][1]["evidence"]["entireBaseBordersAdjacentParent"])

    def test_budget_rejects_the_whole_large_scan_and_small_path_bypasses_it(self):
        v, f, _ = _spherical_cap()
        owner = np.full(len(f), 16, dtype=np.uint32)
        with patch.object(domes, "compact_topology", side_effect=AssertionError("ordinary branch")):
            ordinary, _ = domes.propose_domed_candidates(v, f, owner, parent=16)
        self.assertEqual(len(ordinary), 1)
        with (
            patch.object(domes, "_MAX_PARENT_FACES", 50),
            patch.object(topology, "_MAX_QUOTIENT_VERTICES", 0),
        ):
            actual, stats = domes.propose_domed_candidates(v, f, owner, parent=16)
        self.assertFalse(actual)
        self.assertEqual(stats["status"], "large_topology_budget")
        with (
            patch.object(domes, "_MAX_PARENT_FACES", 50),
            patch.object(domes, "_MAX_LARGE_SEEDS", 0),
        ):
            actual, stats = domes.propose_domed_candidates(v, f, owner, parent=16)
        self.assertFalse(actual)
        self.assertEqual(stats["status"], "large_verification_budget")
        with patch.object(domes, "_MAX_LARGE_PARENT_FACES", 50):
            actual, stats = domes.propose_domed_candidates(v, f, owner, parent=16)
        self.assertFalse(actual)
        self.assertEqual(stats["status"], "parent_face_budget_or_empty")
