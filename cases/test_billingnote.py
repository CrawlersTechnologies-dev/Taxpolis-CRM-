from audit.models import AuditEntry
from accounts.models import Profile, Role

from .test_take import UnassignedCpaFileTests


class BillingNoteTests(UnassignedCpaFileTests):
    """Billing records the client's answer and remarks on a file; nobody else can."""

    def setUp(self):
        super().setUp()
        self.billing = Profile.objects.create(email='kiran@firm.test', role=Role.BILLING, full_name='Kiran B.', status='active')

    def note(self, who, body):
        return self.call(who, 'post', f'/api/cases/{self.id}/billing-note', body)

    def test_billing_sets_the_outcome_and_adds_remarks(self):
        r = self.note(self.billing, {'disposition': 'willpay'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['billDisposition'], 'willpay')
        r = self.note(self.billing, {'remark': 'Sent estimate on WhatsApp'})
        self.assertEqual(r.json()['billRemarks'][-1]['text'], 'Sent estimate on WhatsApp')
        self.assertEqual(r.json()['billRemarks'][-1]['by'], 'Kiran B.')
        self.assertEqual(AuditEntry.objects.filter(action='case.billing_note').count(), 2)
        self.assertEqual(self.note(self.billing, {'disposition': ''}).json()['billDisposition'], '')

    def test_bad_input_is_refused(self):
        self.assertEqual(self.note(self.billing, {'disposition': 'nonsense'}).status_code, 400)
        self.assertEqual(self.note(self.billing, {'remark': '   '}).status_code, 400)
        self.assertEqual(self.note(self.billing, {'remark': 'x' * 301}).status_code, 400)
        self.assertEqual(self.note(self.billing, {}).status_code, 400)

    def test_only_billing_and_the_owner_can_write_it(self):
        for who in (self.agent, self.process, self.meera):
            self.assertEqual(self.note(who, {'disposition': 'dnd'}).status_code, 403, who.role)
        self.assertEqual(self.note(self.owner, {'disposition': 'dnd'}).status_code, 200)


class LogResponseTests(BillingNoteTests):
    """Log response: the client's answer, a note and when to follow up, kept on the file with a task for the follow-up."""

    def log(self, who=None, **body):
        from .models import Case
        if not getattr(self, '_moved', False):  # the file is with Billing (only for these tests, not the inherited ones)
            Case.objects.filter(pk=self.case.pk).update(status='billing')
            self._moved = True
        return self.note(who or self.billing, {'response': True, **body})

    def test_a_response_with_a_follow_up(self):
        from datetime import timedelta
        from django.utils import timezone
        from work.models import Task
        from .models import CaseEvent
        when = timezone.now() + timedelta(days=2)
        r = self.log(disposition='willpay', note='Agreed $650, pays after the 22nd', next_at=when.isoformat())
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual((d['billDisposition'], d['billLog'][0]['label'], d['billLog'][0]['note'], d['billLog'][0]['by']),
                         ('willpay', 'Will pay on date', 'Agreed $650, pays after the 22nd', 'Kiran B.'))
        self.assertIsNotNone(d['billNextAt'])
        self.assertEqual(d['billRemarks'][-1]['text'], 'Agreed $650, pays after the 22nd')  # shows under Remarks in the list too
        self.assertTrue(CaseEvent.objects.filter(case=self.case, kind='payment', text__startswith='Billing response: Will pay on date').exists())
        task = Task.objects.get(assignee=self.billing)
        self.assertEqual((task.title.startswith('Follow up '), abs((task.due_at - when).total_seconds()) < 1), (True, True))
        self.assertTrue(AuditEntry.objects.filter(action='case.billing_response').exists())
        # newest first; a response without a date clears the follow-up and adds no task
        d = self.log(disposition='callback').json()
        self.assertEqual(([x['st'] for x in d['billLog']], d['billNextAt']), (['callback', 'willpay'], None))
        self.assertEqual(Task.objects.filter(assignee=self.billing).count(), 1)

    def test_will_pay_needs_a_date_and_bad_input_is_refused(self):
        from datetime import timedelta
        from django.utils import timezone
        self.assertEqual(self.log(disposition='willpay').status_code, 400)
        self.assertEqual(self.log(disposition='nonsense').status_code, 400)
        self.assertEqual(self.log(disposition='callback', next_at='not a date').status_code, 400)
        self.assertEqual(self.log(disposition='callback', next_at=(timezone.now() - timedelta(days=1)).isoformat()).status_code, 400)
        self.assertEqual(self.log(disposition='callback', note='SSN 123-45-6789').status_code, 400)
        self.assertEqual(self.log(disposition='callback', note='x' * 301).status_code, 400)

    def test_only_while_with_billing_and_only_billing_or_the_owner(self):
        from .models import Case
        self.assertEqual(self.log(self.agent, disposition='callback').status_code, 403)
        self.assertEqual(self.log(self.owner, disposition='callback').status_code, 200)
        Case.objects.filter(pk=self.case.pk).update(status='filed')
        self.assertEqual(self.log(disposition='callback').status_code, 400)
