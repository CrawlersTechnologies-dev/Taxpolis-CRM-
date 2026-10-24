import time
import uuid
from types import SimpleNamespace
from unittest import mock

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Profile, Role

# A throwaway key pair stands in for the Supabase project's signing key.
TEST_KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_KEY = ec.generate_private_key(ec.SECP256R1())
ISSUER = settings.SUPABASE_URL.rstrip('/') + '/auth/v1'


def make_token(sub, key=TEST_KEY, alg='ES256', **overrides):
    now = int(time.time())
    claims = {
        'iss': ISSUER,
        'aud': 'authenticated',
        'sub': str(sub),
        'role': 'authenticated',
        'aal': 'aal1',
        'iat': now,
        'exp': now + 3600,
        'session_id': str(uuid.uuid4()),
        'email': 'someone@test.local',
    }
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm=alg, headers={'kid': 'test-key'})


class MeEndpointTests(TestCase):
    def setUp(self):
        # Serve the test public key instead of fetching Supabase's JWKS.
        fake_jwks = mock.Mock()
        fake_jwks.get_signing_key_from_jwt.return_value = SimpleNamespace(key=TEST_KEY.public_key())
        patcher = mock.patch('accounts.authentication.jwks_client', return_value=fake_jwks)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.agent = Profile.objects.create(
            supabase_user_id=uuid.uuid4(), email='agent@test.local',
            full_name='Test Agent', role=Role.CALLER,
        )
        self.client = APIClient()

    def get_me(self, token=None):
        if token:
            self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return self.client.get('/api/me')

    def test_no_token_is_refused(self):
        self.assertEqual(self.get_me().status_code, 401)

    def test_garbage_token_is_refused(self):
        self.assertEqual(self.get_me('not-a-token').status_code, 401)

    def test_token_signed_with_another_key_is_refused(self):
        token = make_token(self.agent.supabase_user_id, key=OTHER_KEY)
        self.assertEqual(self.get_me(token).status_code, 401)

    def test_shared_secret_hs256_token_is_refused(self):
        token = make_token(self.agent.supabase_user_id, key='guessable-secret-at-least-32-bytes-long', alg='HS256')
        self.assertEqual(self.get_me(token).status_code, 401)

    def test_expired_token_is_refused(self):
        token = make_token(self.agent.supabase_user_id, exp=int(time.time()) - 60)
        response = self.get_me(token)
        self.assertEqual(response.status_code, 401)
        self.assertIn('expired', response.json()['detail'])

    def test_token_from_slightly_fast_clock_is_accepted(self):
        # Supabase's clock a few seconds ahead of ours must not lock people out.
        now = int(time.time())
        token = make_token(self.agent.supabase_user_id, iat=now + 5)
        self.assertEqual(self.get_me(token).status_code, 200)

    def test_token_issued_far_in_future_is_refused(self):
        now = int(time.time())
        token = make_token(self.agent.supabase_user_id, iat=now + 600, exp=now + 4200)
        self.assertEqual(self.get_me(token).status_code, 401)

    def test_anon_audience_is_refused(self):
        token = make_token(self.agent.supabase_user_id, aud='anon')
        self.assertEqual(self.get_me(token).status_code, 401)

    def test_other_project_issuer_is_refused(self):
        token = make_token(self.agent.supabase_user_id, iss='https://someone-else.supabase.co/auth/v1')
        self.assertEqual(self.get_me(token).status_code, 401)

    def test_valid_token_without_profile_is_refused(self):
        token = make_token(uuid.uuid4())
        self.assertEqual(self.get_me(token).status_code, 403)

    def test_deactivated_profile_is_refused(self):
        self.agent.status = Profile.Status.DEACTIVATED
        self.agent.save()
        token = make_token(self.agent.supabase_user_id)
        self.assertEqual(self.get_me(token).status_code, 403)

    def test_valid_token_returns_role_from_profile(self):
        token = make_token(self.agent.supabase_user_id)
        response = self.get_me(token)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['role'], 'caller')
        self.assertEqual(body['email'], 'agent@test.local')
        self.assertFalse(body['two_factor_done'])

    def test_role_claim_in_token_is_ignored(self):
        # Even if a token carried a role, only the Profile decides.
        token = make_token(self.agent.supabase_user_id, user_role='owner', app_metadata={'role': 'owner'})
        self.assertEqual(self.get_me(token).json()['role'], 'caller')

    def test_aal2_token_reports_two_factor_done(self):
        token = make_token(self.agent.supabase_user_id, aal='aal2')
        self.assertTrue(self.get_me(token).json()['two_factor_done'])


