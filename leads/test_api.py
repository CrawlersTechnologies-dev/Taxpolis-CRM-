import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Profile, Role
from accounts.tests import TEST_KEY, make_token
from work.models import Notification, Task

from .models import Lead, LeadEvent, LeadSource


class LeadApiTestCase(TestCase):
    """People of each role, a few leads, and a client that signs in as anyone."""

    def setUp(self):
        fake_jwks = mock.Mock()
        fake_jwks.get_signing_key_from_jwt.return_value = SimpleNamespace(key=TEST_KEY.public_key())
        patcher = mock.patch('accounts.authentication.jwks_client', return_value=fake_jwks)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = APIClient()
        self.owner = self.person(Role.OWNER, 'Upaad')
        self.anita = self.person(Role.CALLER, 'Anita K.')
        self.dev = self.person(Role.CALLER, 'Dev S.')
        self.support = self.person(Role.SUPPORT, 'Meera J.')
        self.process = self.person(Role.PROCESS, 'Anita C.')
        self.compliance = self.person(Role.COMPLIANCE, 'Sunil R.')
        self.cpa = self.person(Role.CPA, 'R. Kapoor')
        self.mt = LeadSource.objects.get(prefix='MT')
        self.lead_a = Lead.objects.create(name='Imran Das', phone='+1 (703) 555-0101', email='imran@x.com',
                                          source=self.mt, owner=self.anita)
        self.lead_d = Lead.objects.create(name='Varun S.', phone='4255550102', source=self.mt, owner=self.dev)
        self.lead_new = Lead.objects.create(name='Pooja N.', phone='2485550103', source=self.mt)

    def person(self, role, name):
        return Profile.objects.create(supabase_user_id=uuid.uuid4(), email=f'{uuid.uuid4().hex[:8]}@t.local',
                                      full_name=name, role=role)

    def as_(self, profile, aal='aal2'):
        token = make_token(profile.supabase_user_id, aal=aal)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return self.client

    def ids(self, response):
        return {r['lead_id'] for r in response.json()['results']}


class WhoSeesWhatTests(LeadApiTestCase):
    def test_agent_sees_only_their_own_leads(self):
        r = self.as_(self.anita).get('/api/leads')
        self.assertEqual(self.ids(r), {self.lead_a.lead_id})

    def test_agent_cannot_open_another_agents_lead(self):
        self.assertEqual(self.as_(self.anita).get(f'/api/leads/{self.lead_d.lead_id}').status_code, 404)

    def test_owner_support_process_compliance_see_every_lead(self):
        for who in [self.owner, self.support, self.process, self.compliance]:
            self.assertEqual(len(self.ids(self.as_(who).get('/api/leads'))), 3, who.role)

    def test_cpa_sees_no_leads(self):
        self.assertEqual(self.as_(self.cpa).get('/api/leads').status_code, 403)
        self.assertEqual(self.as_(self.cpa).get(f'/api/leads/{self.lead_a.lead_id}').status_code, 404)

    def test_staff_without_two_factor_are_refused(self):
        self.assertEqual(self.as_(self.owner, aal='aal1').get('/api/leads').status_code, 403)

    def test_signed_out_is_refused(self):
        self.client.credentials()
        self.assertEqual(self.client.get('/api/leads').status_code, 401)


