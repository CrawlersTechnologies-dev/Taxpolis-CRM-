import uuid

from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import Profile, Role, RolePermissions
from accounts.tests import sign_in
from audit.models import AuditEntry
from cases import services as case_services
from cases.models import Case, CaseStatus
from leads.models import Lead, LeadSource
from work.models import Notification, Task

from .models import SignatureRequest

START = {'summary': 'Return prepared and ready to e-file.', 'instructions': 'Ask the client to sign Form 8879 today.'}


class EsignTestCase(TestCase):
    def person(self, role, name):
        return Profile.objects.create(email=f'{uuid.uuid4().hex[:8]}@t.local', full_name=name, role=role)

    def as_(self, profile, aal='aal2'):
        sign_in(self.client, profile, aal=aal)
        return self.client

    def setUp(self):
        self.client = APIClient()
        self.owner = self.person(Role.OWNER, 'Owner Upaad')
        self.anita = self.person(Role.CALLER, 'Anita K.')
        self.rahul = self.person(Role.CALLER, 'Rahul M.')
        self.process = self.person(Role.PROCESS, 'Nandini P.')
        self.cpa = self.person(Role.CPA, 'Meera Rao')
        self.compliance = self.person(Role.COMPLIANCE, 'Sunil R.')
        mt = LeadSource.objects.get(prefix='MT')
        self.lead_a = Lead.objects.create(name='Aarav Mehta', phone='2145550101', email='aarav@x.com', source=mt, owner=self.anita)
        self.lead_r = Lead.objects.create(name='Rohit Sharma', phone='2145550102', email='rohit@x.com', source=mt, owner=self.rahul)
        self.case_a, _ = case_services.get_or_create_case(self.lead_a, self.anita)
        self.case_r, _ = case_services.get_or_create_case(self.lead_r, self.rahul)
        self.support = self.person(Role.SUPPORT, 'Farah S.')
        self.other_cpa = self.person(Role.CPA, 'Suresh Iyer')
        Case.objects.filter(pk=self.case_a.pk).update(status=CaseStatus.IN_PROGRESS, exec_cpa=self.cpa, review_cpa=self.cpa)
        self.cid = self.case_a.case_id

    def url(self, step, case=None):
        return f'/api/esign/{case or self.cid}/{step}'

    def post(self, who, step, data=None, case=None):
        return self.as_(who).post(self.url(step, case), data or {}, format='json')

    def started(self):
        r = self.post(self.cpa, 'start', START)
        self.assertEqual(r.status_code, 200, r.content)
        return r

    def status(self):
        return Case.objects.get(pk=self.case_a.pk).status


class StartTests(EsignTestCase):
    def test_cpa_finishes_filing_work_and_support_gets_a_task(self):
        r = self.started()
        self.assertEqual(r.json()['status'], 'esign')
        self.assertEqual(r.json()['esign']['status'], 'sent')
        self.assertEqual(r.json()['supportNote'], START['instructions'])
        self.assertEqual(self.status(), CaseStatus.ESIGN)
        task = Task.objects.get(role=Role.SUPPORT)
        self.assertIn('Get signature', task.title)
        self.assertEqual(task.lead_id, self.lead_a.pk)
        self.assertIn('esign', [h['kind'] for h in r.json()['history']])

    def test_owner_can_too(self):
        self.assertEqual(self.post(self.owner, 'start', START).status_code, 200)

    def test_only_the_assigned_cpa_may_start(self):
        for who in (self.support, self.other_cpa, self.anita, self.process, self.compliance):
            self.assertIn(self.post(who, 'start', START).status_code, (403, 404), who.role)
        self.assertEqual(self.status(), CaseStatus.IN_PROGRESS)
        self.assertFalse(SignatureRequest.objects.exists())

    def test_only_while_filing_is_in_progress(self):
        Case.objects.filter(pk=self.case_a.pk).update(status=CaseStatus.PAID)
        self.assertEqual(self.post(self.cpa, 'start', START).status_code, 403)
        Case.objects.filter(pk=self.case_a.pk).update(status=CaseStatus.IN_PROGRESS)
        self.started()
        self.assertEqual(self.post(self.cpa, 'start', START).status_code, 403)  # already sent

    def test_bad_input_is_refused(self):
        for data in ({'summary': '', 'instructions': 'ok ok'}, {'summary': 'ok ok', 'instructions': ' '},
                     {'summary': 'SSN 123-45-6789', 'instructions': 'ok ok'}):
            self.assertEqual(self.post(self.cpa, 'start', data).status_code, 400, data)
        self.assertEqual(self.status(), CaseStatus.IN_PROGRESS)

    def test_needs_sign_in_and_two_factor(self):
        self.client.credentials()
        self.assertEqual(self.client.post(self.url('start'), START, format='json').status_code, 401)
        self.assertEqual(self.as_(self.cpa, aal='aal1').post(self.url('start'), START, format='json').status_code, 403)


