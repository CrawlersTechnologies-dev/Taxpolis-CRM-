from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from . import invytra, template_sync
from .models import ClientMessage, MessageTemplate

ALL_ON = {c: {'connected': True, 'name': c, 'account': ''} for c in ('email', 'whatsapp', 'sms')}


def invytra_template(name='greeting', body='Hi {{1}}, welcome to Taxpolis!', status='pending', category='marketing', language='en'):
    return {'name': name, 'language': language, 'category': category, 'status': status, 'header': {'type': 'none'}, 'headerMedia': None,
            'body': body, 'footer': 'Taxpolis', 'buttons': [], 'variables': [{'name': '1', 'label': '{{1}}'}]}


class WordsTests(SimpleTestCase):
    def test_numbered_blanks_become_our_names(self):
        self.assertEqual(template_sync.our_words('Hi {{1}}, your invoice of {{2}}: {{3}}'),
                         'Hi {{first_name}}, your invoice of {{invoice_amount}}: {{doc_link}}')
        self.assertEqual(template_sync.our_words('No blanks here'), 'No blanks here')

    def test_blanks_we_cannot_map_are_not_imported(self):
        self.assertIsNone(template_sync.our_words('{{2}} then {{1}}'))   # out of order
        self.assertIsNone(template_sync.our_words('{{1}} and {{1}}'))    # the same number twice
        self.assertIsNone(template_sync.our_words('{{1}}{{2}}{{3}}{{4}}'))  # more than we have names for

    def test_approval_follows_metas_status(self):
        self.assertEqual([template_sync.approval_of(s) for s in ('approved', 'pending', 'in_review', 'rejected', 'paused', None)],
                         ['approved', 'pending', 'pending', 'rejected', 'rejected', 'pending'])


