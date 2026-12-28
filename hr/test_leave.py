from datetime import date, time, timedelta

from django.utils import timezone

from audit.models import AuditEntry
from work.models import Notification

from .leave import balances
from .models import Attendance, Employee, LeaveRequest, PunchRequest, ShiftTeam
from .tests import HrTestCase


def next_monday(after=None):
    d = (after or timezone.localdate()) + timedelta(days=7)
    return d + timedelta(days=(7 - d.weekday()) % 7)


class LeaveTests(HrTestCase):
    def ask(self, who, start, end=None, kind='Casual', **extra):
        end = end or start
        return self.mgr('post', 'leave', {'kind': kind, 'from_date': str(start), 'to_date': str(end), **extra}, who=who)

    def test_request_counts_days_without_sundays_and_shows_balance(self):
        mon = next_monday()
        r = self.ask(self.anita, mon, mon + timedelta(days=6))  # Monday to Sunday
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['days'], 6.0)
        d = self.mgr('get', 'leave', who=self.anita).json()
        self.assertEqual(len(d['mine']), 1)
        self.assertEqual(d['balances'][0], {'kind': 'Casual', 'quota': 12, 'used': 0.0, 'left': 12.0})
        self.assertNotIn('pending', d)

    def test_bad_requests_refused(self):
        mon = next_monday()
        self.assertEqual(self.ask(self.anita, mon, mon - timedelta(days=1)).status_code, 400)
        self.assertEqual(self.ask(self.anita, mon, mon + timedelta(days=1), half=True).status_code, 400)
        self.assertEqual(self.ask(self.anita, mon, mon + timedelta(days=20), kind='Sick').status_code, 400)  # over the 8-day quota
        self.assertEqual(self.ask(self.anita, timezone.localdate() - timedelta(days=30)).status_code, 400)
        self.ask(self.anita, mon)
        self.assertEqual(self.ask(self.anita, mon).status_code, 400)  # overlapping
        self.assertEqual(self.ask(self.dev, mon).status_code, 201)  # a team member with no HR record gets one on first use

    def test_manager_approves_and_balance_drops(self):
        mon = next_monday()
        lid = self.ask(self.anita, mon, mon + timedelta(days=1)).json()['id']
        pending = self.mgr('get', 'leave')
        self.assertEqual(pending.json()['pending'][0]['name'], 'Anita K.')
        self.assertEqual(self.mgr('post', f'leave/{lid}/decide', {'approve': True}, who=self.anita).status_code, 403)
        self.assertEqual(self.mgr('post', f'leave/{lid}/decide', {'approve': True}).status_code, 200)
        self.assertEqual(self.mgr('post', f'leave/{lid}/decide', {'approve': True}).status_code, 400)
        self.assertEqual(balances(self.anita, mon.year)[0]['used'], 2.0)  # the leave's own year (next Monday can fall in January)
        if mon.year == timezone.localdate().year:
            self.assertEqual(self.mgr('get', 'leave', who=self.anita).json()['balances'][0]['used'], 2.0)
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='approved').exists())
        self.assertTrue(AuditEntry.objects.filter(action='hr.leave.decide').exists())

    def test_peak_season_allows_one_person_per_team_per_day(self):
        mate = self.person('caller', 'Kiran P.')
        Employee.objects.create(profile=mate, designation='Calling agent', status='Active', join_date=date(2025, 1, 3), gross='25000')
        peak_day = date(timezone.localdate().year + 1, 3, 10)
        a = LeaveRequest.objects.create(profile=mate, kind='Casual', from_date=peak_day, to_date=peak_day, days=1, status='approved')
        r = self.ask(self.anita, peak_day).json()
        pending = self.mgr('get', 'leave').json()['pending'][0]
        self.assertTrue(pending['peak'] and pending['blocked'])
        self.assertEqual(self.mgr('post', f'leave/{r["id"]}/decide', {'approve': True}).status_code, 400)
        self.assertEqual(self.mgr('post', f'leave/{r["id"]}/decide', {'approve': False}).json()['status'], 'rejected')


class ShiftAndPunchTests(HrTestCase):
    def test_shifts_default_edit_and_us_time(self):
        d = self.mgr('get', 'shifts').json()
        self.assertEqual(len(d['shifts']), 6)
        cpa = next(s for s in d['shifts'] if s['team'] == 'CPA')
        self.assertEqual(cpa['ist'], '8:00 PM - 5:00 AM IST')
        self.assertTrue(cpa['us'].endswith('CT'))
        body = [{'team': 'Billing', 'start': '10:00', 'end': '19:00', 'days': 'Mon-Sat'}]
        self.assertEqual(self.mgr('put', 'shifts', body).status_code, 200)
        self.assertEqual(ShiftTeam.objects.get(team='Billing').start, time(10, 0))
        self.assertEqual(self.mgr('put', 'shifts', body, who=self.anita).status_code, 403)

    def test_team_shift_is_used_when_the_person_has_none(self):
        self.mgr('get', 'shifts')  # makes the defaults
        from . import calc
        self.assertEqual(calc.effective_start(self.emp), time(18, 30))  # Calling agents
        self.emp.shift_start = time(9, 0)
        self.assertEqual(calc.effective_start(self.emp), time(9, 0))

    def test_punch_correction_creates_and_closes_attendance(self):
        day = timezone.localdate() - timedelta(days=2)
        r = self.mgr('post', 'me/punch', {'date': str(day), 'kind': 'in', 'time': '09:30', 'reason': 'App error'}, who=self.anita)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.mgr('post', 'me/punch', {'date': str(day), 'kind': 'in', 'time': '09:30', 'reason': 'x'}, who=self.anita).status_code, 400)
        pid = r.json()['id']
        self.assertEqual(self.mgr('get', 'shifts').json()['punches'][0]['name'], 'Anita K.')
        self.assertEqual(self.mgr('post', f'punch/{pid}/decide', {'approve': True}, who=self.anita).status_code, 403)
        self.assertEqual(self.mgr('post', f'punch/{pid}/decide', {'approve': True}).status_code, 200)
        self.assertEqual(Attendance.objects.get(profile=self.anita, date=day).clock_out, None)
        out = self.mgr('post', 'me/punch', {'date': str(day), 'kind': 'out', 'time': '18:30', 'reason': 'Forgot to clock out'}, who=self.anita).json()
        self.mgr('post', f'punch/{out["id"]}/decide', {'approve': True})
        self.assertIsNotNone(Attendance.objects.get(profile=self.anita, date=day).clock_out)
        self.assertEqual(PunchRequest.objects.filter(status='approved').count(), 2)

    def test_closing_a_day_that_has_no_clock_in_is_refused(self):
        day = timezone.localdate() - timedelta(days=3)
        pid = self.mgr('post', 'me/punch', {'date': str(day), 'kind': 'out', 'time': '18:30', 'reason': 'Forgot to clock out'}, who=self.anita).json()['id']
        self.assertEqual(self.mgr('post', f'punch/{pid}/decide', {'approve': True}).status_code, 400)
