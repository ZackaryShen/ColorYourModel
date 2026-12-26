import asyncio
from copy import deepcopy
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from cym_island_review import (accept_named_pieces, inspect_named_pieces, partition_named_pieces,
                               verify_edit, verify_review)
from cym_scene import Scene


class IslandReviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.vertices, self.faces, self.labels = [], [], []

    def square(self, x, z=0, side=.65, *, label=1):
        i = len(self.vertices)
        self.vertices += [(x - side, -side, z), (x + side, -side, z),
                          (x + side, side, z), (x - side, side, z)]
        self.faces += [[i, i + 1, i + 2], [i, i + 2, i + 3]]
        self.labels += [label, label]

    def scene(self):
        for name, values, dtype in [('v', self.vertices, '<f4'), ('f', self.faces, '<u4'),
                                    ('labels', self.labels, '<u4')]:
            np.asarray(values, dtype=dtype).tofile(self.path / name)
        scene = Scene(self.path)
        scene.names = {1: 'Original region', 2: 'Another region'}
        return scene

    def separated(self):
        for x in (-4, -1.5, 1.5, 4):
            self.square(x)
        self.square(5.5, label=2)
        return self.scene()

    def views(self, scene, angles=((0, 90), (0, 51))):
        return [scene.render(az, el)[1]['view_id'] for az, el in angles]

    @staticmethod
    def trace_views(scene, ids):
        return {v: (scene.frames[v]['revision'], np.array(scene.frames[v]['camera']['toward_camera']))
                for v in ids}

    def test_live_edit_and_offline_replay_leave_unselected_faces_unchanged(self):
        scene = self.separated()
        before = scene.regions.labels.copy()
        ids = self.views(scene)
        data, images = inspect_named_pieces(scene, 1, ids)
        self.assertEqual(scene.revision, 0)
        np.testing.assert_array_equal(before, scene.regions.labels)
        self.assertTrue(data['ready'])
        self.assertEqual([x['id'] for x in data['pieces']], [1, 2, 3, 4])
        np.testing.assert_allclose([x['centerWorld'][0] for x in data['pieces']], [-4., -1.5, 1.5, 4.])
        self.assertTrue(all(row['faceCount'] == 2 and row['area'] > 0 and row['ready'] for row in data['pieces']))
        self.assertEqual(len(images), 2)
        for photo in images:
            with Image.open(BytesIO(photo)) as im:
                self.assertEqual(im.format, 'JPEG')
                self.assertEqual(im.size, (768, 768))
        groups = [dict(name='Two similar pieces', pieces=[1, 3]), dict(name='One insert', pieces=[2])]
        token = data['proposal']
        with patch.object(scene, 'modify', wraps=lambda _, **kw: partition_named_pieces(scene, **kw)) as modify:
            live = accept_named_pieces(scene, token, groups)
            modify.assert_called_once_with('island_split', parent=1, proposal=token, groups=groups)
        self.assertEqual(live['splits'], [
            dict(name='Two similar pieces', pieces=[1, 3], label=3, parent=1, faces=4),
            dict(name='One insert', pieces=[2], label=4, parent=1, faces=2),
        ])
        self.assertEqual(scene.names[1], 'Original region')
        np.testing.assert_array_equal(scene.regions.labels, [3, 3, 4, 4, 3, 3, 1, 1, 2, 2])
        replay = self.scene()
        self.assertFalse(replay.frames)
        result = partition_named_pieces(replay, parent=1, proposal=token, groups=groups)
        self.assertEqual(result, live)
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        self.assertFalse(replay.frames)

    def test_hidden_piece_cannot_be_applied(self):
        self.square(-4)
        self.square(0)
        self.square(4)
        self.square(0, z=1.5, side=2, label=2)
        scene = self.scene()
        ids = self.views(scene)
        data, _ = inspect_named_pieces(scene, 1, ids)
        self.assertGreater(data['pieces'][0]['visiblePixels'][0], 0)
        self.assertEqual(data['pieces'][1]['visiblePixels'], [0, 0])
        self.assertFalse(data['pieces'][1]['ready'])
        for state in (scene, self.scene()):
            with self.assertRaisesRegex(ValueError, 'visible'):
                partition_named_pieces(state, parent=1, proposal=data['proposal'],
                                       groups=[dict(name='Hidden', pieces=[2])])

    def test_mcp_undo_and_replay_preserve_all_other_pieces(self):
        from cym_mcp import create_server
        from cym_paint_plan import _verify_colors
        from cym_receipts import check_edit
        scene = self.separated()
        original, names = scene.regions.labels.copy(), scene.names.copy()
        server = create_server(scene, edit_receipts=True)
        restricted = create_server(scene, organize_only=True)
        tools = {t.name for t in asyncio.run(restricted.list_tools())}
        self.assertFalse({'inspect_named_pieces', 'split_named_pieces'} & tools)

        def request(tool, **args):
            blocks = asyncio.run(server.call_tool(tool, args))
            return json.loads(blocks[0].text)

        ids = self.views(scene)
        data = request('inspect_named_pieces', label=1, view_ids=ids)
        args = dict(proposal=data['proposal'], groups=[dict(name='Dial', pieces=[1, 3])])
        reply = request('split_named_pieces', **args)
        check_edit(scene.steps, 1, 'split_named_pieces', args, reply, required=True)
        self.assertEqual(reply['changedFaces'], 4)
        changed = scene.regions.labels.copy()
        # The standalone tool can split a named part. Photo review is narrower.
        with self.assertRaisesRegex(ValueError, 'newly extracted'):
            _verify_colors(names, scene.names, dict(steps=scene.steps), {})
        replay = self.scene()
        replay.modify('island_split', **scene.steps[0]['parameters'])
        np.testing.assert_array_equal(replay.regions.labels, changed)
        self.assertEqual(replay.names, scene.names)
        request('revert_preview', action='undo')
        np.testing.assert_array_equal(scene.regions.labels, original)
        self.assertEqual(scene.names, names)
        with self.assertRaisesRegex(ValueError, 'Inspect pieces'):
            accept_named_pieces(scene, **args)

    def test_global_third_incidence_and_coincident_seam_are_not_joined(self):
        self.square(-4)
        self.square(0)
        self.square(0)  # Identical positions and independent vertex indices.
        self.vertices.append((-3.5, -.4, 1.))
        self.faces.append([0, 2, len(self.vertices) - 1])
        self.labels.append(2)  # Third incidence on the first square's diagonal.
        scene = self.scene()
        data, _ = inspect_named_pieces(scene, 1, self.views(scene))
        self.assertEqual([r['faceCount'] for r in data['pieces']], [1, 1, 2, 2])
        self.assertEqual([r['id'] for r in data['pieces']], [1, 2, 3, 4])

    def test_invalid_requests_and_stale_or_tampered_proposals_do_not_edit(self):
        scene = self.separated()
        current = self.views(scene)
        data, _ = inspect_named_pieces(scene, 1, current)
        token = data['proposal']
        groups = [dict(name='New feature', pieces=[1])]
        bad = [
            [dict(name='New feature', pieces=[5])],
            [dict(name='New feature', pieces=[1, 1])],
            [dict(name='New feature', pieces=[True])],
            [dict(name='New feature', pieces=[1], faces=[0, 1])],
            [dict(name='Another  Region', pieces=[1])],
            [dict(name='New feature', pieces=[1, 2, 3, 4])],
            [dict(name='New feature', pieces=[1]), dict(name='Other feature', pieces=[1])],
        ]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                partition_named_pieces(scene, parent=1, proposal=token, groups=value)
        with self.assertRaises(ValueError):
            partition_named_pieces(scene, parent=2, proposal=token, groups=groups)
        with self.assertRaisesRegex(ValueError, 'tampered'):
            proposal = token[:-1] + ('0' if token[-1] != '0' else '1')
            partition_named_pieces(scene, parent=1, proposal=proposal, groups=groups)
        np.testing.assert_array_equal(scene.regions.labels, self.labels)
        scene.modify('rename', names={'Same faces new revision': 1})
        with self.assertRaisesRegex(ValueError, 'current'):
            accept_named_pieces(scene, token, groups)
        with self.assertRaisesRegex(ValueError, 'Stale'):
            partition_named_pieces(scene, parent=1, proposal=token, groups=groups)

    def test_filtered_stale_and_nearly_identical_cameras_are_refused(self):
        scene = self.separated()
        ids = self.views(scene)
        filtered = scene.render(30, 41, only=[1])[1]['view_id']
        with self.assertRaisesRegex(ValueError, 'without filters'):
            inspect_named_pieces(scene, 1, [ids[0], filtered])
        with self.assertRaisesRegex(ValueError, '30 degrees'):
            inspect_named_pieces(scene, 1, self.views(scene, ((0, 90), (20, 89))))
        with self.assertRaisesRegex(ValueError, 'distinct'):
            inspect_named_pieces(scene, 1, [ids[0], ids[0]])
        scene.modify('rename', names={'Same native scope': 1})
        with self.assertRaisesRegex(ValueError, 'current'):
            inspect_named_pieces(scene, 1, ids)

    def test_scope_fragment_and_raster_budgets_abstain(self):
        scene = self.separated()
        ids = self.views(scene)
        for key, reason in [('_MAX_PARENT_FACES', 'scope_budget'), ('_MAX_PIECES', 'fragment_budget')]:
            with patch('cym_island_review.' + key, 2):
                data, images = inspect_named_pieces(scene, 1, ids)
                self.assertEqual(data['reason'], reason)
                self.assertIsNone(data['proposal'])
                self.assertFalse(images)
        with patch('cym_island_review._raster_faces', return_value=None), self.assertRaisesRegex(ValueError, 'raster budget'):
            inspect_named_pieces(scene, 1, ids)
        with self.assertRaisesRegex(ValueError, 'before splitting'):
            accept_named_pieces(scene, 'i1.abc', [dict(name='New feature', pieces=[1])])

    def test_trace_binds_exact_visible_pieces_names_counts_and_revision(self):
        scene = self.separated()
        ids = self.views(scene)
        data, images = inspect_named_pieces(scene, 1, ids)
        views = self.trace_views(scene, ids)
        cards = dict(content=[dict(type='image', data=True) for _ in images])
        receipt = verify_review(views, dict(label='1', view_ids=ids), data, cards)
        args = dict(proposal=data['proposal'], groups=[dict(name='New feature', pieces=['3', '1'])])
        live = partition_named_pieces(scene, parent=1, proposal=data['proposal'],
                                     groups=[dict(name='New feature', pieces=[3, 1])])
        reply = dict(live, changedFaces=4, revision=1)
        step = verify_edit(receipt, args, reply)
        self.assertEqual(step['operation'], 'island_split')
        self.assertEqual(step['parameters']['groups'][0]['pieces'], [3, 1])
        for field, value in [('revision', 2), ('changedFaces', 2), ('parent', 2)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify_edit(receipt, args, dict(reply, **{field: value}))
        for key, value in [('name', 'False name'), ('label', 2)]:
            tampered_edit = deepcopy(reply)
            tampered_edit['splits'][0][key] = value
            with self.assertRaises(ValueError):
                verify_edit(receipt, args, tampered_edit)
        tampered = deepcopy(data)
        tampered['pieces'][0]['visiblePixels'][0] += 1
        with self.assertRaisesRegex(ValueError, 'Tampered'):
            verify_review(views, dict(label=1, view_ids=ids), tampered, cards)

    def test_partition_replays_a_focused_unfiltered_view(self):
        scene = self.separated()
        ids = [scene.render(az, el, zoom=1.35, focus=(-2., 0., 0.))[1]['view_id']
               for az, el in [(0, 90), (0, 48)]]
        data, _ = inspect_named_pieces(scene, 1, ids)
        self.assertTrue(data['pieces'][0]['ready'])
        independent = self.scene()
        result = partition_named_pieces(independent, parent=1, proposal=data['proposal'],
                                        groups=[dict(name='Left tip', pieces=[1])])
        self.assertEqual(result['splits'][0]['faces'], 2)


if __name__ == '__main__':
    unittest.main()
