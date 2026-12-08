from datetime import date, timedelta

from django.utils import timezone

from audit.models import AuditEntry

from .models import Attendance, AttendanceRules
from .tests import HrTestCase


class AttendanceRulesTests(HrTestCase):
    def me(self, method, path, data=None, who=None):
        return getattr(self.as_(who or self.anita), method)('/api/hr/' + path, data or {}, format='json')

    def clock_in(self, minutes_ago=0):
        row = Attendance.objects.create(profile=self.anita, date=timezone.localdate(), clock_in=timezone.now() - timedelta(minutes=minutes_ago),
                                        last_active=timezone.now() - timedelta(minutes=minutes_ago))
        return row

    def test_defaults_and_hr_changes_them_with_checks(self):
        self.assertEqual(self.me('get', 'attendance-rules').json(), {'idle_break': 10, 'auto_in': False, 'auto_out': False})
        body = {'idle_break': 15, 'auto_in': True, 'auto_out': True}
        self.assertEqual(self.me('put', 'attendance-rules', body).status_code, 403)  # an agent cannot
        self.assertEqual(self.mgr('put', 'attendance-rules', body).status_code, 200)
        self.assertTrue(AuditEntry.objects.filter(action='hr.attendance_rules').exists())
        for bad in ({'idle_break': 2}, {'idle_break': 'x'}, {'idle_break': 500}, {'auto_in': 'yes'}):
            r = self.mgr('put', 'attendance-rules', {**body, **bad})
            self.assertEqual(r.status_code, 400, bad)
        self.assertEqual(AttendanceRules.get().idle_break, 15)

    def test_idle_ten_minutes_starts_an_automatic_break_and_returning_ends_it(self):
        row = self.clock_in(minutes_ago=25)
        s = self.me('get', 'me/attendance').json()
        self.assertEqual((s['status'], s['auto_break']), ('break', True))
        self.assertEqual(self.mgr('get', 'live').json()['counts']['break'], 1)
        s = self.me('post', 'me/activity').json()
        self.assertEqual((s['status'], s['auto_break']), ('online', False))
        row.refresh_from_db()
        self.assertTrue(24 <= row.break_minutes <= 26, row.break_minutes)  # the idle time counted as break

    def test_idle_for_hours_stays_a_break_and_never_clocks_out(self):
        row = self.clock_in(minutes_ago=180)
        s = self.me('get', 'me/attendance').json()
        self.assertEqual((s['status'], s['auto_break']), ('break', True))
        row.refresh_from_db()
        self.assertIsNone(row.clock_out)
        s = self.me('post', 'me/activity').json()  # back at the computer
        self.assertEqual((s['status'], s['auto_break']), ('online', False))
        row.refresh_from_db()
        self.assertIsNone(row.clock_out)
        self.assertTrue(178 <= row.break_minutes <= 181, row.break_minutes)  # the whole absence counted as break

    def test_a_break_they_started_is_never_touched_by_the_idle_rules(self):
        row = self.clock_in(minutes_ago=120)
        Attendance.objects.filter(pk=row.pk).update(break_started=timezone.now() - timedelta(minutes=100), break_kind='Lunch')
        self.me('get', 'me/attendance')
        row.refresh_from_db()
        self.assertIsNone(row.clock_out)
        self.assertEqual(row.break_kind, 'Lunch')

    def test_rules_set_to_zero_are_off(self):
        self.mgr('put', 'attendance-rules', {'idle_break': 0, 'auto_in': False, 'auto_out': False})
        row = self.clock_in(minutes_ago=300)
        self.assertEqual(self.me('post', 'me/activity').json()['status'], 'online')
        row.refresh_from_db()
        self.assertIsNone(row.clock_out)

    def test_sign_in_asks_or_clocks_in_by_the_rule(self):
        s = self.me('post', 'me/session-start').json()
        self.assertEqual((s['ask_clock_in'], s['auto_in_done'], s['status']), (True, False, 'off'))
        self.mgr('put', 'attendance-rules', {'idle_break': 10, 'auto_in': True, 'auto_out': False})
        s = self.me('post', 'me/session-start').json()
        self.assertEqual((s['ask_clock_in'], s['auto_in_done'], s['status']), (False, True, 'online'))
        self.assertTrue(AuditEntry.objects.filter(action='hr.clock.auto_in').exists())
        s = self.me('post', 'me/session-start').json()  # signing in again while clocked in does nothing
        self.assertEqual((s['ask_clock_in'], s['auto_in_done']), (False, False))
        self.assertEqual(Attendance.objects.filter(profile=self.anita).count(), 1)

    def test_no_prompt_when_the_shift_was_already_worked(self):
        Attendance.objects.create(profile=self.anita, date=timezone.localdate(), clock_in=timezone.now() - timedelta(hours=9), clock_out=timezone.now() - timedelta(hours=1))
        s = self.me('post', 'me/session-start').json()
        self.assertFalse(s['ask_clock_in'])

    def test_sign_out_clocks_out_or_reports_still_clocked_in(self):
        self.assertEqual(self.me('post', 'me/sign-out-check').json()['open'], False)
        row = self.clock_in()
        r = self.me('post', 'me/sign-out-check').json()
        self.assertEqual((r['open'], r['auto_out_done']), (True, False))
        row.refresh_from_db()
        self.assertIsNone(row.clock_out)
        self.mgr('put', 'attendance-rules', {'idle_break': 10, 'auto_in': False, 'auto_out': True})
        r = self.me('post', 'me/sign-out-check').json()
        self.assertEqual((r['open'], r['auto_out_done']), (False, True))
        row.refresh_from_db()
        self.assertIsNotNone(row.clock_out)
        self.assertTrue(AuditEntry.objects.filter(action='hr.clock.auto_out').exists())

    def test_a_forgotten_day_is_closed_and_its_idle_break_never_reaches_the_pay(self):
        from . import calc
        row = self.clock_in(minutes_ago=60 * 24 * 6)  # opened six days ago and never closed
        self.me('get', 'me/attendance')  # the idle rule starts an automatic break on it
        s = calc.break_month(self.emp)  # reading the break figures closes the stale day first
        row.refresh_from_db()
        self.assertTrue(row.auto_closed and row.clock_out and row.break_started is None)
        self.assertLess(row.break_minutes, 5)  # nothing like six days of break
        self.assertLess(s['used'], 5)