class SignedInTestCase(TestCase):
    """Helpers to call the API as a person with a given role."""

    def setUp(self):
        fake_jwks = mock.Mock()
        fake_jwks.get_signing_key_from_jwt.return_value = SimpleNamespace(key=TEST_KEY.public_key())
        patcher = mock.patch('accounts.authentication.jwks_client', return_value=fake_jwks)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = APIClient()

    def sign_in_as(self, role, aal='aal2'):
        profile = Profile.objects.create(
            supabase_user_id=uuid.uuid4(), email=f'{role}@test.local', full_name=role, role=role,
        )
        token = make_token(profile.supabase_user_id, aal=aal)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return profile

    def screens_in_sidebar(self):
        me = self.client.get('/api/me').json()
        return {item['key'] for section in me['sidebar'] for item in section['items']}


class SidebarAndScreenTests(SignedInTestCase):
    """The sidebar comes from the role, and the server guards every screen."""

    def test_owner_sees_everything_but_my_work(self):
        self.sign_in_as(Role.OWNER)
        me = self.client.get('/api/me').json()
        self.assertEqual(me['home'], 'owner')
        self.assertTrue({'users', 'roles', 'owner', 'import', 'audit', 'hrpay', 'portal'} <= self.screens_in_sidebar())
        self.assertNotIn('home', self.screens_in_sidebar())

    def test_agent_sidebar_matches_prototype_in_order(self):
        self.sign_in_as(Role.CALLER)
        me = self.client.get('/api/me').json()
        self.assertEqual(
            [(s['key'], [i['key'] for i in s['items']]) for s in me['sidebar']],
            [('home', ['home']), ('leads', ['leads', 'dialer', 'agrefs', 'analytics']),
             ('cases', ['cases', 'efiled']), ('comms', ['templates', 'comms']), ('chat', ['chat']),
             ('hr', ['myhr', 'hrme', 'leave'])],
        )
        self.assertEqual(me['sidebar'][1]['icon'], 'phone')

    def test_cpa_and_hr_see_only_their_desks(self):
        self.sign_in_as(Role.CPA)
        self.assertEqual(self.screens_in_sidebar(),
                         {'home', 'cases', 'efiled', 'cpadesk', 'cpaleads', 'myhr', 'hrme', 'leave'})
        self.sign_in_as(Role.HR)
        self.assertEqual(self.screens_in_sidebar(), {
            'home', 'hrhome', 'hremp', 'hrletters', 'hrpay', 'hradv', 'hrappr', 'hrbreak',
            'myhr', 'hrme', 'leave', 'liveboard', 'shifts',
        })

    def test_compliance_starts_on_its_own_section(self):
        self.sign_in_as(Role.COMPLIANCE)
        me = self.client.get('/api/me').json()
        self.assertEqual(me['home'], 'cmphome')
        self.assertEqual(me['sidebar'][0]['key'], 'compliance')
        screens = self.screens_in_sidebar()
        self.assertTrue({'audit', 'callreview', 'cmplogins', 'templates'} <= screens)
        self.assertFalse({'chat', 'users', 'roles', 'portal', 'billing', 'comms'} & screens)

    def test_sidebar_screen_opens(self):
        self.sign_in_as(Role.CALLER)
        response = self.client.get('/api/screens/leads')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['title'], 'Leads')
        self.assertEqual(response.json()['eyebrow'], 'Lead management')

    def test_description_follows_the_role(self):
        self.sign_in_as(Role.CALLER)
        self.assertTrue(self.client.get('/api/screens/leads').json()['lede'].startswith('Leads assigned to you'))
        self.sign_in_as(Role.OWNER)
        self.assertTrue(self.client.get('/api/screens/leads').json()['lede'].startswith('Add or upload leads'))

    def test_tabs_show_only_screens_the_role_can_open(self):
        self.sign_in_as(Role.CALLER)
        tabs = self.client.get('/api/screens/leads').json()['tabs']
        self.assertEqual([t['key'] for t in tabs], ['leads', 'dialer', 'analytics', 'agrefs'])
        self.sign_in_as(Role.OWNER)
        tabs = self.client.get('/api/screens/billing').json()['tabs']
        self.assertEqual([t['label'] for t in tabs], ['Invoices & payments', 'Auto dialer', 'Referral payouts'])

    def test_compliance_sees_other_teams_read_only(self):
        self.sign_in_as(Role.COMPLIANCE)
        self.assertTrue(self.client.get('/api/screens/leads').json()['read_only'])
        self.assertFalse(self.client.get('/api/screens/audit').json()['read_only'])

    def test_screen_outside_role_is_refused_by_server(self):
        self.sign_in_as(Role.CALLER)
        for screen in ['users', 'roles', 'billing', 'owner', 'audit', 'import']:
            self.assertEqual(self.client.get(f'/api/screens/{screen}').status_code, 403, screen)

    def test_unknown_screen_is_not_found(self):
        self.sign_in_as(Role.OWNER)
        self.assertEqual(self.client.get('/api/screens/nope').status_code, 404)

    def test_screens_need_sign_in(self):
        self.assertEqual(self.client.get('/api/screens/leads').status_code, 401)

    def test_every_role_has_a_home_it_can_open(self):
        from .navigation import HOME_SCREEN, can_open
        for role in Role:
            self.assertTrue(can_open(role, HOME_SCREEN[role]), role)


