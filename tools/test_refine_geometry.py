from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from refine_geometry import (ask, check_fit, choice, connected, crosses_joint, from_crop,
                             neck_axis, proxy, resolve, slab, support_height)


class ReconstructionTest(unittest.TestCase):
    def test_fit_coordinates_and_invalid_templates(self):
        fit = dict(shape="oval", box=[0, 100, 1000, 900])
        self.assertEqual(from_crop(fit, (100, 200, 300, 400), 500)["box"],
                         [200, 440, 600, 760])
        for invalid in (dict(fit, shape="other"), dict(fit, box=[False, 0, 20, 30]),
                        dict(fit, box=[50, 0, 30, 20])):
            with self.assertRaises(ValueError):
                check_fit(invalid)

    def test_contact_at_one_vertex_is_not_a_mesh_edge(self):
        faces = np.array([[0, 1, 2], [1, 2, 3], [3, 4, 5], [6, 7, 8]])
        groups = connected(faces, np.ones(4, bool), np.array([0, 1, 2, -1]))
        self.assertEqual([g.tolist() for g in groups], [[0, 1], [2]])

    def test_support_above_build_plate(self):
        v = np.array([[x, y, z] for z in (0, 1, 10) for x, y in ((0, 0), (2, 0), (0, 2))])
        faces = np.arange(9).reshape(3, 3)
        self.assertAlmostEqual(support_height(v, faces), 1)
        self.assertIsNone(support_height(v, faces[[0, 2]]))

    def test_waist_requires_a_narrow_section(self):
        angle, z = np.meshgrid(np.linspace(0, 2*np.pi, 16), np.linspace(-5, 5, 151))
        cylinder = np.c_[np.cos(angle.ravel()), np.sin(angle.ravel()), z.ravel()]
        self.assertIsNone(neck_axis(cylinder))
        cylinder[abs(cylinder[:, 2]) < .8, :2] *= .45
        _, division = neck_axis(cylinder)
        self.assertLess(abs(division), .8)

    def test_joint_veto_uses_area_not_face_count(self):
        left = np.array([True, False, False, False])
        cuts = [(left, ~left)]
        area = np.array([10, 10, 1, 1])
        self.assertFalse(crosses_joint(np.array([1, 0, 1, 1], bool), cuts, area))
        self.assertTrue(crosses_joint(np.array([1, 1, 0, 0], bool), cuts, area))

    def test_reject_invalid_votes(self):
        for n in [True, 0, -1, 3, '1', None]:
            self.assertIsNone(choice(dict(choice=n), 2, reverse=True))

    @patch("refine_geometry.gallery")
    @patch("refine_geometry.picture")
    @patch("refine_geometry.ask")
    def test_reversed_ballot_and_bounded_runoff(self, query, picture, gallery):
        args = ([1, 2, 3], "hand", None, Path(), "main", Path(), "alt", None, Path(), True)
        query.side_effect = [{"choice": 1}, {"choice": 3}]
        self.assertEqual(resolve(*args), (0, 0, 0))
        query.side_effect = [{"choice": 1}, {"choice": 1}, {"choice": 2}]
        self.assertEqual(resolve(*args), (0, 2, 2))
        query.side_effect = [{"choice": 1}, {"choice": 0}]
        self.assertIsNone(resolve(*args))

    @patch("refine_geometry.subprocess.run")
    def test_replay_is_offline_even_when_missing(self, run):
        with TemporaryDirectory() as directory:
            output = Path(directory)/"vote.json"
            with self.assertRaises(FileNotFoundError):
                ask(None, output, "", [], True)
            output.write_text('{"choice":1}')
            self.assertEqual(ask(None, output, "", [], True), {"choice": 1})
        run.assert_not_called()

    @unittest.skipUnless(shutil.which("node") and
                         (Path(__file__).resolve().parents[1]/"node_modules/openscad-wasm").exists(),
                         "Install openscad-wasm to run the reconstruction test")
    def test_real_scad_volume_and_whitelist(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)/"slab.stl"
            pts = np.array([[0., 0., -1.], [1., 1., 0.], [2., 2., 1.]])
            np.testing.assert_array_equal(slab(pts, -.5, .5, path), [False, True, False])
            self.assertGreater(path.stat().st_size, 0)
            with self.assertRaises(subprocess.CalledProcessError):
                proxy(dict(shape="unknown", center=[0]*3, radii=[1]*3), path)


if __name__ == "__main__":
    unittest.main()
