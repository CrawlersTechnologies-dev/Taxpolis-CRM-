from datetime import timedelta

from django.utils import timezone

from accounts.models import Profile
from work.models import Notification

from .models import Message
from .tests import ChatTestCase


class ChatBellTests(ChatTestCase):
    def bell(self, who):
        return self.as_(who).get('/api/work/notifications').json()

    def badges(self, who):
        return self.as_(who).get('/api/work/badges').json()

    def read(self, who, channel):
        self.assertEqual(self.as_(who).post(f"/api/chat/channels/{channel['id']}/read", {}, format='json').status_code, 204)

    def test_a_message_reaches_the_other_persons_bell_and_opens_that_chat(self):
        c = self.dm(self.anita, self.dev)
        self.assertEqual(self.say(self.anita, c, 'Can you check TX-4101 today?').status_code, 201)
        d = self.bell(self.dev)
        self.assertEqual((d['unread'], d['items'][0]['text'], d['items'][0]['link'], d['items'][0]['read']),
                         (1, 'Anita K.: Can you check TX-4101 today?', f"chat/{c['id']}", False))
        self.assertEqual(self.bell(self.anita)['unread'], 0)  # not the sender

    def test_many_messages_make_one_bell_line_with_a_count_not_a_flood(self):
        c = self.dm(self.anita, self.dev)
        for text in ('one', 'two', 'three'):
            self.say(self.anita, c, text)
        d = self.bell(self.dev)
        self.assertEqual((d['unread'], len(d['items'])), (1, 1))
        self.assertEqual(d['items'][0]['text'], 'Anita K.: three (+2 more)')

    def test_opening_the_chat_clears_the_bell_and_the_next_message_starts_a_new_line(self):
        c = self.dm(self.anita, self.dev)
        self.say(self.anita, c, 'first')
        self.read(self.dev, c)
        self.assertEqual(self.bell(self.dev)['unread'], 0)
        self.say(self.anita, c, 'second')
        d = self.bell(self.dev)
        self.assertEqual((d['unread'], len(d['items']), d['items'][0]['text']), (1, 2, 'Anita K.: second'))

    def test_writing_in_a_chat_clears_my_own_notice_for_it(self):
        c = self.dm(self.anita, self.dev)
        self.say(self.anita, c, 'ping')
        self.say(self.dev, c, 'on it')  # replying counts as reading
        self.assertEqual(self.bell(self.dev)['unread'], 0)
        self.assertEqual(self.bell(self.anita)['unread'], 1)

    def test_a_group_message_names_the_group_and_reaches_everyone_else(self):
        g = self.group(self.owner, 'Filing desk', [self.anita, self.dev, self.support])
        self.say(self.anita, g, 'Lunch at 1?')
        for who in (self.owner, self.dev, self.support):
            self.assertEqual(self.bell(who)['items'][0]['text'], 'Anita K. in Filing desk: Lunch at 1?', who.full_name)
        self.assertEqual(self.bell(self.anita)['unread'], 0)

    def test_creating_a_group_or_adding_people_does_not_ring_the_bell(self):
        self.group(self.owner, 'Filing desk', [self.anita, self.dev])
        self.assertEqual(Notification.objects.filter(target__startswith='chat/').count(), 0)

    def test_long_messages_are_cut_in_the_bell(self):
        c = self.dm(self.anita, self.dev)
        self.say(self.anita, c, 'word ' * 60)
        text = self.bell(self.dev)['items'][0]['text']
        self.assertTrue(text.endswith('…'))
        self.assertLessEqual(len(text), len('Anita K.: ') + 80)

    def test_deactivated_people_and_roles_without_chat_hear_nothing(self):
        g = self.group(self.owner, 'Filing desk', [self.anita, self.dev])
        Profile.objects.filter(pk=self.dev.pk).update(status=Profile.Status.DEACTIVATED)
        self.say(self.anita, g, 'hello')
        self.assertEqual(Notification.objects.filter(recipient=self.dev).count(), 0)
        self.assertEqual(Notification.objects.filter(recipient=self.owner).count(), 1)

    def test_the_chat_counter_on_the_sidebar_follows_unread_messages(self):
        c = self.dm(self.anita, self.dev)
        self.assertNotIn('chat', self.badges(self.dev))
        self.say(self.anita, c, 'a')
        self.say(self.anita, c, 'b')
        self.assertEqual(self.badges(self.dev)['chat'], [2, 'red'])
        Message.objects.update(at=timezone.now() - timedelta(seconds=5))  # so "now" below is clearly later, whatever the clock's tick
        self.read(self.dev, c)
        self.assertNotIn('chat', self.badges(self.dev))

    def test_roles_without_chat_get_no_chat_counter(self):
        self.assertNotIn('chat', self.badges(self.compliance))

    def test_the_bell_text_never_holds_a_ssn_because_chat_refuses_them(self):
        c = self.dm(self.anita, self.dev)
        self.assertEqual(self.say(self.anita, c, 'SSN 123-45-6789').status_code, 400)
        self.assertEqual(Notification.objects.filter(recipient=self.dev).count(), 0)

    def test_other_bell_items_still_open_their_lead(self):
        from leads.models import Lead, LeadSource
        source = LeadSource.objects.first()
        lead = Lead.objects.create(name='Imran Das', phone='7035550101', source=source)
        Notification.objects.create(recipient=self.anita, text='Imran Das replied', lead=lead)
        self.assertEqual(self.bell(self.anita)['items'][0]['link'], f'lead/{lead.lead_id}')
