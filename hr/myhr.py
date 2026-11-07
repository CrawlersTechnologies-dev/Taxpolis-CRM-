"""My HR: what one employee sees about themselves: letters, payslips, advances, break allowance and their review."""
import json

from django.http import Http404
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit

from . import advances, appraisals, calc, incentives, letters, payroll
from .models import Advance, BreakPolicy, Letter, Payslip
from .views import own_employee


class MyHrView(APIView):
    def get(self, request):
        e = own_employee(request.user)
        now = timezone.now()
        b = calc.break_month(e, now=now)
        mine = list(Letter.objects.filter(employee=e).exclude(status='Draft').select_related('employee__profile'))
        slips = Payslip.objects.filter(employee=e)
        a = appraisals.current(e)
        return Response({
            'letters': [letters.row(l) for l in mine],
            'todo': [letters.row(l) for l in mine if l.status in letters.OPEN],
            'payslips': [{'month': p.month, 'label': payroll.month_label(p.month), 'net': json.loads(p.data)['net'], 'sent_at': p.sent_at, 'viewed_at': p.viewed_at} for p in slips],
            'incentives': [{'month': i.month, 'label': payroll.month_label(i.month), 'type': i.type, 'amount': i.amount, 'reason': i.reason, 'status': i.status} for i in e.incentives.exclude(status='rejected')],
            'advances': [advances.row(x) for x in Advance.objects.filter(employee=e).select_related('employee__profile', 'decided_by')],
            'break': {k: b[k] for k in ('used', 'over', 'allow', 'left', 'beyond', 'lop')} | {'penalty': b['penalty']},
            'policy': {'daily': BreakPolicy.get().daily, 'mode': BreakPolicy.get().mode},
            'gross': e.gross_amount, 'max_advance': e.gross_amount * 2,
            'appraisal': {'cycle': a.cycle, 'status': a.status, 'self': a.self_rating, 'comment': a.self_comment, 'open': a.status in ('Not started', 'Self review done')},
        })


class MyPayslipView(APIView):
    def get(self, request, month):
        e = own_employee(request.user)
        p = Payslip.objects.filter(employee=e, month=month).first()
        if not p:
            raise Http404
        if not p.viewed_at:
            p.viewed_at = timezone.now()
            p.save(update_fields=['viewed_at'])
        audit.record(request, 'hr.salary.view', 'Opened their own payslip', f'{e.emp_id} · {month}')
        return Response({'id': e.emp_id, 'name': e.profile.full_name, 'designation': e.designation, 'bank_name': e.bank_name, 'bank_last4': e.bank_last4,
                         **json.loads(p.data), 'sent': True, 'sent_at': p.sent_at, 'viewed_at': p.viewed_at, 'month': month, 'label': payroll.month_label(month)})
