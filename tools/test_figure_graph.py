import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from figure_graph import FigureGraph


class FigureGraphTest(unittest.TestCase):
    def setUp(self):
        self.v = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [1., 1., 0.],
                           [2., 0., 0.], [2., 1., 0.]])
        self.f = np.array([[0, 1, 2], [1, 3, 2], [1, 4, 3], [4, 5, 3]], np.uint32)
        self.labels = np.array([5, 5, 7, 7], np.uint32)
        self.selected = np.array([True, False, False, False])
        self.joints = {'seam': {'length': 2**.5}, 'neighbors': [{'label': 7, 'length': 1.}]}
        self.evidence = {'id': 'survey-1', 'proposal': 'shoe', 'decision': 'rejected'}
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'graph.json'

    def open_graph(self, path=None):
        return FigureGraph.open(self.v, self.f, self.labels, path)

    def test_3d_nodes_containment_and_contacts(self):
        graph = self.open_graph()
        self.assertEqual(graph.history(5, self.selected), [])
        candidate = graph.observe(5, self.selected, self.joints, self.evidence)
        graph.save(self.path)
        data = json.loads(self.path.read_text())
        hypothesis = data['hypotheses'][candidate]
        observation = hypothesis['observations'][0]
        self.assertEqual(graph.face_indices(candidate).tolist(), [0])
        self.assertEqual(graph.face_indices(hypothesis['parent']).tolist(), [0, 1])
        self.assertEqual(graph.face_indices(hypothesis['remainder']).tolist(), [1])
        self.assertEqual(graph.face_indices(observation['neighbors'][0]['node']).tolist(), [2, 3])
        self.assertEqual(observation['joints']['seam'], self.joints['seam'])
        self.assertEqual(data['nodes'][candidate]['center'], [1/3, 1/3, 0.])
        self.assertEqual(data['nodes'][candidate]['bbox'], [[0., 0., 0.], [1., 1., 0.]])
        self.assertEqual(data['nodes'][candidate]['area'], .5)

    def test_round_trip_deduplicates_and_retains_history(self):
        graph = self.open_graph()
        candidate = graph.observe(5, self.selected, self.joints, self.evidence)
        graph.save(self.path)

        graph = self.open_graph(self.path)
        self.assertEqual(graph.observe(5, self.selected, self.joints, self.evidence), candidate)
        next_evidence = {'id': 'survey-2', 'proposal': 'cloth', 'decision': 'accepted'}
        self.assertEqual(graph.observe(5, self.selected, self.joints, next_evidence), candidate)
        self.assertEqual(graph.history(5, self.selected), [self.evidence, next_evidence])
        other = np.array([False, False, True, False])
        other_id = graph.observe(7, other, {'seam': {}, 'neighbors': []}, self.evidence)
        self.assertNotEqual(other_id, candidate)
        copy = graph.history(5, self.selected)
        copy[0]['decision'] = 'accepted'
        graph.save(self.path)
        reopened = self.open_graph(self.path)
        self.assertEqual(reopened.history(5, self.selected), [self.evidence, next_evidence])
        self.assertEqual(reopened.history(7, other), [self.evidence])

    def test_identity_accepts_storage_variants_and_rejects_input_changes(self):
        graph = self.open_graph()
        candidate = graph.observe(5, self.selected, self.joints, self.evidence)
        graph.save(self.path)
        reopened = FigureGraph.open(self.v.astype('>f4'), self.f.astype('>i8'),
                                    self.labels.astype('>u8'), self.path)
        self.assertEqual(reopened.observe(5, self.selected, self.joints, self.evidence), candidate)

        for v, f, labels in [(self.v + 1, self.f, self.labels),
                             (self.v, self.f[:, ::-1], self.labels),
                             (self.v, self.f, self.labels[::-1])]:
            with self.assertRaisesRegex(ValueError, 'mesh or labels have changed'):
                FigureGraph.open(v, f, labels, self.path)

    def test_incorrect_membership_and_damaged_graph_are_rejected(self):
        graph = self.open_graph()
        for selected in (self.labels == 5, self.labels == 7, self.labels == 0,
                         self.selected.astype(int)):
            with self.assertRaises(ValueError):
                graph.observe(5, selected, self.joints, self.evidence)
        with self.assertRaisesRegex(ValueError, 'Unknown neighbor'):
            graph.observe(5, self.selected, {'seam': {}, 'neighbors': [{'label': 99}]},
                          self.evidence)
        self.assertEqual(graph.history(5, self.selected), [])

        candidate = graph.observe(5, self.selected, self.joints, self.evidence)
        graph.save(self.path)
        data = json.loads(self.path.read_text())
        data['nodes'][candidate]['faces']['sha256'] = 'corrupted'
        self.path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            self.open_graph(self.path)


if __name__ == '__main__':
    unittest.main()
