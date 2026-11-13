import json
from unittest import mock
from urllib import error

from django.test import SimpleTestCase, override_settings

from config.prodcheck import problems
from leads.test_api import LeadApiTestCase
from ownerdesk.test_golive import GOOD

from . import provider

KEYS = dict(TWILIO_ACCOUNT_SID='ACtest', TWILIO_API_KEY_SID='SKtest', TWILIO_API_KEY_SECRET='secret-value', TWILIO_PHONE_NUMBER='+14155550123')


class PhoneNumberTests(SimpleTestCase):
    def test_numbers_become_international_format(self):
        self.assertEqual(provider.e164('(415) 555-0123'), '+14155550123')
        self.assertEqual(provider.e164('1 415 555 0123'), '+14155550123')
        self.assertEqual(provider.e164('+91 98765 43210'), '+919876543210')

    def test_things_that_are_not_phone_numbers_are_refused(self):
        for bad in ('', '12345', 'abc', None, '1' * 20):
            self.assertEqual(provider.e164(bad), '', bad)


class ModeTests(SimpleTestCase):
    @override_settings(TWILIO_MODE='')
    def test_default_is_off_and_cannot_send(self):
        self.assertEqual((provider.mode(), provider.ready()), ('off', False))
        with self.assertRaises(provider.ProviderError):
            provider.send_sms('4155550123', 'Hi')

    @override_settings(TWILIO_MODE='nonsense')
    def test_an_unknown_mode_counts_as_off(self):
        self.assertEqual(provider.mode(), 'off')

    @override_settings(TWILIO_MODE='fake')
    def test_fake_mode_sends_nothing_and_says_so(self):
        with mock.patch('telephony.provider.request.urlopen') as net:
            r = provider.send_sms('(415) 555-0123', 'Your documents are ready')
        net.assert_not_called()
        self.assertTrue(r['simulated'] and r['sid'].startswith('SMfake'))
        self.assertEqual(provider.status()['name'], 'Twilio (simulator)')

    @override_settings(TWILIO_MODE='fake')
    def test_bad_input_is_refused_in_every_mode(self):
        for to, body in (('123', 'Hi'), ('4155550123', '   '), ('4155550123', 'x' * 1601)):
            with self.assertRaises(provider.ProviderError):
                provider.send_sms(to, body)

    @override_settings(TWILIO_MODE='live', TWILIO_ACCOUNT_SID='', TWILIO_API_KEY_SID='', TWILIO_API_KEY_SECRET='', TWILIO_PHONE_NUMBER='')
    def test_live_without_keys_is_not_ready_and_names_what_is_missing(self):
        self.assertFalse(provider.ready())
        self.assertEqual(len(provider.missing()), 4)
        with self.assertRaises(provider.ProviderError):
            provider.send_sms('4155550123', 'Hi')

    @override_settings(TWILIO_MODE='live', **KEYS)
    def test_live_sends_to_twilio_with_the_api_key_and_returns_its_id(self):
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps({'sid': 'SM123'}).encode()
        with mock.patch('telephony.provider.request.urlopen', return_value=resp) as net:
            r = provider.send_sms('4155550199', 'Hello')
        self.assertEqual(r, {'sid': 'SM123', 'simulated': False})
        req = net.call_args[0][0]
        self.assertIn('/Accounts/ACtest/Messages.json', req.full_url)
        self.assertTrue(req.get_header('Authorization').startswith('Basic '))
        self.assertIn(b'To=%2B14155550199', req.data)
        self.assertIn(b'From=%2B14155550123', req.data)

    @override_settings(TWILIO_MODE='live', **KEYS)
    def test_a_refusal_from_twilio_becomes_a_plain_message_without_keys(self):
        err = error.HTTPError('u', 400, 'bad', {}, mock.MagicMock(read=lambda: json.dumps({'message': 'The number is unverified.'}).encode()))
        with mock.patch('telephony.provider.request.urlopen', side_effect=err):
            with self.assertRaises(provider.ProviderError) as ctx:
                provider.send_sms('4155550199', 'Hello')
        self.assertEqual(str(ctx.exception), 'The number is unverified.')
        self.assertNotIn('secret-value', str(ctx.exception))

    @override_settings(TWILIO_MODE='live', **KEYS)
    def test_status_never_shows_a_key(self):
        text = json.dumps(provider.status())
        for secret in ('secret-value', 'SKtest', 'ACtest'):
            self.assertNotIn(secret, text)


class ProductionRuleTests(SimpleTestCase):
    def test_the_simulator_is_refused_in_production(self):
        self.assertTrue(any('simulator' in p for p in problems({**GOOD, 'TWILIO_MODE': 'fake'})))

    def test_live_needs_all_four_values(self):
        self.assertTrue(problems({**GOOD, 'TWILIO_MODE': 'live', 'TWILIO_KEYS': ['AC', 'SK', '', '+1']}))
        self.assertEqual(problems({**GOOD, 'TWILIO_MODE': 'live', 'TWILIO_KEYS': ['AC', 'SK', 's', '+1']}), [])

    def test_off_is_fine_and_a_typo_is_reported(self):
        self.assertEqual(problems({**GOOD, 'TWILIO_MODE': 'off'}), [])
        self.assertTrue(problems({**GOOD, 'TWILIO_MODE': 'lvie'}))


class StatusViewTests(LeadApiTestCase):
    @override_settings(TWILIO_MODE='fake')
    def test_staff_see_the_mode_and_only_the_owner_sees_more(self):
        r = self.as_(self.owner).get('/api/telephony/status')
        self.assertEqual((r.status_code, r.json()['mode'], r.json()['missing']), (200, 'fake', []))
        r = self.as_(self.anita).get('/api/telephony/status')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('missing', r.json())
        self.assertNotIn('number', r.json())

    def test_a_visitor_without_a_login_is_refused(self):
        self.assertEqual(self.client.get('/api/telephony/status').status_code, 401)

    @override_settings(TWILIO_MODE='fake')
    def test_the_sms_channel_shows_as_connected_in_fake_mode(self):
        from messaging import services
        self.assertTrue(services.channel_status()['sms']['connected'])
        with override_settings(TWILIO_MODE='off'):
            self.assertFalse(services.channel_status()['sms']['connected'])
