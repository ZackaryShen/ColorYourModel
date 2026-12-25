import asyncio
import importlib.util
import json
import unittest
from unittest.mock import patch

import numpy as np

from cym_boundary_preview import BoundaryPreview
from cym_detail_scan import scan
from test_cym_boundary_preview import BoundaryFixture
from test_cym_wrap import _plate, _DONOR, _NAMES, _TARGET


class ScanTests(BoundaryFixture):
    def scene(self):
        mesh, _ = _plate()
        return self.mesh_scene(mesh._vertices, mesh._faces, mesh.labels, _NAMES)

    def test_orbit_is_unfiltered_and_edits_are_reversible(self):
        scene = self.scene()
        original = scene.regions.labels.copy()
        bp = BoundaryPreview(scene)
        info, images = scan(bp, _DONOR, _TARGET, 'wrap')
        self.assertTrue(info['preview'])
        self.assertEqual(len(images), len(info['cameras']))
        self.assertEqual(info['columns'], ['solid', 'current', 'proposed'])
        self.assertTrue(2 <= len(images) <= 4)
        self.assertTrue(all(not scene.frames[c['viewId']]['filtered'] for c in info['cameras']))
        self.assertEqual(scene.revision, 0)
        np.testing.assert_array_equal(scene.regions.labels, original)
        self.assertEqual(bp.apply(info['preview'])['changedFaces'], info['selectedFaces'])
        scene.modify('undo')
        np.testing.assert_array_equal(scene.regions.labels, original)

    def test_failures_clear_authority_even_when_raster_budget_runs_out(self):
        scene = self.scene()
        bp = BoundaryPreview(scene)
        token = scan(bp, _DONOR, _TARGET, 'wrap')[0]['preview']
        with patch('cym_detail_scan._raster_faces', return_value=None):
            info, images = scan(bp, _DONOR, _TARGET, 'refit')
        self.assertIsNone(info['preview'])
        self.assertEqual(images, [])
        with self.assertRaisesRegex(ValueError, 'fresh nonempty'):
            bp.apply(token)
        for args in [(_DONOR, _DONOR, 'wrap'), (_DONOR, 0, 'wrap'), (_DONOR, _TARGET, 'unknown')]:
            with self.assertRaises(ValueError):
                scan(bp, *args)

    def test_failed_comparison_render_leaves_no_token(self):
        scene = self.scene()
        bp = BoundaryPreview(scene)
        with patch('cym_detail_scan._strip', side_effect=ValueError('bad image')):
            with self.assertRaisesRegex(ValueError, 'bad image'):
                scan(bp, _DONOR, _TARGET, 'wrap')
        self.assertIsNone(bp.pending)
        self.assertEqual(scene.revision, 0)

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install requirements-cym-mcp.txt')
    def test_mcp_round_trip(self):
        from cym_mcp import create_server
        server = create_server(self.scene())
        result = asyncio.run(server.call_tool('preview_detail_scan',
                                              dict(donor=_DONOR, target=_TARGET, method='wrap')))
        blocks = result[0] if isinstance(result, tuple) else result
        info = json.loads(blocks[0].text)
        self.assertTrue(info['preview'])
        self.assertEqual(len(blocks), 1 + len(info['cameras']))
        self.assertTrue(all(image.mimeType == 'image/jpeg' for image in blocks[1:]))
