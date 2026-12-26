import colorsys
import json
import unittest

import numpy as np
from PIL import Image

from cym_reference_colors import extract_colors


def rgba(width, height):
    return np.zeros((height, width, 4), dtype=np.uint8)


class ReferenceColorsTest(unittest.TestCase):
    def test_transparent_hidden_rgb_does_not_supply_palette(self):
        pic = rgba(90, 60)
        pic[:, :, :3] = [255, 0, 0]
        pic[10:45, 10:55] = [20, 120, 230, 255]
        pic[45:50, 10:55] = [250, 50, 120, 254]
        labels, confidence, palette = extract_colors(Image.fromarray(pic))
        self.assertEqual(len(palette), 1)
        self.assertEqual(palette[0]['rgb'], [20, 120, 230])
        self.assertTrue(np.all(labels[pic[..., 3] < 255] == 0))
        self.assertTrue(np.all(confidence[labels == 0] == 0))
        self.assertTrue(np.all((confidence >= 0) & (confidence <= 1)))
        self.assertEqual(palette[0]['pixels'], np.count_nonzero(labels))
        self.assertEqual([row['id'] for row in palette], list(range(1, len(palette) + 1)))
        json.dumps(palette, allow_nan=False)

    def test_color_family_survives_exposure_and_disconnected_regions(self):
        pic = rgba(128, 64)
        pic[4:30, 5:32] = [18, 86, 174, 255]
        pic[33:55, 30:59] = [12, 55, 115, 255]
        pic[15:50, 80:114] = [224, 88, 25, 255]
        labels, _, palette = extract_colors(Image.fromarray(pic))
        self.assertEqual(len(palette), 2)
        first, shadow, separate = labels[15, 15], labels[40, 45], labels[25, 95]
        self.assertEqual(first, shadow)
        self.assertNotEqual(first, separate)
        self.assertGreater(min(first, separate), 0)

    def test_thin_black_and_small_stable_color_survive(self):
        pic = rgba(110, 64)
        pic[8:51, 8:102] = [232, 232, 232, 255]
        pic[25, 12:97] = [12, 12, 12, 255]
        pic[36, 70:82] = [2, 175, 171, 255]
        labels, _, palette = extract_colors(Image.fromarray(pic))
        self.assertEqual(len(palette), 3)
        self.assertGreater(labels[25, 50], 0)
        self.assertGreater(labels[36, 75], 0)
        self.assertEqual(len({labels[17, 15], labels[25, 50], labels[36, 75]}), 3)
        self.assertGreaterEqual(np.count_nonzero(labels[25, 12:97]), 80)

    def test_blended_opaque_boundary_does_not_add_a_color_mode(self):
        pic = rgba(112, 64)
        pic[4:58, 4:55] = [240, 20, 30, 255]
        pic[4:58, 55] = [130, 40, 125, 255]
        pic[4:58, 56:108] = [20, 60, 220, 255]
        labels, _, palette = extract_colors(Image.fromarray(pic))
        self.assertEqual(len(palette), 2)
        self.assertTrue(np.all(labels[4:58, 55] == 0))
        self.assertGreater(labels[25, 30], 0)
        self.assertGreater(labels[25, 70], 0)

    def test_one_channel_ramp_is_not_treated_as_discrete_gray_colors(self):
        ramp = np.arange(30, 245, dtype=np.uint8)
        raw = np.tile(ramp[np.newaxis, :, None], (40, 1, 3))
        labels, _, _ = extract_colors(Image.fromarray(raw))
        self.assertLess(np.mean(labels > 0), .15)

    def test_continuous_hue_wheel_strip_is_not_a_palette(self):
        colors = np.array([colorsys.hsv_to_rgb(a, .83, .84) for a in np.linspace(0, 1, 330, endpoint=False)])
        strip = np.tile(np.round(colors * 255).astype(np.uint8)[np.newaxis, :, :], (60, 1, 1))
        labels, _, _ = extract_colors(Image.fromarray(strip))
        self.assertLess(np.mean(labels > 0), .15)

    def test_empty_foreground_returns_empty_palette(self):
        labels, confidence, palette = extract_colors(Image.new('RGBA', (9, 12), (255, 70, 65, 0)))
        self.assertEqual(labels.shape, (12, 9))
        self.assertFalse(labels.any())
        self.assertFalse(confidence.any())
        self.assertEqual(palette, [])


if __name__ == '__main__':
    unittest.main()
