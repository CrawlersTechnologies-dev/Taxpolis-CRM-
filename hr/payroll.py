"""Payroll: a monthly slip per employee from their salary, break penalties and (later) advances. Sent slips are frozen and encrypted."""
import json
from datetime import date

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit

from . import advances, calc, incentives
from .models import Employee, Payslip, BreakPolicy
from .views import get_employee, require_manager


def month_list(now, n=7):
    y, m = calc.ist(now).year, calc.ist(now).month
    out = []
    for i in range(n):
        out.append(f'{y}-{m:02d}')
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def joined_by(employee, month):
    y, m = int(month[:4]), int(month[5:])
    return employee.join_date <= date(y, m, 28)


def month_label(month):
    return date(int(month[:4]), int(month[5:]), 1).strftime('%B %Y')


def compute(employee, month, now, policy, pre=None):
    """Every figure on one slip, worked out from the live attendance.
    `pre` (from preload()) holds everyone's attendance, advances and incentives already loaded, so a list of slips costs a few queries, not a few per person."""
    pre = pre or {}
    b = calc.break_month(employee, month=month, now=now, policy=policy, rows=pre['rows'][employee.profile_id] if pre else None, stale_closed=bool(pre))
    g = employee.gross_amount
    basic, hra = round(g * 0.5), round(g * 0.2)
    lop = b['lop']
    lop_amt = round(g / 30 * lop)
    brk_amt = round(b['beyond'] * g / (26 * 9 * 60)) if policy.mode == 'deduct' else 0
    pf, pt = min(1800, round(basic * 0.12)), (200 if g > 15000 else 0)
    adv = advances.due(employee, month, pre['adv'].get(employee.pk, []) if pre else None)
    inc = incentives.approved_total(employee, month, pre['inc'].get(employee.pk, []) if pre else None)
    return {'gross': g, 'basic': basic, 'hra': hra, 'special': g - basic - hra, 'lop': lop, 'lop_amt': lop_amt, 'brk_over': b['beyond'],
            'brk_amt': brk_amt, 'pf': pf, 'pt': pt, 'adv': adv, 'inc': inc, 'days': 30 - lop, 'net': g - lop_amt - brk_amt - pf - pt - adv + inc}


def preload(employees, month, now):
    """Everything compute() reads for a list of people, in four queries."""
    from .models import Advance, Incentive
    calc.close_stale(now)
    adv, inc = {}, {}
    for a in Advance.objects.filter(status='Approved'):
        adv.setdefault(a.employee_id, []).append(a)
    for i in Incentive.objects.filter(month=month, status='approved'):
        inc.setdefault(i.employee_id, []).append(i)
    return {'rows': calc.month_rows_bulk(employees, month), 'adv': adv, 'inc': inc}


def slip_for(employee, month, now, policy, saved=None, pre=None):
    """The frozen figures if the slip was sent, otherwise the live ones."""
    if saved is not None:
        return json.loads(saved.data), True
    return compute(employee, month, now, policy, pre), False


def row(employee, month, now, policy, saved, pre=None):
    data, frozen = slip_for(employee, month, now, policy, saved, pre)
    return {'id': employee.emp_id, 'name': employee.profile.full_name, **data, 'sent': bool(saved),
            'sent_at': saved.sent_at if saved else None, 'viewed_at': saved.viewed_at if saved else None}


def valid_month(value, now):
    if value not in month_list(now):
        raise ValidationError('Choose one of the last 7 months.')
    return value


