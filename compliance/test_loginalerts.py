from datetime import timedelta

from django.core import mail
from django.utils import timezone

from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase
from signin import log
from signin.models import AuthEvent

from . import loginalerts
from .models import LoginAlert, LoginAlertSettings
from .test_signins import ANDROID, WIN

RECIPIENT = {'name': 'Owner', 'email': 'owner.alerts@example.com', 'phone': '+91 98450 11223', 'on': True}


class LoginAlertTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.put({'recipients': [RECIPIENT]})
        mail.outbox.clear()

    def put(self, over=None, who=None):
        body = {'on': True, 'mode': 'sus', 'fail_n': 3, 'rules': {k: k != 'odd' for k in loginalerts.KEYS}, 'recipients': [RECIPIENT], **(over or {})}
        return self.as_(who or self.owner).put('/api/admin/login-alerts', body, format='json')

    def sign_in(self, ip='103.1.1.1', ua=WIN, ago=0, who=None):
        who = who or self.anita
        e = AuthEvent.objects.create(kind='signed_in', email=who.email, profile=who, ip=ip, user_agent=ua)
        AuthEvent.objects.filter(pk=e.pk).update(at=timezone.now() - timedelta(minutes=ago))
        e.refresh_from_db()
        return loginalerts.check(e)

    def test_first_sign_in_is_quiet_and_a_new_device_and_address_alerts(self):
        self.assertIsNone(self.sign_in(ago=600))
        a = self.sign_in(ip='49.36.1.1', ua=ANDROID)
        self.assertEqual(a.kind, 'sus')
        self.assertIn('New device', a.flags)
        self.assertIn('New network address', a.flags)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['owner.alerts@example.com'])
        self.assertIn('WhatsApp to 1 waiting for a provider', a.status)

    def test_odd_hours_flags_only_between_4_and_8_india_time_whatever_the_clock_is_now(self):
        from datetime import datetime, timezone as tz
        self.put({'rules': {k: k == 'odd' for k in loginalerts.KEYS}})
        self.sign_in(ago=600)
        for hour, expect in ((5, True), (12, False)):
            e = AuthEvent.objects.create(kind='signed_in', email=self.anita.email, profile=self.anita, ip='103.1.1.1', user_agent=WIN)
            # 05:00 / 12:00 India time (UTC+5:30) on a fixed day, so the test does not depend on when it runs
            AuthEvent.objects.filter(pk=e.pk).update(at=datetime(2026, 3, 3, hour, 0, tzinfo=tz.utc) - timedelta(hours=5, minutes=30))
            e.refresh_from_db()
            a = loginalerts.check(e)
            self.assertEqual(bool(a and any('Odd hours' in f for f in a.flags)), expect, hour)

    def test_same_device_and_address_is_not_suspicious(self):
        self.sign_in(ago=600)
        self.assertIsNone(self.sign_in())

    def test_two_places_at_once(self):
        self.put({'rules': {'ip': False, 'device': False, 'conc': True, 'fail': True, 'odd': False}})
        self.sign_in(ago=10)
        a = self.sign_in(ip='5.5.5.5', ua=ANDROID)
        self.assertEqual(a.flags, ['Two places at once'])

    def test_rules_can_be_switched_off(self):
        self.put({'rules': {k: False for k in loginalerts.KEYS}})
        self.sign_in(ago=600)
        self.assertIsNone(self.sign_in(ip='49.36.1.1', ua=ANDROID))

    def test_every_sign_in_mode_sends_for_quiet_ones_too(self):
        self.put({'mode': 'all'})
        a = self.sign_in(ago=600)
        self.assertEqual((a.kind, a.flags), ('info', []))

    def test_failed_attempts_alert_once_at_the_limit(self):
        for i in range(5):
            e = log.log_event(None, 'otp_wrong', email=self.anita.email)
        self.assertEqual(LoginAlert.objects.filter(kind='sus').count(), 1)
        self.assertIn('3 failed attempts in 30 min', LoginAlert.objects.get().flags[0])

    def test_alerts_off_or_no_recipients_send_nothing(self):
        self.sign_in(ago=600)
        self.put({'on': False})
        self.assertIsNone(self.sign_in(ip='49.36.1.1', ua=ANDROID))
        self.put({'recipients': [{**RECIPIENT, 'on': False}]})
        self.assertIsNone(self.sign_in(ip='49.36.2.2', ua=ANDROID))
        self.assertEqual(mail.outbox, [])

    def test_a_broken_alert_never_stops_a_sign_in(self):
        LoginAlertSettings.objects.update(recipients='nonsense')
        e = log.log_event(None, 'signed_in', email=self.anita.email, profile=self.anita)
        self.assertEqual(e.kind, 'signed_in')

    def test_settings_are_owner_only_checked_and_audited(self):
        self.assertEqual(self.as_(self.compliance).get('/api/admin/login-alerts').status_code, 403)
        self.assertEqual(self.put(who=self.anita).status_code, 403)
        for bad in ({'mode': 'x'}, {'fail_n': 4}, {'recipients': [{'name': '', 'email': 'a@b.co'}]}, {'recipients': [{'name': 'A'}]},
                    {'recipients': [{'name': 'A', 'email': 'nope'}]}, {'recipients': [{'name': 'A', 'phone': 'abc'}]}):
            self.assertEqual(self.put(bad).status_code, 400, bad)
        self.assertTrue(AuditEntry.objects.filter(action='compliance.login_alerts').exists())
        d = self.as_(self.owner).get('/api/admin/login-alerts').json()
        self.assertEqual(d['settings']['recipients'][0]['email'], 'owner.alerts@example.com')

    def test_test_message_is_sent_and_logged(self):
        r = self.as_(self.owner).post('/api/admin/login-alerts/test', {}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()['kind'], 'test')
        self.assertIn('TEST MESSAGE', mail.outbox[0].body)
        self.put({'recipients': [{**RECIPIENT, 'on': False}]})
        self.assertEqual(self.as_(self.owner).post('/api/admin/login-alerts/test', {}, format='json').status_code, 400)

    def test_sign_in_monitor_shows_recent_alerts_to_compliance(self):
        self.sign_in(ago=600)
        self.sign_in(ip='49.36.1.1', ua=ANDROID)
        d = self.as_(self.compliance).get('/api/compliance/signins').json()['alerts']
        self.assertEqual(len(d['rows']), 1)
        self.assertEqual(d['to'], ['Owner'])
        self.assertNotIn('recipients', d)