class AddAndEditTests(LeadApiTestCase):
    new = {'name': 'Zoya Thakur', 'phone': '(214) 555-0199', 'email': 'zoya@x.com', 'visa': 'H1B',
           'state': 'Texas', 'source': 'GA'}

    def test_owner_adds_a_lead_with_a_source_id_and_history(self):
        r = self.as_(self.owner).post('/api/leads', self.new, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()['lead_id'], 'GA-1000')
        self.assertTrue(r.json()['events'][0]['text'].startswith('Lead added by Upaad'))

    def test_duplicate_phone_or_email_is_blocked(self):
        same_phone = dict(self.new, phone='703.555.0101', email='other@x.com')
        r = self.as_(self.owner).post('/api/leads', same_phone, format='json')
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['duplicate_of'], self.lead_a.lead_id)
        same_email = dict(self.new, email=' IMRAN@X.com ')
        self.assertEqual(self.as_(self.owner).post('/api/leads', same_email, format='json').status_code, 409)

    def test_adding_with_an_agent_gives_them_a_task_and_notification(self):
        r = self.as_(self.owner).post('/api/leads', dict(self.new, owner=self.dev.id), format='json')
        self.assertEqual(r.json()['owner']['name'], 'Dev S.')
        self.assertTrue(Task.objects.filter(assignee=self.dev, title='First call: Zoya Thakur').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.dev, text='New lead assigned: Zoya Thakur').exists())

    def test_only_the_owner_can_add_or_edit(self):
        for who in [self.anita, self.support, self.compliance]:
            self.assertEqual(self.as_(who).post('/api/leads', self.new, format='json').status_code, 403, who.role)
        self.assertEqual(self.as_(self.anita).patch(f'/api/leads/{self.lead_a.lead_id}', {'name': 'X'},
                                                    format='json').status_code, 403)

    def test_bad_input_is_explained(self):
        r = self.as_(self.owner).post('/api/leads', dict(self.new, name='Z', phone='123', source='NOPE'), format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(set(r.json()), {'name', 'phone', 'source'})

    def test_owner_edits_and_edit_cannot_create_a_duplicate(self):
        url = f'/api/leads/{self.lead_new.lead_id}'
        r = self.as_(self.owner).patch(url, {'name': 'Pooja Naidu'}, format='json')
        self.assertEqual(r.json()['name'], 'Pooja Naidu')
        r = self.as_(self.owner).patch(url, {'phone': '7035550101'}, format='json')
        self.assertEqual(r.status_code, 409)


class AssignTests(LeadApiTestCase):
    def test_owner_assigns_many_leads_at_once(self):
        r = self.as_(self.owner).post('/api/leads/assign', {
            'lead_ids': [self.lead_new.lead_id, self.lead_d.lead_id], 'agent': self.anita.id}, format='json')
        self.assertEqual(r.json()['assigned'], 2)
        self.assertEqual(Lead.objects.filter(owner=self.anita).count(), 3)
        self.assertEqual(Task.objects.filter(assignee=self.anita, done=False).count(), 2)

    def test_reassigning_closes_the_old_agents_tasks(self):
        self.as_(self.owner).post('/api/leads/assign', {'lead_ids': [self.lead_new.lead_id], 'agent': self.dev.id},
                                  format='json')
        self.as_(self.owner).post('/api/leads/assign', {'lead_ids': [self.lead_new.lead_id], 'agent': self.anita.id},
                                  format='json')
        self.assertFalse(Task.objects.filter(assignee=self.dev, done=False).exists())
        self.assertTrue(Task.objects.filter(assignee=self.anita, done=False).exists())

    def test_only_the_owner_assigns_and_only_to_agents(self):
        body = {'lead_ids': [self.lead_new.lead_id], 'agent': self.anita.id}
        self.assertEqual(self.as_(self.anita).post('/api/leads/assign', body, format='json').status_code, 403)
        body['agent'] = self.support.id
        self.assertEqual(self.as_(self.owner).post('/api/leads/assign', body, format='json').status_code, 400)

    def test_unknown_lead_ids_are_reported(self):
        r = self.as_(self.owner).post('/api/leads/assign', {'lead_ids': ['MT-9999'], 'agent': self.anita.id},
                                      format='json')
        self.assertEqual(r.status_code, 404)


class StatusTests(LeadApiTestCase):
    def url(self, lead):
        return f'/api/leads/{lead.lead_id}/status'

    def test_agent_updates_their_lead_and_first_call_task_is_done(self):
        self.as_(self.owner).post('/api/leads/assign', {'lead_ids': [self.lead_new.lead_id], 'agent': self.anita.id},
                                  format='json')
        r = self.as_(self.anita).post(self.url(self.lead_new), {'status': 'interested'}, format='json')
        self.assertEqual(r.json()['status'], 'interested')
        self.assertEqual(r.json()['events'][0]['text'], 'Status set to Interested')
        self.assertFalse(Task.objects.filter(assignee=self.anita, lead=self.lead_new, done=False).exists())

    def test_call_back_needs_a_time(self):
        r = self.as_(self.anita).post(self.url(self.lead_a), {'status': 'callback'}, format='json')
        self.assertEqual(r.status_code, 400)
        when = (timezone.now() + timedelta(days=1)).isoformat()
        r = self.as_(self.anita).post(self.url(self.lead_a), {'status': 'callback', 'callback_at': when}, format='json')
        self.assertEqual(r.json()['status'], 'callback')

    def test_reason_is_kept_in_the_history(self):
        r = self.as_(self.anita).post(self.url(self.lead_a), {'status': 'dnc', 'note': 'Asked not to be called'},
                                      format='json')
        self.assertEqual(r.json()['events'][0]['text'], 'Status set to DNC · Asked not to be called')

    def test_client_status_is_not_picked_by_hand(self):
        self.assertEqual(self.as_(self.owner).post(self.url(self.lead_a), {'status': 'client'},
                                                   format='json').status_code, 400)

    def test_agents_cannot_touch_others_and_support_only_their_assigned(self):
        self.assertEqual(self.as_(self.anita).post(self.url(self.lead_d), {'status': 'dnc'},
                                                   format='json').status_code, 404)
        self.assertEqual(self.as_(self.support).post(self.url(self.lead_d), {'status': 'dnc'},
                                                     format='json').status_code, 403)
        self.assertEqual(self.as_(self.process).post(self.url(self.lead_d), {'status': 'dnc'},
                                                     format='json').status_code, 403)

    def test_owner_can_change_any_status(self):
        r = self.as_(self.owner).post(self.url(self.lead_d), {'status': 'no_answer'}, format='json')
        self.assertEqual(r.status_code, 200)


class RemarkAndNotifyTests(LeadApiTestCase):
    def test_remarks_by_agent_and_back_office_but_not_compliance(self):
        url = f'/api/leads/{self.lead_a.lead_id}/remarks'
        self.assertEqual(self.as_(self.anita).post(url, {'text': 'Asked for W-2'}, format='json').status_code, 200)
        self.assertEqual(self.as_(self.process).post(url, {'text': 'Docs look fine'}, format='json').status_code, 200)
        self.assertEqual(self.as_(self.compliance).post(url, {'text': 'x'}, format='json').status_code, 403)
        self.assertEqual(LeadEvent.objects.filter(lead=self.lead_a, kind='remark').count(), 2)

    def test_support_notifies_the_agent(self):
        url = f'/api/leads/{self.lead_a.lead_id}/notify'
        r = self.as_(self.support).post(url, {'text': 'Client called about W-2'}, format='json')
        self.assertEqual(r.status_code, 200)
        task = Task.objects.get(assignee=self.anita, title__startswith='Follow up on Imran Das')
        self.assertIn('Support team', task.title)
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='Client called').exists())

    def test_agents_cannot_notify_and_unassigned_leads_cannot_be_notified(self):
        url = f'/api/leads/{self.lead_a.lead_id}/notify'
        self.assertEqual(self.as_(self.anita).post(url, {'text': 'x'}, format='json').status_code, 403)
        url = f'/api/leads/{self.lead_new.lead_id}/notify'
        self.assertEqual(self.as_(self.support).post(url, {'text': 'x'}, format='json').status_code, 403)


