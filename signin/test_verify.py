import re
from datetime import timedelta
from unittest import mock

import jwt
from django.conf import settings
from django.core import mail
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import Profile, Role

from .models import AuthEvent, EmailCode
from .test_google import CLIENT_ID, GoogleTestCase, google_token
from .tokens import issue_token


@override_settings(GOOGLE_CLIENT_ID=CLIENT_ID)
class VerifyCodeTests(GoogleTestCase):
    def start(self, sub='google-sub-1'):
        """Google sign-in; returns (code id, the emailed code)."""
        body = self.sign_in(google_token(self.owner.email, sub=sub)).json()
        code = re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)
        return body['challenge_id'], code

    def verify(self, challenge_id, code):
        return self.client.post('/api/auth/verify-otp/', {'challenge_id': challenge_id, 'code': code}, format='json')

    def wrong(self, code):
        return '000000' if code != '000000' else '111111'

    def test_right_code_signs_in_activates_and_links_google(self):
        cid, code = self.start()
        r = self.verify(cid, code)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['role'], 'owner')
        self.owner.refresh_from_db()
        self.assertEqual((self.owner.status, self.owner.google_sub), ('active', 'google-sub-1'))
        self.assertEqual(self.kinds()[-2:], ['otp_ok', 'signed_in'])

    def test_the_token_opens_the_api_with_the_role_from_the_profile(self):
        cid, code = self.start()
        token = self.verify(cid, code).json()['token']
        claims = jwt.decode(token, options={'verify_signature': False})
        self.assertEqual((claims['iss'], claims['aal'], claims['amr']), ('taxpolis', 'aal2', ['google', 'email_otp']))
        self.assertAlmostEqual(claims['exp'] - claims['iat'], 12 * 3600, delta=2)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        me = self.client.get('/api/me').json()
        self.assertEqual((me['email'], me['role'], me['two_factor_done']), (self.owner.email, 'owner', True))
        self.assertEqual(me['profile_id'], self.owner.id)
        self.assertEqual(self.client.get('/api/screens/users').status_code, 200)

    def test_a_code_works_once(self):
        cid, code = self.start()
        self.verify(cid, code)
        r = self.verify(cid, code)
        self.assertEqual(r.status_code, 400)
        self.assertIn('no longer valid', r.json()['detail'])

    def test_wrong_codes_count_down_then_lock(self):
        cid, code = self.start()
        answers = [self.verify(cid, self.wrong(code)) for _ in range(5)]
        self.assertEqual([a.json().get('tries_left') for a in answers[:4]], [4, 3, 2, 1])
        self.assertEqual(answers[4].status_code, 429)
        # Locked: even the right code no longer works.
        self.assertEqual(self.verify(cid, code).status_code, 429)
        record = EmailCode.objects.get(pk=cid)
        self.assertEqual(record.wrong_tries, 5)
        self.assertIsNotNone(record.locked_at)
        self.assertEqual(self.kinds().count('otp_wrong'), 5)  # 4 wrong + 1 tried while locked
        self.assertIn('otp_locked', self.kinds())

    def test_lock_blocks_new_codes_for_15_minutes(self):
        cid, code = self.start()
        for _ in range(5):
            self.verify(cid, self.wrong(code))
        AuthEvent.objects.filter(kind='otp_sent').update(at=timezone.now() - timedelta(minutes=2))
        self.assertEqual(self.sign_in(google_token(self.owner.email)).status_code, 429)

    def test_expired_code_is_refused_and_logged(self):
        cid, code = self.start()
        EmailCode.objects.filter(pk=cid).update(expires_at=timezone.now() - timedelta(seconds=1))
        r = self.verify(cid, code)
        self.assertIn('expired', r.json()['detail'])
        self.assertIn('otp_expired', self.kinds())

    def test_comparison_takes_constant_time(self):
        cid, code = self.start()
        with mock.patch('signin.codes.hmac.compare_digest', wraps=__import__('hmac').compare_digest) as cmp:
            self.verify(cid, self.wrong(code))
        cmp.assert_called_once()

    def test_bad_input_does_not_reach_the_check(self):
        cid, _ = self.start()
        self.assertEqual(self.verify(cid, '12ab56').status_code, 400)
        self.assertEqual(self.verify('not-a-uuid', '123456').status_code, 400)
        self.assertEqual(EmailCode.objects.get(pk=cid).wrong_tries, 0)

    def test_deactivated_before_entering_the_code(self):
        cid, code = self.start()
        Profile.objects.filter(pk=self.owner.pk).update(status=Profile.Status.DEACTIVATED)
        self.assertEqual(self.verify(cid, code).status_code, 403)

    def test_google_account_already_linked_to_someone_else(self):
        Profile.objects.create(email='other@x.com', full_name='Other', role=Role.CALLER, google_sub='google-sub-1')
        cid, code = self.start()
        self.assertEqual(self.verify(cid, code).status_code, 403)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.status, 'invited')

    def test_resend_sends_a_new_code_and_the_old_one_stops(self):
        cid, old_code = self.start()
        AuthEvent.objects.filter(kind='otp_sent').update(at=timezone.now() - timedelta(minutes=2))
        r = self.client.post('/api/auth/resend-otp/', {'challenge_id': cid}, format='json')
        self.assertEqual(r.status_code, 200)
        new_cid = r.json()['challenge_id']
        new_code = re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)
        self.assertEqual(self.verify(cid, old_code).status_code, 400)
        self.assertEqual(self.verify(new_cid, new_code).status_code, 200)
        self.assertIn('otp_resent', self.kinds())

    def test_resend_keeps_the_limits(self):
        cid, _ = self.start()
        r = self.client.post('/api/auth/resend-otp/', {'challenge_id': cid}, format='json')
        self.assertEqual(r.status_code, 429)
        EmailCode.objects.filter(pk=cid).update(created_at=timezone.now() - timedelta(minutes=31))
        AuthEvent.objects.filter(kind='otp_sent').update(at=timezone.now() - timedelta(minutes=2))
        r = self.client.post('/api/auth/resend-otp/', {'challenge_id': cid}, format='json')
        self.assertIn('Sign in with Google again', r.json()['detail'])


