from django.utils import timezone

from cases import services as case_services
from cases.models import Case, current_tax_year

from . import services
from .models import Lead, LeadEvent
from .test_api import LeadApiTestCase


class RemarksAndHistoryTests(LeadApiTestCase):
    def get(self, path, who=None):
        return self.as_(who or self.anita).get('/api/leads' + path)

    def test_source_is_for_owner_only_and_everyone_else_sees_remarks(self):
        self.assertEqual(self.get('', self.owner).json()['results'][0]['source']['prefix'], 'MT')
        row = self.get('').json()['results'][0]
        self.assertIsNone(row['source'])
        self.assertIn('remarks', row)
        d = self.get('/' + self.lead_a.lead_id).json()
        self.assertIsNone(d['source'])
        self.assertEqual(self.get('/meta').json()['sources'], [])
        self.assertTrue(len(self.get('/meta', self.owner).json()['sources']) > 0)
        for who in (self.support, self.process):
            self.assertIsNone(self.get('', who).json()['results'][0]['source'], who.role)

    def test_a_source_filter_from_an_agent_is_ignored(self):
        other = Lead.objects.create(name='Other', phone='3105550111', source=self.mt, owner=self.anita)
        self.assertEqual(len(self.get('?source=ZZ').json()['results']), 2)

    def test_list_remarks_show_the_latest_call_remark_else_the_notes(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(notes='NRE accounts')
        self.assertEqual(self.get('').json()['results'][0]['remarks'], 'NRE accounts')
        services.add_remark(self.lead_a, self.anita, 'Spoke: wants a quote Friday')
        self.assertEqual(self.get('').json()['results'][0]['remarks'], 'Spoke: wants a quote Friday')

    def test_agent_edits_remarks_on_their_own_lead_only(self):
        r = self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/notes', {'notes': ' Rental in India '}, format='json')
        self.assertEqual((r.status_code, r.json()['notes']), (200, 'Rental in India'))
        self.assertTrue(LeadEvent.objects.filter(lead=self.lead_a, text='Remarks updated').exists())
        self.assertEqual(self.as_(self.anita).post(f'/api/leads/{self.lead_d.lead_id}/notes', {'notes': 'x'}, format='json').status_code, 404)
        self.assertEqual(self.as_(self.compliance).post(f'/api/leads/{self.lead_a.lead_id}/notes', {'notes': 'x'}, format='json').status_code, 403)
        self.assertEqual(self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/notes', {'notes': 'x' * 2001}, format='json').status_code, 400)

    def test_previous_agents_come_from_the_assignment_history(self):
        services.assign([self.lead_a], self.dev, self.owner)
        services.assign([self.lead_a], self.anita, self.owner)
        d = self.get('/' + self.lead_a.lead_id, self.owner).json()
        self.assertEqual(d['previous_agents'], ['Dev S.'])

    def test_previous_year_agent_for_a_returning_client(self):
        old_lead = Lead.objects.create(name='Imran Das', phone='+1 (703) 555-0101', source=self.mt, owner=self.dev)
        old = case_services.get_or_create_case(old_lead, self.dev, '1040')[0]
        Case.objects.filter(pk=old.pk).update(tax_year=current_tax_year() - 1, file_no='TP-OLD')
        d = self.get('/' + self.lead_a.lead_id).json()
        self.assertEqual(d['prev_year'], {'year': current_tax_year() - 1, 'agent': 'Dev S.', 'fileNo': 'TP-OLD'})
        self.assertIsNone(self.get('/' + self.lead_d.lead_id, self.owner).json()['prev_year'])

    def test_new_cases_use_the_current_tax_year(self):
        case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        self.assertEqual(case.tax_year, timezone.localdate().year - 1)
