from datetime import date

from django.core import mail
from django.db import connection
from django.utils import timezone

from accounts.models import Role
from audit.models import AuditEntry
from compliance.models import Warning
from work.models import Notification

from . import advances, payroll
from .models import Advance, Appraisal, Employee, Letter, Payslip
from .tests import HrTestCase


class AdvanceTests(HrTestCase):
    def ask(self, who, amount=10000, inst=2, **extra):
        return self.mgr('post', 'me/advance', {'amount': amount, 'reason': 'Medical', 'installments': inst, **extra}, who=who)

    def test_request_approve_and_recovery_on_payslips(self):
        r = self.ask(self.anita)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.ask(self.anita).status_code, 400)  # one waiting request at a time
        with connection.cursor() as c:
            c.execute('select amount from hr_advance')
            self.assertNotIn('10000', c.fetchone()[0])
        self.assertEqual(self.mgr('post', f'advances/{r.json()["id"]}/decide', {'approve': True}, who=self.anita).status_code, 403)
        done = self.mgr('post', f'advances/{r.json()["id"]}/decide', {'approve': True}).json()
        self.assertEqual((done['status'], done['part'], done['recovered']), ('Approved', 5000, 0))
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='approved').exists())
        a = Advance.objects.get()
        self.assertEqual(advances.due(self.emp, a.start_month), 5000)
        self.assertEqual(advances.due(self.emp, advances.next_month()), 5000)
        self.assertEqual(advances.due(self.emp, '2020-01'), 0)
        # a sent payslip counts as one part recovered
        Payslip.objects.create(employee=self.emp, month=a.start_month, data='{}')
        self.assertEqual(advances.recovered(a), 5000)
        Payslip.objects.create(employee=self.emp, month=self._after(a.start_month), data='{}')
        self.assertEqual(advances.state(a), 'Closed')

    def _after(self, month):
        y, m = int(month[:4]), int(month[5:])
        return f'{y + 1}-01' if m == 12 else f'{y}-{m + 1:02d}'

    def test_limits(self):
        self.assertEqual(self.ask(self.anita, amount=100).status_code, 400)
        self.assertEqual(self.ask(self.anita, amount=70000).status_code, 400)  # more than two months' gross
        self.assertEqual(self.ask(self.dev).status_code, 400)  # no employee record

    def test_hr_can_record_an_agreed_advance_and_slip_shows_the_recovery(self):
        r = self.mgr('post', 'advances', {'emp_id': self.emp.emp_id, 'amount': 6000, 'reason': 'Rent', 'installments': 3})
        self.assertEqual(r.json()['status'], 'Approved')
        month = advances.next_month()
        slip = payroll.compute(self.emp, month, timezone.now(), payroll.BreakPolicy.get())
        self.assertEqual(slip['adv'], 2000)
        self.assertEqual(self.mgr('get', 'advances').json()['kpis']['outstanding'], 6000)
        for who in (self.anita, self.support):
            self.assertEqual(self.mgr('get', 'advances', who=who).status_code, 403)


class AppraisalTests(HrTestCase):
    def test_self_review_rating_and_letter_applies_the_raise(self):
        self.assertEqual(self.mgr('post', 'me/appraisal', {'rating': 4, 'comment': 'Good year'}, who=self.anita).status_code, 204)
        d = self.mgr('get', 'appraisals').json()
        row = d['rows'][0]
        self.assertEqual((row['self'], row['status']), (4, 'Self review done'))
        self.assertEqual(self.mgr('post', f'appraisals/{self.emp.emp_id}/rate', {'rating': 9}).status_code, 400)
        self.assertEqual(self.mgr('post', f'appraisals/{self.emp.emp_id}/rate', {'rating': 4}).status_code, 204)
        row = self.mgr('get', 'appraisals').json()['rows'][0]
        self.assertEqual((row['increment'], row['new_gross']), (10, 33000))
        self.assertEqual(self.mgr('post', 'me/appraisal', {'rating': 5}, who=self.anita).status_code, 400)  # manager has started
        r = self.mgr('post', 'letters', {'kind': 'appraisal', 'emp_id': self.emp.emp_id, 'increment': 10, 'send': True})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Employee.objects.get(pk=self.emp.pk).gross_amount, 33000)
        self.assertEqual(Appraisal.objects.get().status, 'Letter sent')
        self.assertNotIn('33', AuditEntry.objects.get(action='hr.letter.send').record)

    def test_recent_stats_count_warnings(self):
        Warning.objects.create(person=self.anita, severity='Warning', category='Other', reason='Late replies again', issued_by=self.compliance)
        self.assertEqual(self.mgr('get', 'appraisals').json()['rows'][0]['recent']['warnings'], 1)