class PayrollView(APIView):
    def get(self, request):
        require_manager(request.user)
        now = timezone.now()
        months = month_list(now)
        month = valid_month(request.query_params.get('month', months[1]), now)
        policy = BreakPolicy.get()
        saved = {(p.employee_id, p.month): p for p in Payslip.objects.all()}
        employees = [e for e in Employee.objects.select_related('profile') if e.gross_amount]  # people HR has not given a salary yet have no payslip
        pre = preload(employees, month, now)
        rows = [row(e, month, now, policy, saved.get((e.pk, month)), pre) for e in employees if joined_by(e, month)]
        tracker = [{'id': e.emp_id, 'name': e.profile.full_name,
                    'months': [('na' if not joined_by(e, m) else 'sent' if (e.pk, m) in saved else 'none') for m in months[:6]]} for e in employees]
        return Response({
            'months': [{'key': m, 'label': month_label(m), 'running': m == months[0]} for m in months], 'month': month, 'running': month == months[0],
            'rows': rows,
            'kpis': {'net': sum(r['net'] for r in rows), 'sent': sum(r['sent'] for r in rows), 'total': len(rows), 'opened': sum(1 for r in rows if r['viewed_at']),
                     'incentives': sum(r.get('inc', 0) for r in rows), 'lop_days': sum(r['lop'] for r in rows), 'lop_amount': sum(r['lop_amt'] + r['brk_amt'] for r in rows), 'advances': sum(r['adv'] for r in rows)},
            'tracker': tracker,
        })


class SlipView(APIView):
    def get(self, request, emp_id, month):
        require_manager(request.user)
        now = timezone.now()
        valid_month(month, now)
        e = get_employee(emp_id)
        saved = Payslip.objects.filter(employee=e, month=month).first()
        audit.record(request, 'hr.salary.view', 'Opened a payslip', f'{e.emp_id} · {e.profile.full_name} · {month}')
        return Response({**row(e, month, now, BreakPolicy.get(), saved), 'month': month, 'label': month_label(month), 'designation': e.designation,
                         'bank_name': e.bank_name, 'bank_last4': e.bank_last4})


def email_body(e, month, d):
    inr = lambda n: f'Rs {n:,}'
    lines = [f'Payslip for {month_label(month)}', f'{e.profile.full_name} ({e.emp_id}) · {e.designation}', '',
             f'Gross: {inr(d["gross"])}  (basic {inr(d["basic"])}, HRA {inr(d["hra"])}, special {inr(d["special"])})', f'Paid days: {d["days"]} of 30']
    if d['lop']:
        lines.append(f'Loss of pay: {d["lop"]} days (-{inr(d["lop_amt"])})')
    if d['brk_amt']:
        lines.append(f'Break deduction: {d["brk_over"]} min over (-{inr(d["brk_amt"])})')
    lines += [f'Provident fund: -{inr(d["pf"])}', f'Professional tax: -{inr(d["pt"])}']
    if d['adv']:
        lines.append(f'Advance recovery: -{inr(d["adv"])}')
    if d.get('inc'):
        lines.append(f'Incentives: +{inr(d["inc"])}')
    lines += ['', f'Net pay: {inr(d["net"])}']
    return '\n'.join(lines)


class SendView(APIView):
    """Freeze and email the slips for one finished month. `employees` is a list of employee ids, or leave it out for everyone pending."""

    def post(self, request):
        require_manager(request.user)
        now = timezone.now()
        months = month_list(now)
        month = valid_month(request.data.get('month'), now)
        if month == months[0]:
            raise ValidationError('This month is still running. Pick a finished month.')
        policy = BreakPolicy.get()
        wanted = request.data.get('employees')
        employees = [e for e in Employee.objects.select_related('profile') if e.gross_amount and joined_by(e, month) and (not wanted or e.emp_id in wanted)]
        sent, failed = 0, []
        for e in employees:
            if Payslip.objects.filter(employee=e, month=month).exists():
                continue
            d = compute(e, month, now, policy)
            try:
                send_mail(f'Your payslip for {month_label(month)}', email_body(e, month, d), settings.DEFAULT_FROM_EMAIL, [e.profile.email], fail_silently=False)
            except Exception:
                failed.append(e.profile.full_name)
                continue
            Payslip.objects.create(employee=e, month=month, data=json.dumps(d), sent_by=request.user)
            sent += 1
        if sent:
            audit.record(request, 'hr.payslip.send', f'Sent {sent} payslips', f'{month}' + (f' · {len(failed)} failed' if failed else ''))
        return Response({'sent': sent, 'failed': failed})
