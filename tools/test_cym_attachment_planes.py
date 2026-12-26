"""Regression tests for native cavity attachment proposals."""

import unittest
from pathlib import Path

import numpy as np
from cym_attachment_planes import propose_attachment_planes
from cym_scene import Scene


class AttachmentPlaneTests(unittest.TestCase):
    def setUp(self):
        root = Path("/Users/zackary/build/CYM-cold-20261221/mcp22")
        self.scene = Scene(
            root / "figure-recheck/unknown/F03",
            prior=root / "figure-recheck/live53/F03/local/preview.json",
        )

    def test_f03_sockets_keep_parent_scope_and_emit_auditable_boundaries(self):
        candidates, diagnostics = propose_attachment_planes(
            self.scene, [12, 13], [5], seed_views=[[115, 58], [140, 49]]
        )
        self.assertEqual(diagnostics["status"], "ok")
        for ids, facts in candidates:
            self.assertGreater(facts["commonEdges"], 5)
            self.assertGreater(facts["closure"], 0.8)
            self.assertEqual(ids.dtype, np.uint32)
            self.assertEqual(set(self.scene.regions.labels[ids]), {5})
            self.assertEqual(len(np.unique(ids)), len(ids))
            self.assertLess(facts["faceCount"], 100000)

    def test_empty_scope_and_one_view_are_refused(self):
        self.assertEqual(
            propose_attachment_planes(self.scene, [], [5])[1]["reason"], "empty_scope"
        )
        self.assertEqual(
            propose_attachment_planes(self.scene, [12], [5], seed_views=[[0, 0]])[1][
                "reason"
            ],
            "need_independent_views",
        )

    def test_unrelated_parent_does_not_get_a_plane(self):
        candidates, diagnostics = propose_attachment_planes(
            self.scene, [12, 13], [1], seed_views=[[115, 58], [140, 49]]
        )
        self.assertFalse(candidates)
        self.assertTrue(diagnostics["rejections"])


if __name__ == "__main__":
    unittest.main()
