import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from repartition_figure import infer, read_pixels, read_seeds


class RepartitionTest(unittest.TestCase):
    def test_requires_real_views_and_unambiguous_marker_ids(self):
        maps = [{1: 10, 2: 20}, {21: 11, 22: 21}, {41: 12}]
        reply = dict(mixed=True, positive=[1, 21, 41], negative=[2, 22])
        self.assertEqual(read_seeds(reply, maps)[2], dict(view='2', positive=[12], negative=[]))
        for ids in [[1], [True, 21], [1, 42], [1, 21, 2]]:
            self.assertEqual(read_seeds(dict(reply, positive=ids), maps), [])
        self.assertEqual(read_seeds(dict(reply, mixed=False), maps), [])

    def test_free_points_cannot_snap_through_occluders_or_reuse_a_single_witness(self):
        rasters = {key: np.array([[0, 1, 2], [3, 4, -1]]) for key in ('a', 'b')}
        parent = np.array([1, 1, 1, 1, 0], bool)
        row = dict(view='a', positive=[[0, 0], [1, 0]], negative=[[2, 0], [0, 1]])

        def parse(second):
            return read_pixels({'groups': [dict(label='part', views=[row, second])]}, rasters, parent)

        self.assertEqual(parse(row), [])
        for point in [[1, 1], [2, 1], [2, 0], [0.5, 1], [-1, 0], [True, 0]]:
            self.assertEqual(parse(dict(row, view='b', negative=[[2, 0], point])), [])
        self.assertEqual(parse(dict(row, view='b'))[0][1][1]['negative'], [2, 3])

    def test_replay_refuses_changed_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            saved = Path(root)
            (saved/'locate.sha256').write_text('stale')
            (saved/'locate.json').write_text(json.dumps({'mixed': True}))
            args = SimpleNamespace(replay=saved, relay=None)
            with self.assertRaisesRegex(ValueError, 'Evidence changed'):
                infer(args, 'locate', 'changed prompt', [], [])
