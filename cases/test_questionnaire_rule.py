from django.test import override_settings

from questionnaire import services as q
from questionnaire.tests import required_answers

from .test_api import CaseApiTestCase


class QuestionnaireRuleTests(CaseApiTestCase):
    """STAFF_NEEDS_QUESTIONNAIRE: off by default; on, staff steps wait for a complete questionnaire."""

    def external(self):
        return self.as_(self.anita).post(f'/api/cases/{self.case_a.case_id}/external-docs')

    def test_off_by_default_the_case_moves_on_without_the_questionnaire(self):
        self.assertEqual(self.external().status_code, 200)

    @override_settings(STAFF_NEEDS_QUESTIONNAIRE=True)
    def test_on_an_incomplete_questionnaire_stops_the_step_with_a_clear_message(self):
        r = self.external()
        self.assertEqual(r.status_code, 400)
        self.assertIn('questionnaire is incomplete', r.json()['detail'])
        self.case_a.refresh_from_db()
        self.assertEqual(self.case_a.status, 'link_shared')

    @override_settings(STAFF_NEEDS_QUESTIONNAIRE=True)
    def test_on_a_complete_questionnaire_lets_it_through(self):
        _, errors = q.save(self.case_a, required_answers())
        self.assertFalse(errors)
        self.assertTrue(q.is_complete(self.case_a), 'the questionnaire should count as complete')
        self.assertEqual(self.external().status_code, 200)
