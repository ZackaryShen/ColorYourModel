"""Tests for optional, replayable foot geometry evidence."""

import unittest

import numpy as np
from cym_foot_geometry import propose_foot_candidate, verify_foot_evidence


def ring_fixture():
    vertices, faces, labels = [], [], []
    rings = []
    for z, radius in ((0.0, 1.2), (0.18, 1.2), (0.22, 1.0), (0.8, 0.8)):
        ring = []
        for i in range(12):
            angle = 2 * np.pi * i / 12
            ring.append(len(vertices))
            vertices.append([radius * np.cos(angle), radius * np.sin(angle), z])
        rings.append(ring)
    for lower, upper, label in (
        (rings[0], rings[1], 1),
        (rings[1], rings[2], 2),
        (rings[2], rings[3], 1),
    ):
        for i in range(12):
            j = (i + 1) % 12
            faces.extend(
                ((lower[i], lower[j], upper[j]), (lower[i], upper[j], upper[i]))
            )
            labels.extend((label, label))
    faces = np.asarray(faces, dtype=np.uint32)
    labels = np.asarray(labels, dtype=np.uint32)
    return np.asarray(vertices, dtype=np.float32), faces, labels


class FootGeometryTests(unittest.TestCase):
    def test_optional_sidewall_evidence_is_replayable(self):
        vertices, faces, labels = ring_fixture()
        ids = np.flatnonzero(labels == 2)
        facts = propose_foot_candidate(vertices, faces, labels, parent=2, candidate=ids)
        self.assertEqual(facts["supportLabel"], 1)
        self.assertEqual(facts["faceCount"], len(ids))
        self.assertEqual(facts["componentCount"], 1)
        self.assertEqual(len(facts["suggestedViews"]), 2)
        self.assertTrue(verify_foot_evidence(vertices, faces, labels, ids, facts))

    def test_rejects_cross_parent_candidate_and_tampered_facts(self):
        vertices, faces, labels = ring_fixture()
        ids = np.flatnonzero(labels == 2)
        facts = propose_foot_candidate(vertices, faces, labels, parent=2, candidate=ids)
        with self.assertRaises(ValueError):
            propose_foot_candidate(
                vertices,
                faces,
                labels,
                parent=2,
                candidate=np.r_[ids, np.flatnonzero(labels == 1)[:1]],
            )
        facts["boundaryEdges"] += 1
        with self.assertRaises(ValueError):
            verify_foot_evidence(vertices, faces, labels, ids, facts)

    def test_rejects_ambiguous_support(self):
        vertices, faces, labels = ring_fixture()
        ids = np.flatnonzero(labels == 2)
        support = np.flatnonzero(labels == 1)
        labels[support[: len(support) // 2]] = 3
        with self.assertRaises(ValueError):
            propose_foot_candidate(vertices, faces, labels, parent=2, candidate=ids)


if __name__ == "__main__":
    unittest.main()
