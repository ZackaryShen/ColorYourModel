import unittest
from unittest.mock import patch

import numpy as np
from cym_panel_roles import working_face
from scipy.spatial.transform import Rotation


def _fixture(*, supports=(-0.29, 0.29), depth=0.025, clearance=0.003, front=False, tilt=False):
    v, f, labels = [], [], []
    faces = np.array(
        [
            [0, 1, 3],
            [0, 3, 2],
            [4, 6, 7],
            [4, 7, 5],
            [0, 1, 5],
            [0, 5, 4],
            [2, 3, 7],
            [2, 7, 6],
            [0, 2, 6],
            [0, 6, 4],
            [1, 3, 7],
            [1, 7, 5],
        ],
        np.uint32,
    )

    def cuboid(center, size, tag):
        f.extend(faces + len(v))
        labels.extend([tag] * len(faces))
        v.extend(
            np.asarray(center)
            + np.array([[x, y, z] for z in [-0.5, 0.5] for y in [-0.5, 0.5] for x in [-0.5, 0.5]]) * size
        )

    cuboid([0, 0, 0], [1.0, 0.33, depth], 1)
    for i, x in enumerate(supports):
        cuboid([x, 0, -depth / 2 - clearance - 0.055], [0.095, 0.16, 0.11], 2 + i)
    if front:
        cuboid([0.12, 0, depth / 2 + 0.055], [0.16, 0.17, 0.11], 22)
    rot = Rotation.from_rotvec([2.1, -0.55, 1.3]) if tilt else Rotation.identity()
    return rot.apply(v) * 55.2 - 84, np.asarray(f), np.asarray(labels), rot.apply([0, 0, 1.0])


class PanelRoleTests(unittest.TestCase):
    def test_loaded_side_is_never_the_exposed_face(self):
        for tilt in [True, False]:
            v, f, l, n = _fixture(tilt=tilt)
            s = working_face(v, f, l, 1, np.array([2, 3]), n)
            self.assertEqual(s["mounts"], 2)
            self.assertGreater(s["mountSpread"], 0.4)
            self.assertIsNone(working_face(v, f, l, 1, np.array([0, 1]), -n))
            self.assertIsNone(working_face(v, f, l, 1, np.array([0, 1]), n))

    def test_one_pad_thick_shell_nearby_objects_and_obstructed_front_are_not_evidence(self):
        for opt in [
            {"depth": 0.15},
            {"clearance": 0.25},
            {"front": True},
            {"supports": (-0.1,)},
            {"supports": (-0.07, 0.07)},
            {"supports": ()},
        ]:
            with self.subTest(opt=opt):
                v, f, l, n = _fixture(**opt)
                self.assertIsNone(working_face(v, f, l, 1, np.array([2, 3]), n))

    def test_one_sided_or_over_budget_input_abstains(self):
        v, f, l, n = _fixture()
        ids = np.array([2, 3])
        l[:2] = 0
        self.assertIsNone(working_face(v, f, l, 1, ids, n))
        with patch("cym_panel_roles._MAX_FOOTPRINT", 1):
            self.assertIsNone(working_face(v, f, l, 1, ids, n))

    def test_placement_and_orientation_independent_of_triangle_winding(self):
        v, f, l, n = _fixture(tilt=True)
        for scale in (1e-3, 1e3):
            for w in [f, f[:, ::-1]]:
                evidence = working_face(v * scale, w, l, 1, np.array([2, 3]), n)
                self.assertIsNotNone(evidence)
                self.assertGreater(evidence["backSupport"], 0.04)


class BendReferenceTests(unittest.TestCase):
    def test_disambiguate_a_pair_from_a_separate_anchor_on_one_side(self):
        from cym_panel_roles import bend_reference

        for tilt in [True, False]:
            for x in [-0.29, 0.29, 0.0, 5.0]:
                v, f, labels, _n = _fixture(tilt=tilt, supports=(-0.29, 0.29, x))
                labels[labels == 3] = 2
                ends = [np.arange(12, 24), np.arange(24, 36)]
                result = bend_reference(v, f, labels, {1: "Main", 2: "Braces", 4: "Offset"}, 2, ends)
                if x in (0.0, 5.0):
                    self.assertIsNone(result)
                else:
                    self.assertEqual(result[int(x > 0)]["alongSpan"], "near")
                    self.assertEqual(result[int(x <= 0)]["alongSpan"], "opposite")
                    self.assertEqual(result[0]["anchorLabel"], 4)
                    self.assertEqual(result[::-1], bend_reference(v, f, labels, {4: "Offset"}, 2, ends[::-1]))