class LeadIdAndSecondAgentTests(LeadApiTestCase):
    def test_owner_changes_a_lead_id_and_it_is_logged(self):
        r = self.as_(self.owner).post(f'/api/leads/{self.lead_a.lead_id}/lead-id', {'lead_id': 'ex-2041'}, format='json')
        self.assertEqual(r.json()['lead_id'], 'EX-2041')
        self.assertTrue(r.json()['events'][0]['text'].startswith(f'Lead ID changed from {self.lead_a.lead_id} to EX-2041'))
        self.assertEqual(self.as_(self.anita).get('/api/leads/EX-2041').status_code, 200)

    def test_lead_id_must_be_valid_and_unique(self):
        url = f'/api/leads/{self.lead_a.lead_id}/lead-id'
        self.assertEqual(self.as_(self.owner).post(url, {'lead_id': 'MT 12'}, format='json').status_code, 400)
        r = self.as_(self.owner).post(url, {'lead_id': self.lead_d.lead_id}, format='json')
        self.assertIn('already used', r.json()['lead_id'][0])
        self.assertEqual(self.as_(self.anita).post(url, {'lead_id': 'MT-5555'}, format='json').status_code, 403)

    def test_owner_names_and_removes_a_second_agent(self):
        url = f'/api/leads/{self.lead_a.lead_id}/second-agent'
        r = self.as_(self.owner).post(url, {'agent': self.dev.id}, format='json')
        self.assertEqual(r.json()['second_agent']['name'], 'Dev S.')
        self.assertEqual(r.json()['events'][0]['text'], 'Second agent set to Dev S. by Upaad')
        r = self.as_(self.owner).post(url, {'agent': None}, format='json')
        self.assertIsNone(r.json()['second_agent'])

    def test_assigning_to_the_second_agent_clears_the_label(self):
        self.as_(self.owner).post(f'/api/leads/{self.lead_a.lead_id}/second-agent', {'agent': self.dev.id}, format='json')
        self.as_(self.owner).post('/api/leads/assign', {'lead_ids': [self.lead_a.lead_id], 'agent': self.dev.id},
                                  format='json')
        r = self.as_(self.owner).get(f'/api/leads/{self.lead_a.lead_id}').json()
        self.assertEqual((r['owner']['name'], r['second_agent']), ('Dev S.', None))

    def test_second_agent_rules(self):
        url = f'/api/leads/{self.lead_a.lead_id}/second-agent'
        self.assertEqual(self.as_(self.owner).post(url, {'agent': self.anita.id}, format='json').status_code, 400)
        self.assertEqual(self.as_(self.anita).post(url, {'agent': self.dev.id}, format='json').status_code, 403)
        # A label only, like the prototype: it gives Dev no access to the lead.
        self.as_(self.owner).post(url, {'agent': self.dev.id}, format='json')
        self.assertEqual(self.as_(self.dev).get(f'/api/leads/{self.lead_a.lead_id}').status_code, 404)


