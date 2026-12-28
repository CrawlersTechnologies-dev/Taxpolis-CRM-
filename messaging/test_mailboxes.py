"""My email: each staff member can connect their own email, and emails they send to clients then come from that address."""
from email.header import decode_header, make_header
from unittest import mock

from django.core import mail
from django.core.mail import get_connection

from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase
from securedata import crypto

from . import mailboxes
from .conversations import deliver_email
from .models import AgentMailbox

LOCMEM = lambda *a, **k: get_connection('django.core.mail.backends.locmem.EmailBackend')  # noqa: E731


class MailboxTests(LeadApiTestCase):
    url = '/api/me/email'

    def connect(self, who=None, **extra):
        body = {'provider': 'gmail', 'email': 'jay@gmail.com', 'name': 'Jay · Taxpolis', 'password': 'abcd efgh ijkl mnop', **extra}
        return self.as_(who or self.anita).put(self.url, body, format='json')

    @mock.patch.object(mailboxes, 'check_sign_in')
    def test_connecting_checks_the_sign_in_and_stores_the_password_encrypted(self, checked):
        r = self.connect()
        self.assertEqual(r.status_code, 200, r.content)
        checked.assert_called_once_with('smtp.gmail.com', 587, 'tls', 'jay@gmail.com', 'abcdefghijklmnop')
        box = AgentMailbox.objects.get(profile=self.anita)
        self.assertTrue(crypto.is_encrypted(box.password))
        self.assertEqual(crypto.decrypt(box.password), 'abcdefghijklmnop')
        self.assertNotIn('password', r.json()['mailbox'])
        self.assertNotIn('abcd', r.content.decode())
        self.assertTrue(AuditEntry.objects.filter(action='mailbox.connect').exists())

    @mock.patch.object(mailboxes, 'check_sign_in', side_effect=mailboxes.MailboxProblem('The email account did not accept the sign-in.'))
    def test_a_refused_sign_in_saves_nothing(self, _checked):
        r = self.connect()
        self.assertEqual(r.status_code, 400)
        self.assertIn('did not accept', r.json()['detail'])
        self.assertFalse(AgentMailbox.objects.exists())

    @mock.patch.object(mailboxes, 'check_sign_in')
    def test_each_person_has_their_own_and_can_disconnect(self, _checked):
        self.connect()
        self.connect(who=self.dev, email='dev@outlook.com', provider='outlook')
        self.assertEqual(AgentMailbox.objects.count(), 2)
        self.assertEqual(self.as_(self.anita).get(self.url).json()['mailbox']['email'], 'jay@gmail.com')
        self.assertEqual(self.as_(self.anita).delete(self.url).status_code, 200)
        self.assertFalse(AgentMailbox.objects.filter(profile=self.anita).exists())
        self.assertTrue(AgentMailbox.objects.filter(profile=self.dev).exists())

    @mock.patch.object(mailboxes, 'check_sign_in')
    @mock.patch.object(mailboxes, '_connection', side_effect=LOCMEM)
    def test_client_emails_come_from_the_agents_own_address(self, _conn, _checked):
        self.connect()
        deliver_email(self.lead_a, 'Hello', 'Hi Imran', sender=self.anita)
        self.assertEqual(str(make_header(decode_header(mail.outbox[-1].from_email))), 'Jay · Taxpolis <jay@gmail.com>')  # the name is encoded for the email header; mail apps show it decoded
        self.assertEqual(mail.outbox[-1].to, ['imran@x.com'])

    def test_without_a_connected_email_it_goes_from_the_company_account(self):
        from django.conf import settings
        deliver_email(self.lead_a, 'Hello', 'Hi Imran', sender=self.anita)
        self.assertEqual(mail.outbox[-1].from_email, settings.DEFAULT_FROM_EMAIL)