class LetterTests(HrTestCase):
    def make(self, **data):
        return self.mgr('post', 'letters', data)

    def test_offer_is_emailed_to_the_candidate_and_resolved_by_hr(self):
        r = self.make(kind='offer', cand_name='Rohit Patil', cand_email='rohit@example.com', cand_designation='Calling agent', gross=31000, join_on='2026-12-01', send=True)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(mail.outbox[0].to, ['rohit@example.com'])
        self.assertIn('₹31,000', mail.outbox[0].body)
        pk = r.json()['pk']
        self.assertEqual(self.mgr('post', f'letters/{pk}/offer', {'action': 'accepted'}).json()['status'], 'Accepted')
        self.assertEqual(self.mgr('post', f'letters/{pk}/offer', {'action': 'declined'}).status_code, 400)  # already answered
        self.assertEqual(self.make(kind='offer', cand_name='X', send=False).status_code, 400)

    def test_warning_letter_reaches_the_employee_who_opens_and_acknowledges_it(self):
        self.assertEqual(self.make(kind='warning', emp_id=self.emp.emp_id, reason='short').status_code, 400)
        r = self.make(kind='warning', emp_id=self.emp.emp_id, level='Second', reason='Repeated late clock-in and untouched leads.', send=True)
        pk = r.json()['pk']
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='waiting').exists())
        me = self.mgr('get', 'me/hr', who=self.anita).json()
        self.assertEqual([t['id'] for t in me['todo']], [r.json()['id']])
        self.assertEqual(self.mgr('get', f'letters/{pk}', who=self.dev).status_code, 404)  # not theirs
        d = self.mgr('get', f'letters/{pk}', who=self.anita).json()
        self.assertTrue(d['mine'])
        self.assertIn('formal second warning', ' '.join(d['paragraphs']))
        self.assertEqual(Letter.objects.get().status, 'Viewed')
        s = self.mgr('post', f'letters/{pk}/sign', {}, who=self.anita).json()
        self.assertEqual(s['status'], 'Acknowledged')
        self.assertEqual(self.mgr('post', f'letters/{pk}/sign', {}, who=self.anita).status_code, 404)
        self.assertEqual(self.mgr('get', 'me/hr', who=self.anita).json()['todo'], [])

    def test_drafts_are_hidden_from_the_employee_and_can_be_sent_once(self):
        pk = self.make(kind='showcause', emp_id=self.emp.emp_id, reason='Missed three client call backs this week.').json()['pk']
        self.assertEqual(self.mgr('get', f'letters/{pk}', who=self.anita).status_code, 404)
        self.assertEqual(self.mgr('get', 'me/hr', who=self.anita).json()['letters'], [])
        self.assertEqual(self.mgr('post', f'letters/{pk}/send').status_code, 200)
        self.assertEqual(self.mgr('post', f'letters/{pk}/send').status_code, 400)

    def test_others_refused(self):
        for who in (self.anita, self.support, self.compliance):
            self.assertEqual(self.mgr('get', 'letters', who=who).status_code, 403)
            self.assertEqual(self.mgr('post', 'letters', {'kind': 'relieving', 'emp_id': self.emp.emp_id}, who=who).status_code, 403)


class MyHrTests(HrTestCase):
    def test_own_payslip_is_visible_once_sent_and_marks_opened(self):
        month = payroll.month_list(timezone.now())[1]
        Employee.objects.filter(pk=self.emp.pk).update(join_date=date(2024, 1, 3))
        self.mgr('post', 'payroll/send', {'month': month})
        d = self.mgr('get', 'me/hr', who=self.anita).json()
        self.assertEqual([p['month'] for p in d['payslips']], [month])
        slip = self.mgr('get', f'me/payslip/{month}', who=self.anita).json()
        self.assertEqual(slip['gross'], 30000)
        self.assertIsNotNone(Payslip.objects.get().viewed_at)
        self.assertEqual(self.mgr('get', f'me/payslip/{month}', who=self.dev).status_code, 404)  # no slip for them
        Employee.objects.filter(profile=self.dev).update(gross='20000', join_date=date(2024, 1, 3))  # made on their first request above
        self.assertEqual(self.mgr('get', f'me/payslip/{month}', who=self.dev).status_code, 404)  # not someone else's slip
        self.assertEqual(d['max_advance'], 60000)
