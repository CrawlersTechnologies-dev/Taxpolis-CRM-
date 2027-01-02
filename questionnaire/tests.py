from cases.models import current_tax_year
import re
import tempfile
from pathlib import Path

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings
from rest_framework.test import APIClient

from audit.models import AuditEntry
from cases.models import Case, CaseDocument
from leads.test_api import LeadApiTestCase

from . import services
from .models import Questionnaire
from .schema import SECTIONS

PDF = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n' + b'x' * 200


def required_answers():
    """A valid answer for every question that is required when single and without dependents."""
    out = {'first_name': 'Varun', 'last_name': 'S', 'dob': '1990-04-12', 'marital': 'Single', 'has_dependents': 'no', 'health_insured': 'yes'}
    for s in SECTIONS:
        if s['id'] == 'income':
            out.update({x['key']: 'no' for x in s['fields']})
    return out


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class QuestionnaireTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.case = Case.objects.create(case_id='TX-9500', lead=self.lead_a, agent=self.anita, ref_code='q1', status='link_shared')
        self.w2 = CaseDocument.objects.create(case=self.case, name='W-2')
        self.public = APIClient()
        r = self.as_(self.anita).post(f'/api/cases/{self.case.case_id}/doc-link', {}, format='json')
        self.token = re.search(r'upload=(\S+)', r.json()['url']).group(1)
        self.url = f'/api/upload/{self.token}/questionnaire'

    def put(self, answers):
        return self.public.put(self.url, {'answers': answers}, format='json')

    def test_page_has_the_questions_and_prefills_what_we_know(self):
        d = self.public.get(self.url).json()
        self.assertEqual([s['id'] for s in d['sections']], ['personal', 'spouse', 'dependents', 'health', 'income', 'expenses', 'extra'])
        a = d['answers']
        self.assertEqual((a['tax_year'], a['email']), (str(current_tax_year()), self.lead_a.email))
        self.assertEqual(a['first_name'], self.lead_a.name.split()[0])
        self.assertFalse(d['complete'])

    def test_a_draft_saves_and_completes_when_every_required_question_is_answered(self):
        r = self.put({'first_name': 'Varun', 'dob': '1990-04-12', 'stocks': 'no'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(r.json()['complete'])
        self.assertGreater(r.json()['missing'], 10)
        r = self.put(required_answers())
        self.assertTrue(r.json()['complete'], r.json()['missing'])
        self.assertEqual(r.json()['missing'], 0)
        self.assertTrue(AuditEntry.objects.filter(action='questionnaire.save').exists())

    def test_married_clients_need_no_spouse_answers_but_marital_status_is_required(self):
        a = required_answers()
        a['marital'] = 'Married'
        self.assertTrue(self.put(a).json()['complete'])  # spouse details are optional
        self.assertFalse(self.put({'marital': ''}).json()['complete'])

    def test_bad_values_are_refused_and_nothing_is_saved(self):
        for bad in ({'dob': 'not-a-date'}, {'dob': '2999-01-01'}, {'email': 'nope'}, {'marital': 'Complicated'}, {'stocks': 'maybe'},
                    {'exp_gas': '-5'}, {'exp_gas': 'lots'}, {'ssn': '123'}, {'occupation': 'x' * 500}):
            r = self.put({'first_name': 'Changed', **bad})
            self.assertEqual(r.status_code, 400, bad)
        self.assertFalse(Questionnaire.objects.filter(case=self.case).exists())

    def test_ssn_is_stored_encrypted_and_only_the_last_four_come_back(self):
        r = self.put({'ssn': '900-70-1234'})
        self.assertEqual(r.json()['answers']['ssn'], '•••-••-1234')
        self.assertEqual(services.load(self.case)['ssn'], '900701234')
        with connection.cursor() as c:
            c.execute('SELECT answers FROM questionnaire_questionnaire')
            raw = c.fetchone()[0]
        self.assertNotIn('900701234', raw)
        again = self.put({'ssn': '•••-••-1234', 'first_name': 'Varun'})  # the masked placeholder keeps the saved number
        self.assertEqual(services.load(self.case)['ssn'], '900701234')
        self.assertEqual(again.json()['answers']['ssn'], '•••-••-1234')
        self.assertNotIn('900701234', str(self.public.get(self.url).json()))

    def test_ssn_or_account_numbers_are_refused_in_ordinary_boxes(self):
        for field in ('occupation', 'comments', 'stocks_detail', 'street'):
            self.assertEqual(self.put({'stocks': 'yes', field: 'my ssn is 123-45-6789'}).status_code, 400, field)
        self.assertEqual(self.put({'comments': 'account 123456789012345'}).status_code, 400)

    def test_repeating_rows_are_cleaned_and_dependent_ssns_masked(self):
        r = self.put({'has_dependents': 'yes', 'dependents': [{'name': 'Mia', 'relationship': 'Daughter', 'dob': '2018-05-01', 'ssn': '900-80-4321'}, {'name': ''}]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['answers']['dependents'], [{'name': 'Mia', 'relationship': 'Daughter', 'dob': '2018-05-01', 'ssn': '•••-••-4321'}])
        self.put({'dependents': [{'name': 'Mia', 'relationship': 'Daughter', 'dob': '2018-05-01', 'ssn': '•••-••-4321'}]})
        self.assertEqual(services.load(self.case)['dependents'][0]['ssn'], '900804321')

    def test_details_only_count_when_the_answer_is_yes(self):
        self.put({'stocks': 'yes', 'stocks_detail': 'Sold 10 shares'})
        self.assertEqual(services.load(self.case)['stocks_detail'], 'Sold 10 shares')
        self.put({'stocks': 'no'})
        self.assertEqual(services.load(self.case)['stocks_detail'], '')

    def test_submitting_needs_the_questionnaire_and_it_locks_afterwards(self):
        self.public.post(f'/api/upload/{self.token}/docs/{self.w2.pk}', {'file': SimpleUploadedFile('w2.pdf', PDF)}, format='multipart')
        r = self.public.post(f'/api/upload/{self.token}/submit')
        self.assertEqual(r.status_code, 400)
        self.assertIn('questionnaire', str(r.json()))
        self.assertFalse(self.public.get('/api/upload/' + self.token).json()['questionnaire_complete'])
        self.put(required_answers())
        self.assertTrue(self.public.get('/api/upload/' + self.token).json()['questionnaire_complete'])
        self.assertEqual(self.public.post(f'/api/upload/{self.token}/submit').status_code, 200)
        self.assertEqual(self.put({'first_name': 'Late'}).status_code, 400)  # locked

    def test_team_reads_masked_answers_and_full_ssn_is_a_logged_alert_for_some_roles(self):
        self.put({**required_answers(), 'ssn': '900-70-1234', 'stocks': 'yes', 'stocks_detail': 'Sold 10 shares', 'exp_gas': '120.5'})
        get = lambda who, qs='': self.as_(who).get(f'/api/cases/{self.case.case_id}/questionnaire{qs}')
        text = str(get(self.anita).json())
        self.assertIn('•••-••-1234', text)
        self.assertNotIn('900701234', text)
        self.assertIn('Sold 10 shares', text)
        self.assertIn('$120.50', text)
        self.assertEqual(get(self.anita, '?reveal=1').status_code, 403)  # the agent cannot see full numbers
        self.assertEqual(get(self.compliance).status_code, 403)
        self.assertIn('900701234', str(get(self.owner, '?reveal=1').json()))
        self.assertTrue(AuditEntry.objects.filter(action='questionnaire.reveal', result='alert').exists())
        self.assertTrue(AuditEntry.objects.filter(action='questionnaire.view').exists())

    def test_bad_link_is_a_404_and_no_answers_means_nothing_to_show(self):
        self.assertEqual(self.public.get('/api/upload/nope.nope/questionnaire').status_code, 404)
        self.assertEqual(self.as_(self.owner).get(f'/api/cases/{self.case.case_id}/questionnaire').json()['questionnaire'], None)

    def test_the_team_view_hides_the_clients_number_when_their_team_may_not_see_it(self):
        self.put({'phone': '+1 (703) 555-0101'})
        text = lambda who: str(self.as_(who).get(f'/api/cases/{self.case.case_id}/questionnaire').json())
        self.assertIn('555-0101', text(self.owner))
        self.assertIn('••• ••• 0101', text(self.process))  # Process sees the last four by default
        self.assertNotIn('703', text(self.process))
