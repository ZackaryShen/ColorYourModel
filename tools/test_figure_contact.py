import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from figure_atlas import Proposal
from figure_contact import compatible, contact_probe, preserves_anchors
from figure_wrist import wrist_constraints
from test_figure_wrist import hand_and_arm


def braced(*, flare=True, gap=True):
    v, f, parent = hand_and_arm(flare=flare)
    x, _, z = v[f].mean(1).T
    # A long contact opens the section. A second one temporarily divides
    # the distal arc until the flare joins the upstream tube.
    parent &= ~((x < -.9) & (z < 11))
    if gap:
        parent &= ~((x > 1.) & (z < 7.1) & (z > 3))
    rows = [dict(view=view, positive=[i*72+18], negative=[(i+60)*72+18])
            for i, view in zip([11, 19, 23], 'ABC')]
    return v, f, parent, rows


class ContactTest(unittest.TestCase):
    def test_open_transition_follows_mesh_under_rigid_motion_and_scaling(self):
        v, f, parent, rows = braced()
        retained, section = wrist_constraints(v, f, parent, rows, contact_only=True)
        self.assertEqual(rows, retained)
        self.assertTrue(section['contact'])
        self.assertLess(abs(section['center'][2] - 7), .5)
        for indices in section['constraints'].values():
            self.assertTrue(parent[indices].all())
        moved = v[:, [2, 0, 1]] * 2.8 + [3, 9, -1]
        _, other = wrist_constraints(moved, f, parent, rows, contact_only=True)
        self.assertEqual(other['constraints'], section['constraints'])

    def test_contact_without_flare_or_arc_transition_is_insufficient(self):
        for fixture in (braced(flare=False), braced(gap=False)):
            _, section = wrist_constraints(*fixture, contact_only=True)
            self.assertNotIn('constraints', section)

    def test_no_relabeling_opposite_branch_or_swapped_cores(self):
        v, f, parent, rows = braced()
        p = Proposal('hand/skin', rows, {1: 'hand/skin', 2: 'arm/skin'},
                     {'hand/skin'}, dict(body='hand', surface='skin'))
        args = SimpleNamespace(skeleton=True, reobserve=True, branch={'kind': 'leg'})
        self.assertIsNone(contact_probe(args, v, f, parent, p, 0))
        args.branch = None
        with patch('figure_contact.contact_angles', return_value=[]):
            probe = contact_probe(args, v, f, parent, p, 0)
        self.assertTrue(compatible(probe, p))
        p.alternate = True
        self.assertFalse(compatible(probe, p))
        p.alternate = False
        glove = Proposal('hand/clothing', rows, {1: 'hand/clothing', 2: 'arm/skin'},
                         {'hand/clothing'}, dict(body='hand', surface='clothing'))
        self.assertTrue(compatible(probe, glove))
        args.branch = {'kind': 'arm'}
        with patch('figure_contact.contact_angles', return_value=[]):
            other = contact_probe(args, v, f, parent, p, 0)
        np.testing.assert_array_equal(other['zones'], probe['zones'])
        self.assertTrue(preserves_anchors(rows, probe['zones'] == 1))
        self.assertFalse(preserves_anchors(rows, probe['zones'] == 2))
        p.roles = {1: 'arm/skin', 2: 'hand/skin'}
        self.assertFalse(compatible(probe, p))

    def test_independent_cut_requires_both_sides_and_disjoint_cameras(self):
        from figure_contact import confirm_contact
        mask = np.arange(100) < 80
        zones = np.where(mask, 1, 2)
        first = [dict(view='A', positive=[0], negative=[85]),
                 dict(view='B', positive=[1], negative=[]),
                 dict(view='C', positive=[], negative=[86])]
        second = [dict(view='A', positive=[4], negative=[90]),
                  dict(view='B', positive=[5], negative=[]),
                  dict(view='C', positive=[], negative=[91])]
        p = Proposal('hand/skin', second, {1: 'hand/skin', 2: 'arm/skin'},
                     {'hand/skin'}, dict(body='hand', surface='skin'))
        probe = dict(firstAngles=[(0, 0), (90, 0), (180, 0)], angles=[(30, 0), (60, 0), (120, 0)],
                     retained=first, initialZones=zones, section=dict(withdrawn={}), proposal=p)
        args = SimpleNamespace(contact=probe)
        record = dict(vote=dict(reason='insufficient_votes', pair_scores=[]), cuts={})

        def check(size):
            return confirm_contact(args, np.ones(100, bool), np.ones(100), p, {'ABC': mask},
                                   record, lambda *args: ({}, np.arange(100) < size))

        self.assertEqual(check(80)['target_iou'], 1.)
        self.assertIsNone(check(83))  # 80/83 agrees, but 17/20 on the arm side fails.
        probe['angles'][0] = (360, 0)
        self.assertIsNone(check(80))
        probe['angles'][0] = (30, 0)
        second[0]['positive'], second[1]['positive'] = [0], [1]
        self.assertIsNone(check(80))
        record['cuts']['AB'] = dict(excluded='region evidence')
        self.assertIsNone(check(80))

    def test_partial_withdrawal_does_not_retire_a_patch(self):
        from figure_contact import initial_roles
        zones = np.array([1, 1, 2, 2, 2, 3, 3])
        p = Proposal('hand/skin', [], {1: 'hand/skin', 2: 'arm/skin', 3: 'arm/skin'},
                     {'hand/skin'}, dict(body='hand', surface='skin'))
        row = dict(positive=[0, 1], negative=[5, 6])
        probe = dict(proposal=p, retained=[row], initialZones=zones,
                     zones=np.where(zones == 3, 2, 1),
                     section=dict(withdrawn=dict(A=dict(positive=[], negative=[2, 3]))))
        def agrees():
            return initial_roles(probe, np.ones(7), zones != 3)['arm/skin']['agrees']
        self.assertTrue(agrees())
        row['negative'].append(4)
        self.assertFalse(agrees())
        row['negative'].pop()
        probe['zones'][3] = 0
        self.assertFalse(agrees())
