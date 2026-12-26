"""Synthetic handoff fixtures. No operator records are collected by these tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_repair import check_final, score


class RepairTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.save('geometry', dict(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, .01, 0]],
                                   faces=[[0, 1, 2], [0, 1, 3]], labels=[1, 2]))
        self.save('truth', [1, 1])
        self.save('initial', [2, 0])
        self.save('done', [5, 5])
        self.case = dict(model='test', name='fixture', geometry='geometry', truth='truth',
                         fused='initial', manualRepair=dict(
                             operator='fixture', first='baseline',
                             baseline=dict(startedAt=0, finishedAt=10, finalLabels='done'),
                             fused=dict(startedAt=11, finishedAt=18, finalLabels='done')))
        self.document = dict(cases=[self.case], edits=[
            dict(requestedMm=1, actualMm=1, regionIou=.9, outsideUnchanged=True)])

    def save(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value))
        return path

    def grade(self):
        return score(self.save('manifest', self.document))

    def test_unassigned_sliver_cannot_certify_time(self):
        self.case['manualRepair']['fused']['finalLabels'] = 'initial'
        result = self.grade()
        row = result['cases'][0]['manualRepair']['fused']
        self.assertGreater(row['minimumPairedIoU'], .99)
        self.assertEqual(row['pendingFaces'], 1)
        self.assertFalse(row['verified'])
        self.assertIsNone(result['score']['manualTime'])
        self.assertIsNone(result['score']['total'])
        self.assertIsNone(result['target90'])

    def test_extra_region_and_unassigned_are_different_failures(self):
        result = check_final(np.ones(2), [1, 1], [2, 3])
        self.assertEqual(result['pendingFaces'], 0)
        self.assertFalse(result['verified'])

    def test_only_frozen_roi_counts(self):
        self.case['roi'] = 'roi'
        self.save('roi', [0])
        self.case['manualRepair']['fused']['finalLabels'] = 'initial'
        self.assertTrue(self.grade()['cases'][0]['manualRepair']['fused']['verified'])

    def test_partial_first_preview_does_not_disqualify_completed_repairs(self):
        result = self.grade()
        self.assertEqual(result['score']['manualTime'], 25)
        self.assertTrue(result['target90'])

    def test_missing_operator_data_stays_pending(self):
        del self.case['manualRepair']
        result = self.grade()
        self.assertIsNone(result['target90'])
        self.assertIsNotNone(result['score']['initialQuality'])

    def test_same_operator_required_across_panel(self):
        import copy
        other = copy.deepcopy(self.case)
        other['name'] = 'other'
        other['manualRepair'].update(operator='second', first='fused')
        self.document['cases'].append(other)
        with self.assertRaisesRegex(ValueError, 'operator'):
            self.grade()
