import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cym_topology import read_topology


class TopologyTests(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.mesh = self.root / 'mesh.json'
        self.mesh.write_text(json.dumps(dict(
            vertices=[[0, 0, 0], [2, 0, 0], [0, 2, 0], [2, 2, 0]],
            faces=[[0, 1, 2], [1, 3, 2]], labels=[1, 1])))
        self.v = np.array([[0, 0, 0], [2, 0, 0], [0, 2, 0], [2, 2, 0], [1, 1, 0]], dtype='<f4')
        self.f = np.array([[1, 3, 2], [0, 4, 2], [0, 1, 4]], dtype='<u4')
        self.offset = np.array([42, 3, -16], dtype='<f4')
        self.parents = np.array([1, 0, 0], dtype='<u4')

    def load(self, *, world=False, shift=0):
        (self.v - self.offset).tofile(self.root / 'v')
        self.f.tofile(self.root / 'f')
        self.parents.tofile(self.root / 'parents')
        meta = dict(formatVersion=1, worldOffset=self.offset.tolist())
        if world:
            (self.v + shift).astype('<f4').tofile(self.root / 'worldVertices')
            meta['worldVertices'] = 'worldVertices'
        (self.root / 'info.json').write_text(json.dumps(meta))
        return read_topology(self.mesh, self.root)

    def test_world_and_translated_native_orders_are_independent(self):
        for explicit in [True, False]:
            result = self.load(world=explicit)
            self.assertEqual(result.metrics['nativeArea'], 4)
            self.assertEqual(result.metrics['sourceArea'], 4)
            np.testing.assert_array_equal(np.array([17, 9])[result.parents], [9, 17, 17])
            np.testing.assert_array_equal(result.vertices, self.v - self.offset)
            self.assertFalse(result.parents.flags.writeable)

    def test_child_outside_source_and_plane_and_inverted(self):
        for point in [[1.5, 1.5, 0], [1, 1, .1], [1, .85, 0]]:
            self.v[4] = point
            with self.assertRaises(ValueError):
                self.load()
        self.v[4] = [1, 1, 0]
        self.f[0] = self.f[0, ::-1]
        with self.assertRaisesRegex(ValueError, 'orientation'):
            self.load()

    def test_duplicate_equal_area_child_cannot_replace_its_sibling(self):
        self.f[1] = self.f[2]
        with self.assertRaisesRegex(ValueError, 'centroid'):
            self.load()

    def test_missing_parent_wrong_transform_and_invalid_order(self):
        with self.assertRaisesRegex(ValueError, 'translation'):
            self.load(world=True, shift=.1)
        for ids in [[0, 0, 0], [1, 0], [0, 1, 0], [1, 0, 7]]:
            self.parents = np.asarray(ids, dtype='<u4')
            with self.assertRaises(ValueError):
                self.load()

    def test_line_and_point_degeneracy_cannot_hide_a_different_face(self):
        self.mesh.write_text(json.dumps(dict(
            vertices=[[0, 0, 0], [1, 1, 0], [2, 2, 0]], faces=[[0, 1, 2]], labels=[1])))
        self.f = np.array([[0, 4, 3]], dtype='<u4')
        self.parents = np.array([0], dtype='<u4')
        self.assertEqual(self.load().metrics['nativeArea'], 0)
        self.v[4] = [1, 1.5, 0]
        with self.assertRaises(ValueError):
            self.load()
