import re
from datetime import timedelta

from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases.models import Case
from leads.test_api import LeadApiTestCase
from signin.models import AuthEvent

from .models import ClientCode


class PortalSignInTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        Case.objects.create(case_id='TX-9100', lead=self.lead_a, ref_code='abc')  # imran@x.com is a client with a case
        self.api = APIClient()

    def ask(self, email='imran@x.com'):
        return self.api.post('/api/portal/auth/request', {'email': email}, format='json')

    def verify(self, **data):
        return self.api.post('/api/portal/auth/verify', data, format='json')

    def sent(self):
        body = mail.outbox[-1].body
        return re.search(r'code is (\d{6})', body).group(1), re.search(r'portal_token=(\S+)', body).group(1)

    def test_a_client_gets_a_code_and_a_link_and_signs_in(self):
        self.assertEqual(self.ask().status_code, 200)
        self.assertEqual(mail.outbox[0].to, ['imran@x.com'])
        code, _ = self.sent()
        r = self.verify(email='IMRAN@x.com', code=code)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['role'], 'client')
        p = Profile.objects.get(email='imran@x.com')
        self.assertEqual((p.role, p.full_name), (Role.CLIENT, 'Imran Das'))
        me = APIClient()
        me.credentials(HTTP_AUTHORIZATION='Bearer ' + r.json()['token'])
        self.assertEqual(me.get('/api/me').json()['role'], 'client')
        self.assertEqual(me.get('/api/screens/portal').status_code, 200)
        self.assertTrue(AuditEntry.objects.filter(action='client.login').exists())
        self.assertEqual(self.verify(email='imran@x.com', code=code).status_code, 400)  # works once

    def test_the_answer_is_the_same_for_everyone_and_only_clients_get_email(self):
        first = self.ask().json()
        self.assertEqual(self.ask('nobody@example.com').json(), first)
        self.assertEqual(self.ask(self.anita.email).json(), first)  # a staff email
        self.assertEqual(self.ask(self.lead_new.email or 'x@y.com').json(), first)  # a lead with no case
        self.assertEqual(len(mail.outbox), 1)
        self.assertFalse(Profile.objects.filter(email='nobody@example.com').exists())
        self.assertEqual(Profile.objects.filter(role=Role.CLIENT).count(), 1)

    def test_link_signs_in_once_and_a_wrong_secret_does_not(self):
        self.ask()
        _, token = self.sent()
        cid = token.split('.')[0]
        self.assertEqual(self.verify(token=cid + '.wrongsecret').status_code, 400)
        self.assertEqual(self.verify(token='not-a-link').status_code, 400)
        ok = self.verify(token=token)
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(self.verify(token=token).status_code, 400)

    def test_five_wrong_codes_lock_it_even_for_the_right_code(self):
        self.ask()
        code, _ = self.sent()
        wrong = '000000' if code != '000000' else '111111'
        for left in (4, 3, 2, 1):
            r = self.verify(email='imran@x.com', code=wrong)
            self.assertEqual((r.status_code, r.json()['tries_left']), (400, left))
        self.assertEqual(self.verify(email='imran@x.com', code=wrong).status_code, 429)
        self.assertEqual(self.verify(email='imran@x.com', code=code).status_code, 429)
        self.assertTrue(AuthEvent.objects.filter(kind='client_locked').exists())
        self.assertTrue(AuditEntry.objects.filter(action='client.locked').exists())

    def test_expired_and_replaced_codes_are_refused(self):
        self.ask()
        old, _ = self.sent()
        AuthEvent.objects.filter(kind='client_code_sent').update(at=timezone.now() - timedelta(minutes=2))
        self.ask()
        new, _ = self.sent()
        self.assertEqual(self.verify(email='imran@x.com', code=old).status_code, 400)  # a newer code replaced it
        ClientCode.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        r = self.verify(email='imran@x.com', code=new)
        self.assertEqual(r.status_code, 400)
        self.assertIn('expired', r.json()['detail'])

    def test_sending_is_throttled_per_email_and_per_network_address(self):
        self.ask()
        self.ask()  # inside the same minute: answered the same, but no second email
        self.assertEqual(len(mail.outbox), 1)
        for _ in range(25):
            r = self.ask('someone%d@example.com' % _)
            if r.status_code == 429:
                break
        self.assertEqual(r.status_code, 429)

    def test_a_deactivated_client_cannot_sign_in(self):
        self.ask()
        code, _ = self.sent()
        Profile.objects.filter(email='imran@x.com').update(status='deactivated')
        self.assertEqual(self.verify(email='imran@x.com', code=code).status_code, 403)
        AuthEvent.objects.all().delete()
        self.ask()
        self.assertEqual(len(mail.outbox), 1)  # no new email


class ClientsAreKeptOutOfStaffApis(LeadApiTestCase):
    def test_a_client_token_opens_nothing_that_staff_use(self):
        client = self.person(Role.CLIENT, 'Imran Das')
        api = self.as_(client, aal='aal1')
        for path in ('/api/leads', '/api/work/home', '/api/tickets', '/api/chat/channels', '/api/owner/dashboard', '/api/hr/employees',
                     '/api/compliance/warnings', '/api/audit', '/api/cases', '/api/admin/roles', '/api/hr/me/attendance', '/api/hr/leave'):
            self.assertEqual(api.get(path).status_code, 403, path)
        self.assertEqual(api.get('/api/me').status_code, 200)
