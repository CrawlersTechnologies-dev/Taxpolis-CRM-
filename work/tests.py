import uuid

from django.test import TestCase

from accounts.models import Profile, Role
from leads.models import Lead, LeadSource

from .models import Notification, Task


class TaskAndNotificationTests(TestCase):
    def test_open_tasks_come_first_then_by_due_date(self):
        agent = Profile.objects.create(supabase_user_id=uuid.uuid4(), email='a@t.local', full_name='A', role=Role.CALLER)
        Task.objects.create(title='done', assignee=agent, done=True)
        Task.objects.create(title='later', assignee=agent, due_at='2026-11-02T10:00Z')
        Task.objects.create(title='sooner', assignee=agent, due_at='2026-11-01T10:00Z')
        self.assertEqual([t.title for t in agent.tasks.all()], ['sooner', 'later', 'done'])

    def test_deleting_a_lead_removes_its_tasks_and_notifications(self):
        agent = Profile.objects.create(supabase_user_id=uuid.uuid4(), email='a@t.local', full_name='A', role=Role.CALLER)
        lead = Lead.objects.create(name='L', phone='1', source=LeadSource.objects.first())
        Task.objects.create(title='First call: L', assignee=agent, lead=lead)
        Notification.objects.create(recipient=agent, text='New lead assigned: L', lead=lead)
        lead.delete()
        self.assertFalse(Task.objects.exists())
        self.assertFalse(Notification.objects.exists())
