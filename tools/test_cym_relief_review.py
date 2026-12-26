"""An embossed split must be visible, local, replayable and reversible."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_mcp import create_server
from cym_relief_review import accept_terraces, inspect_terraces, verify_edit, verify_review
from cym_scene import Scene
from test_cym_terraces import panel, subdivide_one


class ReliefReviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.mesh = Path(directory.name) / 'panel.json'
        v, f, self.roles = panel()
        self.mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(),
                                             labels=[7] * len(f))))
        self.scene = Scene(self.mesh)
        self.scene.modify('claim', groups={'Cover': [7]})
        self.before = self.scene.regions.labels.copy()

    def views(self, elevation=54):
        return [self.scene.render(a, elevation, mode='named')[1]['view_id'] for a in (15, 120)]

    def test_unnamed_plate_cannot_drop_its_backing_after_grouping(self):
        self.scene = Scene(self.mesh)
        views = [self.scene.render(a, 54, mode='solid')[1]['view_id'] for a in (15, 120)]
        report, images = inspect_terraces(self.scene, views)
        self.assertEqual((report['candidates'], images), ([], []))
        self.assertEqual(report['unnamedParents'], 1)

    def test_exact_subdivision_seam_is_replayable_but_not_a_physical_gap(self):
        v, f, _ = panel()
        for offset in (0, .015):
            vertices, faces, _ = subdivide_one(v.astype(np.float32), f, gap=offset)
            self.mesh.write_text(json.dumps(dict(vertices=vertices.tolist(), faces=faces.tolist(),
                                                 labels=[7] * len(faces))))
            self.scene = scene = Scene(self.mesh)
            scene.modify('claim', groups={'Plate': [7]})
            report, _ = inspect_terraces(scene, self.views())
            if offset:
                self.assertEqual(report['candidates'], [])
                continue
            self.assertTrue(report['seamCheck'])
            self.assertTrue(report['candidates'][0]['ready'])
            accept_terraces(scene, report['proposal'], [1])
            self.assertEqual(scene.steps[-1]['operation'], 'terraces')
            replay = Scene(self.mesh)
            for step in scene.steps:
                replay.modify(step['operation'], **step['parameters'])
            np.testing.assert_array_equal(scene.regions.labels, replay.regions.labels)
            np.testing.assert_array_equal(scene.f, faces)

    def test_two_views_keep_the_back_undo_and_replay(self):
        scene = self.scene
        views = self.views()
        report, images = inspect_terraces(scene, views)
        self.assertEqual(len(images), 2)
        self.assertNotIn('faces', report['candidates'][0]['layers'][0])
        self.assertTrue(report['candidates'][0]['ready'])
        np.testing.assert_array_equal(self.before, scene.regions.labels)
        ids = [1]
        result = accept_terraces(scene, report['proposal'], ids)
        ids.clear()
        self.assertEqual(scene.steps[-1]['parameters']['candidates'], [1])
        self.assertEqual(len(result['raised']), 2)
        self.assertEqual(scene.names[7], 'Cover')
        self.assertEqual(result['changedFaces'], int((self.roles > .6).sum()))
        np.testing.assert_array_equal(scene.regions.labels == 7, self.roles <= .6)
        other = Scene(self.mesh)
        for step in scene.steps:
            other.modify(step['operation'], **step['parameters'])
        np.testing.assert_array_equal(other.regions.labels, scene.regions.labels)
        self.assertEqual(other.names, scene.names)
        scene.modify('undo')
        np.testing.assert_array_equal(scene.regions.labels, self.before)
        self.assertEqual(scene.names, {7: 'Cover'})
        with self.assertRaisesRegex(ValueError, 'stale'):
            scene.modify('terraces', proposal=report['proposal'], candidates=[1])

    def test_hidden_filtered_or_parallel_views_cannot_approve(self):
        s = self.scene
        one, two = self.views(-60)
        report, _ = inspect_terraces(s, [one, two])
        self.assertFalse(report['candidates'][0]['ready'])
        with self.assertRaises(ValueError):
            accept_terraces(s, report['proposal'], [1])
        for other in (one, s.render(16, -58)[1]['view_id'],
                      s.render(125, 55, only=[7])[1]['view_id']):
            with self.assertRaises(ValueError):
                inspect_terraces(s, [one, other])
        np.testing.assert_array_equal(s.regions.labels, self.before)

    def test_only_exact_visible_selection_is_allowed(self):
        report, _ = inspect_terraces(self.scene, self.views())
        key = report['proposal']
        for token, chosen in [('x', [1]), (key, [2]), (key, [1, 1]), (key, []), (key, [True])]:
            with self.assertRaises(ValueError):
                accept_terraces(self.scene, token, chosen)
        self.assertEqual(self.scene.revision, 1)
        np.testing.assert_array_equal(self.scene.regions.labels, self.before)

    def test_proof_requires_images_and_correct_edit_count(self):
        views = self.views()
        doc, _ = inspect_terraces(self.scene, views)
        proof = {v: (1, np.array(self.scene.frames[v]['camera']['toward_camera'])) for v in views}
        images = dict(content=[dict(type='image', data='jpeg')] * 2)
        args = dict(view_ids=views)
        receipt = verify_review(proof, args, doc, images)
        split = dict(proposal=doc['proposal'], candidates=[1])
        reply = accept_terraces(self.scene, **split)
        self.assertEqual(verify_edit(receipt, split, reply), self.scene.steps[-1])
        with self.assertRaises(ValueError):
            verify_review(proof, args, doc, dict(content=[]))
        fake = deepcopy(doc)
        fake['candidates'][0]['layers'][0]['visibleFaces'][1] = 0
        with self.assertRaises(ValueError):
            verify_edit(verify_review(proof, args, fake, images), split, reply)
        for bad in [dict(changedFaces=0), dict(revision=7)]:
            with self.assertRaises(ValueError):
                verify_edit(receipt, split, reply | bad)

    def test_live_mcp_and_restricted_organizer(self):
        async def check():
            read_only = create_server(self.scene, organize_only=True)
            self.assertFalse({'inspect_terraces', 'split_terraces'}
                             & {tool.name for tool in await read_only.list_tools()})
            server = create_server(self.scene)
            result = await server.call_tool('inspect_terraces', dict(view_ids=self.views()))
            self.assertEqual([c.type for c in result], ['text', 'image', 'image'])
            receipt = json.loads(result[0].text)
            await server.call_tool('split_terraces', dict(proposal=receipt['proposal'], candidates=[1]))
            self.assertEqual(self.scene.revision, 2)
        asyncio.run(check())