class ShiftDoneTests(HrTestCase):
    """The screens hide the Clock in button (and its error) once today's shift has been worked."""

    def state(self):
        return self.as_(self.anita).get('/api/hr/me/attendance').json()

    def today(self):
        from . import calc
        from .views import own_employee
        return calc.shift_day_and_late(own_employee(self.anita), timezone.now())[0]

    def test_nothing_worked_yet_means_the_clock_in_button_stays(self):
        self.assertFalse(self.state()['shift_done'])

    def test_clocked_in_is_not_done(self):
        Attendance.objects.create(profile=self.anita, date=self.today(), clock_in=timezone.now() - timedelta(hours=1), last_active=timezone.now())
        s = self.state()
        self.assertEqual((s['shift_done'], s['status'] in ('online', 'late')), (False, True))

    def test_clocked_out_for_the_shift_is_done(self):
        Attendance.objects.create(profile=self.anita, date=self.today(), clock_in=timezone.now() - timedelta(hours=9), clock_out=timezone.now() - timedelta(hours=1))
        self.assertTrue(self.state()['shift_done'])

    def test_yesterdays_shift_does_not_count_today(self):
        Attendance.objects.create(profile=self.anita, date=self.today() - timedelta(days=1), clock_in=timezone.now() - timedelta(hours=33),
                                  clock_out=timezone.now() - timedelta(hours=25))
        self.assertFalse(self.state()['shift_done'])

    def test_somebody_elses_shift_does_not_count(self):
        Attendance.objects.create(profile=self.process, date=self.today(),
                                  clock_in=timezone.now() - timedelta(hours=9), clock_out=timezone.now() - timedelta(hours=1))
        self.assertFalse(self.state()['shift_done'])

    def test_the_server_still_refuses_a_second_clock_in_for_the_same_shift(self):
        Attendance.objects.create(profile=self.anita, date=self.today(), clock_in=timezone.now() - timedelta(hours=9), clock_out=timezone.now() - timedelta(hours=1))
        r = self.as_(self.anita).post('/api/hr/me/clock-in', {}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Attendance.objects.filter(profile=self.anita).count(), 1)
