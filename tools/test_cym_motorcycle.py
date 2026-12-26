import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from cym_motorcycle import (
    mesh_digest, motorcycle, motorcycle_geometry, motorcycle_part_view, record_motorcycle_assembly,
)


class MotorcycleTest(unittest.TestCase):
    def test_incomplete_snapshot_detected_before_running_vite(self):
        from unittest.mock import patch

        repo = self.path.parent
        fake_script = repo / "tools" / "cym_motorcycle.ts"
        for source in (fake_script, repo / "node_modules/vite-node/vite-node.mjs"):
            source.parent.mkdir(parents=True)
            source.touch()
        with patch("cym_motorcycle.__file__", str(fake_script.with_suffix(".py"))), \
                patch("cym_motorcycle.subprocess.run") as run:
            with self.assertRaisesRegex(RuntimeError, "repository dependencies"):
                motorcycle(self.vertices, self.faces, np.ones(4, np.uint32), [self.path],
                           assembly=self.path, view_types=['oblique'], wheel_parts=[3, 4])
            run.assert_not_called()

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'placements.json'
        self.vertices = np.array([[0, 0, 0], [1, 0, 0], [0, 0, 1]], np.float32)
        self.faces = np.tile(np.array([[0, 1, 2]], np.uint32), (4, 1))
        self.placements = [{'firstFace': i, 'endFace': i + 1,
                            'transform': [1, 0, 0, 0, 1, 0, 0, 0, 1, i * 2, .25, 3]}
                           for i in range(4)]
        self.write_evidence()

    def write_evidence(self):
        self.path.write_text(json.dumps({'meshSha256': mesh_digest(self.vertices, self.faces),
                                         'placements': self.placements}))

    def test_transforms_preserve_native_face_order(self):
        vertices, faces, parts = motorcycle_geometry(self.vertices, self.faces, self.path)
        np.testing.assert_array_equal(faces, np.arange(12).reshape(4, 3))
        for i, part in enumerate(parts):
            self.assertEqual((part['number'], part['firstFace'], part['endFace']), (i + 1, i, i + 1))
            np.testing.assert_array_equal(vertices[faces[i]], self.vertices + [i * 2, .25, 3])

    def test_changed_mesh_and_singular_transform_rejected(self):
        with self.assertRaisesRegex(ValueError, 'must match'):
            motorcycle_geometry(self.vertices + 1, self.faces, self.path)
        self.placements[0]['transform'][0] = 0
        self.write_evidence()
        with self.assertRaisesRegex(ValueError, 'Invalid assembly transform'):
            motorcycle_geometry(self.vertices, self.faces, self.path)

    def test_export_only_native_matching_transforms(self):
        fixture = self.path.with_name('native.json')
        fixture.write_text(json.dumps({
            'authoredAssembly': [{**entry, 'toObjectSpace': entry['transform']} for entry in self.placements],
            'originalObjects': None,
            'plate': {'faces': self.faces.ravel().tolist(), 'faceColors': [0],
                      'vertices': self.vertices.ravel().tolist()},
        }, separators=(',', ':')))
        output = self.path.with_name('recorded.json')
        with self.assertRaisesRegex(ValueError, 'editable mesh differ'):
            record_motorcycle_assembly(fixture, self.vertices + 1, self.faces, output)
        record_motorcycle_assembly(fixture, self.vertices, self.faces, output)
        self.assertEqual(json.loads(output.read_text())['placements'], self.placements)

    def test_numbered_view_uses_assembly_ids(self):
        jpeg, info = motorcycle_part_view(self.vertices, self.faces, self.path, elevation=0)
        self.assertTrue(jpeg.startswith(b'\xff\xd8'))
        self.assertEqual([part['number'] for part in info['parts']], [1, 2, 3, 4])
        xs = [part['marker'][0] for part in info['parts']]
        self.assertEqual(xs, sorted(xs))

    def test_invalid_wheel_choice_and_unsupported_geometry(self):
        photo = self.path.with_name('reference.png')
        Image.new('RGBA', (32, 32), (200, 200, 200, 255)).save(photo)
        labels = np.ones(4, np.uint32)
        with self.assertRaisesRegex(ValueError, 'two distinct'):
            motorcycle(self.vertices, self.faces, labels, [photo], assembly=self.path,
                       view_types=['oblique'], wheel_parts=[1, 1])
        result, info = motorcycle(self.vertices, self.faces, labels, [photo], assembly=self.path,
                                  view_types=['oblique'], wheel_parts=[3, 4])
        self.assertEqual(info['status'], 'withheld')
        self.assertEqual(result.dtype, np.uint32)
        np.testing.assert_array_equal(result, np.zeros(4, np.uint32))


if __name__ == '__main__':
    unittest.main()
