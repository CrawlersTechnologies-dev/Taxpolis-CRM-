from django.core.cache import cache
from rest_framework.test import APIClient

from accounts.models import Role
from audit.models import AuditEntry
from cases.models import Case, CaseEvent
from leads.test_api import LeadApiTestCase
from work.models import Notification

from . import services
from .models import Questionnaire
from .tests import required_answers


class AgentFillTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.case = Case.objects.create(case_id='TX-9600', lead=self.lead_a, agent=self.anita, ref_code='af1', status='link_shared')
        self.url = f'/api/cases/{self.case.case_id}/questionnaire/fill'

    def get(self, who=None):
        return self.as_(who or self.anita).get(self.url)

    def put(self, answers, who=None, url=None):
        return self.as_(who or self.anita).put(url or self.url, {'answers': answers}, format='json')

    def test_the_agent_opens_the_clients_questions_with_what_we_already_know(self):
        r = self.get()
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual((d['case_id'], d['client'], d['editable'], d['complete']), ('TX-9600', self.lead_a.name, True, False))
        self.assertEqual(d['answers']['first_name'], self.lead_a.name.split()[0])
        self.assertTrue(d['sections'])
        self.assertTrue(AuditEntry.objects.filter(action='questionnaire.agent_open').exists())

    def test_the_new_agent_can_take_details_after_the_lead_is_reassigned(self):
        # The case keeps its original agent assignment, but the lead page and
        # Take details action follow the current owner of the lead.
        self.lead_a.owner = self.dev
        self.lead_a.save(update_fields=['owner'])

        opened = self.get(who=self.dev)
        self.assertEqual(opened.status_code, 200, opened.content)
        self.assertEqual(opened.json()['case_id'], self.case.case_id)

        saved = self.put({'first_name': 'Imran'}, who=self.dev)
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(services.load(self.case)['first_name'], 'Imran')
        self.assertEqual(self.get(who=self.anita).status_code, 404)

    def test_what_the_agent_types_is_saved_for_the_client_and_completes_it(self):
        r = self.put(required_answers())
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['complete'])
        self.assertEqual(services.load(self.case)['dob'], '1990-04-12')
        self.assertTrue(Questionnaire.objects.get(case=self.case).complete)

    def test_a_ssn_is_stored_but_only_shown_masked(self):
        r = self.put({'ssn': '123-45-6789'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(services.load(self.case)['ssn'], '123456789')
        self.assertNotIn('123456789', r.content.decode())
        self.assertEqual(r.json()['answers']['ssn'], '•••-••-6789')
        again = self.put({'ssn': r.json()['answers']['ssn'], 'first_name': 'Varun'})  # the masked value coming back keeps the saved one
        self.assertEqual(again.status_code, 200)
        self.assertEqual(services.load(self.case)['ssn'], '123456789')
        for entry in AuditEntry.objects.all():
            self.assertNotIn('123456789', str(vars(entry)))

    def test_a_bad_answer_is_refused_and_nothing_is_saved(self):
        r = self.put({'first_name': 'Varun', 'dob': 'not a date'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('dob', r.json()['errors'])
        self.assertFalse(Questionnaire.objects.filter(case=self.case).exists())

    def test_history_gets_one_line_and_one_audit_entry_however_many_times_it_autosaves(self):
        for name in ('V', 'Va', 'Var'):
            self.put({'first_name': name})
        lines = CaseEvent.objects.filter(case=self.case, kind='sheet')
        self.assertEqual((lines.count(), lines.first().by, lines.first().by_client), (1, self.anita, False))
        self.assertEqual(AuditEntry.objects.filter(action='questionnaire.agent_save').count(), 1)

    def test_the_cpa_is_told_when_details_change_after_the_link_stage(self):
        cpa = self.person(Role.CPA, 'Kiran Rao')
        Case.objects.filter(pk=self.case.pk).update(status='cpa_review', review_cpa=cpa)
        self.put({'first_name': 'Varun'})
        self.assertTrue(Notification.objects.filter(recipient=cpa, text__contains='questionnaire').exists())

    def test_no_notice_to_anyone_while_the_case_is_still_at_the_link_stage(self):
        cpa = self.person(Role.CPA, 'Kiran Rao')
        Case.objects.filter(pk=self.case.pk).update(review_cpa=cpa)
        self.put({'first_name': 'Varun'})
        self.assertFalse(Notification.objects.filter(recipient=cpa).exists())

    def test_the_owner_can_fill_it_too(self):
        self.assertEqual(self.put({'first_name': 'Varun'}, who=self.owner).status_code, 200)

    def test_an_agent_cannot_open_another_agents_client(self):
        other = Case.objects.create(case_id='TX-9601', lead=self.lead_d, agent=self.owner, ref_code='af2', status='link_shared')
        url = f'/api/cases/{other.case_id}/questionnaire/fill'
        self.assertEqual(self.as_(self.anita).get(url).status_code, 404)
        self.assertEqual(self.put({'first_name': 'X'}, url=url).status_code, 404)

    def test_roles_with_no_part_in_taking_details_cannot_fill_it(self):
        for who in (self.compliance,):
            self.assertEqual(self.get(who).status_code, 403, who.role)
            self.assertEqual(self.put({'first_name': 'X'}, who=who).status_code, 403, who.role)
        self.assertFalse(Questionnaire.objects.filter(case=self.case).exists())

    def test_billing_and_support_take_the_details_the_agent_missed(self):
        billing = self.person(Role.BILLING, 'Bina B.')
        for who in (self.support, billing):
            self.assertEqual(self.get(who).status_code, 200, who.role)
            self.assertEqual(self.put({'first_name': 'Asha'}, who=who).status_code, 200, who.role)

    def test_nobody_signed_out_can_use_it(self):
        self.assertIn(APIClient().get(self.url).status_code, (401, 403))
        self.assertIn(APIClient().put(self.url, {'answers': {}}, format='json').status_code, (401, 403))

    def test_once_the_return_is_filed_it_is_locked(self):
        Case.objects.filter(pk=self.case.pk).update(status='filed')
        self.assertFalse(self.get().json()['editable'])
        r = self.put({'first_name': 'X'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('filed', r.json()['detail'])

    def test_a_non_object_body_is_refused(self):
        r = self.as_(self.anita).put(self.url, {'answers': 'oops'}, format='json')
        self.assertEqual(r.status_code, 400)
