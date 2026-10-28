from datetime import date, timedelta

from django.utils import timezone

from .models import Advance, Employee, LeaveRequest, Letter
from .tests import HrTestCase


class HrOverviewTests(HrTestCase):
    def get(self, who=None):
        return self.mgr('get', 'overview', who=who)

    def test_counts_and_todo_list(self):
        Employee.objects.filter(pk=self.emp.pk).update(join_date=date(2024, 1, 3))
        Advance.objects.create(employee=self.emp, amount='5000', reason='Rent', installments=2, start_month='2099-01')
        LeaveRequest.objects.create(profile=self.anita, kind='Casual', from_date=date(2099, 1, 5), to_date=date(2099, 1, 5), days=1)
        Letter.objects.create(kind='offer', cand_name='Rohit', cand_email='r@example.com', cand_designation='Calling agent', amount='30000', status='Sent',
                              sent_at=timezone.now(), expires_at=timezone.now() + timedelta(hours=20))
        Letter.objects.create(kind='warning', employee=self.emp, level='First', reason='Repeated late clock-in', status='Sent', sent_at=timezone.now())
        d = self.get().json()
        k = d['kpis']
        self.assertEqual((k['headcount'], k['unsent_slips'], k['offers_out'], k['leave_pending'], k['advance_requests']), (1, 1, 1, 1, 1))
        titles = ' | '.join(t['title'] for t in d['todo'])
        for part in ('payslip for', 'Advance request · Anita K.', 'Offer expiring · Rohit', '1 leave request to approve', 'Warning letter not acknowledged'):
            self.assertIn(part, titles)
        self.assertEqual({t['go'] for t in d['todo']} >= {'hrpay', 'hradv', 'hrletters', 'leave'}, True)

    def test_empty_state_and_permissions(self):
        Employee.objects.all().delete()
        d = self.get().json()
        self.assertEqual((d['kpis']['headcount'], d['todo'], d['breaks']), (0, [], []))
        for who in (self.anita, self.support, self.compliance):
            self.assertEqual(self.get(who).status_code, 403)
