import json
from datetime import date, datetime, time, timedelta

from django.core import mail
from django.db import connection
from django.utils import timezone

from audit.models import AuditEntry

from . import calc, payroll
from .models import Attendance, BreakPolicy, Employee, Payslip
from .tests import HrTestCase


class PayrollTests(HrTestCase):
    def setUp(self):
        super().setUp()
        self.months = payroll.month_list(timezone.now())
        self.last = self.months[1]
        # the employee joined long ago, so every listed month includes them
        Employee.objects.filter(pk=self.emp.pk).update(join_date=date(2024, 1, 3))
        BreakPolicy.objects.update_or_create(pk=1, defaults={'daily': 60, 'extra': 30, 'mode': 'lop', 'block': 30})
        y, m = int(self.last[:4]), int(self.last[5:])
        for i, mins in enumerate((90, 100)):
            d = datetime.combine(date(y, m, 2 + i), time(9, 0), tzinfo=calc.IST)
            Attendance.objects.create(profile=self.anita, date=d.date(), clock_in=d, clock_out=d + timedelta(hours=9), break_minutes=mins)

    def get(self, month=None, who=None):
        return self.mgr('get', 'payroll' + (f'?month={month}' if month else ''), who=who)

    def test_slip_figures(self):
        r = self.get(self.last).json()['rows'][0]
        # over = 30 + 40 = 70 minutes, allowance 30, so 40 beyond: one block of 30 = a half day, then another half = 1 day
        self.assertEqual((r['gross'], r['basic'], r['hra'], r['special']), (30000, 15000, 6000, 9000))
        self.assertEqual((r['lop'], r['lop_amt'], r['pf'], r['pt']), (1.0, 1000, 1800, 200))
        self.assertEqual(r['net'], 30000 - 1000 - 1800 - 200)
        self.assertFalse(r['sent'])

    def test_current_month_cannot_be_sent_and_unknown_month_refused(self):
        self.assertEqual(self.mgr('post', 'payroll/send', {'month': self.months[0]}).status_code, 400)
        self.assertEqual(self.mgr('post', 'payroll/send', {'month': '2019-01'}).status_code, 400)
        self.assertTrue(self.get().json()['months'][0]['running'])

    def test_send_freezes_encrypts_and_emails(self):
        r = self.mgr('post', 'payroll/send', {'month': self.last}).json()
        self.assertEqual((r['sent'], r['failed']), (1, []))
        self.assertEqual(mail.outbox[0].to, [self.anita.email])
        self.assertIn('Net pay: Rs 27,000', mail.outbox[0].body)
        with connection.cursor() as c:
            c.execute('select data from hr_payslip')
            self.assertNotIn('27000', c.fetchone()[0])
        self.assertEqual(json.loads(Payslip.objects.get().data)['net'], 27000)
        # changing the policy afterwards does not change a sent slip
        BreakPolicy.objects.filter(pk=1).update(extra=500)
        row = self.get(self.last).json()['rows'][0]
        self.assertEqual((row['net'], row['sent']), (27000, True))
        self.assertEqual(self.mgr('post', 'payroll/send', {'month': self.last}).json()['sent'], 0)  # not sent twice
        self.assertEqual(len(mail.outbox), 1)
        entry = AuditEntry.objects.get(action='hr.payslip.send')
        self.assertNotIn('27', entry.record)

    def test_viewing_a_slip_is_audited_and_others_refused(self):
        s = self.mgr('get', f'payroll/{self.emp.emp_id}/{self.last}').json()
        self.assertEqual(s['label'][-4:], self.last[:4])
        self.assertTrue(AuditEntry.objects.filter(action='hr.salary.view').exists())
        for who in (self.anita, self.support, self.compliance):
            self.assertEqual(self.get(who=who).status_code, 403)
            self.assertEqual(self.mgr('get', f'payroll/{self.emp.emp_id}/{self.last}', who=who).status_code, 403)
            self.assertEqual(self.mgr('post', 'payroll/send', {'month': self.last}, who=who).status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_tracker_marks_sent_and_not_joined(self):
        self.mgr('post', 'payroll/send', {'month': self.last})
        t = self.get().json()['tracker'][0]['months']
        self.assertEqual(t[1], 'sent')
        self.assertEqual(t[2], 'none')
