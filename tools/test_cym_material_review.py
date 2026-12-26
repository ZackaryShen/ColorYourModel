import asyncio
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_motorcycle import mesh_digest
from cym_scene import Scene


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        v = [[0, 0, 0], [1, 0, 0], [1, 0, 1], [0, 0, 1]]
        f = [[0, 1, 2], [0, 2, 3]] * 4
        self.file = root / 'plate.json'
        self.file.write_text(json.dumps(dict(vertices=v, faces=f, labels=[100] * len(f))))
        assembly = root / 'assembly.json'
        placements = [dict(firstFace=2*i, endFace=2*i+2,
                           transform=[1, 0, 0, 0, 1, 0, 0, 0, 1, i*2, 0, 0]) for i in range(4)]
        assembly.write_text(json.dumps(dict(meshSha256=mesh_digest(v, f), placements=placements)))
        self.scene = Scene(self.file, assembly=assembly, output=root / 'result.json')
        self.initial = np.array([1, 1, 1, 1, 2, 2, 3, 3], dtype=np.uint32)
        info = dict(status='preview', regions=[dict(label=i, name=str(i), color=c)
                                              for i, c in enumerate(['#111111', '#cc0011', '#fefefe'], 1)])
        with patch('cym_motorcycle.motorcycle', return_value=(self.initial, info)):
            self.scene.modify('motorcycle')

    def test_explore_orders_by_unseen_area_without_using_color(self):
        review = self.scene.materials
        with self.assertRaisesRegex(ValueError, 'first'):
            review.explore()
        # Hide three quads behind the first by stacking them on the camera axis.
        review.v[:, 1] += (review.v[:, 0] // 2) * 2
        review.v[:, 0] %= 2
        first = review.render(0, 0)[1]
        self.assertAlmostEqual(first['newVisibleArea'], 1)
        self.assertEqual(review.render(0, 0)[1]['newVisibleArea'], 0)
        best = review.explore()[1]
        self.assertEqual(best['sampledDirections'], 26)
        self.assertAlmostEqual(best['newVisibleArea'], 3)
        self.assertAlmostEqual(best['seenArea'], best['totalArea'])
        self.assertIsNotNone(review.views.pick(first['view_id'], 384, 384))
        with self.assertRaisesRegex(ValueError, 'No additional'):
            review.explore()

    def test_inspect_reassign_and_undo(self):
        s = self.scene
        before, meta = s.materials.render(0, 0)
        view = meta['view_id']
        self.assertEqual(meta['space'], 'assembly')
        self.assertNotIn(view, s.frames)
        overlay, info = s.materials.preview(view, 285, 384, 12)
        self.assertNotEqual(before, overlay)
        self.assertEqual((info['label'], info['part'], info['faces']), (1, 2, 2))
        np.testing.assert_array_equal(s.regions.labels, self.initial)
        with self.assertRaises(ValueError):
            s.submit(1, 'no plate inspection')
        s.render(0, 0, mode='labels')
        result = s.modify('patch', patch=info['patch'], target=2, rationale='same panel')
        self.assertEqual(result['changedFaces'], 2)
        np.testing.assert_array_equal(s.regions.labels, [1, 1, 2, 2, 2, 2, 3, 3])
        with self.assertRaises(ValueError):
            s.submit(2, 'no inspection after change')
        with self.assertRaises(ValueError):
            s.materials.preview(view, 285, 384, 12)
        s.modify('undo')
        np.testing.assert_array_equal(s.regions.labels, self.initial)
        restored, metadata = s.materials.render(0, 0)
        self.assertEqual(before, restored)
        self.assertEqual(metadata['newVisibleArea'], 0)
        with self.assertRaises(ValueError):
            s.modify('patch', patch=info['patch'], target=2, rationale='expired')

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install requirements-cym-mcp.txt')
    def test_first_preview_mcp_rejects_open_patch_without_editing(self):
        from cym_mcp import create_server
        from mcp.server.fastmcp.exceptions import ToolError
        s = self.scene
        _, meta = s.materials.render(0, 0)
        _, info = s.materials.preview(meta['view_id'], 285, 384, 12)
        self.assertIsNone(info['enclosedTarget'])
        with self.assertRaisesRegex(ToolError, 'enclosedTarget'):
            asyncio.run(create_server(s).call_tool('reassign_patch', dict(
                patch=info['patch'], target=2, rationale='looks similar')))
        np.testing.assert_array_equal(s.regions.labels, self.initial)
        self.assertEqual(s.revision, 1)

    def test_reject_old_preview_unknown_target_and_removal(self):
        s = self.scene
        _, meta = s.materials.render(0, 0)
        first = s.materials.preview(meta['view_id'], 285, 384, 10)[1]
        last = s.materials.preview(meta['view_id'], 490, 384, 10)[1]
        for token, target in [(first['patch'], 2), (last['patch'], 0), (last['patch'], 1)]:
            with self.assertRaises(ValueError):
                s.modify('patch', patch=token, target=target, rationale='test')
        self.assertEqual(s.revision, 1)
        np.testing.assert_array_equal(s.regions.labels, self.initial)
        s.modify('reset')
        with self.assertRaises(ValueError):
            s.materials.render(0, 0)
        s.modify('undo')
        self.assertIn(2, s.colors)


class EnclosureTests(unittest.TestCase):
    def target(self, labels=(2, 1, 1, 1), areas=(1, 1, 1, 1), end=4, omit=False):
        from cym_material_review import enclosed_target
        from cym_patch import native_manifold_edges
        f = np.array([[0, 1, 2], [1, 0, 3], [2, 1, 3], [0, 2, 3]])
        pairs = native_manifold_edges(f[:-1] if omit else f)
        return enclosed_target(pairs, np.array(labels), np.array(areas), np.array([0]), 0, end)

    def test_smaller_manifold_island_has_a_unique_destination(self):
        self.assertEqual(self.target(), 1)

    def test_reject_open_edges_part_boundaries_and_mixed_rims(self):
        self.assertIsNone(self.target(omit=True))
        self.assertIsNone(self.target(end=3))
        self.assertIsNone(self.target(labels=(2, 1, 3, 1)))
        self.assertIsNone(self.target(labels=(2, 2, 2, 2)))

    def test_large_patch_does_not_absorb_into_smaller_neighbor(self):
        self.assertIsNone(self.target(areas=(3, 1, 1, 1)))
