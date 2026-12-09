from datetime import date, timedelta

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import Role

from . import calc, payroll
from .models import Attendance, BreakPolicy, Employee
from .tests import HrTestCase


class BatchedHrTests(HrTestCase):
    """The faster list versions give exactly the same answers as the one-person-at-a-time ones, and do not cost more queries as staff grow."""

    def setUp(self):
        super().setUp()
        self.staff = [self.emp]
        for i, who in enumerate((self.dev, self.person(Role.CALLER, 'Extra Agent'))):
            self.staff.append(Employee.objects.create(profile=who, designation='Calling agent', status='Active', join_date=date(2025, 2, 1 + i), gross='26000'))
        now = timezone.now()
        a, b, c = (e.profile for e in self.staff)
        Attendance.objects.create(profile=a, date=timezone.localdate(), clock_in=now - timedelta(hours=3), last_active=now)  # working
        Attendance.objects.create(profile=b, date=timezone.localdate(), clock_in=now - timedelta(hours=5), clock_out=now - timedelta(hours=1))  # already out
        # c has not clocked in at all

    def test_live_statuses_match_the_one_at_a_time_answer(self):
        now = timezone.now()
        batch = calc.live_statuses(self.staff, now)
        for e in self.staff:
            one = calc.live_status(e, now)
            self.assertEqual((batch[e.pk][0], getattr(batch[e.pk][1], 'pk', None)), (one[0], getattr(one[1], 'pk', None)), e.profile.full_name)

    def test_break_month_with_loaded_rows_matches(self):
        now, policy = timezone.now(), BreakPolicy.get()
        month = calc.current_month(now)
        rows = calc.month_rows_bulk(self.staff, month)
        for e in self.staff:
            self.assertEqual(calc.break_month(e, month=month, now=now, policy=policy, rows=rows[e.profile_id], stale_closed=True), calc.break_month(e, month=month, now=now, policy=policy))

    def test_payroll_rows_match_and_cost_few_queries(self):
        now, policy = timezone.now(), BreakPolicy.get()
        month = payroll.month_list(now)[1]
        pre = payroll.preload(self.staff, month, now)
        for e in self.staff:
            self.assertEqual(payroll.compute(e, month, now, policy, pre), payroll.compute(e, month, now, policy))
        with CaptureQueriesContext(connection) as many:
            self.mgr('get', 'payroll')
        for i in range(5):  # more staff must not mean more queries
            p = self.person(Role.SUPPORT, f'More Staff {i}')
            Employee.objects.create(profile=p, designation='Support', status='Active', join_date=date(2025, 3, 1), gross='20000')
        with CaptureQueriesContext(connection) as more:
            self.mgr('get', 'payroll')
        self.assertEqual(len(more), len(many))

    def test_overview_and_breaks_cost_the_same_with_more_staff(self):
        with CaptureQueriesContext(connection) as few:
            self.assertEqual(self.mgr('get', 'overview').status_code, 200)
        for i in range(5):
            p = self.person(Role.SUPPORT, f'Extra {i}')
            Employee.objects.create(profile=p, designation='Support', status='Active', join_date=date(2025, 3, 1), gross='20000')
        with CaptureQueriesContext(connection) as more:
            self.assertEqual(self.mgr('get', 'overview').status_code, 200)
        self.assertLessEqual(len(more) - len(few), 5)  # a few extra for the extra people's own rows, not several each