class ListFilterTests(LeadApiTestCase):
    def test_lost_leads_hide_unless_asked_for(self):
        self.lead_d.status = 'dnc'
        self.lead_d.save()
        c = self.as_(self.owner)
        self.assertNotIn(self.lead_d.lead_id, self.ids(c.get('/api/leads')))
        self.assertEqual(self.ids(c.get('/api/leads?status=dnc')), {self.lead_d.lead_id})
        self.assertEqual(c.get('/api/leads').json()['counts']['all'], 2)

    def test_search_by_name_id_or_phone_digits(self):
        c = self.as_(self.owner)
        self.assertEqual(self.ids(c.get('/api/leads?q=imran')), {self.lead_a.lead_id})
        self.assertEqual(self.ids(c.get('/api/leads?q=555-0102')), {self.lead_d.lead_id})
        self.assertEqual(self.ids(c.get(f'/api/leads?q={self.lead_new.lead_id.lower()}')), {self.lead_new.lead_id})

    def test_filters_agent_unassigned_and_untouched(self):
        c = self.as_(self.owner)
        self.assertEqual(self.ids(c.get(f'/api/leads?agent={self.dev.id}')), {self.lead_d.lead_id})
        self.assertEqual(self.ids(c.get('/api/leads?agent=none')), {self.lead_new.lead_id})
        Lead.objects.filter(pk=self.lead_a.pk).update(last_touch_at=timezone.now() - timedelta(days=2))
        r = c.get('/api/leads?stale=1')
        self.assertEqual(self.ids(r), {self.lead_a.lead_id})
        self.assertTrue(r.json()['results'][0]['untouched'])

    def test_counts_for_the_summary_cards(self):
        self.lead_a.status = 'callback'
        self.lead_a.save()
        counts = self.as_(self.owner).get('/api/leads').json()['counts']
        self.assertEqual(counts, {'all': 3, 'callback': 1, 'interested': 0, 'moved': 0})

    def test_pages(self):
        for i in range(30):
            Lead.objects.create(name=f'L{i}', phone=f'90055501{i:02d}', source=self.mt)
        r = self.as_(self.owner).get('/api/leads?page_size=25&page=2').json()
        self.assertEqual((r['total'], r['pages'], r['page'], len(r['results'])), (33, 2, 2, 8))


