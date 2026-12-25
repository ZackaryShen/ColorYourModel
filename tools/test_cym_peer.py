import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_peer import Peer
from cym_scene import Scene


class PeerTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.mesh_path = self.folder / 'mesh.json'
        vertices, faces = [], []
        for area in range(1, 10):
            offset = len(vertices)
            vertices.extend([[0, 0, 0], [2 * area, 0, 0], [0, 1, 0]])
            faces.append([offset, offset + 1, offset + 2])
        self.current = [2, 2, 2, 2, 7, 7, 7, 99, 0]
        self.mesh = {'vertices': vertices, 'faces': faces, 'labels': self.current}
        self.mesh_path.write_text(json.dumps(self.mesh))
        self.scene = Scene(self.mesh_path)
        self.scene.names = {2: 'Arms', 7: 'Legs', 99: 'Cape'}
        self.regions, self.names = self.scene.regions, self.scene.names
        self.high = 2**32 - 1
        self.preview_path = self.folder / 'preview.json'
        self.preview = {
            'meshSha256': self.scene.fingerprint,
            'labels': [self.high, 0, 7, 4_200_000_000, 2, self.high, 4_100_000_000, 7, 13],
            'names': {self.high: 'Boot', 7: 'Cape', 2: 'Accessory', 13: 'Face'},
        }

    def peer(self, **updates):
        self.preview_path.write_text(json.dumps({**self.preview, **updates}))
        return Peer(self.scene, self.preview_path)

    def test_overlap_uses_native_face_area_and_keeps_unnamed_and_omitted_separate(self):
        peer = self.peer()
        report = peer.overlap(self.regions, self.names, [2, 7], limit=1)
        arms, legs = report['parents']
        self.assertEqual((arms['label'], arms['name'], arms['area'], arms['faceCount']),
                         (2, 'Arms', 10.0, 4))
        self.assertEqual(arms['matches'], [{'label': 7, 'name': 'Cape', 'area': 3.0,
                                           'faceCount': 1, 'parentFraction': 0.3,
                                           'peerFraction': 3 / 11}])
        self.assertEqual(arms['unnamed'], {'area': 6.0, 'faceCount': 2, 'parentFraction': 0.6})
        self.assertEqual(arms['other'], {'area': 1.0, 'faceCount': 1, 'parentFraction': 0.1,
                                         'regions': 1})
        self.assertEqual(legs['matches'][0]['label'], self.high)
        self.assertEqual(legs['matches'][0]['peerFraction'], 6 / 7)
        self.assertEqual(legs['unnamed']['area'], 7.0)
        self.assertEqual(legs['other']['area'], 5.0)
        json.dumps(report, allow_nan=False)

    def test_selection_preserves_native_order_and_does_not_modify_inputs(self):
        peer = self.peer()
        raw = self.preview_path.read_bytes()
        self.assertEqual(peer.digest, hashlib.sha256(raw).hexdigest())
        original_names = self.names.copy()
        self.assertEqual(peer.names, self.preview['names'])
        self.assertEqual(peer.labels.dtype, np.uint32)
        self.assertFalse(peer.labels.flags.writeable)
        with self.assertRaises(ValueError):
            peer.labels.setflags(write=True)
        peer.names[4_100_000_000] = 'Injected name'
        np.testing.assert_array_equal(peer.selection(self.regions, self.names, [7, 2], [7, self.high]),
                                      [0, 2, 5])
        np.testing.assert_array_equal(self.regions.labels, self.current)
        np.testing.assert_array_equal(peer.labels, self.preview['labels'])
        self.assertEqual(peer.names, self.preview['names'])
        self.assertEqual(self.names, original_names)
        self.assertEqual(self.preview_path.read_bytes(), raw)

    def test_rejects_another_mesh_and_duplicate_json_keys(self):
        with self.assertRaisesRegex(ValueError, 'meshSha256'):
            self.peer(meshSha256=self.scene.fingerprint.upper())
        self.peer()
        self.mesh['faces'].reverse()
        self.mesh_path.write_text(json.dumps(self.mesh))
        with self.assertRaisesRegex(ValueError, 'meshSha256'):
            Peer(Scene(self.mesh_path), self.preview_path)
        raw = self.preview_path.read_text().replace('"7": "Cape"', '"7": "Cape", "7": "Arm"')
        self.preview_path.write_text(raw)
        with self.assertRaisesRegex(ValueError, 'duplicate keys'):
            Peer(self.scene, self.preview_path)

    def test_rejects_invalid_preview_labels_and_names(self):
        for invalid in [[], [2**32, *self.preview['labels'][1:]],
                        [10**100, *self.preview['labels'][1:]],
                        [-1, *self.preview['labels'][1:]], [True, *self.preview['labels'][1:]]]:
            with self.subTest(labels=invalid), self.assertRaisesRegex(ValueError, 'one uint32'):
                self.peer(labels=invalid)
        for names, error in [
            ({}, 'at least one named region'),
            ({0: 'Blank'}, 'invalid named label'),
            ({2**32: 'Out of range'}, 'invalid named label'),
            ({10**100: 'Too large'}, 'invalid named label'),
            ({2: '   '}, 'empty or conflicting'),
            ({88: 'Missing'}, 'no faces'),
            ({7: 'Cape', '07': 'Other'}, 'conflicting'),
            ({7: ' OVER   Coat ', 2: 'over coat'}, 'conflicting'),
        ]:
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, error):
                self.peer(names=names)

    def test_selection_rejects_unusable_parents_and_alternatives(self):
        peer = self.peer()
        for parents, alternatives, error in [
            ([2], [2], 'Parent label 2 has no faces in the intersection'),
            ([2, 7], [7], 'Parent label 7 has no faces in the intersection'),
            ([2, 99], [7], 'Parent label 99 must retain faces'),
            ([2], [7, 13], 'Alternative labels have no faces in the intersection'),
            ([2], [4_200_000_000], 'positive and named'),
            ([2], [0], 'positive and named'),
            ([2], [7, 7], 'unique'),
            ([2, 2], [7], 'unique'),
            ([0], [7], 'positive and named'),
            ([True], [7], 'integer'),
            ([10**100], [7], 'outside the uint32 range'),
            ([2], [10**100], 'outside the uint32 range'),
            ([], [7], '1 to 16'),
            ([2] * 17, [7], '1 to 16'),
        ]:
            with self.subTest(parents=parents, alternatives=alternatives):
                with self.assertRaisesRegex(ValueError, error):
                    peer.selection(self.regions, self.names, parents, alternatives)
        np.testing.assert_array_equal(self.regions.labels, self.current)

    def test_overlap_rejects_missing_current_label_or_wrong_regions(self):
        peer = self.peer()
        with self.assertRaisesRegex(ValueError, 'has no faces'):
            peer.overlap(self.regions, {51: 'Stale name'}, [51])
        with self.assertRaisesRegex(ValueError, 'belong to the peer preview mesh'):
            peer.overlap(Scene(self.mesh_path).regions, self.names, [2])

    def test_overlap_uses_current_labels_and_reports_parents_with_no_named_peer_match(self):
        peer = self.peer()
        self.regions.labels[0] = 7
        self.regions.labels[2] = 7
        row = peer.overlap(self.regions, self.names, [2])['parents'][0]
        self.assertEqual(row['matches'], [])
        self.assertEqual(row['unnamed'], {'area': 6.0, 'faceCount': 2, 'parentFraction': 1.0})
        self.assertEqual(row['other'], {'area': 0.0, 'faceCount': 0, 'parentFraction': 0.0,
                                        'regions': 0})


if __name__ == '__main__':
    unittest.main()