@override_settings(INVYTRA_API_KEY='inv_test')
class SyncTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.addCleanup(mock.patch.stopall)
        self.found = [invytra_template()]
        self.templates = mock.patch.object(invytra, 'templates', side_effect=lambda status='approved': list(self.found)).start()

    def sync(self, who=None):
        return self.as_(who or self.owner).post('/api/templates/sync', {}, format='json')

    def test_a_template_from_invytra_appears_in_the_whatsapp_list(self):
        r = self.sync()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['created'], r.json()['updated'], r.json()['skipped']), (1, 0, []))
        t = MessageTemplate.objects.get()
        self.assertEqual((t.name, t.channel, t.body, t.approval, t.provider_key, t.status), ('greeting', 'whatsapp', 'Hi {{first_name}}, welcome to Taxpolis!', 'pending', 'greeting|en', 'active'))
        self.assertEqual(t.teams, ['caller', 'support'])
        self.assertEqual(t.category, 'Introduction')  # a marketing template
        self.assertTrue(AuditEntry.objects.filter(action='template.sync').exists())

    def test_the_list_shows_it_as_awaiting_approval_and_from_invytra(self):
        self.sync()
        with mock.patch('messaging.services.channel_status', return_value=ALL_ON):
            row = self.as_(self.owner).get('/api/templates').json()['templates'][0]
        self.assertEqual((row['state'], row['from_invytra']), ('awaiting_approval', True))

    def test_when_meta_approves_the_next_fetch_updates_it_and_repeating_changes_nothing(self):
        self.sync()
        self.assertEqual(self.sync().json()['unchanged'], 1)
        self.found = [invytra_template(status='approved')]
        r = self.sync()
        self.assertEqual((r.json()['updated'], r.json()['created']), (1, 0))
        self.assertEqual(MessageTemplate.objects.get().approval, 'approved')
        self.assertEqual(MessageTemplate.objects.count(), 1)

    def test_a_waiting_template_turns_approved_by_itself_when_the_list_is_opened(self):
        self.sync()  # created as awaiting approval
        self.found = [invytra_template(status='approved')]  # Meta approved it meanwhile; nobody presses Fetch
        cache.clear()
        with mock.patch('messaging.services.channel_status', return_value=ALL_ON):
            row = self.as_(self.owner).get('/api/templates').json()['templates'][0]
        self.assertEqual(row['state'], 'active')  # approved by Meta and switched on
        self.assertEqual(MessageTemplate.objects.get().approval, 'approved')
        self.assertTrue(AuditEntry.objects.filter(action='template.sync.auto').exists())

    def test_the_automatic_check_asks_at_most_once_a_minute_and_only_while_something_waits(self):
        self.sync()
        calls = self.templates.call_count
        template_sync.refresh_waiting()
        template_sync.refresh_waiting()
        self.assertEqual(self.templates.call_count, calls + 1)  # the second one was within the minute
        MessageTemplate.objects.update(approval='approved')
        cache.clear()
        template_sync.refresh_waiting()
        self.assertEqual(self.templates.call_count, calls + 1)  # nothing waiting, nothing asked

    def test_an_invytra_failure_never_stops_the_list_opening(self):
        self.sync()
        self.templates.side_effect = invytra.InvytraError('down', 'UNREACHABLE')
        cache.clear()
        with mock.patch('messaging.services.channel_status', return_value=ALL_ON):
            r = self.as_(self.owner).get('/api/templates')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(MessageTemplate.objects.get().approval, 'pending')

    def test_a_rejected_template_is_shown_as_rejected_and_cannot_be_used(self):
        self.found = [invytra_template(status='rejected')]
        self.sync()
        with mock.patch('messaging.services.channel_status', return_value=ALL_ON):
            row = self.as_(self.owner).get('/api/templates').json()['templates'][0]
        self.assertEqual(row['state'], 'rejected')

    def test_a_hand_made_template_with_the_same_name_is_adopted_not_duplicated(self):
        mine = MessageTemplate.objects.create(name='Greeting', channel='whatsapp', category='Follow-up', teams=['billing'], body='old words', approval='approved')
        self.sync()
        mine.refresh_from_db()
        self.assertEqual((MessageTemplate.objects.count(), mine.body, mine.approval, mine.teams, mine.provider_key),
                         (1, 'Hi {{first_name}}, welcome to Taxpolis!', 'pending', ['billing'], 'greeting|en'))

    def test_templates_with_blanks_we_cannot_map_are_skipped_and_named(self):
        self.found = [invytra_template(), invytra_template(name='odd', body='{{2}} before {{1}}')]
        r = self.sync()
        self.assertEqual((r.json()['created'], r.json()['skipped']), (1, ['odd']))

    def test_the_words_of_a_fetched_template_cannot_be_edited_here_but_its_teams_can(self):
        self.sync()
        t = MessageTemplate.objects.get()
        body = {'name': 'greeting', 'channel': 'whatsapp', 'category': 'Introduction', 'teams': ['support'], 'body': t.body, 'status': 'active'}
        self.assertEqual(self.as_(self.owner).put(f'/api/templates/{t.code}', body, format='json').status_code, 200)
        r = self.as_(self.owner).put(f'/api/templates/{t.code}', dict(body, body='Changed words {{first_name}}'), format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('comes from Invytra', str(r.json()))
        t.refresh_from_db()
        self.assertEqual((t.teams, t.approval, t.body), (['support'], 'pending', 'Hi {{first_name}}, welcome to Taxpolis!'))

    def test_a_fetched_template_cannot_be_ticked_approved_by_hand(self):
        self.sync()
        t = MessageTemplate.objects.get()
        r = self.as_(self.owner).post(f'/api/templates/{t.code}/approve', {}, format='json')
        self.assertEqual(r.status_code, 400)
        t.refresh_from_db()
        self.assertEqual(t.approval, 'pending')

    def test_only_people_who_manage_templates_can_fetch(self):
        self.assertIn(self.sync(self.anita).status_code, (400, 403))
        self.assertFalse(MessageTemplate.objects.exists())

    def test_without_the_key_it_says_so(self):
        with override_settings(INVYTRA_API_KEY=''):
            r = self.sync()
        self.assertEqual(r.status_code, 400)
        self.assertIn('not connected', str(r.json()).lower())
        self.templates.assert_not_called()

    def test_an_invytra_error_is_shown_in_plain_words(self):
        self.templates.side_effect = invytra.InvytraError(invytra.FRIENDLY['UNAUTHORIZED'], 'UNAUTHORIZED')
        r = self.sync()
        self.assertEqual(r.status_code, 400)
        self.assertIn('API key', str(r.json()))


@override_settings(INVYTRA_API_KEY='inv_test')
class FetchedTemplateSendsTests(LeadApiTestCase):
    def test_a_fetched_and_approved_template_goes_out_with_the_clients_first_name(self):
        self.addCleanup(mock.patch.stopall)
        cache.clear()
        self.addCleanup(cache.clear)
        approved = [invytra_template(status='approved')]
        mock.patch.object(invytra, 'templates', side_effect=lambda status='approved': list(approved)).start()
        mock.patch('messaging.services.channel_status', return_value=ALL_ON).start()
        send = mock.patch.object(invytra, 'send_template', return_value={'wamid': 'wamid.G1'}).start()
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_whatsapp=True)
        self.as_(self.owner).post('/api/templates/sync', {}, format='json')
        t = MessageTemplate.objects.get()
        name = self.lead_a.name.split()[0]
        r = self.as_(self.owner).post(f'/api/conversations/{self.lead_a.lead_id}/send',
                                      {'channel': 'whatsapp', 'subject': '', 'body': f'Hi {name}, welcome to Taxpolis!', 'template_id': t.code}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        args = send.call_args[0]
        self.assertEqual((args[1], args[2], args[3]), ('greeting', 'en', {'1': name}))
        self.assertEqual(ClientMessage.objects.get().external_id, 'wamid.G1')