class MetaTests(LeadApiTestCase):
    def test_owner_gets_agents_and_agents_do_not(self):
        meta = self.as_(self.owner).get('/api/leads/meta').json()
        self.assertEqual({a['name'] for a in meta['agents']}, {'Anita K.', 'Dev S.'})
        self.assertEqual(len(meta['sources']), 11)
        self.assertNotIn('client', [s['key'] for s in meta['settable_statuses']])
        self.assertEqual(self.as_(self.anita).get('/api/leads/meta').json()['agents'], [])

    def test_actions_follow_the_role(self):
        self.assertFalse(any(self.as_(self.compliance).get('/api/leads/meta').json()['can'].values()))
        can = self.as_(self.anita).get(f'/api/leads/{self.lead_a.lead_id}').json()['can']
        self.assertEqual((can['status'], can['remark'], can['assign'], can['call']), (True, True, False, True))

    def test_lead_page_flags(self):
        mine = self.as_(self.anita).get(f'/api/leads/{self.lead_a.lead_id}').json()
        self.assertTrue(mine['mine'])
        self.assertTrue(mine['can']['message'])
        other = self.as_(self.support).get(f'/api/leads/{self.lead_a.lead_id}').json()
        self.assertFalse(other['mine'])
        self.assertTrue(other['can']['notify'])
        Lead.objects.filter(pk=self.lead_a.pk).update(status='dnc')
        self.assertFalse(self.as_(self.anita).get(f'/api/leads/{self.lead_a.lead_id}').json()['can']['message'])
        self.assertFalse(self.as_(self.compliance).get(f'/api/leads/{self.lead_d.lead_id}').json()['can']['message'])

    def test_access_note_matches_the_prototype(self):
        self.assertEqual(self.as_(self.support).get('/api/leads/meta').json()['access_text'],
                         'You can view every lead, call, re-send document links, message clients by email, '
                         'WhatsApp and SMS, add remarks and notify the assigned agent. '
                         'Your Admin sets these permissions.')
        self.assertEqual(self.as_(self.compliance).get('/api/leads/meta').json()['access_text'],
                         'Read-only view of every lead.')
        self.assertEqual(self.as_(self.owner).get('/api/leads/meta').json()['access_text'], '')


class ListExtrasTests(LeadApiTestCase):
    def test_newest_first(self):
        rows = self.as_(self.owner).get('/api/leads').json()['results']
        self.assertEqual([r['lead_id'] for r in rows], [self.lead_new.lead_id, self.lead_d.lead_id, self.lead_a.lead_id])

    def test_lost_picks_all_three_and_status_counts(self):
        Lead.objects.filter(pk=self.lead_d.pk).update(status='wrong')
        Lead.objects.filter(pk=self.lead_new.pk).update(status='dnc')
        c = self.as_(self.owner)
        self.assertEqual(self.ids(c.get('/api/leads?status=lost')), {self.lead_d.lead_id, self.lead_new.lead_id})
        counts = c.get('/api/leads?count_only=1').json()
        self.assertEqual(counts['by_status'], {'active': 1, 'lost': 2, 'new': 1, 'no_answer': 0, 'callback': 0,
                                               'interested': 0})
        self.assertEqual(counts['total'], 1)

    def test_select_all_matching_is_for_assigners_only(self):
        ids = self.as_(self.owner).get('/api/leads?agent=none&ids_only=1').json()['lead_ids']
        self.assertEqual(ids, [self.lead_new.lead_id])
        self.assertEqual(self.as_(self.support).get('/api/leads?ids_only=1').status_code, 403)

    def test_row_buttons_follow_role_and_lead(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(status='dnc')
        rows = {r['lead_id']: r['can'] for r in self.as_(self.anita).get('/api/leads?status=dnc').json()['results']}
        self.assertEqual(rows[self.lead_a.lead_id], {'status': True, 'call': False, 'link': False,
                                                     'to_process': False})
        rows = {r['lead_id']: r['can'] for r in self.as_(self.support).get('/api/leads').json()['results']}
        self.assertEqual(rows[self.lead_d.lead_id], {'status': False, 'call': True, 'link': False,
                                                     'to_process': False})
        self.assertFalse(rows[self.lead_new.lead_id]['call'], 'unassigned leads cannot be called yet')
