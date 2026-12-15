from datetime import timedelta

from django.utils import timezone

from leads.models import Lead
from leads.test_api import LeadApiTestCase

from .models import Notification, Task


class HomeTests(LeadApiTestCase):
    def assign_new_lead_to_anita(self):
        self.as_(self.owner).post('/api/leads/assign', {'lead_ids': [self.lead_new.lead_id], 'agent': self.anita.id},
                                  format='json')

    def test_agent_home_has_cards_tasks_and_updates(self):
        self.assign_new_lead_to_anita()
        home = self.as_(self.anita).get('/api/work/home').json()
        self.assertEqual(home['cards'][0], ['My open leads', 2])
        self.assertEqual(home['open_tasks'], 1)
        task = home['tasks'][0]
        self.assertEqual((task['title'], task['link']), ('First call: Pooja N.', f'lead/{self.lead_new.lead_id}'))
        self.assertEqual(home['updates'][0]['text'], 'New lead assigned: Pooja N.')

    def test_a_cpa_task_opens_the_case_not_a_lead_page_the_cpa_cannot_see(self):
        from cases import services as case_services
        case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        Task.objects.create(title='Prepare quotation: Imran', assignee=self.cpa, lead=self.lead_a, due_at=timezone.now() + timedelta(days=1))
        Task.objects.create(title='No case for this one', assignee=self.cpa, lead=self.lead_new, due_at=timezone.now() + timedelta(days=1))
        links = {t['title']: t['link'] for t in self.as_(self.cpa).get('/api/work/home').json()['tasks']}
        self.assertEqual(links['Prepare quotation: Imran'], f'case/{case.case_id}')
        self.assertIsNone(links['No case for this one'])  # nothing the CPA could open, so no broken link
        agent_links = {t['title']: t['link'] for t in self.as_(self.anita).get('/api/work/home').json()['tasks']}
        self.assertTrue(all(l is None or l.startswith('lead/') for l in agent_links.values()))  # agents still open the lead

    def test_other_roles_get_their_own_cards(self):
        self.assertEqual([c[0] for c in self.as_(self.support).get('/api/work/home').json()['cards']],
                         ['Signatures pending', 'Signed · verify', 'Open tickets', 'Unread chats'])
        self.assertEqual(self.as_(self.owner).get('/api/work/home').json()['cards'], [])

    def test_tick_and_untick_your_own_task(self):
        self.assign_new_lead_to_anita()
        task = Task.objects.get(assignee=self.anita)
        url = f'/api/work/tasks/{task.id}/toggle'
        self.assertTrue(self.as_(self.anita).post(url).json()['done'])
        self.assertFalse(self.as_(self.anita).post(url).json()['done'])

    def test_cannot_tick_someone_elses_task(self):
        self.assign_new_lead_to_anita()
        task = Task.objects.get(assignee=self.anita)
        self.assertEqual(self.as_(self.dev).post(f'/api/work/tasks/{task.id}/toggle').status_code, 404)

    def test_tasks_given_to_a_whole_role(self):
        Task.objects.create(title='Review new templates', role='caller')
        titles = [t['title'] for t in self.as_(self.dev).get('/api/work/home').json()['tasks']]
        self.assertIn('Review new templates', titles)
        self.assertNotIn('Review new templates', [t['title'] for t in self.as_(self.support).get('/api/work/home').json()['tasks']])

    def test_needs_two_factor(self):
        self.assertEqual(self.as_(self.anita, aal='aal1').get('/api/work/home').status_code, 403)


class NotificationTests(LeadApiTestCase):
    def test_unread_count_and_mark_all_read(self):
        Notification.objects.create(recipient=self.anita, text='One', lead=self.lead_a)
        Notification.objects.create(recipient=self.anita, text='Two')
        Notification.objects.create(recipient=self.dev, text='Not hers')
        bell = self.as_(self.anita).get('/api/work/notifications').json()
        self.assertEqual((bell['unread'], len(bell['items'])), (2, 2))
        self.assertEqual(bell['items'][1]['link'], f'lead/{self.lead_a.lead_id}')
        self.as_(self.anita).post('/api/work/notifications')
        self.assertEqual(self.as_(self.anita).get('/api/work/notifications').json()['unread'], 0)
        self.assertEqual(self.as_(self.dev).get('/api/work/notifications').json()['unread'], 1)


class BadgeTests(LeadApiTestCase):
    def test_owner_sees_unassigned_leads(self):
        self.assertEqual(self.as_(self.owner).get('/api/work/badges').json()['leads'], [1, 'red'])

    def test_agent_counters(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(status='callback', callback_at=timezone.now() + timedelta(minutes=20))
        Task.objects.create(title='Call', assignee=self.anita)
        badges = self.as_(self.anita).get('/api/work/badges').json()
        self.assertEqual(badges['dialer'], [1, 'red'])
        self.assertEqual(badges['home'], [1, ''])
        self.assertNotIn('leads', badges, 'nothing interested or untouched yet')
        Lead.objects.filter(pk=self.lead_a.pk).update(status='interested')
        self.assertEqual(self.as_(self.anita).get('/api/work/badges').json()['leads'], [1, 'red'])

    def test_a_freshly_assigned_lead_shows_on_the_agents_leads_dot_at_once(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(status='new')
        self.assertEqual(self.as_(self.anita).get('/api/work/badges').json()['leads'], [1, 'red'])
