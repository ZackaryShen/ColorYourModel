import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from recognize_geometry_contours import contours, map_regions, request


class ContoursTest(unittest.TestCase):
    def setUp(self):
        self.region = {"key": "hair", "polygon": [[0, 0], [1000, 0], [0, 1000], [0, 0]]}
        self.reply = {"match": True, "regions": [self.region]}

    def test_normalized_extents_and_duplicate_closure(self):
        self.assertEqual(contours(self.reply, ["hair"], 640),
                         {"hair": [(0, 0), (639, 0), (0, 639)]})

    def test_reject_conflicts(self):
        self.assertFalse(contours(self.reply, ["face"], 10))
        self.assertFalse(contours(dict(self.reply, match=False), ["hair"], 10))
        self.reply["regions"].append(self.region)
        self.assertFalse(contours(self.reply, ["hair"], 10))

    def test_invalid_polygons(self):
        for points in ([[0, 0], [1, 1], [2, 2]], [[0, 0], [1000, 850], [0, 900], [750, 0]],
                       [[0, 10], [1001, 0], [0, 500]], [[False, 100], [1, 0], [0, 500]]):
            self.region["polygon"] = points
            self.assertFalse(contours(self.reply, ["hair"], 640))

    def test_mapping_needs_no_evaluation_masks(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            np.array([0, 1, -1, 2], dtype="<i4").tofile(path / "1.bin")
            for method in ["reference", "coarse", "mid", "fine", "raw"]:
                np.arange(3, dtype="<u4").tofile(path / f"1-{method}.u32")
            result = map_regions(path, "1", 2, contours(self.reply, ["hair"], 2))
            np.testing.assert_array_equal(result["hair"], [True, True, False])

    @patch("recognize_geometry_contours.subprocess.run")
    def test_relay_receives_reference_then_grid(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps({"result": self.reply})
        with TemporaryDirectory() as folder:
            path = Path(folder) / "render.png"
            Image.new("RGB", (64, 64), "white").save(path)
            self.assertEqual(request("relay", [path], path, {"hair": "hair"}, grid=True), self.reply)
        payload = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(len(payload["diagnosticImages"]), 2)
        self.assertNotEqual(*payload["diagnosticImages"])
        self.assertIn("calibrated grid", payload["diagnosticPrompt"])


if __name__ == "__main__":
    unittest.main()
