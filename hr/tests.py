from datetime import date, datetime, time, timedelta

from django.db import connection
from django.utils import timezone

from accounts.models import Role
from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase
from work.models import Notification

from . import calc
from . import payroll as payroll_module
from .models import Attendance, BreakPolicy, Employee


class HrTestCase(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.hr_person = self.person(Role.HR, 'Hema R.')
        self.emp = Employee.objects.create(profile=self.anita, designation='Calling agent', status='Active', join_date=date(2025, 1, 3), gross='30000')

    def mgr(self, method, path, data=None, who=None):
        return getattr(self.as_(who or self.hr_person), method)('/api/hr/' + path, data, format='json')


class EmployeeTests(HrTestCase):
    def test_gross_is_stored_encrypted(self):
        with connection.cursor() as c:
            c.execute('select gross from hr_employee where id = %s', [self.emp.pk])
            stored = c.fetchone()[0]
        self.assertNotIn('30000', stored)
        self.assertEqual(Employee.objects.get(pk=self.emp.pk).gross_amount, 30000)

    def test_list_setup_and_edit(self):
        d = self.mgr('get', 'employees').json()
        self.assertEqual([e['name'] for e in d['employees']], ['Anita K.'])
        self.assertIn('Dev S.', [p['name'] for p in d['not_set_up']])
        r = self.mgr('post', 'employees', {'profile_id': self.dev.pk, 'designation': 'Calling agent', 'join_date': '2026-02-01', 'gross': 28000, 'shift_start': '18:30'})
        self.assertEqual(r.status_code, 201, r.content)
        eid = r.json()['id']
        self.assertEqual(self.mgr('post', 'employees', {'profile_id': self.dev.pk, 'designation': 'Calling agent', 'join_date': '2026-02-01', 'gross': 1}).status_code, 400)
        r = self.mgr('patch', f'employees/{eid}', {'gross': 31000, 'status': 'Active'})
        self.assertEqual(r.json()['gross'], 31000)
        self.assertEqual(AuditEntry.objects.filter(action='hr.employee.edit').count(), 1)
        self.assertNotIn('31000', AuditEntry.objects.get(action='hr.employee.edit').record)

    def test_salary_view_is_audited_and_others_refused(self):
        self.mgr('get', f'employees/{self.emp.emp_id}')
        self.assertTrue(AuditEntry.objects.filter(action='hr.salary.view').exists())
        for who in (self.anita, self.support, self.compliance):
            self.assertEqual(self.mgr('get', 'employees', who=who).status_code, 403)
            self.assertEqual(self.mgr('get', f'employees/{self.emp.emp_id}', who=who).status_code, 403)
            self.assertEqual(self.mgr('get', 'live', who=who).status_code, 403)


class AttendanceTests(HrTestCase):
    def test_clock_in_break_clock_out(self):
        r = self.mgr('post', 'me/clock-in', who=self.anita)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['status'], 'online')
        self.assertEqual(self.mgr('post', 'me/clock-in', who=self.anita).status_code, 400)
        self.assertEqual(self.mgr('post', 'me/break/start', {'kind': 'Nap'}, who=self.anita).status_code, 400)
        self.assertEqual(self.mgr('post', 'me/break/start', {'kind': 'Lunch'}, who=self.anita).json()['status'], 'break')
        Attendance.objects.update(break_started=timezone.now() - timedelta(minutes=25))
        s = self.mgr('post', 'me/break/end', who=self.anita).json()
        self.assertEqual((s['status'], s['break_minutes']), ('online', 25))
        short = self.mgr('post', 'me/clock-out', who=self.anita)
        self.assertEqual(short.status_code, 400)  # a few minutes is far less than an 8-hour shift
        self.assertIn('Add a reason', str(short.json()))
        s = self.mgr('post', 'me/clock-out', {'reason': 'Doctor appointment'}, who=self.anita).json()
        self.assertEqual(s['status'], 'off')
        self.assertEqual((s['recent'][0]['short'], s['recent'][0]['note']), (True, 'Doctor appointment'))
        self.assertTrue(Notification.objects.filter(recipient=self.hr_person, text__contains='clocked out early: Doctor appointment').exists())
        self.assertTrue(AuditEntry.objects.filter(action='hr.clock.early').exists())
        self.assertEqual(self.mgr('post', 'me/clock-in', who=self.anita).status_code, 400)  # one shift per day

    def test_anyone_on_the_team_can_clock_in_and_gets_a_record_without_a_salary(self):
        self.assertFalse(Employee.objects.filter(profile=self.dev).exists())
        self.assertEqual(self.mgr('post', 'me/clock-in', who=self.dev).status_code, 201)
        e = Employee.objects.get(profile=self.dev)
        self.assertEqual((e.designation, e.gross_amount), ('Calling agent', 0))
        self.assertEqual(self.mgr('post', 'me/clock-in', who=self.owner).status_code, 201)  # the Owner too
        month = payroll_module.month_list(timezone.now())[1]
        names = [r['name'] for r in self.mgr('get', f'payroll?month={month}').json()['rows']]
        self.assertNotIn('Dev S.', names)  # no salary, so no payslip row

    def test_late_is_counted_from_the_shift_start_with_grace(self):
        self.emp.shift_start = time(9, 30)
        self.emp.save()
        ist = calc.IST
        now = datetime.combine(date(2026, 3, 4), time(9, 55), tzinfo=ist)
        day, late = calc.shift_day_and_late(self.emp, now)
        self.assertEqual((day, late), (date(2026, 3, 4), 15))
        self.assertEqual(calc.shift_day_and_late(self.emp, datetime.combine(date(2026, 3, 4), time(9, 38), tzinfo=ist))[1], 0)
        self.emp.shift_start = time(18, 30)  # a night shift that goes past midnight stays on the day it started
        past_midnight = datetime.combine(date(2026, 3, 5), time(0, 20), tzinfo=ist)
        self.assertEqual(calc.shift_day_and_late(self.emp, past_midnight)[0], date(2026, 3, 4))

    def test_forgotten_clock_out_is_closed_next_day(self):
        old = timezone.now() - timedelta(hours=30)
        Attendance.objects.create(profile=self.anita, date=calc.ist(old).date(), clock_in=old)
        self.assertEqual(self.mgr('post', 'me/clock-in', who=self.anita).status_code, 201)
        self.assertTrue(Attendance.objects.get(date=calc.ist(old).date()).auto_closed)