@override_settings(GOOGLE_CLIENT_ID=CLIENT_ID)
class WrongTriesSurviveTheTransactionTests(TransactionTestCase):
    """Real transactions (not the test wrapper): a wrong code must still be counted."""

    def test_wrong_try_is_saved_although_the_check_failed(self):
        owner = Profile.objects.create(email='o@x.com', full_name='O', role=Role.OWNER, status='invited')
        from .codes import hash_code
        record = EmailCode(profile=owner, google_sub='s', expires_at=timezone.now() + timedelta(minutes=10))
        record.code_hash = hash_code(record.id, '424242')
        record.save()
        self.client.post('/api/auth/verify-otp/', {'challenge_id': str(record.id), 'code': '000000'},
                         content_type='application/json')
        record.refresh_from_db()
        self.assertEqual(record.wrong_tries, 1)
        self.assertTrue(AuthEvent.objects.filter(kind='otp_wrong').exists())


class OurTokenTests(TransactionTestCase):
    def setUp(self):
        self.agent = Profile.objects.create(email='a@x.com', full_name='A', role=Role.CALLER)

    def call(self, token):
        return self.client.get('/api/me', HTTP_AUTHORIZATION=f'Bearer {token}')

    def test_expired_and_tampered_tokens_are_refused(self):
        token, _ = issue_token(self.agent)
        with mock.patch('signin.tokens.timezone.now', return_value=timezone.now() - timedelta(hours=13)):
            old, _ = issue_token(self.agent)
        self.assertEqual(self.call(old).status_code, 401)
        head, body, sig = token.split('.')
        self.assertEqual(self.call(f'{head}.{body}.{sig[::-1]}').status_code, 401)
        forged = jwt.encode(jwt.decode(token, options={'verify_signature': False}), 'not-our-key-but-long-enough-xx',
                            algorithm='HS256')
        self.assertEqual(self.call(forged).status_code, 401)
        self.assertEqual(self.call(token).status_code, 200)

    def test_role_comes_from_the_profile_not_the_token(self):
        claims = jwt.decode(issue_token(self.agent)[0], options={'verify_signature': False})
        claims['role'] = 'owner'
        token = jwt.encode(claims, settings.AUTH_TOKEN_SIGNING_KEY, algorithm='HS256')
        self.assertEqual(self.call(token).json()['role'], 'caller')

    def test_deactivating_stops_tokens_at_once(self):
        token, _ = issue_token(self.agent)
        Profile.objects.filter(pk=self.agent.pk).update(status=Profile.Status.DEACTIVATED)
        self.assertEqual(self.call(token).status_code, 403)


@override_settings(GOOGLE_CLIENT_ID=CLIENT_ID, SUPPORT_NOTICE_EMAIL='support@taxpolis.example')
class SupportNoticeTests(GoogleTestCase):
    def test_an_agent_code_request_sends_the_support_address_a_notice_without_the_code(self):
        agent = Profile.objects.create(email='agent.one@example.com', full_name='Anita K.', role=Role.CALLER)
        self.sign_in(google_token(agent.email, sub='google-agent'))
        to_agent = [m for m in mail.outbox if m.to == [agent.email]]
        notice = [m for m in mail.outbox if m.to == ['support@taxpolis.example']]
        self.assertEqual((len(to_agent), len(notice)), (1, 1))
        code = re.search(r'\b(\d{6})\b', to_agent[0].body).group(1)
        self.assertNotIn(code, notice[0].subject + notice[0].body)
        self.assertIn('Anita K.', notice[0].body)

    def test_other_roles_do_not_trigger_the_notice(self):
        self.sign_in(google_token(self.owner.email, sub='google-owner'))
        self.assertEqual([m for m in mail.outbox if m.to == ['support@taxpolis.example']], [])

    @override_settings(SUPPORT_NOTICE_EMAIL='')
    def test_nothing_is_sent_when_no_support_address_is_set(self):
        agent = Profile.objects.create(email='agent.two@example.com', full_name='Rahul M.', role=Role.CALLER)
        self.sign_in(google_token(agent.email, sub='google-agent-2'))
        self.assertEqual(len(mail.outbox), 1)