class TwoFactorTests(SignedInTestCase):
    """Staff must finish two-factor (aal2) before anything but /api/me."""

    def test_staff_without_two_factor_gets_no_sidebar(self):
        self.sign_in_as(Role.OWNER, aal='aal1')
        me = self.client.get('/api/me').json()
        self.assertTrue(me['two_factor_required'])
        self.assertEqual(me['sidebar'], [])
        self.assertIsNone(me['home'])

    def test_staff_without_two_factor_cannot_open_screens(self):
        self.sign_in_as(Role.CALLER, aal='aal1')
        response = self.client.get('/api/screens/leads')
        self.assertEqual(response.status_code, 403)
        self.assertIn('Two-factor', response.json()['detail'])

    def test_staff_with_two_factor_can_open_screens(self):
        self.sign_in_as(Role.CALLER, aal='aal2')
        me = self.client.get('/api/me').json()
        self.assertFalse(me['two_factor_required'])
        self.assertTrue(me['sidebar'])
        self.assertEqual(self.client.get('/api/screens/leads').status_code, 200)

    def test_every_staff_role_needs_two_factor(self):
        from .navigation import HOME_SCREEN
        for role in Role:
            if role == Role.CLIENT:
                continue
            self.sign_in_as(role, aal='aal1')
            response = self.client.get(f'/api/screens/{HOME_SCREEN[role]}')
            self.assertEqual(response.status_code, 403, role)
            self.assertIn('Two-factor', response.json()['detail'], role)

    def test_clients_do_not_need_two_factor(self):
        self.sign_in_as(Role.CLIENT, aal='aal1')
        self.assertFalse(self.client.get('/api/me').json()['two_factor_required'])
        self.assertEqual(self.client.get('/api/screens/portal').status_code, 200)


class CorsTests(TestCase):
    def test_react_dev_server_may_call_api(self):
        response = APIClient().options(
            '/api/me', HTTP_ORIGIN='http://localhost:5180', HTTP_ACCESS_CONTROL_REQUEST_METHOD='GET',
        )
        self.assertEqual(response.headers.get('access-control-allow-origin'), 'http://localhost:5180')

    def test_other_websites_may_not(self):
        response = APIClient().options(
            '/api/me', HTTP_ORIGIN='https://evil.example', HTTP_ACCESS_CONTROL_REQUEST_METHOD='GET',
        )
        self.assertIsNone(response.headers.get('access-control-allow-origin'))
