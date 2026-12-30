import base64
import re
from datetime import timedelta

import jwt
from django.conf import settings
from django.core import mail
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from accounts.models import Profile, Role
from audit.models import AuditEntry

from . import totp
from .models import AuthEvent, RecoveryCode, SecuritySetting, TotpDevice
from .test_google import CLIENT_ID, GoogleTestCase, google_token

# RFC 6238's test secret is the ASCII text 12345678901234567890
RFC_SECRET = base64.b32encode(b'12345678901234567890').decode().rstrip('=')


class TotpMathTests(GoogleTestCase):
    def test_matches_the_published_rfc_6238_values(self):
        self.assertEqual(totp.code_at(RFC_SECRET, 59 // 30), '287082')
        self.assertEqual(totp.code_at(RFC_SECRET, 1111111109 // 30), '081804')
        self.assertEqual(totp.code_at(RFC_SECRET, 2000000000 // 30), '279037')

    def test_accepts_clock_drift_but_not_older_and_never_twice(self):
        now = 1111111109
        step = now // 30
        self.assertEqual(totp.match(RFC_SECRET, '081804', 0, now=now), step)
        self.assertEqual(totp.match(RFC_SECRET, totp.code_at(RFC_SECRET, step - 1), 0, now=now), step - 1)  # 30 seconds late
        self.assertIsNone(totp.match(RFC_SECRET, totp.code_at(RFC_SECRET, step - 2), 0, now=now))  # a minute late
        self.assertIsNone(totp.match(RFC_SECRET, '081804', step, now=now))  # already used
        for bad in ('', 'abcdef', '12345', '1234567', None):
            self.assertIsNone(totp.match(RFC_SECRET, bad, 0, now=now))
        self.assertEqual(totp.match(RFC_SECRET, '081 804', 0, now=now), step)  # apps show it with a space

    def test_the_setup_uri_works_with_authenticator_apps(self):
        uri = totp.uri('a@b.com', 'ABCD')
        self.assertTrue(uri.startswith('otpauth://totp/Taxpolis%3Aa%40b.com?secret=ABCD&issuer=Taxpolis'))
        self.assertEqual(totp.spaced('ABCDEFGHIJ'), 'ABCD EFGH IJ')


@override_settings(GOOGLE_CLIENT_ID=CLIENT_ID)
class TotpSignInTests(GoogleTestCase):
    def email_step(self):
        """Google sign-in and the emailed code: returns the answer of the verify-otp call."""
        cid = self.sign_in(google_token(self.owner.email, sub='google-sub-1')).json()['challenge_id']
        code = re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)
        return self.client.post('/api/auth/verify-otp/', {'challenge_id': cid, 'code': code}, format='json')

    def enrol(self):
        d = totp.start_setup(self.owner)
        self.codes = totp.confirm_setup(self.owner, totp.code_at(d.secret, int(timezone.now().timestamp() // 30)))
        TotpDevice.objects.filter(profile=self.owner).update(last_step=0)
        return TotpDevice.objects.get(profile=self.owner)

    def now_code(self, device, offset=0):
        return totp.code_at(device.secret, int(timezone.now().timestamp() // 30) + offset)

    def second(self, challenge, code):
        return self.client.post('/api/auth/totp/verify', {'challenge': challenge, 'code': code}, format='json')

    def test_without_an_app_sign_in_is_unchanged(self):
        r = self.email_step().json()
        self.assertIn('token', r)

    def test_with_an_app_the_email_code_alone_gives_no_token(self):
        device = self.enrol()
        r = self.email_step().json()
        self.assertEqual(r['status'], 'totp_required')
        self.assertNotIn('token', r)
        ok = self.second(r['challenge'], self.now_code(device)).json()
        claims = jwt.decode(ok['token'], options={'verify_signature': False})
        self.assertEqual((claims['aal'], claims['amr']), ('aal2', ['google', 'email_otp', 'totp']))
        self.assertEqual(self.kinds()[-2:], ['totp_ok', 'signed_in'])

    def test_a_code_cannot_be_used_twice_and_a_wrong_one_is_refused(self):
        device = self.enrol()
        ch = self.email_step().json()['challenge']
        code = self.now_code(device)
        self.assertEqual(self.second(ch, code).status_code, 200)
        self.assertEqual(self.second(ch, code).status_code, 400)  # replay
        self.assertEqual(self.second(ch, '000000' if code != '000000' else '111111').status_code, 400)

    def test_five_wrong_codes_lock_even_the_right_code(self):
        device = self.enrol()
        ch = self.email_step().json()['challenge']
        for _ in range(5):
            self.assertEqual(self.second(ch, '000000').status_code, 400)
        r = self.second(ch, self.now_code(device))
        self.assertEqual(r.status_code, 429)
        self.assertTrue(AuditEntry.objects.filter(action='login.totp.locked').exists())

    def test_a_recovery_code_works_once_and_is_flagged(self):
        self.enrol()
        ch = self.email_step().json()['challenge']
        code = self.codes[0]
        self.assertEqual(self.second(ch, code.lower()).status_code, 200)  # case does not matter
        self.assertEqual(self.second(ch, code).status_code, 400)
        self.assertEqual(totp.recovery_left(self.owner), 9)
        self.assertTrue(AuditEntry.objects.filter(action='login.recovery', result='alert').exists())

    def test_the_challenge_is_checked(self):
        device = self.enrol()
        self.assertEqual(self.second('not-a-token', self.now_code(device)).status_code, 400)
        forged = jwt.encode({'iss': 'taxpolis', 'aud': totp.AUDIENCE, 'sub': str(self.owner.id), 'stage': 'verify', 'exp': 9999999999}, 'wrong-key-wrong-key-wrong-key-12345', algorithm='HS256')
        self.assertEqual(self.second(forged, self.now_code(device)).status_code, 400)
        setup_pass = totp.make_challenge(self.owner, 'setup')
        self.assertEqual(self.second(setup_pass, self.now_code(device)).status_code, 400)  # a setup pass can't sign in
        expired = jwt.encode({'iss': 'taxpolis', 'aud': totp.AUDIENCE, 'sub': str(self.owner.id), 'stage': 'verify', 'exp': 1000000000}, settings.AUTH_TOKEN_SIGNING_KEY, algorithm='HS256')
        self.assertEqual(self.second(expired, self.now_code(device)).status_code, 400)

    def test_when_required_a_staff_member_without_an_app_must_set_one_up_first(self):
        SecuritySetting.objects.update_or_create(pk=1, defaults={'require_totp': True})
        r = self.email_step().json()
        self.assertEqual(r['status'], 'totp_setup_required')
        self.assertNotIn('token', r)
        s = self.client.post('/api/auth/totp/setup', {'challenge': r['challenge']}, format='json').json()
        self.assertIn('otpauth://totp/', s['uri'])
        secret = s['secret'].replace(' ', '')
        bad = self.client.post('/api/auth/totp/confirm', {'challenge': r['challenge'], 'code': '000000'}, format='json')
        self.assertEqual(bad.status_code, 400)
        code = totp.code_at(secret, int(timezone.now().timestamp() // 30))
        ok = self.client.post('/api/auth/totp/confirm', {'challenge': r['challenge'], 'code': code}, format='json').json()
        self.assertIn('token', ok)
        self.assertEqual(len(ok['recovery_codes']), 10)
        self.assertTrue(AuditEntry.objects.filter(action='login.totp.on').exists())
        # the next sign-in now asks for the app
        self.assertEqual(self.email_step_again()['status'], 'totp_required')

    def email_step_again(self):
        AuthEvent.objects.filter(kind__in=['otp_sent', 'otp_resent']).update(at=timezone.now() - timedelta(minutes=5))
        return self.email_step().json()

    def test_secrets_are_encrypted_and_recovery_codes_are_hashed(self):
        device = self.enrol()
        with connection.cursor() as c:
            c.execute('select secret from signin_totpdevice')
            self.assertNotIn(device.secret, c.fetchone()[0])
        hashes = ' '.join(RecoveryCode.objects.values_list('code_hash', flat=True))
        self.assertFalse(any(code.replace('-', '') in hashes for code in self.codes))


class TotpInAppTests(GoogleTestCase):
    def setUp(self):
        super().setUp()
        self.api = self.as_(self.owner)

    def as_(self, profile):
        from rest_framework.test import APIClient
        from .tokens import issue_token
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION='Bearer ' + issue_token(profile)[0])
        return c

    def code(self, device):
        return totp.code_at(device.secret, int(timezone.now().timestamp() // 30))

    def test_set_up_from_inside_the_app_then_back_up_and_turn_off(self):
        self.assertFalse(self.api.get('/api/me/security').json()['enabled'])
        s = self.api.post('/api/me/security/setup').json()
        self.assertEqual(self.api.post('/api/me/security/confirm', {'code': '000000'}, format='json').status_code, 400)
        code = totp.code_at(s['secret'].replace(' ', ''), int(timezone.now().timestamp() // 30))
        r = self.api.post('/api/me/security/confirm', {'code': code}, format='json')
        self.assertEqual((r.status_code, len(r.json()['recovery_codes'])), (200, 10))
        self.assertEqual(self.api.get('/api/me/security').json()['recovery_left'], 10)
        self.assertEqual(self.api.post('/api/me/security/setup').status_code, 400)  # already on
        device = TotpDevice.objects.get()
        TotpDevice.objects.update(last_step=0)
        r = self.api.post('/api/me/security/recovery-codes', {'code': self.code(device)}, format='json')
        self.assertEqual(len(r.json()['recovery_codes']), 10)
        self.assertEqual(self.api.delete('/api/me/security', {'code': '000000'}, format='json').status_code, 400)
        TotpDevice.objects.update(last_step=0)
        self.assertEqual(self.api.delete('/api/me/security', {'code': self.code(device)}, format='json').status_code, 204)
        self.assertFalse(TotpDevice.objects.exists())
        self.assertEqual(RecoveryCode.objects.count(), 0)

    def test_the_owner_can_require_it_and_then_nobody_can_turn_it_off(self):
        self.assertEqual(self.api.put('/api/admin/security', {'require_totp': 'yes'}, format='json').status_code, 400)
        r = self.api.put('/api/admin/security', {'require_totp': True}, format='json').json()
        self.assertTrue(r['require_totp'])
        self.assertTrue(AuditEntry.objects.filter(action='security.totp.policy').exists())
        d = totp.start_setup(self.owner)
        totp.confirm_setup(self.owner, totp.code_at(d.secret, int(timezone.now().timestamp() // 30)))
        TotpDevice.objects.update(last_step=0)
        self.assertEqual(self.api.delete('/api/me/security', {'code': self.code(TotpDevice.objects.get())}, format='json').status_code, 400)

    def test_only_the_owner_can_change_policy_or_reset_someone(self):
        agent = Profile.objects.create(email='agent@x.com', full_name='Agent A', role=Role.CALLER, status='active')
        d = totp.start_setup(agent)
        totp.confirm_setup(agent, totp.code_at(d.secret, int(timezone.now().timestamp() // 30)))
        other = self.as_(agent)
        self.assertEqual(other.put('/api/admin/security', {'require_totp': True}, format='json').status_code, 403)
        self.assertEqual(other.post(f'/api/staff/{self.owner.id}/reset-totp').status_code, 403)
        self.assertEqual(self.api.post(f'/api/staff/{agent.id}/reset-totp').status_code, 204)
        self.assertFalse(TotpDevice.objects.filter(profile=agent).exists())
        self.assertTrue(AuditEntry.objects.filter(action='login.totp.reset', result='alert').exists())
        self.assertEqual(self.api.post(f'/api/staff/{self.owner.id}/reset-totp').status_code, 400)  # not your own
        staff = {p['id']: p for p in self.api.get('/api/staff').json()['staff']}
        self.assertFalse(staff[agent.id]['authenticator'])

    def test_clients_cannot_reach_any_of_it(self):
        client = Profile.objects.create(email='c@x.com', full_name='Client C', role=Role.CLIENT, status='active')
        c = self.as_(client)
        for method, path in (('get', '/api/me/security'), ('post', '/api/me/security/setup'), ('get', '/api/admin/security')):
            self.assertEqual(getattr(c, method)(path).status_code, 403, path)


@override_settings(GOOGLE_CLIENT_ID=CLIENT_ID)
class AdminManagedTotpTests(GoogleTestCase):
    """Client, 30 Dec 2026: staff have no phones at the office, so the Owner sets up their authenticator; they only sign in."""

    def setUp(self):
        super().setUp()
        self.agent = Profile.objects.create(email='anita@x.com', full_name='Anita', role=Role.CALLER, status=Profile.Status.INVITED)
        self.owner.status = 'active'
        self.owner.save()
        self.boss = self.api(self.owner)
        self.me = None

    def api(self, profile):
        from rest_framework.test import APIClient
        from .tokens import issue_token
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION='Bearer ' + issue_token(profile)[0])
        return c

    def agent_email_step(self):
        AuthEvent.objects.filter(kind__in=['otp_sent', 'otp_resent']).update(at=timezone.now() - timedelta(minutes=5))
        cid = self.sign_in(google_token(self.agent.email, sub='google-sub-anita')).json()['challenge_id']
        code = re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)
        return self.client.post('/api/auth/verify-otp/', {'challenge_id': cid, 'code': code}, format='json')

    def now(self, secret, offset=0):
        return totp.code_at(secret.replace(' ', ''), int(timezone.now().timestamp() // 30) + offset)

    def test_staff_cannot_set_up_or_change_their_own(self):
        a = self.api(self.agent)
        self.assertTrue(a.get('/api/me/security').json()['managed'])
        self.assertFalse(self.boss.get('/api/me/security').json()['managed'])
        for call in (a.post('/api/me/security/setup'), a.post('/api/me/security/confirm', {'code': '123456'}, format='json'),
                     a.post('/api/me/security/recovery-codes', {'code': '123456'}, format='json'),
                     a.delete('/api/me/security', {'code': '123456'}, format='json')):
            self.assertEqual(call.status_code, 403)
        self.assertFalse(TotpDevice.objects.exists())
        # nor another person's, through the Owner's door
        self.assertEqual(a.post(f'/api/staff/{self.owner.id}/totp/setup').status_code, 403)

    def test_required_but_not_set_up_stops_sign_in_with_a_clear_message(self):
        SecuritySetting.objects.update_or_create(pk=1, defaults={'require_totp': True})
        r = self.agent_email_step()
        self.assertEqual(r.status_code, 403)
        self.assertIn('Ask the Admin', r.json()['detail'])
        self.assertNotIn('token', r.json())

    def test_the_owner_sets_it_up_on_their_phone_then_the_agent_signs_in_with_that_code(self):
        SecuritySetting.objects.update_or_create(pk=1, defaults={'require_totp': True})
        self.assertEqual(self.boss.post(f'/api/staff/{self.owner.id}/totp/setup').status_code, 400)  # your own: from Security
        s = self.boss.post(f'/api/staff/{self.agent.id}/totp/setup').json()
        self.assertIn('anita%40x.com', s['uri'])
        self.assertEqual(self.boss.post(f'/api/staff/{self.agent.id}/totp/confirm', {'code': '000000'}, format='json').status_code, 400)
        r = self.boss.post(f'/api/staff/{self.agent.id}/totp/confirm', {'code': self.now(s['secret'], -1)}, format='json')
        self.assertEqual((r.status_code, len(r.json()['recovery_codes'])), (200, 10))
        self.assertTrue(AuditEntry.objects.filter(action='login.totp.setup').exists())
        self.assertEqual(self.boss.post(f'/api/staff/{self.agent.id}/totp/setup').status_code, 400)  # already on: reset first
        staff = {p['id']: p for p in self.boss.get('/api/staff').json()['staff']}
        self.assertTrue(staff[self.agent.id]['authenticator'])
        step = self.agent_email_step().json()
        self.assertEqual((step['status'], step['managed']), ('totp_required', True))
        ok = self.client.post('/api/auth/totp/verify', {'challenge': step['challenge'], 'code': self.now(s['secret'])}, format='json')
        self.assertIn('token', ok.json())
        # and the sign-in screen's own setup door stays shut for staff
        self.assertEqual(self.client.post('/api/auth/totp/setup', {'challenge': totp.make_challenge(self.agent, 'setup')}, format='json').status_code, 403)
