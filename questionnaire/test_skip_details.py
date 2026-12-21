"""Take details is not compulsory: the agent can skip it with a reason, or upload a filled questionnaire Excel."""
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile

from audit.models import AuditEntry
from cases import services as case_services
from cases.models import Case, CaseEvent
from leads.test_api import LeadApiTestCase

from . import services, sheet


class SkipDetailsTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.case = Case.objects.create(case_id='TX-9700', lead=self.lead_a, agent=self.anita, ref_code='sk1', status='link_shared')
        self.url = f'/api/cases/{self.case.case_id}/questionnaire/skip'

    def test_a_reason_is_needed(self):
        r = self.as_(self.anita).post(self.url, {'reason': '  '}, format='json')
        self.assertEqual(r.status_code, 400)
        self.case.refresh_from_db()
        self.assertIsNone(self.case.details_skip)

    def test_skipping_lets_the_case_move_on_and_is_recorded(self):
        with self.settings(STAFF_NEEDS_QUESTIONNAIRE=True):
            with self.assertRaises(ValueError):
                case_services._require_questionnaire_complete(self.case)
            r = self.as_(self.anita).post(self.url, {'reason': 'Returning client, we have last year’s details'}, format='json')
            self.assertEqual(r.status_code, 200, r.content)
            self.assertEqual(r.json()['skipped']['reason'], 'Returning client, we have last year’s details')
            self.case.refresh_from_db()
            case_services._require_questionnaire_complete(self.case)  # no longer blocked
        self.assertTrue(CaseEvent.objects.filter(case=self.case, text__startswith='Details skipped').exists())
        self.assertTrue(AuditEntry.objects.filter(action='questionnaire.skip').exists())

    def test_the_skip_can_be_undone(self):
        self.as_(self.anita).post(self.url, {'reason': 'Team has the details'}, format='json')
        r = self.as_(self.anita).delete(self.url)
        self.assertEqual(r.status_code, 200, r.content)
        self.case.refresh_from_db()
        self.assertIsNone(self.case.details_skip)

    def test_someone_who_cannot_take_details_cannot_skip(self):
        self.assertIn(self.as_(self.dev).post(self.url, {'reason': 'x'}, format='json').status_code, (403, 404))

    def test_the_agent_can_download_and_upload_the_excel(self):
        base = f'/api/cases/{self.case.case_id}/questionnaire/fill'
        got = self.as_(self.anita).get(base + '/export')
        self.assertEqual(got.status_code, 200)
        raw = sheet.build(self.case)
        up = SimpleUploadedFile('notes.xlsx', raw, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        r = self.as_(self.anita).post(base + '/import', {'file': up}, format='multipart')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(AuditEntry.objects.filter(action='questionnaire.agent_import').exists())
        self.assertEqual(services.load(self.case).get('first_name'), self.lead_a.name.split()[0])

    def test_a_file_that_is_not_our_sheet_is_refused(self):
        up = SimpleUploadedFile('x.xlsx', b'not an excel file')
        r = self.as_(self.anita).post(f'/api/cases/{self.case.case_id}/questionnaire/fill/import', {'file': up}, format='multipart')
        self.assertEqual(r.status_code, 400)