class BreakTests(HrTestCase):
    def day(self, offset, minutes):
        d = datetime.combine(calc.ist(timezone.now()).date().replace(day=offset + 1), time(9, 0), tzinfo=calc.IST)  # always inside this month
        Attendance.objects.create(profile=self.anita, date=d.date(), clock_in=d, clock_out=d + timedelta(hours=9), break_minutes=minutes)

    def test_extra_minutes_allowance_and_loss_of_pay(self):
        BreakPolicy.objects.update_or_create(pk=1, defaults={'daily': 60, 'extra': 30, 'mode': 'lop', 'block': 30})
        for i, m in enumerate((90, 100, 50)):
            self.day(i, m)
        month = calc.month_key(calc.ist(timezone.now()))
        b = calc.break_month(Employee.objects.get(pk=self.emp.pk), month=month)
        self.assertEqual((b['over'], b['allow'], b['beyond']), (70, 30, 40))
        self.assertEqual((b['lop'], b['penalty']), (1.0, 1000))

    def test_policy_and_allowance_changes_are_audited(self):
        r = self.mgr('put', 'breaks', {'daily': 45, 'extra': 90, 'mode': 'deduct', 'block': 60})
        self.assertEqual(r.json()['extra'], 90)
        self.assertEqual(self.mgr('put', 'breaks', {'daily': 45, 'extra': 90, 'mode': 'x', 'block': 60}).status_code, 400)
        self.assertEqual(self.mgr('put', f'employees/{self.emp.emp_id}/break-allowance', {'minutes': 200}).status_code, 204)
        self.assertEqual(Employee.objects.get(pk=self.emp.pk).break_extra, 200)
        self.mgr('put', f'employees/{self.emp.emp_id}/break-allowance', {'minutes': 90})  # equal to the default removes the custom value
        self.assertIsNone(Employee.objects.get(pk=self.emp.pk).break_extra)
        self.assertEqual(AuditEntry.objects.filter(action__startswith='hr.breaks').count(), 3)

    def test_notify_puts_a_notification_on_their_bell(self):
        self.mgr('post', f'employees/{self.emp.emp_id}/break-notify')
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__startswith='Break reminder').exists())


