import unittest

from cym_name_format import format_hints
from cym_semantics import rename


class NameFormatTests(unittest.TestCase):
    def test_splits_readable_words_and_moves_independent_side_markers(self):
        names = {
            1: 'LeftShoe', 2: 'EyeL', 3: 'R Eye', 4: 'LFoot',
            5: 'StaffBore', 6: 'wideArmSocket', 7: 'Grip_Peg', 8: 'Brow_R',
        }
        self.assertEqual(format_hints(names), {
            'left shoe': 1, 'left eye': 2, 'right eye': 3, 'left foot': 4,
            'staff bore': 5, 'wide arm socket': 6, 'grip peg': 7, 'right brow': 8,
        })

    def test_preserves_acronyms_and_numeric_identifiers(self):
        names = {
            1: 'RGBPanel', 2: '3MFPlug', 3: 'EyeUV', 4: 'ISO9001Cover',
            5: 'UV2', 6: 'R2D2', 7: 'STL', 8: 'LiDARMount',
            9: 'iPhoneCover', 10: 'G10Fastener',
        }
        self.assertEqual(format_hints(names), {
            'RGB panel': 1, '3MF plug': 2, 'eye UV': 3, 'ISO9001 cover': 4,
            'LiDAR mount': 8, 'iPhone cover': 9, 'G10 fastener': 10,
        })

    def test_skips_normal_spaces_only_case_changes_and_unclear_word_boundaries(self):
        names = {
            1: 'Left Shoe', 2: 'Hair', 3: 'lower lip', 4: 'waistcoat',
            5: 'multi-part clip', 6: 'left-shoe', 7: '左鞋',
            8: '配件ShoeHeel', 9: 'T-shirt', 10: 'RGB LED', 11: 'eyelashes',
        }
        self.assertEqual(format_hints(names), {})

    def test_skips_ambiguous_or_internal_side_markers(self):
        names = {
            1: 'L Eye R', 2: 'LeftEyeR', 3: 'Eye L socket', 4: 'L',
            5: 'L L Foot', 6: 'left eye r', 7: 'EyeR guard', 8: 'LLeftEye',
        }
        self.assertEqual(format_hints(names), {})

    def test_existing_and_proposed_collisions_do_not_choose_winners(self):
        names = {
            1: 'EyeL', 2: 'LEFT   EYE', 3: 'BrowR', 4: 'R Brow',
            5: 'LEDPanel', 6: 'led panel', 7: 'RightShoe',
        }
        self.assertEqual(format_hints(names), {'right shoe': 7})
        self.assertEqual(format_hints(dict(reversed(list(names.items())))), {'right shoe': 7})

    def test_output_is_accepted_by_rename_and_preserves_original_names(self):
        names = {5: 'OpenHand', 10: 'HandR', 15: 'Foot L', 20: 'Chinese 手'}
        before = names.copy()
        result = rename(names, format_hints(names))
        self.assertEqual(names, before)
        self.assertEqual(result, {
            5: 'open hand', 10: 'right hand', 15: 'left foot', 20: 'Chinese 手',
        })
        self.assertEqual(format_hints(result), {})

    def test_skips_suggestions_too_long_for_rename(self):
        self.assertEqual(format_hints({1: 'a'*94 + 'Eye'}), {})


if __name__ == '__main__':
    unittest.main()
