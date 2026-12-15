import io
import json
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from . import invytra, invytra_pull
from .models import ClientMessage, StrayMessage
from .test_invytra_webhook import message

ON = override_settings(INVYTRA_API_KEY='inv_test', INVYTRA_API_URL='https://invytra.test/api/v1')


class Reply:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@ON
class PullTestCase(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.addCleanup(mock.patch.stopall)
        self.phone = '1' + self.lead_a.phone_key
        self.pages = [{'data': [], 'nextBefore': None}]
        self.ask = mock.patch.object(invytra, 'messages', side_effect=lambda **kw: self.pages.pop(0) if self.pages else {'data': [], 'nextBefore': None}).start()

    def incoming(self, phone=None, text='Hi', wamid='wamid.P1'):
        return message('in', phone or self.phone, text, wamid)


class PullTests(PullTestCase):
    def test_a_new_message_from_a_client_lands_on_their_timeline(self):
        self.pages = [{'data': [self.incoming(text='hii')], 'nextBefore': None}]
        r = invytra_pull.pull()
        self.assertEqual((r['checked'], r['new'], r['unknown']), (1, 1, 0))
        m = ClientMessage.objects.get()
        self.assertEqual((m.lead, m.direction, m.body, m.seen, m.external_id), (self.lead_a, 'in', 'hii', False, 'wamid.P1'))
        self.assertTrue(AuditEntry.objects.filter(action='whatsapp.pull').exists())

    def test_a_message_from_a_number_we_do_not_know_goes_to_unknown_numbers(self):
        self.pages = [{'data': [self.incoming('919800005856', 'hii', 'wamid.U9')], 'nextBefore': None}]
        r = invytra_pull.pull()
        self.assertEqual((r['new'], r['unknown']), (1, 1))
        self.assertEqual(StrayMessage.objects.get().body, 'hii')

    def test_asking_again_never_saves_a_message_twice(self):
        data = {'data': [self.incoming()], 'nextBefore': None}
        self.pages = [data, data]
        invytra_pull.pull(force=True)
        r = invytra_pull.pull(force=True)
        self.assertEqual((r['checked'], r['new']), (1, 0))
        self.assertEqual(ClientMessage.objects.count(), 1)

    def test_messages_arrive_in_the_order_they_were_written(self):
        newest_first = [self.incoming(text='second', wamid='wamid.2'), self.incoming(text='first', wamid='wamid.1')]
        self.pages = [{'data': newest_first, 'nextBefore': None}]
        invytra_pull.pull()
        self.assertEqual(list(ClientMessage.objects.order_by('id').values_list('body', flat=True)), ['first', 'second'])

    def test_every_page_is_read(self):
        self.pages = [{'data': [self.incoming(text='b', wamid='wamid.B')], 'nextBefore': 'cursor1'},
                      {'data': [self.incoming(text='a', wamid='wamid.A')], 'nextBefore': None}]
        r = invytra_pull.pull()
        self.assertEqual((r['checked'], r['new']), (2, 2))
        self.assertEqual(self.ask.call_args_list[1].kwargs['before'], 'cursor1')

    def test_a_stop_reply_switches_whatsapp_off(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_whatsapp=True)
        self.pages = [{'data': [self.incoming(text='STOP', wamid='wamid.S')], 'nextBefore': None}]
        invytra_pull.pull()
        self.lead_a.refresh_from_db()
        self.assertFalse(self.lead_a.consent_whatsapp)

    def test_a_second_ask_within_seconds_is_skipped_unless_forced(self):
        invytra_pull.pull()
        self.assertEqual(self.ask.call_count, 1)
        self.assertTrue(invytra_pull.pull()['skipped'])
        self.assertEqual(self.ask.call_count, 1)
        self.assertFalse(invytra_pull.pull(force=True)['skipped'])
        self.assertEqual(self.ask.call_count, 2)

    def test_without_the_key_nothing_is_asked(self):
        with override_settings(INVYTRA_API_KEY=''):
            r = invytra_pull.pull()
        self.assertTrue(r['skipped'])
        self.ask.assert_not_called()


class StartingPointTests(PullTestCase):
    def test_with_nothing_saved_it_looks_back_a_week(self):
        now = timezone.now()
        self.assertAlmostEqual((now - invytra_pull.starting_point(now)).total_seconds(), 7 * 86400, delta=5)

    def test_it_starts_a_little_before_the_newest_incoming_message(self):
        at = timezone.now() - timedelta(hours=5)
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='x', at=at, delivery='received', external_id='wamid.OLD')
        self.assertEqual(invytra_pull.starting_point(), at - invytra_pull.OVERLAP)

    def test_messages_we_sent_do_not_move_the_starting_point(self):
        at = timezone.now() - timedelta(hours=5)
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='x', at=at, delivery='received', external_id='wamid.OLD')
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='out', body='y', external_id='wamid.OUT')
        self.assertEqual(invytra_pull.starting_point(), at - invytra_pull.OVERLAP)

    def test_it_never_looks_back_more_than_a_week(self):
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='x', delivery='received', external_id='wamid.ANCIENT',
                                     at=timezone.now() - timedelta(days=60))
        now = timezone.now()
        self.assertAlmostEqual((now - invytra_pull.starting_point(now)).total_seconds(), 7 * 86400, delta=5)

    def test_the_question_to_invytra_carries_the_start_and_only_asks_for_incoming(self):
        invytra_pull.pull()
        kw = self.ask.call_args.kwargs
        self.assertEqual((kw['direction'], bool(kw['since'])), ('in', True))


