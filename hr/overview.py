"""The HR overview: what HR needs to do today and who is using extra break time. Worked out from the other HR screens."""
from datetime import timedelta

from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from . import advances, calc, payroll
from .letters import OPEN
from .models import Advance, BreakPolicy, Employee, LeaveRequest, Letter, Payslip, PunchRequest, LETTER_TYPES, SIGNED_TYPES
from .views import require_manager


def todo_items(now, employees, policy, breaks):
    items = []
    month = payroll.month_list(now)[1]
    due = [e for e in employees if e.gross_amount and payroll.joined_by(e, month)]
    sent = set(Payslip.objects.filter(month=month).values_list('employee_id', flat=True))
    unsent = [e for e in due if e.pk not in sent]
    if unsent:
        items.append({'icon': 'receipt', 'title': f'{len(unsent)} payslip{"s" if len(unsent) > 1 else ""} for {payroll.month_label(month)} not sent',
                      'detail': ', '.join(e.profile.full_name for e in unsent[:6]), 'go': 'hrpay'})
    for a in Advance.objects.filter(status='Requested').select_related('employee__profile'):
        items.append({'icon': 'receipt', 'title': f'Advance request · {a.employee.profile.full_name} · ₹{a.rupees:,}', 'detail': a.reason, 'go': 'hradv'})
    for l in Letter.objects.filter(kind='offer', status__in=OPEN, expires_at__lt=now + timedelta(days=2)):
        items.append({'icon': 'file', 'title': f'Offer expiring · {l.cand_name}', 'detail': f'{l.cand_designation} · {l.status} · expires {l.expires_at:%b %d}', 'go': 'hrletters'})
    for e, b in breaks:
        if b['beyond']:
            penalty = f'{b["lop"]} day loss of pay' if policy.mode == 'lop' else f'₹{b["penalty"]:,} deduction'
            items.append({'icon': 'clock', 'title': f'Break limit crossed · {e.profile.full_name}', 'detail': f'{b["over"]} extra min of {b["allow"]} allowed · {penalty}', 'go': 'hrbreak'})
    leave = LeaveRequest.objects.filter(status='pending').count()
    if leave:
        items.append({'icon': 'cal', 'title': f'{leave} leave request{"s" if leave > 1 else ""} to approve', 'detail': '', 'go': 'leave'})
    punches = PunchRequest.objects.filter(status='pending').count()
    if punches:
        items.append({'icon': 'clock', 'title': f'{punches} missed punch request{"s" if punches > 1 else ""}', 'detail': '', 'go': 'shifts'})
    for l in Letter.objects.filter(employee__isnull=False, status__in=OPEN).select_related('employee__profile'):
        verb = 'signed' if l.kind in SIGNED_TYPES else 'acknowledged'
        items.append({'icon': 'file', 'title': f'{LETTER_TYPES[l.kind]} not {verb} · {l.employee.profile.full_name}', 'detail': f'Sent {l.sent_at:%b %d}', 'go': 'hrletters'})
    return items, len(unsent), month


class HrOverviewView(APIView):
    def get(self, request):
        require_manager(request.user)
        now = timezone.now()
        policy = BreakPolicy.get()
        employees = list(Employee.objects.select_related('profile'))
        calc.close_stale(now)  # once for everyone, not once per person
        rows = calc.month_rows_bulk(employees, calc.current_month(now))
        breaks = [(e, calc.break_month(e, now=now, policy=policy, rows=rows[e.profile_id], stale_closed=True)) for e in employees]
        live = calc.live_statuses(employees, now)
        statuses = [live[e.pk][0] for e in employees]
        items, unsent, month = todo_items(now, employees, policy, breaks)
        approved = [advances.row(a) for a in Advance.objects.filter(status='Approved').select_related('employee__profile', 'decided_by')]
        offers = Letter.objects.filter(kind='offer')
        used = sorted(((e, b) for e, b in breaks if b['over'] > 0), key=lambda x: -x[1]['over'])[:6]
        return Response({
            'kpis': {'headcount': len(employees), 'probation': sum(e.status == 'Probation' for e in employees),
                     'present': sum(s in ('online', 'break', 'late') for s in statuses), 'leave_pending': LeaveRequest.objects.filter(status='pending').count(),
                     'unsent_slips': unsent, 'slip_month': payroll.month_label(month),
                     'offers_out': offers.filter(status__in=OPEN).count(), 'offers_accepted': offers.filter(status='Accepted').count(),
                     'advances_outstanding': sum(a['amount'] - a['recovered'] for a in approved if a['status'] == 'Approved'),
                     'advance_requests': Advance.objects.filter(status='Requested').count()},
            'todo': items,
            'breaks': [{'name': e.profile.full_name, 'over': b['over'], 'allow': b['allow'], 'beyond': b['beyond']} for e, b in used],
            'daily_break': policy.daily,
        })
