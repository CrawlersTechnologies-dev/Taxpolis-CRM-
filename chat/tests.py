import uuid
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Profile, Role, RolePermissions
from accounts.tests import sign_in
from audit.models import AuditEntry
from work.models import Notification
from cases import services as case_services
from leads.models import Lead, LeadSource

from .models import Channel, Member, Message


class ChatTestCase(TestCase):
    def person(self, role, name):
        return Profile.objects.create(email=f'{uuid.uuid4().hex[:8]}@t.local', full_name=name, role=role)

    def as_(self, profile, aal='aal2'):
        client = APIClient()
        sign_in(client, profile, aal=aal)
        return client

    def setUp(self):
        self.owner = self.person(Role.OWNER, 'Upaad')
        self.anita = self.person(Role.CALLER, 'Anita K.')
        self.dev = self.person(Role.CALLER, 'Dev S.')
        self.support = self.person(Role.SUPPORT, 'Farah S.')
        self.process = self.person(Role.PROCESS, 'Nandini P.')
        self.billing = self.person(Role.BILLING, 'Kiran B.')
        self.cpa = self.person(Role.CPA, 'Meera Rao')
        self.compliance = self.person(Role.COMPLIANCE, 'Sunil R.')

    def dm(self, who, other):
        r = self.as_(who).post('/api/chat/dm', {'user_id': other.pk}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def group(self, who, name, members):
        r = self.as_(who).post('/api/chat/groups', {'name': name, 'members': [m.pk for m in members]}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def say(self, who, channel, text):
        return self.as_(who).post(f"/api/chat/channels/{channel['id']}/send", {'text': text}, format='json')


class WhoCanChatTests(ChatTestCase):
    def test_roles_with_the_switch_chat_others_do_not(self):
        for who in (self.cpa, self.compliance):
            c = self.as_(who)
            self.assertEqual(c.get('/api/chat/channels').status_code, 403, who.role)
            self.assertEqual(c.get('/api/chat/people').status_code, 403, who.role)
            self.assertEqual(c.post('/api/chat/dm', {'user_id': self.anita.pk}, format='json').status_code, 403, who.role)
        for who in (self.owner, self.anita, self.support, self.process, self.billing):
            self.assertEqual(self.as_(who).get('/api/chat/channels').status_code, 200, who.role)

    def test_people_list_has_only_active_chat_staff(self):
        Profile.objects.filter(pk=self.dev.pk).update(status='deactivated')
        names = {p['name'] for p in self.as_(self.anita).get('/api/chat/people').json()['people']}
        self.assertEqual(names, {'Upaad', 'Farah S.', 'Nandini P.', 'Kiran B.'})  # not herself, CPA, Compliance or a deactivated account

    def test_needs_sign_in_and_two_factor(self):
        self.assertEqual(APIClient().get('/api/chat/channels').status_code, 401)
        self.assertEqual(self.as_(self.anita, aal='aal1').get('/api/chat/channels').status_code, 403)

    def test_roles_screen_switch_can_give_a_role_chat(self):
        RolePermissions.objects.create(role='cpa', changes={'mod.chat': True})
        self.assertEqual(self.as_(self.cpa).get('/api/chat/channels').status_code, 200)
        self.assertIn('Meera Rao', {p['name'] for p in self.as_(self.anita).get('/api/chat/people').json()['people']})


class DirectMessageTests(ChatTestCase):
    def test_opening_a_dm_twice_gives_the_same_chat_from_either_side(self):
        a = self.dm(self.anita, self.process)
        self.assertEqual(self.dm(self.anita, self.process)['id'], a['id'])
        self.assertEqual(self.dm(self.process, self.anita)['id'], a['id'])
        self.assertEqual(Channel.objects.count(), 1)
        self.assertEqual((a['kind'], a['name'], a['subtitle']), ('dm', 'Nandini P.', 'Process team'))
        self.assertEqual(self.as_(self.process).get(f"/api/chat/channels/{a['id']}").json()['name'], 'Anita K.')

    def test_bad_dm_targets(self):
        for target in (self.anita.pk, self.cpa.pk, self.compliance.pk, 9999, 'x'):
            r = self.as_(self.anita).post('/api/chat/dm', {'user_id': target}, format='json')
            self.assertEqual(r.status_code, 400, target)
        self.assertFalse(Channel.objects.exists())

    def test_messages_arrive_and_unread_counts_work(self):
        ch = self.dm(self.anita, self.process)
        self.assertEqual(self.say(self.anita, ch, 'Please check TX-4101').status_code, 201)
        self.say(self.anita, ch, 'And the W-2')
        listed = self.as_(self.process).get('/api/chat/channels').json()['channels']
        self.assertEqual((listed[0]['unread'], listed[0]['last']['text']), (2, 'And the W-2'))
        self.assertEqual(self.as_(self.anita).get('/api/chat/channels').json()['channels'][0]['unread'], 0)  # your own don't count
        self.assertEqual(self.as_(self.process).post(f"/api/chat/channels/{ch['id']}/read").status_code, 204)
        self.assertEqual(self.as_(self.process).get('/api/chat/channels').json()['channels'][0]['unread'], 0)

    def test_polling_returns_only_new_messages(self):
        ch = self.dm(self.anita, self.process)
        first = self.say(self.anita, ch, 'one').json()
        self.say(self.anita, ch, 'two')
        new = self.as_(self.process).get(f"/api/chat/channels/{ch['id']}", {'after': first['id']}).json()['messages']
        self.assertEqual([m['text'] for m in new], ['two'])


class PrivacyTests(ChatTestCase):
    def test_only_members_can_open_read_or_write_even_the_owner(self):
        ch = self.dm(self.anita, self.process)
        self.say(self.anita, ch, 'private words')
        for who in (self.owner, self.dev, self.support):
            c = self.as_(who)
            self.assertEqual(c.get(f"/api/chat/channels/{ch['id']}").status_code, 404, who.role)
            self.assertEqual(c.post(f"/api/chat/channels/{ch['id']}/send", {'text': 'hi'}, format='json').status_code, 404, who.role)
            self.assertEqual(c.post(f"/api/chat/channels/{ch['id']}/read").status_code, 404, who.role)
            self.assertEqual(c.get('/api/chat/channels').json()['channels'], [], who.role)
        self.assertEqual(Message.objects.count(), 1)

    def test_search_finds_messages_only_in_my_chats(self):
        mine = self.dm(self.anita, self.process)
        other = self.dm(self.dev, self.billing)
        self.say(self.anita, mine, 'the refund question')
        self.say(self.dev, other, 'the refund secret')
        found = self.as_(self.anita).get('/api/chat/channels', {'q': 'refund'}).json()['channels']
        self.assertEqual([c['id'] for c in found], [mine['id']])
        self.assertEqual(self.as_(self.anita).get('/api/chat/channels', {'q': 'nandini'}).json()['channels'][0]['id'], mine['id'])
        self.assertEqual(self.as_(self.anita).get('/api/chat/channels', {'q': 'zzz'}).json()['channels'], [])


class SendingRulesTests(ChatTestCase):
    def test_bad_messages_are_refused(self):
        ch = self.dm(self.anita, self.process)
        for text in ('  ', 'My SSN is 123-45-6789', 'acct 0012345678901234', 'x' * 2001):
            self.assertEqual(self.say(self.anita, ch, text).status_code, 400, text[:20])
        self.assertFalse(Message.objects.exists())

    def test_phone_numbers_and_case_ids_are_fine(self):
        ch = self.dm(self.anita, self.process)
        self.assertEqual(self.say(self.anita, ch, 'Call +91 98765 43210 about TX-4101').status_code, 201)

    def test_case_ids_link_only_when_the_reader_can_open_the_case(self):
        mt = LeadSource.objects.get(prefix='MT')
        lead = Lead.objects.create(name='Aarav Mehta', phone='2145550101', email='a@x.com', source=mt, owner=self.anita)
        case, _ = case_services.get_or_create_case(lead, self.anita)
        ch = self.dm(self.process, self.dev)
        self.say(self.process, ch, f'Look at {case.case_id} and TX-9999')
        self.assertEqual(self.as_(self.process).get(f"/api/chat/channels/{ch['id']}").json()['cases'], [case.case_id])  # Process sees all cases
        self.assertEqual(self.as_(self.dev).get(f"/api/chat/channels/{ch['id']}").json()['cases'], [])  # Dev isn't the agent on this case


class GroupTests(ChatTestCase):
    def test_creating_a_group(self):
        g = self.group(self.support, 'Billing + Support', [self.billing])
        self.assertEqual((g['kind'], g['name'], g['subtitle'], g['can_edit']), ('group', 'Billing + Support', '3 members', True))
        self.assertEqual(sorted(m['name'] for m in g['members']), ['Farah S.', 'Kiran B.', 'Upaad'])  # the Owner joins every group
        self.assertEqual(g['messages'][0]['by'], None)
        self.assertIn('created the group', g['messages'][0]['text'])
        self.assertTrue(AuditEntry.objects.filter(action='chat.group_create').exists())

    def test_agents_cannot_create_groups_until_the_roles_screen_allows_it(self):
        r = self.as_(self.anita).post('/api/chat/groups', {'name': 'Agents', 'members': [self.dev.pk]}, format='json')
        self.assertEqual(r.status_code, 403)
        RolePermissions.objects.create(role='caller', changes={'chat.groups': True})
        self.assertEqual(self.as_(self.anita).post('/api/chat/groups', {'name': 'Agents', 'members': [self.dev.pk]}, format='json').status_code, 201)

    def test_bad_groups_are_refused(self):
        for data in ({'name': 'x', 'members': [self.dev.pk]}, {'name': 'Fine name', 'members': []}, {'name': 'Fine name', 'members': [self.cpa.pk]},
                     {'name': 'Fine name', 'members': [self.support.pk]}):  # the last one is just the creator again
            self.assertEqual(self.as_(self.support).post('/api/chat/groups', data, format='json').status_code, 400, data)
        self.assertFalse(Channel.objects.exists())

    def test_group_members_see_it_and_messages(self):
        g = self.group(self.owner, 'All staff', [self.anita, self.dev])
        self.say(self.owner, g, 'Morning team')
        self.assertEqual(self.as_(self.dev).get(f"/api/chat/channels/{g['id']}").json()['messages'][-1]['text'], 'Morning team')
        self.assertEqual(self.as_(self.dev).get('/api/chat/channels').json()['channels'][0]['unread'], 1)  # system lines don't count

    def test_creator_edits_adds_removes_and_renames(self):
        g = self.group(self.support, 'Old name', [self.billing, self.process])
        r = self.as_(self.support).put(f"/api/chat/channels/{g['id']}", {'name': 'New name', 'members': [self.support.pk, self.billing.pk, self.anita.pk]}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual((d['name'], sorted(m['name'] for m in d['members'])), ('New name', ['Anita K.', 'Farah S.', 'Kiran B.', 'Upaad']))
        texts = [m['text'] for m in d['messages'] if m['by'] is None]
        self.assertTrue(any('renamed' in t for t in texts) and any('added Anita K.' in t for t in texts) and any('removed Nandini P.' in t for t in texts))
        self.assertEqual(self.as_(self.process).get(f"/api/chat/channels/{g['id']}").status_code, 404)  # removed: no longer sees it
        self.assertTrue(AuditEntry.objects.filter(action='chat.group_edit').exists())

    def test_only_creator_or_owner_may_edit(self):
        g = self.group(self.support, 'Team', [self.billing, self.process])
        body = {'name': 'Hijacked', 'members': [self.billing.pk, self.process.pk]}
        self.assertEqual(self.as_(self.billing).put(f"/api/chat/channels/{g['id']}", body, format='json').status_code, 403)
        self.assertEqual(self.as_(self.anita).put(f"/api/chat/channels/{g['id']}", body, format='json').status_code, 404)  # not a member
        self.assertEqual(Channel.objects.get().name, 'Team')

    def test_the_owner_may_edit_but_stays_in_the_group(self):
        g = self.group(self.support, 'Team', [self.billing, self.process])
        r = self.as_(self.owner).put(f"/api/chat/channels/{g['id']}", {'name': 'Team', 'members': [self.support.pk, self.billing.pk]}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(sorted(m['name'] for m in r.json()['members']), ['Farah S.', 'Kiran B.', 'Upaad'])
        # the creator can't take the Owner out either, and the Owner can't leave
        r = self.as_(self.support).put(f"/api/chat/channels/{g['id']}", {'name': 'Team', 'members': [self.support.pk, self.billing.pk]}, format='json')
        self.assertIn('Upaad', [m['name'] for m in r.json()['members']])
        self.assertEqual(self.as_(self.owner).post(f"/api/chat/channels/{g['id']}/leave").status_code, 400)
        self.assertFalse(self.as_(self.owner).get(f"/api/chat/channels/{g['id']}").json()['can_leave'])

    def test_a_group_needs_two_people(self):
        g = self.group(self.support, 'Team', [self.billing])
        r = self.as_(self.support).put(f"/api/chat/channels/{g['id']}", {'name': 'Team', 'members': [self.support.pk]}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_leaving(self):
        g = self.group(self.support, 'Team', [self.billing, self.process])
        self.assertEqual(self.as_(self.process).post(f"/api/chat/channels/{g['id']}/leave").status_code, 204)
        self.assertEqual(self.as_(self.process).get(f"/api/chat/channels/{g['id']}").status_code, 404)
        self.assertIn('Nandini P. left the group', [m['text'] for m in self.as_(self.support).get(f"/api/chat/channels/{g['id']}").json()['messages']])
        self.assertEqual(self.as_(self.billing).post(f"/api/chat/channels/{g['id']}/leave").status_code, 400)  # only two left
        self.assertTrue(AuditEntry.objects.filter(action='chat.group_leave').exists())

    def test_dms_cannot_be_left_or_edited(self):
        ch = self.dm(self.anita, self.process)
        self.assertEqual(self.as_(self.anita).post(f"/api/chat/channels/{ch['id']}/leave").status_code, 400)
        self.assertEqual(self.as_(self.anita).put(f"/api/chat/channels/{ch['id']}", {'name': 'x1', 'members': [self.process.pk]}, format='json').status_code, 400)

    def test_message_text_is_never_in_the_audit_log(self):
        g = self.group(self.support, 'Team', [self.billing])
        self.say(self.support, g, 'a very private sentence')
        self.assertFalse(AuditEntry.objects.filter(record__contains='private').exists())
        self.assertFalse(AuditEntry.objects.filter(action__startswith='chat.send').exists())


class UnreadTests(ChatTestCase):
    def test_old_messages_before_last_read_do_not_count(self):
        ch = self.dm(self.anita, self.process)
        self.say(self.anita, ch, 'old')
        Message.objects.update(at=timezone.now() - timedelta(hours=2))
        Member.objects.filter(profile=self.process).update(last_read_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(self.as_(self.process).get('/api/chat/channels').json()['channels'][0]['unread'], 0)
        self.say(self.anita, ch, 'new')
        self.assertEqual(self.as_(self.process).get('/api/chat/channels').json()['channels'][0]['unread'], 1)


class OwnerSeesAllTests(ChatTestCase):
    """The client's decision (8 Dec 2026): the Owner is in every group and can read staff direct chats, read only and audited."""

    def test_groups_made_before_the_rule_get_the_owner_when_they_open_team_chat(self):
        g = self.group(self.support, 'Old team', [self.billing, self.process])
        Member.objects.filter(channel_id=g['id'], profile=self.owner).delete()  # as if made before the rule
        names = [c['name'] for c in self.as_(self.owner).get('/api/chat/channels').json()['channels']]
        self.assertIn('Old team', names)
        texts = [m['text'] for m in self.as_(self.support).get(f"/api/chat/channels/{g['id']}").json()['messages']]
        self.assertIn('Upaad (Owner) was added automatically', texts)

    def test_the_owner_gets_the_bell_for_group_messages(self):
        g = self.group(self.support, 'Team', [self.billing, self.process])
        self.say(self.billing, g, 'Invoice for TX-4101 is out')
        self.assertTrue(Notification.objects.filter(recipient=self.owner, text__contains='Invoice for TX-4101').exists())

    def test_the_owner_reads_staff_direct_chats_read_only_and_each_opening_is_audited(self):
        ch = self.dm(self.anita, self.process)
        self.say(self.anita, ch, 'Can you check the W-2?')
        rows = self.as_(self.owner).get('/api/chat/staff-dms').json()['channels']
        self.assertEqual([r['name'] for r in rows], ['Anita K. ↔ Nandini P.'])
        d = self.as_(self.owner).get(f"/api/chat/staff-dms/{ch['id']}").json()
        self.assertTrue(d['read_only'])
        self.assertEqual([m['text'] for m in d['messages']], ['Can you check the W-2?'])
        self.assertTrue(AuditEntry.objects.filter(action='chat.owner_read', record='Anita K. ↔ Nandini P.').exists())
        # read only: the Owner can't write in it, and isn't made a member
        self.assertEqual(self.as_(self.owner).post(f"/api/chat/channels/{ch['id']}/send", {'text': 'hi'}, format='json').status_code, 404)
        self.assertFalse(Member.objects.filter(channel_id=ch['id'], profile=self.owner).exists())

    def test_only_the_owner_has_the_staff_direct_chats_view(self):
        ch = self.dm(self.anita, self.process)
        for who in (self.support, self.billing, self.dev):
            self.assertEqual(self.as_(who).get('/api/chat/staff-dms').status_code, 404)
            self.assertEqual(self.as_(who).get(f"/api/chat/staff-dms/{ch['id']}").status_code, 404)
        self.assertFalse(self.as_(self.support).get('/api/chat/channels').json()['can_read_all'])
        self.assertTrue(self.as_(self.owner).get('/api/chat/channels').json()['can_read_all'])