class EndpointAndCommandTests(PullTestCase):
    def test_staff_who_can_use_communication_can_ask_and_get_a_count(self):
        self.pages = [{'data': [self.incoming()], 'nextBefore': None}]
        r = self.as_(self.owner).post('/api/whatsapp/pull', {}, format='json')
        self.assertEqual((r.status_code, r.json()['new']), (200, 1))

    def test_a_client_account_is_refused(self):
        from accounts.models import Role
        r = self.as_(self.person(Role.CLIENT, 'Some Client')).post('/api/whatsapp/pull', {}, format='json')
        self.assertIn(r.status_code, (400, 403))
        self.ask.assert_not_called()

    def test_not_signed_in_is_refused(self):
        from rest_framework.test import APIClient
        self.assertIn(APIClient().post('/api/whatsapp/pull', {}, format='json').status_code, (401, 403))

    def test_an_invytra_error_is_shown_in_plain_words(self):
        self.ask.side_effect = invytra.InvytraError(invytra.FRIENDLY['UNAUTHORIZED'], 'UNAUTHORIZED')
        r = self.as_(self.owner).post('/api/whatsapp/pull', {}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('API key', str(r.json()))

    def test_the_command_fetches_and_reports(self):
        self.pages = [{'data': [self.incoming()], 'nextBefore': None}]
        out = io.StringIO()
        call_command('fetch_whatsapp', stdout=out)
        self.assertIn('1 new', out.getvalue())
        self.assertEqual(ClientMessage.objects.count(), 1)

    def test_the_command_says_so_when_whatsapp_is_not_connected(self):
        out = io.StringIO()
        with override_settings(INVYTRA_API_KEY=''):
            call_command('fetch_whatsapp', stdout=out)
        self.assertIn('not connected', out.getvalue())
        self.ask.assert_not_called()


@ON
class RequestShapeTests(LeadApiTestCase):
    def test_the_history_request_is_built_as_documented(self):
        with mock.patch('urllib.request.urlopen', return_value=Reply({'data': [], 'nextBefore': None})) as fake:
            out = invytra.messages(since='2026-12-01T00:00:00+00:00', direction='in', before='c1')
        url = fake.call_args[0][0].full_url
        self.assertTrue(url.startswith('https://invytra.test/api/v1/whatsapp/messages?'))
        for part in ('since=2026-12-01T00%3A00%3A00%2B00%3A00', 'direction=in', 'before=c1', 'limit=100'):
            self.assertIn(part, url)
        self.assertEqual(out, {'data': [], 'nextBefore': None})


class DeliveryTests(PullTestCase):
    """'Sent' is only Meta accepting the message: the CRM asks Invytra what really happened and shows failures."""

    def sent(self, wamid='wamid.OUT1', template='greeting', age=timedelta(minutes=5)):
        return ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='out', body='Hi', template_name=template, delivery='sent',
                                            external_id=wamid, at=timezone.now() - age)

    def status(self, **fields):
        return mock.patch.object(invytra, 'message', return_value=fields).start()

    def test_a_message_meta_refused_is_marked_not_delivered_with_the_reason(self):
        m = self.sent()
        self.status(status='failed', error={'code': 131042, 'message': 'Payment problem on the WhatsApp account'})
        self.assertEqual(invytra_pull.refresh_delivery(), 1)
        m.refresh_from_db()
        self.assertEqual((m.delivery, m.error), ('failed', 'Payment problem on the WhatsApp account'))
        self.assertTrue(AuditEntry.objects.filter(action='whatsapp.delivery').exists())

    def test_delivered_and_read_messages_are_left_alone(self):
        for st in ('sent', 'delivered', 'read'):
            m = self.sent(wamid='wamid.' + st)
            self.status(status=st)
            self.assertEqual(invytra_pull.refresh_delivery(), 0)
            m.refresh_from_db()
            self.assertEqual(m.delivery, 'sent')

    def test_old_messages_and_an_invytra_failure_are_skipped_quietly(self):
        self.sent(age=timedelta(days=5))
        ask = self.status(status='failed', error='x')
        self.assertEqual(invytra_pull.refresh_delivery(), 0)
        self.assertFalse(ask.called)  # older than 48 hours: not asked
        self.sent(wamid='wamid.NEW')
        ask.side_effect = invytra.InvytraError('down', 'UNREACHABLE')
        self.assertEqual(invytra_pull.refresh_delivery(), 0)

    def test_opening_the_conversation_shows_the_failure(self):
        mock.patch('messaging.services.channel_status', return_value={c: {'connected': True, 'name': c, 'account': ''} for c in ('email', 'whatsapp', 'sms')}).start()
        self.sent()
        self.status(status='failed', error={'message': 'Payment problem on the WhatsApp account'})
        shown = self.as_(self.owner).get(f'/api/conversations/{self.lead_a.lead_id}').json()['messages']
        self.assertEqual((shown[0]['delivery'], shown[0]['error']), ('failed', 'Payment problem on the WhatsApp account'))
