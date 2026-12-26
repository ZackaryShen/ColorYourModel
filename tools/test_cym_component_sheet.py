import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from cym_component_sheet import component_sheet
from cym_scene import Scene
from test_cym_regions import cube


class ComponentSheetTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'mesh.json'
        v, f = cube()
        # Nested shell completely invisible from the outside.
        v = np.vstack((v, v + (2, 0, 0), v * .25 + .25))
        f = np.vstack((f, f + 8, f + 16))
        path.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(),
                                        labels=[12] * 12 + [300] * 12 + [900] * 12)))
        self.scene_path = path
        self.scene = Scene(path)
        self.views = [self.scene.render(a, 0)[1]['view_id'] for a in (0, 90, 180)]

    def test_only_visible_positive_ids_and_no_edits(self):
        s = self.scene
        before = s.regions.labels.copy()
        img, info = component_sheet(s, self.views)
        self.assertEqual(Image.open(BytesIO(img)).format, 'JPEG')
        self.assertEqual({r['label'] for r in info['regions']}, {12, 300})
        self.assertEqual(info['unseen'], 1)
        for r in info['regions']:
            self.assertEqual(len(r['views']), 2)
        np.testing.assert_array_equal(s.regions.labels, before)
        self.assertEqual(s.revision, 0)
        self.assertEqual(list(s.frames), self.views)
        json.dumps(info, allow_nan=False)

    def test_current_views_and_no_repeat_direction(self):
        s = self.scene
        with self.assertRaisesRegex(ValueError, 'direction'):
            component_sheet(s, [self.views[0], s.render(0, 0, zoom=1.3)[1]['view_id']])
        s.modify('claim', groups={'Left': [12]})
        with self.assertRaisesRegex(ValueError, 'current'):
            component_sheet(s, self.views)
        views = [s.render(a, 0)[1]['view_id'] for a in (0, 140)]
        _, info = component_sheet(s, views)
        self.assertEqual([r['label'] for r in info['regions']], [300])

    def test_hidden_regions_are_not_assumed_visible(self):
        v = [self.scene.render(az, 15, only=[12])[1]['view_id'] for az in (0, 90)]
        _, info = component_sheet(self.scene, v)
        self.assertEqual(info['unseen'], 2)
        self.assertEqual([r['label'] for r in info['regions']], [12])
        with self.assertRaises(ValueError):
            component_sheet(self.scene, v, offset=1)

    def test_pages_are_disjoint_and_complete(self):
        v, f = cube()
        path = Path(self.scene_path)
        path.write_text(json.dumps(dict(
            vertices=np.vstack([v + (2*i, 0, 0) for i in range(13)]).tolist(),
            faces=np.vstack([f + 8*i for i in range(13)]).tolist(),
            labels=np.repeat(np.arange(1, 14), len(f)).tolist())))
        scene = Scene(path)
        views = [scene.render(a, 0)[1]['view_id'] for a in (0, 180)]
        _, first = component_sheet(scene, views)
        self.assertEqual(first['nextOffset'], 12)
        _, last = component_sheet(scene, views, first['nextOffset'])
        self.assertIsNone(last['nextOffset'])
        self.assertEqual(sorted(r['label'] for r in first['regions'] + last['regions']), list(range(1, 14)))
