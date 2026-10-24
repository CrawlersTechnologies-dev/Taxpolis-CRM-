from io import StringIO

from django.contrib.admin.sites import site
from django.core import mail
from django.core.management import call_command
from django.test import RequestFactory, TestCase, override_settings

from .checks import signing_key_check
from .log import log_event
from .models import AuthEvent


class SignInLogTests(TestCase):
    def test_log_keeps_who_what_and_where(self):
        request = RequestFactory().post('/x', REMOTE_ADDR='203.0.113.7', HTTP_USER_AGENT='Chrome on Windows')
        event = log_event(request, AuthEvent.Kind.OTP_WRONG, email=' Sudeep@Example.com ', detail='2 tries left')
        self.assertEqual((event.kind, event.email, event.ip, event.user_agent, event.detail),
                         ('otp_wrong', 'sudeep@example.com', '203.0.113.7', 'Chrome on Windows', '2 tries left'))

    def test_long_details_are_cut_not_refused(self):
        request = RequestFactory().get('/x', HTTP_USER_AGENT='x' * 999)
        event = log_event(request, AuthEvent.Kind.GOOGLE_REJECTED, detail='y' * 999)
        self.assertEqual((len(event.detail), len(event.user_agent)), (300, 300))

    def test_nobody_can_edit_the_log_in_the_admin(self):
        admin = site._registry[AuthEvent]
        self.assertFalse(admin.has_add_permission(None))
        self.assertFalse(admin.has_change_permission(None))
        self.assertFalse(admin.has_delete_permission(None))


class EmailTests(TestCase):
    def test_test_email_command_sends_one_email(self):
        out = StringIO()
        call_command('send_test_email', 'someone@example.com', stdout=out)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['someone@example.com'])
        self.assertIn('Sent to someone@example.com', out.getvalue())


class SigningKeyCheckTests(TestCase):
    def test_this_machine_has_a_strong_key(self):
        self.assertEqual(signing_key_check(), [])

    @override_settings(AUTH_TOKEN_SIGNING_KEY='short')
    def test_a_short_or_missing_key_stops_django(self):
        self.assertEqual(signing_key_check()[0].id, 'signin.E001')
