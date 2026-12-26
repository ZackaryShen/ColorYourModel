"""Exact large-parent adjacency and seed competition controls."""

from dataclasses import asdict
from functools import partial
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
