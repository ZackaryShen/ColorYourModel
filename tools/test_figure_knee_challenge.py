import unittest

from figure_knee_challenge import challenge_result


class KneeChallengeTest(unittest.TestCase):
    def setUp(self):
        self.visible = dict(
            V1=dict(teal=['A1'], orange=['B1', 'B2']),
            V2=dict(teal=['C1', 'C2'], orange=['C2']),
            V3=dict(teal=['A2'], orange=[]),
        )
        self.clear = dict(
            status='clear',
            issue='none',
            views=[
                dict(view='V1', teal='A1', orange='B2',
                     observation='The outer contour continues from teal into orange below the bend.'),
                dict(view='V2', teal='C2', orange='C2',
                     observation='A trouser fold follows both patches toward the ankle above the boot cuff.'),
            ],
            reason='The profile and oblique view trace both surfaces along one clothed limb.',
        )
        self.objection = dict(
            status='objection',
            issue='arm_or_prop',
            views=[
                dict(view='V1', teal='A1', orange='B1',
                     observation='Teal curves around separate fingers resting in front of the orange shaft.'),
                dict(view='V2', teal='C1', orange='C2',
                     observation='The teal palm continues up to a cuff behind the orange trouser fold.'),
            ],
            reason='The fingers and wrist cuff are the two ends of a hand draped over the leg.',
        )

    def test_clear_means_no_material_contradiction_in_observed_views(self):
        self.assertEqual(challenge_result(self.clear, self.visible)['status'], 'clear')

    def test_two_views_locate_the_hand_on_the_other_limb(self):
        result = challenge_result(self.objection, self.visible)
        self.assertEqual(result, self.objection)

    def test_two_views_locate_an_intrusion_into_a_terminal(self):
        reply = dict(
            status='objection',
            issue='cuts_into_terminal',
            views=[
                dict(view='V1', teal='A1', orange='B2',
                     observation='Orange continues below the boot cuff and covers the heel.'),
                dict(view='V2', teal='C2', orange='C2',
                     observation='Orange wraps from the rear ankle onto the horizontal sole.'),
            ],
            reason='The heel in profile and the sole in the rear view show the same boot intrusion.',
        )
        self.assertEqual(challenge_result(reply, self.visible), reply)

    def test_local_anatomy_names_are_not_a_defect_code(self):
        for issue in ('shin', 'foot', 'knee', 'wrong_label'):
            with self.subTest(issue=issue):
                self.assertEqual(challenge_result(dict(self.objection, issue=issue), self.visible)['status'],
                                 'unavailable')

    def test_explicit_uncertainty_remains_unavailable(self):
        reply = dict(status='unavailable', issue='uncertain', views=[],
                     reason='The cuff is occluded from both close-ups.')
        self.assertEqual(challenge_result(reply, self.visible),
                         dict(status='unavailable', reason=reply['reason']))

    def test_missing_or_malformed_reply_never_clears(self):
        for reply in (None, 'clear', [], {}, dict(self.clear, issue=[]),
                      dict(self.clear, reason=None), dict(self.clear, extra=True),
                      dict(self.clear, status='objection'), dict(self.clear, views={})):
            with self.subTest(reply=reply):
                self.assertEqual(challenge_result(reply, self.visible)['status'], 'unavailable')

    def test_every_cited_view_must_locate_both_visible_colors(self):
        first, second = self.clear['views']
        invalid = (
            [first], [first, first], [first, dict(second, view='V4')],
            [first, dict(second, view='V3', teal='A2', orange='C2')],
            [first, dict(second, teal='B2')], [first, dict(second, orange=['C2'])],
            [first, second, None], [first, dict(second, frame='C')],
        )
        for views in invalid:
            with self.subTest(views=views):
                reply = dict(self.clear, views=views)
                self.assertEqual(challenge_result(reply, self.visible)['status'], 'unavailable')
        for visible in (None, {}, dict(self.visible, V2=None), dict(self.visible, V2=dict(teal='C2', orange='C2'))):
            with self.subTest(visible=visible):
                self.assertEqual(challenge_result(self.clear, visible)['status'], 'unavailable')

    def test_coordinates_and_verdict_repetition_are_not_observations(self):
        first, second = self.clear['views']
        for observation in (None, 'Looks correct', self.clear['reason'],
                            first['observation'].upper() + ' V2 C2',
                            'Both colored regions are on the same limb.'):
            with self.subTest(observation=observation):
                reply = dict(self.clear, views=[first, dict(second, observation=observation)])
                self.assertEqual(challenge_result(reply, self.visible)['status'], 'unavailable')

    def test_contradiction_must_identify_the_implicated_overlay(self):
        first, second = self.objection['views']
        second = dict(second, observation='The fingers rest over the outer trouser fold.')
        reply = dict(self.objection, views=[first, second])
        self.assertEqual(challenge_result(reply, self.visible)['status'], 'unavailable')


if __name__ == '__main__':
    unittest.main()
