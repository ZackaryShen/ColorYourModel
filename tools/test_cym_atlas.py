from collections import Counter
from io import BytesIO
import unittest

import numpy as np
from PIL import Image

from cym_atlas import atlas
from cym_views import Views


class TestAtlas(unittest.TestCase):
    def setUp(self):
        # Two tiles are visible from the front. The right tile covers a rear tile.
        vertices = []
        labels = (2**32 - 2, 27, 10, 16)
        for lo, hi, y, z in ((-1, -.1, -1, .8), (.1, 1, -1, .5),
                              (.1, 1, 1, .5), (-.05, -.03, -1, .8)):
            vertices.extend(((lo, y, -z), (hi, y, -z), (lo, y, z),
                             (lo, y, z), (hi, y, -z), (hi, y, z)))
        faces = np.arange(len(vertices), dtype=np.uint32).reshape(-1, 3)
        self.views = Views(vertices, faces, np.repeat(np.array(labels, np.uint32), 2))

    def test_visible_markers_are_pickable_and_counts_include_the_whole_label(self):
        _, frame = self.views.render(0, 0)
        view_id = frame["view_id"]
        jpeg, rows = atlas(self.views, view_id)
        faces, visible_labels, unmarked = self.views.label_raster(view_id)
        counts = Counter(visible_labels.tolist())
        self.assertEqual([row["label"] for row in rows], [2**32 - 2, 27])
        self.assertEqual([row["index"] for row in rows], [1, 2])
        self.assertIn(16, counts)
        self.assertNotIn(10, counts)
        self.assertNotEqual(jpeg, unmarked)
        label_image = np.zeros(faces.shape, dtype=np.uint32)
        label_image[faces >= 0] = visible_labels
        with Image.open(BytesIO(jpeg)) as image:
            self.assertEqual((image.format, image.size), ("JPEG", (768, 768)))
            for row in rows:
                x, y = row["pixel"]
                self.assertEqual(self.views.pick(view_id, x, y)["label"], row["label"])
                self.assertEqual(row["pixels"], counts[row["label"]])
                disk_y, disk_x = np.ogrid[-16:17, -16:17]
                footprint = disk_x**2 + disk_y**2 <= 16**2
                self.assertTrue(np.all(label_image[y-16:y+17, x-16:x+17][footprint] == row["label"]))
        self.assertEqual(atlas(self.views, view_id, limit=1)[1], rows[:1])

    def test_empty_and_expired_views(self):
        _, frame = self.views.render(0, 0, only=[])
        view_id = frame["view_id"]
        self.assertEqual(atlas(self.views, view_id)[1], [])
        self.views.set_labels(np.arange(8))
        with self.assertRaises(KeyError):
            atlas(self.views, view_id)

    def test_invalid_limit(self):
        _, frame = self.views.render(0, 0)
        for invalid in (True, 0, -1, 1.5):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                atlas(self.views, frame["view_id"], limit=invalid)


if __name__ == "__main__":
    unittest.main()
