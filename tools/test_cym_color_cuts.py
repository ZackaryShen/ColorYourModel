"""Acceptance and refusal at actual native faces, not just a picture similarity score."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from cym_color_cuts import color_candidates
from cym_color_review import inspect_color_cuts, accept_colors, verify_edit, verify_review
from cym_mcp import create_server
from cym_photo_evidence import Observations
from cym_photo_review import Review
from cym_scene import Scene
from test_cym_terraces import panel

PALETTE = [
    {'id': 1, 'kind': 'chromatic', 'rgb': [211, 14, 35]},
    {'id': 2, 'kind': 'neutral', 'rgb': [198, 198, 198]},
]


def observation(visible, red):
    return Observations(
        np.where(visible, np.where(red, 1, 2), 0).astype(np.uint16),
        np.where(visible, 32, 0).astype(np.int32),
    )


class ColorCutsTest(unittest.TestCase):
    def setUp(self):
        self.v, self.f, self.roles = panel()
        self.labels = np.full(len(self.f), 17, np.uint32)
        self.target = self.roles == 0.85
        self.obs = observation(self.roles > 0, self.target)

    def predict(self, **kwargs):
        return color_candidates(
            **dict(
                dict(
                    v=self.v,
                    f=self.f,
                    labels=self.labels,
                    names={17: 'Blade'},
                    obs=self.obs,
                    palette=PALETTE,
                    scale=6,
                ),
                **kwargs,
            )
        )

    def test_fold_member_and_reordered_scaled_mesh(self):
        (row,) = self.predict()['candidates']
        self.assertEqual(row['method'], 'fold_islands')
        self.assertEqual(row['parent'], 17)
        np.testing.assert_array_equal(row['faces'], np.flatnonzero(self.target))
        order = np.random.default_rng(42).permutation(len(self.f))
        obs = Observations(self.obs.colors[order], self.obs.samples[order])
        (row,) = self.predict(v=self.v * 42, scale=6 / 42, f=self.f[order], obs=obs)['candidates']
        np.testing.assert_array_equal(row['faces'], np.flatnonzero(self.target[order]))

    def test_no_direct_support_contrast_name_or_budget(self):
        self.assertFalse(self.predict(names={})['candidates'])
        self.assertFalse(self.predict(obs=observation(self.target, self.target))['candidates'])
        self.assertFalse(
            self.predict(obs=Observations(self.obs.colors, self.obs.samples * 0))['candidates']
        )
        neutral = [dict(PALETTE[0], kind='neutral', rgb=[45, 45, 45]), PALETTE[1]]
        self.assertFalse(self.predict(palette=neutral)['candidates'])
        with patch('cym_color_cuts._MAX_GRAPH', 10):
            self.assertEqual(self.predict()['skippedBudget'], [17])

    def test_disjoint_islands_and_smooth_light_stripe_have_no_boundary(self):
        ids = np.where(self.target, 1, 2).astype(np.uint32)
        self.assertFalse(self.predict(labels=ids, names={1: 'X', 2: 'Y'})['candidates'])
        v, f, roles = panel(relief=False)
        flat = f[roles == 0.6]
        red = v[flat, 0].mean(axis=1) > 0
        self.assertFalse(
            self.predict(
                v=v, f=flat, labels=self.labels[: len(flat)], obs=observation(np.ones(len(red), bool), red)
            )['candidates']
        )
        pos = np.vstack((v, v + [0, 0, 2]))
        pairs = np.vstack((f, f + len(v)))
        obs = observation(np.ones(len(pairs), bool), np.arange(len(pairs)) < len(f))
        self.assertFalse(
            self.predict(v=pos, f=pairs, labels=np.full(len(pairs), 17), obs=obs)['candidates']
        )

    def test_handles_multiple_parents_with_separate_undoable_details(self):
        v = np.vstack((self.v, self.v + [30, 0, 0]))
        f = np.vstack((self.f, self.f + len(self.v)))
        labels = np.r_[self.labels, self.labels + 1]
        obs = observation(np.tile(self.roles > 0, 2), np.tile(self.target, 2))
        result = self.predict(v=v, f=f, labels=labels, obs=obs, names={17: 'A', 18: 'B'})
        self.assertEqual(len(result['candidates']), 2)
        for row in result['candidates']:
            self.assertTrue(np.all(labels[row['faces']] == row['parent']))

    def test_malformed_observations(self):
        for obs in (
            Observations(self.obs.colors[:-1], self.obs.samples),
            Observations(self.obs.colors + 2, self.obs.samples),
            Observations(self.obs.colors, -self.obs.samples),
            Observations(np.zeros_like(self.obs.colors), self.obs.samples),
        ):
            with self.assertRaises(ValueError):
                self.predict(obs=obs)


class ColorReviewTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.mesh = Path(directory.name) / 'plate.json'
        self.photo = Path(directory.name) / 'ref.png'
        self.photo.write_bytes(b'input image')
        v, f, roles = panel()
        self.target = roles == 0.85
        self.mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(), labels=[7] * len(f))))
        obs = observation(roles > 0, self.target)
        evidence = Review(
            dict(status='observations', reason='test', palette=PALETTE, direction={}),
            b'photo card',
            obs.colors,
            obs.samples,
            6,
        )
        mocked = patch('cym_color_review.analyze_reference', return_value=evidence)
        self.call = mocked.start()
        self.addCleanup(mocked.stop)
        self.scene = self.new()

    def new(self):
        scene = Scene(self.mesh, [self.photo])
        scene.modify('claim', groups={'Blade': [7]})
        return scene

    def views(self, elevation=45):
        return [self.scene.render(az, elevation, mode='named')[1]['view_id'] for az in (10, 115)]

    def test_visible_parent_and_new_detail_in_each_view_replay_and_undo(self):
        scene = self.scene
        before = scene.regions.labels.copy()
        ids = self.views()
        result, images = inspect_color_cuts(scene, 0, ids)
        self.assertEqual(len(images), 3)
        self.assertTrue(result['candidates'][0]['ready'])
        json.dumps(result, allow_nan=False)
        self.assertNotIn('faces', result['candidates'][0])
        np.testing.assert_array_equal(scene.regions.labels, before)
        views = {k: (scene.revision, np.array(scene.frames[k]['camera']['toward_camera'])) for k in ids}
        args = {'index': 0, 'view_ids': ids}
        raw = {'content': [dict(type='image', data=b'jpeg') for _ in images]}
        proof = verify_review(views, args, result, raw)
        bad = deepcopy(result)
        bad['candidates'][0]['visiblePixels'][1][0] = 1
        with self.assertRaises(ValueError):
            verify_review(views, args, result, {'content': raw['content'][:-1]})
        wrong = verify_review(views, args, bad, raw)
        action = dict(index=0, proposal=result['proposal'], candidates=[1])
        data = accept_colors(scene, **action)
        self.assertEqual(self.call.call_count, 1)
        self.assertEqual(data['changedFaces'], self.target.sum())
        self.assertEqual(verify_edit(proof, action, data), scene.steps[-1])
        with self.assertRaises(ValueError):
            verify_edit(wrong, action, data)
        np.testing.assert_array_equal(scene.regions.labels != before, self.target)
        replay = self.new()
        replay.modify('color_cuts', **action)
        self.assertEqual(replay.names, scene.names)
        np.testing.assert_array_equal(replay.regions.labels, scene.regions.labels)
        scene.modify('undo')
        np.testing.assert_array_equal(scene.regions.labels, before)
        with self.assertRaises(ValueError):
            accept_colors(scene, **action)

    def test_hidden_filtered_duplicate_and_mismatched_views(self):
        s = self.scene
        ids = self.views(-55)
        result, _ = inspect_color_cuts(s, 0, ids)
        self.assertFalse(result['candidates'][0]['ready'])
        with self.assertRaises(ValueError):
            accept_colors(s, 0, result['proposal'], [1])
        for other in (ids[0], s.render(11, -55)[1]['view_id'], s.render(112, 30, only=[1])[1]['view_id']):
            with self.assertRaises(ValueError):
                inspect_color_cuts(s, 0, [ids[0], other])
        result, _ = inspect_color_cuts(s, 0, self.views())
        for selection in ([], [1, 1], [0], [True], [2]):
            with self.assertRaises(ValueError):
                accept_colors(s, 0, result['proposal'], selection)
        self.photo.write_bytes(b'another photo')
        with self.assertRaises(ValueError):
            accept_colors(s, 0, result['proposal'], [1])
        self.assertEqual(s.revision, 1)

    def test_mcp_unavailable_without_reference_and_for_grouped_sessions(self):
        async def trial():
            for scene, organize in ((Scene(self.mesh), False), (self.scene, True)):
                server = create_server(scene, organize_only=organize)
                self.assertNotIn('split_color_cuts', [t.name for t in await server.list_tools()])
            server = create_server(self.scene)
            names = {t.name for t in await server.list_tools()}
            self.assertTrue({'inspect_color_cuts', 'split_color_cuts'} <= names)

        asyncio.run(trial())