class SupportStepsTests(EsignTestCase):
    def setUp(self):
        super().setUp()
        self.started()

    def test_contacts_are_logged_newest_first(self):
        self.post(self.support, 'contact', {'channel': 'Phone call', 'note': 'Asked to check the inbox'})
        r = self.post(self.support, 'contact', {'channel': 'WhatsApp', 'note': 'Sent a reminder'})
        contacts = r.json()['esign']['contacts']
        self.assertEqual([c['channel'] for c in contacts], ['WhatsApp', 'Phone call'])
        self.assertEqual(contacts[0]['by'], 'Farah S.')

    def test_bad_contacts_are_refused(self):
        for data in ({'channel': 'Pigeon', 'note': 'hello'}, {'channel': 'Email', 'note': ' '}, {'channel': 'Email', 'note': 'acct 0012345678901234'}):
            self.assertEqual(self.post(self.support, 'contact', data).status_code, 400, data)

    def test_record_signature_then_it_cannot_be_recorded_again(self):
        r = self.post(self.support, 'signed', {'name': 'Aarav Mehta', 'via': 'Email'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['esign']['status'], r.json()['esign']['sig'], r.json()['esign']['via']), ('signed', 'Aarav Mehta', 'Email'))
        self.assertEqual(self.post(self.support, 'signed', {'name': 'Someone', 'via': 'Email'}).status_code, 400)
        self.assertEqual(self.post(self.support, 'contact', {'channel': 'Email', 'note': 'late'}).status_code, 400)

    def test_bad_signatures_are_refused(self):
        for data in ({'name': ' ', 'via': 'Email'}, {'name': 'A', 'via': 'Email'}, {'name': 'Aarav', 'via': 'Pigeon'}, {'name': '123-45-6789', 'via': 'Email'}):
            self.assertEqual(self.post(self.support, 'signed', data).status_code, 400, data)
        self.assertEqual(SignatureRequest.objects.get().status, 'sent')

    def test_cannot_verify_before_it_is_signed(self):
        self.assertEqual(self.post(self.support, 'verify').status_code, 400)
        self.assertEqual(self.status(), CaseStatus.ESIGN)

    def test_verify_moves_the_case_on_and_tells_the_cpa(self):
        self.post(self.support, 'signed', {'name': 'Aarav Mehta', 'via': 'WhatsApp'})
        r = self.post(self.support, 'verify')
        self.assertEqual((r.status_code, r.json()['status']), (200, 'verified'))
        self.assertEqual(self.status(), CaseStatus.VERIFIED)
        self.assertTrue(r.json()['esign']['verified'])
        n = Notification.objects.get(recipient=self.cpa)
        self.assertIn('Ready to file', n.text)
        self.assertTrue(Task.objects.get(role=Role.SUPPORT).done)
        self.assertEqual(self.post(self.support, 'verify').status_code, 400)  # no longer waiting for a signature

    def test_only_support_and_owner_do_the_support_steps(self):
        for who in (self.cpa, self.anita, self.process, self.compliance):
            for step, data in (('contact', {'channel': 'Email', 'note': 'hello'}), ('signed', {'name': 'Aarav', 'via': 'Email'}), ('verify', None)):
                self.assertIn(self.post(who, step, data).status_code, (403, 404), (who.role, step))
        self.assertEqual(SignatureRequest.objects.get().status, 'sent')
        self.assertEqual(self.post(self.owner, 'contact', {'channel': 'Email', 'note': 'owner call'}).status_code, 200)

    def test_roles_screen_switch_decides_who_is_support(self):
        RolePermissions.objects.create(role='process', changes={'mod.support': True})
        self.assertEqual(self.post(self.process, 'contact', {'channel': 'Email', 'note': 'hello'}).status_code, 200)
        RolePermissions.objects.create(role='support', changes={'mod.support': False})
        self.assertEqual(self.post(self.support, 'contact', {'channel': 'Email', 'note': 'hello'}).status_code, 403)

    def test_steps_need_a_case_waiting_for_signature(self):
        Case.objects.filter(pk=self.case_r.pk).update(status=CaseStatus.PAID)
        self.assertEqual(self.post(self.support, 'contact', {'channel': 'Email', 'note': 'hello'}, case=self.case_r.case_id).status_code, 400)

    def test_agents_see_the_status_but_cannot_act(self):
        d = self.as_(self.anita).get(f'/api/cases/{self.cid}').json()
        self.assertEqual(d['esign']['status'], 'sent')
        self.assertIn(self.post(self.anita, 'contact', {'channel': 'Email', 'note': 'hello'}).status_code, (403,))
        self.assertEqual(self.post(self.rahul, 'contact', {'channel': 'Email', 'note': 'hello'}).status_code, 404)  # not their case


class AuditTests(EsignTestCase):
    def test_every_step_is_logged(self):
        self.started()
        self.post(self.support, 'contact', {'channel': 'Email', 'note': 'a private note'})
        self.post(self.support, 'signed', {'name': 'Aarav Mehta', 'via': 'Email'})
        self.post(self.support, 'verify')
        actions = list(AuditEntry.objects.filter(action__startswith='esign.').order_by('id').values_list('action', flat=True))
        self.assertEqual(actions, ['esign.start', 'esign.contact', 'esign.signed', 'esign.verify'])
        self.assertFalse(AuditEntry.objects.filter(record__contains='private').exists())

    def test_case_without_a_request_reports_not_sent(self):
        self.assertEqual(self.as_(self.owner).get(f'/api/cases/{self.cid}').json()['esign'], {'status': 'not_sent', 'contacts': []})
