"""Staff email: the Owner connects each staff member's email, and emails they send to clients then come from that address."""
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

    def staff_url(self, who):
        return f'/api/admin/staff/{who.pk}/email'

    def connect(self, who=None, **extra):
        body = {'provider': 'gmail', 'email': 'jay@gmail.com', 'name': 'Jay · Taxpolis', 'password': 'abcd efgh ijkl mnop', **extra}
        return self.as_(self.owner).put(self.staff_url(who or self.anita), body, format='json')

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
    def test_the_owner_sets_the_address_and_the_agent_only_adds_the_app_password(self, checked):
        body = {'provider': 'gmail', 'email': 'mine@gmail.com', 'password': 'abcd efgh ijkl mnop'}
        r = self.as_(self.anita).put(self.url, body, format='json')
        self.assertEqual(r.status_code, 400)  # no address set by the Owner yet
        self.assertFalse(AgentMailbox.objects.exists())
        r = self.as_(self.owner).put(self.staff_url(self.anita), {'provider': 'gmail', 'email': 'jay@gmail.com', 'name': 'Jay'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(r.json()['mailbox']['connected'])  # address only, waiting for the agent's password
        checked.assert_not_called()
        r = self.as_(self.anita).put(self.url, {'email': 'other@evil.com', 'password': 'abcd efgh ijkl mnop'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        box = AgentMailbox.objects.get(profile=self.anita)
        self.assertEqual((box.email, box.name, bool(box.verified_at)), ('jay@gmail.com', 'Jay', True))  # the address stayed as the Owner set it
        checked.assert_called_once_with('smtp.gmail.com', 587, 'tls', 'jay@gmail.com', 'abcdefghijklmnop')
        self.assertEqual(self.as_(self.anita).get(self.staff_url(self.dev)).status_code, 403)
        self.assertFalse(self.as_(self.anita).get(self.url).json()['can_change'])

    @mock.patch.object(mailboxes, 'check_sign_in')
    def test_each_person_has_their_own_and_only_the_owner_can_disconnect(self, _checked):
        self.connect()
        self.connect(who=self.dev, email='dev@outlook.com', provider='outlook')
        self.assertEqual(AgentMailbox.objects.count(), 2)
        self.assertEqual(self.as_(self.anita).get(self.url).json()['mailbox']['email'], 'jay@gmail.com')  # they can see it
        self.assertEqual(self.as_(self.anita).delete(self.url).status_code, 403)  # but not remove it
        self.assertEqual(self.as_(self.owner).delete(self.staff_url(self.anita)).status_code, 200)
        self.assertFalse(AgentMailbox.objects.filter(profile=self.anita).exists())
        self.assertTrue(AgentMailbox.objects.filter(profile=self.dev).exists())

    @mock.patch.object(mailboxes, 'check_sign_in')
    @mock.patch.object(mailboxes, '_connection', side_effect=LOCMEM)
    def test_client_emails_come_from_the_agents_own_address(self, _conn, _checked):
        self.connect()
        deliver_email(self.lead_a, 'Hello', 'Hi Imran', sender=self.anita)
        self.assertEqual(str(make_header(decode_header(mail.outbox[-1].from_email))), 'Jay · Taxpolis <jay@gmail.com>')  # the name is encoded for the email header; mail apps show it decoded
        self.assertEqual(mail.outbox[-1].to, ['imran@x.com'])

    def test_without_a_connected_email_nothing_goes_from_the_no_reply_address(self):
        # Client's rule (2 Jan 2027): only codes go from no-reply; a staff member's email to a client goes from their own address or not at all.
        with self.assertRaises(mailboxes.MailboxProblem) as no:
            deliver_email(self.lead_a, 'Hello', 'Hi Imran', sender=self.anita)
        self.assertIn('Ask the Admin', str(no.exception))
        self.assertEqual(len(mail.outbox), 0)

    def test_automatic_notices_fall_back_to_no_reply_with_replies_to_support(self):
        from django.conf import settings
        from django.test import override_settings
        from messaging import mailer
        with override_settings(DEFAULT_FROM_EMAIL='Taxpolis <no-reply@taxpolis.com>', EMAIL_REPLY_TO='support@taxpolis.com'):
            mailer.notice_mail('Your return is filed', 'Hi', ['imran@x.com'], sender=self.anita)
        m = mail.outbox[-1]
        self.assertEqual((m.from_email, m.reply_to), ('Taxpolis <no-reply@taxpolis.com>', ['support@taxpolis.com']))
