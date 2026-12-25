import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_scene import Scene
from test_cym_regions import cube


class SemanticTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        mesh = root / 'model.json'
        v, f = cube()
        self.original = [0, 0, 1000, 1000, 3, 3, 5, 5, 9, 9, 42, 42]
        mesh.write_text(json.dumps(dict(vertices=v.tolist(), faces=f.tolist(), labels=self.original)))
        self.scene = Scene(mesh, output=root / 'preview.json')

    def test_character_details_do_not_repeat_the_first_palette(self):
        from cym_semantics import named_colors
        names = {i: f'part {i}' for i in range(1, 97)}
        colors = named_colors(np.arange(99), names)
        self.assertEqual(len(set(colors[i] for i in names)), 96)
        self.assertEqual(colors[0], colors[98])
        self.assertNotIn(colors[0], [colors[i] for i in names])
        self.assertEqual(colors[1], '#d89320')

    def test_incremental_merge_preserves_unassigned_and_unknown_labels(self):
        s = self.scene
        s.modify('claim', groups={'hair': [1000, 3], 'shirt': [5]})
        before = s.regions.labels.copy()
        self.assertEqual(s.names, {1000: 'hair', 5: 'shirt'})
        np.testing.assert_array_equal(before, [0, 0, 1000, 1000, 1000, 1000, 5, 5, 9, 9, 42, 42])
        s.modify('claim', groups={'hair': [42]})
        self.assertTrue((s.regions.labels[-2:] == 1000).all())
        s.modify('undo')
        np.testing.assert_array_equal(s.regions.labels, before)
        image, frame = s.render(0, 10, mode='named')
        self.assertEqual(frame['legend'][5][0], 'shirt')
        self.assertNotEqual(image, s.render(0, 10, mode='solid')[0])
        s.submit(s.revision, 'check')
        self.assertEqual(json.loads(s.output.read_text())['names']['1000'], 'hair')

    def test_cut_intersects_planes_and_retains_parent_outside(self):
        s = self.scene
        r = s.modify('claim', groups={'toe': [3, 5]}, planes=[[1, 0, 0, .8], [0, 0, 1, .5]])
        self.assertEqual(r['selectedFaces'], 1)
        self.assertEqual(s.names, {1001: 'toe'})
        np.testing.assert_array_equal(s.regions.labels, self.original[:4]+[1001]+self.original[5:])
        s.modify('undo')
        np.testing.assert_array_equal(s.regions.labels, self.original)
        self.assertEqual(s.names, {})

    def test_bad_claims_atomic(self):
        s = self.scene
        for groups in ({'a': [3], 'b': [3]}, {'x': [3, 3]}, {'x': [0]}, {'x': [6]}, {'': [3]}, {}):
            with self.assertRaises(ValueError):
                s.modify('claim', groups=groups)
        for plane in ([0, 0, 0, 1], [1, 0, 0, -1], [1, 0, 0, float('inf')]):
            with self.assertRaises(ValueError):
                s.modify('claim', groups={'arm': [3]}, planes=[plane])
        self.assertEqual(s.revision, 0)
        np.testing.assert_array_equal(s.regions.labels, self.original)
        s.modify('claim', groups={'arm': [3]})
        with self.assertRaises(ValueError):
            s.modify('claim', groups={'leg': [3]})
        self.assertEqual(s.names, {3: 'arm'})

    def test_sparse_export_bijective_and_zero_preserved(self):
        from cym_export import project_labels
        raw = np.array([7777, 2, 23, 9, 0, 2, 7777])
        exported, names = project_labels(raw, {'7777': 'hair', '23': 'eye'})
        self.assertEqual(names, ['hair', 'eye'])
        np.testing.assert_array_equal(exported, [1, 3, 2, 4, 0, 3, 1])
        np.testing.assert_array_equal(project_labels(raw, {})[0], raw)
        self.assertEqual(project_labels(exported, {'2': 'eye', '1': 'hair'})[1], names)
        with self.assertRaises(ValueError):
            project_labels(raw, {'92': 'missing'})

    def test_isolated_review_split_reuse_and_undo(self):
        s = self.scene
        s.modify('claim', groups={'arm': [3, 5], 'hand': [42]})
        s.render(0, 0, mode='named')
        s.submit(1, 'first')
        mesh = s.output.parent / 'model.json'
        result = s.output.with_name('followup.json')
        prior = s.output.read_bytes()
        review = Scene(mesh, output=result, prior=s.output)
        self.assertEqual(review.revision, 0)
        self.assertEqual(review.names, s.names)
        with self.assertRaises(ValueError):
            review.modify('refine', parent=3, planes=[[1, 0, 0, 2]], inside='hand', outside='arm')
        np.testing.assert_array_equal(s.regions.labels, review.regions.labels)
        args = dict(parent=3, planes=[[1, 0, 0, .8]], inside='hand', outside='arm')
        review.modify('refine', **args)
        self.assertEqual(list(review.names), list(s.names))
        self.assertEqual(review.regions.labels[4:8].tolist(), [42, 42, 3, 3])
        review.modify('undo')
        np.testing.assert_array_equal(s.regions.labels, review.regions.labels)
        review.modify('refine', **args)
        review.render(0, 0, mode='named')
        review.submit(3, 'reviewed')
        self.assertEqual(json.loads(result.read_text())['priorSha256'], review.prior_digest)
        self.assertEqual(s.output.read_bytes(), prior)

    def test_reject_prior_from_another_plate_or_missing_group(self):
        s = self.scene
        p = s.output
        for digest, names in [('wrong', {3: 'arm'}), (s.fingerprint, {9: 'leg', 3: 'leg'}),
                              (s.fingerprint, {11: 'arm'}), (s.fingerprint, {0: 'unknown'})]:
            p.write_text(json.dumps(dict(meshSha256=digest, labels=self.original, names=names)))
            with self.assertRaises(ValueError):
                Scene(p.parent / 'model.json', prior=p)

    def test_outline_excludes_back_faces_and_unrelated_labels(self):
        s = self.scene
        _, meta = s.render(0, 0)
        view = meta['view_id']
        polygon = [(32, 32), (735, 32), (735, 735), (32, 735)]
        faces = s.views.outline_faces(view, polygon, [3, 9])
        self.assertEqual(faces, [4, 5])
        self.assertEqual(s.views.outline_faces(view, polygon, [9]), [])
        with self.assertRaises(ValueError):
            s.modify('outline', parents=[3], faces=faces, name='tie')
        np.testing.assert_array_equal(s.regions.labels, self.original)
        with self.assertRaises(ValueError):
            s.views.outline_faces(view, [(0, 0), (3, 3), (5, 5)], [3])
        faces = s.views.outline_faces(view, [(40, 720), (720, 720), (720, 40)], [3])
        self.assertEqual(faces, [4])
        s.modify('outline', parents=[3], faces=faces, name='tie')
        self.assertEqual(s.names, {1001: 'tie'})
        with self.assertRaises(ValueError):
            s.views.outline_faces(view, polygon, [3])
        s.modify('outline', parents=[5], faces=[6], name='tie')
        self.assertEqual(s.regions.labels[6], 1001)
        self.assertEqual(s.regions.labels[7], 5)
        s.modify('undo')
        self.assertEqual(s.regions.labels[6], 5)

    def test_empty_semantic_view_does_not_qualify_as_inspection(self):
        with self.assertRaises(ValueError):
            self.scene.render(0, 0, mode='named')
        with self.assertRaises(ValueError):
            self.scene.submit(0, 'no visible groups yet')

    def test_surface_claim_extends_existing_name_protects_rest_and_replays(self):
        s = self.scene
        s.modify('claim', groups={'collar': [1000], 'jacket': [3]})
        start = s.regions.labels.copy()
        params = dict(parents=[3], seeds={'collar': [4], '?': [5]}, crease=8.)
        response = s.modify('surface', **params)
        self.assertEqual(response['changedFaces'], 1)
        self.assertEqual(response['sizes'], {'collar': 1, '?': 1})
        expected = start.copy()
        expected[4] = 1000
        np.testing.assert_array_equal(s.regions.labels, expected)
        self.assertEqual(s.names, {1000: 'collar', 3: 'jacket'})
        replay = Scene(s.output.parent / 'model.json')
        for item in json.loads(json.dumps(s.steps)):
            replay.modify(item['operation'], **item['parameters'])
        np.testing.assert_array_equal(replay.regions.labels, expected)
        self.assertEqual(replay.names, s.names)
        s.modify('undo')
        np.testing.assert_array_equal(s.regions.labels, start)

    def test_surface_claim_drops_empty_parent_and_keeps_invalid_attempts_atomic(self):
        s = self.scene
        s.modify('claim', groups={'whole': [3]})
        for seeds in ({'': [4], '?': [5]}, {'a': [4]}, {'a': [4], 'b': [2]},
                      {'whole': [4], '?': [5]}, {'a': [4], 'b': [4]}):
            with self.assertRaises(ValueError):
                s.modify('surface', parents=[3], seeds=seeds)
            self.assertEqual(s.revision, 1)
            self.assertEqual(s.names, {3: 'whole'})
            np.testing.assert_array_equal(s.regions.labels, self.original)
        s.modify('surface', parents=[3], seeds={'a': [4], 'b': [5]})
        self.assertEqual(s.names, {1001: 'a', 1002: 'b'})
        self.assertNotIn(3, s.regions.labels)
