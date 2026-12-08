from django.test import override_settings

from questionnaire import services as q
from questionnaire.tests import required_answers

from .test_api import CaseApiTestCase


class QuestionnaireRuleTests(CaseApiTestCase):
    """STAFF_NEEDS_QUESTIONNAIRE (on in real use, off in the other tests): staff steps wait for a complete
    questionnaire, except for returning clients, whose case has old file numbers."""

    def external(self):
        return self.as_(self.anita).post(f'/api/cases/{self.case_a.case_id}/external-docs')

    @override_settings(STAFF_NEEDS_QUESTIONNAIRE=False)
    def test_off_the_case_moves_on_without_the_questionnaire(self):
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

    @override_settings(STAFF_NEEDS_QUESTIONNAIRE=True)
    def test_on_a_returning_client_with_old_file_numbers_carries_on(self):
        self.case_a.old_file_nos = 'TX-2024-0117'
        self.case_a.save(update_fields=['old_file_nos'])
        self.assertEqual(self.external().status_code, 200)

    @override_settings(STAFF_NEEDS_QUESTIONNAIRE=True)
    def test_on_blank_old_file_numbers_do_not_count(self):
        self.case_a.old_file_nos = '   '
        self.case_a.save(update_fields=['old_file_nos'])
        self.assertEqual(self.external().status_code, 400)

    def test_switched_on_for_real_use_by_default(self):
        import subprocess, sys
        out = subprocess.run([sys.executable, 'manage.py', 'shell', '-c',
                              'from django.conf import settings; print(settings.STAFF_NEEDS_QUESTIONNAIRE)'],
                             capture_output=True, text=True, env={**__import__('os').environ, 'STAFF_NEEDS_QUESTIONNAIRE': ''})
        self.assertIn('True', out.stdout, out.stderr)
