import re
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Profile, Role

from . import codes
from .models import AuthEvent, EmailCode

CLIENT_ID = 'test-client.apps.googleusercontent.com'
GOOGLE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def google_token(email, sub='google-sub-1', key=GOOGLE_KEY, **overrides):
    now = int(time.time())
    claims = {'iss': 'https://accounts.google.com', 'aud': CLIENT_ID, 'sub': sub, 'email': email,
              'email_verified': True, 'iat': now, 'exp': now + 3600, 'name': 'Test'}
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm='RS256', headers={'kid': 'g1'})


@override_settings(GOOGLE_CLIENT_ID=CLIENT_ID)
class GoogleTestCase(TestCase):
    """An invited Owner and a test Google signing key in place of Google's."""

    def setUp(self):
        keys = mock.Mock()
        keys.get_signing_key_from_jwt.return_value = SimpleNamespace(key=GOOGLE_KEY.public_key())
        patcher = mock.patch('signin.google.google_keys', return_value=keys)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = APIClient()
        self.owner = Profile.objects.create(email='sudeep@crawlerstechnologies.com', full_name='Sudeep',
                                            role=Role.OWNER, status=Profile.Status.INVITED)

    def sign_in(self, token):
        return self.client.post('/api/auth/google', {'credential': token}, format='json')

    def kinds(self):
        return list(AuthEvent.objects.order_by('id').values_list('kind', flat=True))


class GoogleSignInTests(GoogleTestCase):
    def test_staff_get_a_code_by_email_and_no_login_token(self):
        r = self.sign_in(google_token('Sudeep@CrawlersTechnologies.com'))
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body['status'], body['email'], body['expires_in']),
                         ('otp_required', 's••••p@crawlerstechnologies.com', 600))
        self.assertFalse({'token', 'access', 'access_token'} & set(body), 'no login token before the code')
        self.assertEqual(len(mail.outbox), 1)
        code = re.search(r'\b(\d{6})\b', mail.outbox[0].body).group(1)
        record = EmailCode.objects.get(pk=body['challenge_id'])
        self.assertNotIn(code, record.code_hash, 'only a hash is stored')
        self.assertEqual(record.code_hash, codes.hash_code(record.id, code))
        self.assertAlmostEqual((record.expires_at - timezone.now()).total_seconds(), 600, delta=5)
        self.assertEqual(self.kinds(), ['google_ok', 'otp_sent'])

    def test_tokens_we_cannot_trust_are_refused(self):
        now = int(time.time())
        bad = [
            google_token(self.owner.email, key=OTHER_KEY),                   # not signed by Google's key
            google_token(self.owner.email, aud='someone-else'),              # for another app
            google_token(self.owner.email, iss='https://evil.example'),      # not Google
            google_token(self.owner.email, exp=now - 120, iat=now - 3700),   # expired
            google_token(self.owner.email, email_verified=False),            # email not verified
            'not-a-token',
        ]
        for token in bad:
            self.assertEqual(self.sign_in(token).status_code, 401)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(set(self.kinds()), {'google_rejected'})

    def test_people_not_allowed_all_get_the_same_answer(self):
        Profile.objects.create(email='gone@x.com', full_name='Gone', role=Role.CALLER, status=Profile.Status.DEACTIVATED)
        Profile.objects.create(email='client@x.com', full_name='Client', role=Role.CLIENT)
        answers = {self.sign_in(google_token(e)).json()['detail']
                   for e in ['stranger@x.com', 'gone@x.com', 'client@x.com']}
        self.assertEqual(len(answers), 1)
        self.assertIn('isn’t on the Taxpolis team list', answers.pop())
        self.assertEqual(len(mail.outbox), 0)

    def test_once_linked_only_that_google_account_works(self):
        self.owner.google_sub = 'the-real-one'
        self.owner.save()
        self.assertEqual(self.sign_in(google_token(self.owner.email, sub='someone-else')).status_code, 403)
        self.assertEqual(self.sign_in(google_token(self.owner.email, sub='the-real-one')).status_code, 200)

    def test_one_code_a_minute(self):
        self.sign_in(google_token(self.owner.email))
        r = self.sign_in(google_token(self.owner.email))
        self.assertEqual(r.status_code, 429)
        self.assertGreater(r.json()['retry_after'], 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('rate_limited', self.kinds())

    def test_five_codes_an_hour(self):
        for minutes in [50, 40, 30, 20, 10]:
            AuthEvent.objects.create(kind='otp_sent', email=self.owner.email)
            AuthEvent.objects.filter(pk=AuthEvent.objects.latest('id').pk).update(
                at=timezone.now() - timedelta(minutes=minutes))
        r = self.sign_in(google_token(self.owner.email))
        self.assertEqual(r.status_code, 429)
        self.assertIn('last hour', r.json()['detail'])

    def test_no_new_code_for_15_minutes_after_a_lock(self):
        EmailCode.objects.create(profile=self.owner, google_sub='x', code_hash='x',
                                 expires_at=timezone.now(), locked_at=timezone.now() - timedelta(minutes=5))
        r = self.sign_in(google_token(self.owner.email))
        self.assertEqual(r.status_code, 429)
        self.assertAlmostEqual(r.json()['retry_after'], 600, delta=5)

    def test_a_new_code_replaces_the_old_one(self):
        first = self.sign_in(google_token(self.owner.email)).json()['challenge_id']
        AuthEvent.objects.filter(kind='otp_sent').update(at=timezone.now() - timedelta(minutes=2))
        second = self.sign_in(google_token(self.owner.email)).json()['challenge_id']
        self.assertTrue(EmailCode.objects.get(pk=first).replaced)
        self.assertFalse(EmailCode.objects.get(pk=second).replaced)


class CodeHelperTests(TestCase):
    def test_codes_are_six_digits(self):
        for _ in range(200):
            self.assertRegex(codes.make_code(), r'^\d{6}$')

    def test_hash_depends_on_the_code_id(self):
        a, b = uuid.uuid4(), uuid.uuid4()
        self.assertNotEqual(codes.hash_code(a, '123456'), codes.hash_code(b, '123456'))

    def test_masked_email(self):
        self.assertEqual(codes.mask_email('sudeep@example.com'), 's••••p@example.com')
        self.assertEqual(codes.mask_email('ab@example.com'), 'a•b@example.com')
