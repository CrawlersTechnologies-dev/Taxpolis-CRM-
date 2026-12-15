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
        from securedata.models import ProtectedDetails
        for l in (self.lead_a, self.lead_r):  # an SSN is on file, so filing steps are not blocked (see securedata/test_ssnrule.py)
            ProtectedDetails.objects.create(lead=l, ssn_last4='1234')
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
    def test_support_is_asked_to_collect_family_numbers_and_the_address_still_missing(self):
        self.started()
        t = Task.objects.get(role=Role.SUPPORT, title__startswith='Collect SSN / ITIN')
        self.assertIn('US address missing', t.title)

    def test_cpa_finishes_filing_work_and_support_gets_a_task(self):
        r = self.started()
        self.assertEqual(r.json()['status'], 'esign')
        self.assertEqual(r.json()['esign']['status'], 'sent')
        self.assertEqual(r.json()['supportNote'], START['instructions'])
        self.assertEqual(self.status(), CaseStatus.ESIGN)
        task = Task.objects.get(role=Role.SUPPORT, title__startswith='Get signature')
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
        self.assertTrue(Task.objects.get(role=Role.SUPPORT, title__startswith='Get signature').done)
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


class PortalSigningTests(EsignTestCase):
    def setUp(self):
        super().setUp()
        self.client_user = Profile.objects.create(email='aarav@x.com', role=Role.CLIENT, full_name='Aarav Mehta', status='active')
        self.started()
        self.api = APIClient()

    def c(self, method, step='', body=None, case=None):
        from signin.tokens import issue_token
        return getattr(self.api, method)(f'/api/portal/sign/{case or self.cid}', body, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.client_user, aal='aal1')[0])

    def sign(self, name='Aarav Mehta', agree=True):
        return self.c('post', body={'name': name, 'agree': agree})

    def test_the_client_sees_what_they_sign_but_never_the_expected_name(self):
        d = self.c('get').json()
        self.assertEqual((d['can_sign'], d['locked'], d['tries_left'], d['status']), (True, False, 5, 'sent'))
        self.assertIn('I declare that I have examined my', d['text'])
        self.assertNotIn('Mehta', str(d))

    def test_the_right_name_signs_and_support_is_told_to_verify(self):
        r = self.sign('  aarav   MEHTA ')
        self.assertEqual(r.status_code, 200, r.content)
        sig = SignatureRequest.objects.get()
        self.assertEqual((sig.status, sig.signed_name, sig.received_via, sig.wrong_names), ('signed', 'aarav MEHTA', 'Client portal', 0))
        self.assertTrue(Notification.objects.filter(recipient=self.support, text__contains='signed Form 8879 in the portal').exists())
        self.assertTrue(Task.objects.filter(title__startswith='Verify signature', done=False).exists())
        self.assertTrue(AuditEntry.objects.filter(action='esign.portal_signed').exists())
        self.assertEqual(self.sign().status_code, 400)  # already signed
        self.assertEqual(self.post(self.support, 'verify').status_code, 200)  # the normal verification carries on

    def test_dots_hyphens_apostrophes_accents_and_the_questionnaire_name_count(self):
        from questionnaire import services
        Lead.objects.filter(pk=self.lead_a.pk).update(name="Aarav Mehta-D'Souza")
        r = self.sign("AARAV MEHTA DSOUZA")  # the apostrophe drops out, the hyphen is a space
        self.assertEqual(r.status_code, 200, r.content)

    def test_the_questionnaire_name_is_accepted_too(self):
        from questionnaire import services
        services.save(self.case_a, {'first_name': 'Aaravé', 'last_name': 'Mehta'})
        self.assertEqual(self.sign('Aarave Mehta').status_code, 200)

    def test_a_wrong_name_is_counted_and_never_reveals_the_right_one(self):
        r = self.sign('Somebody Else')
        self.assertEqual((r.status_code, r.json()['tries_left']), (400, 4))
        self.assertNotIn('Aarav', r.json()['detail'])
        self.assertEqual(SignatureRequest.objects.get().wrong_names, 1)  # the count survives the error
        self.assertTrue(Case.objects.get(pk=self.case_a.pk).history.filter(text='Signature name did not match (1 of 5)').exists())

    def test_five_wrong_names_lock_signing_and_alert_support_owner_and_compliance(self):
        for _ in range(4):
            self.sign('Wrong Name')
        r = self.sign('Wrong Name')
        self.assertEqual((r.status_code, r.json()['locked']), (423, True))
        self.assertIsNotNone(SignatureRequest.objects.get().locked_at)
        for who in (self.support, self.owner, self.compliance):
            self.assertTrue(Notification.objects.filter(recipient=who, text__contains='typed the wrong name 5 times').exists(), who.role)
        self.assertTrue(AuditEntry.objects.filter(action='esign.locked', result='alert').exists())
        self.assertNotIn('Wrong Name', str(list(AuditEntry.objects.values_list('event', 'record'))))
        self.assertEqual(self.sign('Aarav Mehta').status_code, 423)  # even the right name is refused while locked
        d = self.c('get').json()
        self.assertEqual((d['can_sign'], d['locked']), (False, True))

    def test_support_or_the_owner_unlock_after_confirming_identity(self):
        for _ in range(5):
            self.sign('Wrong Name')
        self.assertEqual(self.post(self.anita, 'unlock', {'how': 'Video call'}).status_code, 403)
        self.assertEqual(self.post(self.support, 'unlock', {'how': 'A hunch'}).status_code, 400)
        r = self.post(self.support, 'unlock', {'how': 'Call to registered mobile'})
        self.assertEqual(r.status_code, 200, r.content)
        sig = SignatureRequest.objects.get()
        self.assertEqual((sig.wrong_names, sig.locked_at), (0, None))
        self.assertTrue(Case.objects.get(pk=self.case_a.pk).history.filter(text__contains='Signing unlocked by Farah S.').exists())
        self.assertEqual(self.post(self.owner, 'unlock', {'how': 'In person'}).status_code, 400)  # not locked now
        self.assertEqual(self.sign('Aarav Mehta').status_code, 200)

    def test_input_rules(self):
        for name, agree in (('Aarav', True), ('Aa', True), ('12345 678', True), ('', True), ('Aarav Mehta', False)):
            self.assertEqual(self.sign(name, agree).status_code, 400, (name, agree))
        self.assertEqual(SignatureRequest.objects.get().status, 'sent')
        self.assertEqual(SignatureRequest.objects.get().wrong_names, 0)  # form problems are not wrong names

    def test_only_the_clients_own_case_and_only_while_waiting(self):
        other = Profile.objects.create(email='rohit@x.com', role=Role.CLIENT, full_name='Rohit', status='active')
        from signin.tokens import issue_token
        r = self.api.post(f'/api/portal/sign/{self.cid}', {'name': 'Aarav Mehta', 'agree': True}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(other, aal='aal1')[0])
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.as_(self.anita).post(f'/api/portal/sign/{self.cid}', {'name': 'Aarav Mehta', 'agree': True}, format='json').status_code, 403)
        Case.objects.filter(pk=self.case_a.pk).update(status=CaseStatus.IN_PROGRESS)
        self.assertEqual(self.sign().status_code, 400)

    def test_staff_see_the_lock_and_the_portal_knows_signing_is_waiting(self):
        for _ in range(5):
            self.sign('Wrong Name')
        e = self.as_(self.support).get(f'/api/cases/{self.cid}').json()['esign']
        self.assertEqual((e['locked'], e['wrongNames']), (True, 5))
        from portal.data import case_json
        case = Case.objects.get(pk=self.case_a.pk)
        self.assertEqual(case_json(case)['sign'], {'waiting': True, 'locked': True})