class LiveBoardTests(HrTestCase):
    def test_counts_by_status(self):
        self.mgr('post', 'me/clock-in', who=self.anita)
        d = self.mgr('get', 'live').json()
        self.assertEqual(d['rows'][0]['status'], 'online')
        self.assertEqual(d['counts']['online'], 1)

    def board(self):
        return self.mgr('get', 'live').json()

    def test_the_board_shows_calls_today_and_a_nudge_reaches_the_person(self):
        from leads.models import LeadCall
        from work.models import Notification
        LeadCall.objects.create(lead=self.lead_a, by=self.anita, outcome='no_answer')
        row = next(r for r in self.board()['rows'] if r['profile_id'] == self.anita.pk)
        self.assertEqual(row['activity'], '1 call today')
        self.assertEqual(self.mgr('post', 'live/nudge', {'profile': self.anita.pk}).status_code, 201)
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='are you coming in').exists())
        self.assertEqual(self.mgr('post', 'live/nudge', {'profile': self.anita.pk}, who=self.anita).status_code, 403)
        self.assertEqual(self.mgr('post', 'live/nudge', {'profile': 99999}).status_code, 400)

    def today(self):
        return calc.ist(timezone.now()).date()

    def test_each_person_shows_what_they_are_doing_right_now(self):
        now = timezone.now()
        # never came in
        d = self.board()
        self.assertEqual((d['rows'][0]['state'], d['counts']['notin']), ('notin', 1))
        # working
        row = Attendance.objects.create(profile=self.anita, date=self.today(), clock_in=now - timedelta(minutes=30), last_active=now)
        r = self.board()['rows'][0]
        self.assertEqual((r['state'], r['break_kind']), ('online', ''))
        self.assertTrue(29 <= r['worked_minutes'] <= 31)
        # a break they took themselves
        Attendance.objects.filter(pk=row.pk).update(break_started=now - timedelta(minutes=5), break_kind='Lunch')
        d = self.board()
        self.assertEqual((d['rows'][0]['state'], d['rows'][0]['break_kind'], d['counts']['on_break'], d['counts']['idle']), ('break', 'Lunch', 1, 0))
        # left the CRM open or closed it: no activity signal, so an automatic idle break
        Attendance.objects.filter(pk=row.pk).update(break_started=None, break_kind='', clock_in=now - timedelta(minutes=90), last_active=now - timedelta(minutes=40))
        d = self.board()
        self.assertEqual((d['rows'][0]['state'], d['counts']['idle'], d['counts']['on_break'], d['counts']['working']), ('idle', 1, 0, 0))
        self.assertIsNotNone(d['rows'][0]['last_seen'])
        # clocked out
        Attendance.objects.filter(pk=row.pk).update(break_started=None, break_kind='', clock_out=now - timedelta(minutes=2))
        d = self.board()
        self.assertEqual((d['rows'][0]['state'], d['counts']['out'], d['counts']['notin']), ('out', 1, 0))
        self.assertIsNotNone(d['rows'][0]['clock_out'])
        self.assertIsNotNone(d['rows'][0]['clock_in'])

    def test_approved_leave_today_shows_on_leave_with_the_team(self):
        from .models import LeaveRequest
        t = self.today()
        LeaveRequest.objects.create(profile=self.anita, kind='Casual', from_date=t, to_date=t, days=1, status='approved')
        d = self.board()
        self.assertEqual((d['rows'][0]['state'], d['counts']['leave'], d['counts']['notin']), ('leave', 1, 0))
        self.assertEqual(d['rows'][0]['team'], 'Agent')
        # a pending request doesn't count, and someone who clocked in anyway is working
        LeaveRequest.objects.update(status='pending')
        self.assertEqual(self.board()['rows'][0]['state'], 'notin')
        LeaveRequest.objects.update(status='approved')
        Attendance.objects.create(profile=self.anita, date=t, clock_in=timezone.now() - timedelta(minutes=10), last_active=timezone.now())
        self.assertEqual(self.board()['rows'][0]['state'], 'online')

    def test_only_hr_and_the_owner_see_the_live_board(self):
        self.assertEqual(self.mgr('get', 'live', who=self.owner).status_code, 200)
        self.assertEqual(self.mgr('get', 'live', who=self.anita).status_code, 403)


class ReportTests(HrTestCase):
    """HR's Excel downloads: payroll, payable days and overtime. Manager only, each one audited."""

    def get(self, name, who=None, month=None):
        from . import payroll
        m = month or payroll.month_list(timezone.now())[1]
        return self.as_(who or self.hr_person).get(f'/api/hr/reports/{name}?month={m}')

    def test_each_report_downloads_as_excel(self):
        for name in ('payroll', 'payable-days', 'overtime'):
            r = self.get(name)
            self.assertEqual(r.status_code, 200, name)
            self.assertTrue(r['Content-Type'].startswith('application/vnd.openxmlformats'), name)
            self.assertTrue(r.content[:2] == b'PK', name)  # a real .xlsx file

    def test_payable_days_also_downloads_as_a_pdf(self):
        from . import payroll
        m = payroll.month_list(timezone.now())[1]
        r = self.as_(self.hr_person).get(f'/api/hr/reports/payable-days?month={m}&as=pdf')
        self.assertEqual((r.status_code, r['Content-Type']), (200, 'application/pdf'))
        self.assertTrue(r.content.startswith(b'%PDF-1.4') and r.content.rstrip().endswith(b'%%EOF'))
        self.assertIn(b'Anita K.', r.content)
        self.assertIn('.pdf', r['Content-Disposition'])
        self.assertEqual(self.as_(self.anita).get(f'/api/hr/reports/payable-days?month={m}&as=pdf').status_code, 403)

    def test_only_hr_and_the_owner_can_download_and_it_is_audited(self):
        for who in (self.anita, self.support, self.compliance):
            self.assertEqual(self.get('payroll', who).status_code, 403, who.role)
        self.assertEqual(self.get('payroll', self.owner).status_code, 200)
        self.assertTrue(AuditEntry.objects.filter(action='hr.payroll.export', result='alert').exists())
        self.assertEqual(self.get('payroll', month='1999-01').status_code, 400)  # only the recent months
