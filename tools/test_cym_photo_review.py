"""A registered image can guide an immutable organizer but cannot color a hidden surface."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from cym_astra import prompt_for
from cym_mcp import create_server
from cym_photo_review import analyze_reference
from cym_scene import Scene
from test_cym_reference_landmarks import _fixture


class PhotoReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        v, f, front, back, image = _fixture()
        self.fit = dict(status='ambiguous', candidates=[back, front])
        mesh = root/'mesh.json'
        mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(),
                                        labels=(np.arange(len(f)) // 12 + 1).tolist())))
        ref = root/'photo.png'
        image.save(ref)
        self.s = Scene(mesh, [ref])
        self.s.names = {1: 'Base', 2: 'Left', 3: 'Rail', 4: 'Pad'}

    def test_read_only_mcp_registration_and_reprojection(self):
        async def check():
            server = create_server(self.s, organize_only=True)
            self.assertIn('inspect_reference_colors', {t.name for t in await server.list_tools()})
            original = self.s.regions.labels.copy()
            _, meta = self.s.render(75, 50)
            view = meta['view_id']
            with patch('cym_photo_review.fit_reference', return_value=self.fit) as fit:
                for args in [dict(index=0), dict(index=0, view_ids=[view])]:
                    blocks = await server.call_tool('inspect_reference_colors', args)
                    data = json.loads(blocks[0].text)
                    self.assertEqual(data['status'], 'observations', data)
                    self.assertEqual(data['chosen'], 2)
                    self.assertEqual(len(data['leaves']), 4)
                    self.assertTrue(0 < data['supportedPixels'] <= data['visiblePixels'])
                    self.assertTrue(all(0 < row['observedPct'] < 100 for row in data['leaves']))
                    self.assertEqual(len(blocks), 2 + len(args.get('view_ids', [])))
                    self.assertTrue(all(b.type == 'image' for b in blocks[1:]))
                self.assertEqual(fit.call_count, 1)
                self.assertEqual(data['views'][0]['viewId'], view)
                self.assertEqual(self.s.revision, 0)
                np.testing.assert_array_equal(self.s.regions.labels, original)
                _, isolated = self.s.render(75, 50, only=[1])
                for bad in [[view, view], [isolated['view_id']], ['unknown']]:
                    with self.assertRaises(Exception):
                        await server.call_tool('inspect_reference_colors', dict(index=0, view_ids=bad))
                self.s.revision += 1
                with self.assertRaises(Exception):
                    await server.call_tool('inspect_reference_colors', dict(index=0, view_ids=[view]))
                await server.call_tool('inspect_reference_colors', dict(index=0))
                self.assertEqual(fit.call_count, 2)
        asyncio.run(check())

    def test_identity_must_survive_the_interior_check(self):
        self.fit['candidates'] = [self.fit['candidates'][0]]
        self.fit['status'] = 'ok'
        with patch('cym_photo_review.fit_reference', return_value=self.fit):
            review = analyze_reference(self.s, 0)
        self.assertEqual(review.data['status'], 'abstain')
        self.assertIsNone(review.face_colors)
        self.assertIsNone(review.image)

    def test_opaque_reference_stays_available_to_the_model(self):
        Image.new('RGB', (80, 80), (120, 100, 95)).save(self.s.references[0])
        review = analyze_reference(self.s, 0)
        self.assertEqual(review.data['status'], 'abstain')
        self.assertIsNone(review.image)
        with self.assertRaises(ValueError):
            analyze_reference(self.s, 1)
        self.s.references.clear()
        server = create_server(self.s)
        self.assertNotIn('inspect_reference_colors', {t.name for t in asyncio.run(server.list_tools())})

    def test_only_reference_family_prompt_requests_color_evidence(self):
        plain = prompt_for('', families=True)
        self.assertNotIn('inspect_reference_colors', plain)
        self.assertIn('inspect_reference_colors', prompt_for('', families=True, with_references=True))
        self.assertEqual(prompt_for('', organize_only=True),
                         prompt_for('', organize_only=True, with_references=True))
