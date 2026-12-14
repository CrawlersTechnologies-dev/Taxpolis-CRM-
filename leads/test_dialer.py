from datetime import timedelta

from django.utils import timezone

from audit.models import AuditEntry

from .models import Lead, LeadCall
from .test_api import LeadApiTestCase


class DialerTests(LeadApiTestCase):
    def get(self, path, who=None):
        return self.as_(who or self.anita).get('/api/leads/' + path)

    def log(self, lead, outcome, who=None, **extra):
        return self.as_(who or self.anita).post('/api/leads/dialer', {'lead': lead.lead_id, 'outcome': outcome, **extra}, format='json')

    def test_queue_shows_only_my_callable_leads_new_first(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(status='new')
        Lead.objects.create(name='No Consent', phone='3105550101', source=self.mt, owner=self.anita, consent_call=False)
        Lead.objects.create(name='Stop', phone='3105550102', source=self.mt, owner=self.anita, status='dnc')
        Lead.objects.create(name='Done', phone='3105550103', source=self.mt, owner=self.anita, status='not_interested')
        d = self.get('dialer').json()
        self.assertEqual([r['name'] for r in d['queue']], ['Imran Das'])
        self.assertEqual(d['counts']['all'], 1)

    def test_the_agent_picks_which_lists_to_dial_and_can_mix_them(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(status='new')
        Lead.objects.create(name='Ring Back', phone='3105550111', source=self.mt, owner=self.anita, status='callback', callback_at=timezone.now() + timedelta(days=1))
        Lead.objects.create(name='Keen', phone='3105550112', source=self.mt, owner=self.anita, status='interested')
        d = self.get('dialer?set=new,callback').json()
        self.assertEqual(sorted(r['name'] for r in d['queue']), ['Imran Das', 'Ring Back'])
        self.assertEqual((d['queue_total'], d['chosen']), (2, ['new', 'callback']))
        self.assertEqual(self.get('dialer?set=interested').json()['queue_total'], 1)
        for odd in ('', 'nonsense', 'all'):  # nothing or anything unknown means every list
            self.assertEqual(self.get('dialer?set=' + odd).json()['queue_total'], 3)

    def test_each_queue_row_has_consent_the_last_three_calls_and_what_i_may_do(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(status='new', consent_whatsapp=False, last_touch_at=timezone.now() - timedelta(days=2))
        for outcome in ('no_answer', 'no_answer', 'no_answer', 'callback'):
            LeadCall.objects.create(lead=self.lead_a, by=self.anita, outcome=outcome, minutes=1)
        row = self.get('dialer').json()['queue'][0]
        self.assertFalse(row['consent_wa'])
        self.assertTrue(row['untouched'])
        self.assertEqual(len(row['last_calls']), 3)
        self.assertEqual(row['case_id'], None)
        self.assertEqual(set(row['can']), {'link', 'reshare', 'to_process', 'message'})
        self.assertTrue(row['can']['link'] and row['can']['to_process'])

    def test_a_due_callback_comes_first(self):
        a = Lead.objects.create(name='Later', phone='3105550104', source=self.mt, owner=self.anita, status='callback', callback_at=timezone.now() + timedelta(days=1))
        b = Lead.objects.create(name='Due', phone='3105550105', source=self.mt, owner=self.anita, status='callback', callback_at=timezone.now() - timedelta(hours=1))
        names = [r['name'] for r in self.get('dialer').json()['queue']]
        self.assertEqual(names[0], 'Due')
        self.assertTrue(self.get('dialer').json()['queue'][0]['due'])

    def test_logging_a_call_saves_it_and_moves_the_lead(self):
        r = self.log(self.lead_a, 'interested', minutes=4, notes='Wants a quote')
        self.assertEqual(r.status_code, 201)
        self.lead_a.refresh_from_db()
        self.assertEqual(self.lead_a.status, 'interested')
        c = LeadCall.objects.get()
        self.assertEqual((c.minutes, c.by), (4, self.anita))
        self.assertTrue(AuditEntry.objects.filter(action='lead.call').exists())
        self.assertEqual(self.get('dialer').json()['today'], 1)

    def test_callback_needs_a_future_time(self):
        self.assertEqual(self.log(self.lead_a, 'callback').status_code, 400)
        self.assertEqual(self.log(self.lead_a, 'callback', callback_at='2020-01-01T10:00:00Z').status_code, 400)
        when = (timezone.now() + timedelta(days=1)).isoformat()
        self.assertEqual(self.log(self.lead_a, 'callback', callback_at=when).status_code, 201)
        self.lead_a.refresh_from_db()
        self.assertIsNotNone(self.lead_a.callback_at)

    def test_do_not_call_outcome_takes_it_off_the_queue(self):
        self.log(self.lead_a, 'dnc')
        self.assertEqual(self.get('dialer').json()['queue'], [])

    def test_cannot_call_someone_elses_lead_or_use_a_bad_outcome(self):
        self.assertEqual(self.log(self.lead_d, 'interested').status_code, 400)  # Dev's lead
        self.assertEqual(self.log(self.lead_a, 'hacked').status_code, 400)
        self.assertEqual(LeadCall.objects.count(), 0)
        for who in (self.process, self.cpa, self.compliance):
            self.assertEqual(self.get('dialer', who).status_code, 403, who.role)

    def test_analytics_for_an_agent_and_for_the_owner(self):
        self.log(self.lead_a, 'interested', minutes=3)
        Lead.objects.filter(pk=self.lead_d.pk).update(status='new')
        self.log(self.lead_d, 'no_answer', who=self.dev)
        mine = self.get('analytics').json()
        self.assertEqual((mine['kpis']['calls'], mine['kpis']['interested'], mine['kpis']['minutes']), (1, 1, 3))
        self.assertFalse(mine['all_scope'])
        self.assertNotIn('agents', mine)
        allc = self.get('analytics?range=all', self.owner).json()
        self.assertEqual(allc['kpis']['calls'], 2)
        self.assertEqual({a['name']: a['calls'] for a in allc['agents']}, {'Anita K.': 1, 'Dev S.': 1})
        one = self.get(f'analytics?agent={self.dev.pk}', self.owner).json()
        self.assertEqual(one['kpis']['calls'], 1)

    def test_today_range_and_the_funnel_numbers(self):
        self.log(self.lead_a, 'interested', minutes=2)
        d = self.get('analytics?range=1').json()
        self.assertEqual((d['range'], d['kpis']['calls'], d['kpis']['handled']), ('1', 1, 1))
        funnel = {x['label']: x['n'] for x in d['pipeline']}
        self.assertEqual(funnel['Contacted'], 1)
        self.assertIn('Sent to Process', funnel)

    def test_a_long_queue_shows_only_the_next_calls_but_counts_all_of_them(self):
        from unittest import mock
        for i in range(5):
            Lead.objects.create(name=f'Extra {i}', phone=f'31055502{i:02d}', source=self.mt, owner=self.anita, status='new')
        with mock.patch('leads.dialer.QUEUE_LIMIT', 3):
            d = self.get('dialer').json()
        self.assertEqual(len(d['queue']), 3)
        self.assertGreaterEqual(d['queue_total'], 5)
        self.assertEqual(d['counts']['all'], d['queue_total'])

    def test_the_dialer_lists_my_recent_calls_newest_first(self):
        self.log(self.lead_a, 'interested', minutes=4)
        self.log(self.lead_a, 'no_answer')
        recent = self.get('dialer').json()['recent']
        self.assertEqual([r['outcome'] for r in recent], ['No answer', 'Interested'])
        self.assertEqual(recent[1]['minutes'], 4)
        self.assertEqual(self.get('dialer', self.dev).json()['recent'], [])  # another agent's calls are not mine

    def test_the_dialer_shows_todays_session_numbers(self):
        self.log(self.lead_a, 'interested', minutes=4)
        st = self.get('dialer').json()['stats']
        self.assertEqual((st['calls'], st['connected'], st['minutes']), (1, 1, 4))

    def test_referrals_show_friends_i_added_who_was_referred_and_each_agents_numbers(self):
        from billing.models import Referral
        from cases import services as case_services
        case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        case.status, case.ref_code = 'in_progress', 'ANI11'
        case.save()
        friend = Lead.objects.create(name='Fred Friend', phone='3105550199', source=self.mt, owner=self.anita)
        Referral.objects.create(lead=friend, referrer=case, added_by=self.anita, via='WhatsApp')
        d = self.get('agent-referrals').json()
        self.assertEqual([(x['name'], x['via']) for x in d['added']], [('Fred Friend', 'WhatsApp')])
        self.assertEqual(d['referred'][0]['agent'], 'Anita K.')
        anita = next(a for a in d['by_agent'] if a['name'] == 'Anita K.')
        self.assertEqual((anita['friends'], anita['won'], anita['asks'], anita['me']), (1, 0, 0, True))
        self.assertEqual(d['by_agent'][0]['name'], 'Anita K.')  # most signups first
        self.assertEqual(d['added'][0]['agent'], 'Anita K.')

    def test_the_leaderboard_lists_every_agent_but_my_clients_stay_mine(self):
        from cases import services as case_services
        case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        case.status, case.ref_code = 'in_progress', 'ANI11'
        case.save()
        self.as_(self.anita).post('/api/leads/agent-referrals/ask', {'case': case.case_id, 'channel': 'SMS'}, format='json')
        d = self.get('agent-referrals', self.dev).json()
        self.assertEqual(d['clients'], [])  # Anita's client is not Dev's
        self.assertFalse(d['all'])
        board = {a['name']: a for a in d['by_agent']}
        self.assertEqual(board['Anita K.']['asks'], 1)
        self.assertFalse(board['Anita K.']['me'])

    def test_opening_a_referral_link_is_counted_on_the_page_without_signing_in(self):
        from billing.models import ReferralOpen
        from cases import services as case_services
        case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        case.status, case.ref_code = 'in_progress', 'ANI11'
        case.save()
        self.client.credentials()  # nobody signed in: the public sign-up page
        self.assertEqual(self.client.post('/api/portal/ref-open', {'code': 'ani11'}, format='json').status_code, 204)
        self.assertEqual(self.client.post('/api/portal/ref-open', {'code': 'NOPE'}, format='json').status_code, 204)  # same answer, nothing saved
        self.assertEqual(ReferralOpen.objects.count(), 1)
        d = self.get('agent-referrals').json()
        self.assertEqual((d['kpis']['opens'], d['kpis']['asks']), (1, 0))
        # opens after the last ask show beside it
        self.as_(self.anita).post('/api/leads/agent-referrals/ask', {'case': case.case_id, 'channel': 'WhatsApp'}, format='json')
        self.client.credentials()
        self.client.post('/api/portal/ref-open', {'code': 'ANI11'}, format='json')
        d = self.get('agent-referrals').json()
        self.assertEqual((d['kpis']['opens'], d['kpis']['asks']), (2, 1))
        self.assertEqual(d['clients'][0]['last_asked']['opens'], 1)

    def test_an_agent_records_asking_a_client_to_refer_and_the_screen_shows_when(self):
        from cases import services as case_services
        case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        case.status, case.ref_code = 'in_progress', 'ANI11'
        case.save()
        self.assertIsNone(self.get('agent-referrals').json()['clients'][0]['last_asked'])
        r = self.as_(self.anita).post('/api/leads/agent-referrals/ask', {'case': case.case_id, 'channel': 'WhatsApp'}, format='json')
        self.assertEqual(r.status_code, 201)
        asked = self.get('agent-referrals').json()['clients'][0]['last_asked']
        self.assertEqual((asked['channel'], asked['by']), ('WhatsApp', 'Anita K.'))
        self.assertTrue(AuditEntry.objects.filter(action='referral.ask').exists())
        for bad in ({'case': case.case_id, 'channel': 'Pigeon'}, {'case': 'TX-0000', 'channel': 'Email'}):
            self.assertEqual(self.as_(self.anita).post('/api/leads/agent-referrals/ask', bad, format='json').status_code, 400)
        # another agent cannot record an ask for a client who is not theirs
        self.assertEqual(self.as_(self.dev).post('/api/leads/agent-referrals/ask', {'case': case.case_id, 'channel': 'Email'}, format='json').status_code, 400)

    def test_the_screens_can_ask_whether_this_person_may_add_a_referred_friend(self):
        self.assertTrue(self.get('meta').json()['can']['ref_add'])  # agents may by default
        self.assertFalse(self.get('meta', self.compliance).json()['can']['ref_add'])

    def test_agent_referrals_list_only_my_clients(self):
        self.assertEqual(self.get('agent-referrals').status_code, 200)
        self.assertEqual(self.get('agent-referrals').json()['kpis']['clients'], 0)
        self.assertEqual(self.get('agent-referrals', self.cpa).status_code, 403)
