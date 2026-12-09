"""HR -> Incentives: rates per team, suggestions from real results, manual incentives, Owner approval, paid with that month's salary."""
import copy
import re
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit
from work.models import Notification

from . import calc
from .models import Employee, Incentive, IncentiveRates
from .views import require_manager

TYPES = ['Performance incentive', 'Per-closing incentive', 'Target bonus', 'Referral incentive', 'Festival bonus', 'Spot award', 'Other']
DEFAULT_RATES = {'caller': {'perConv': 300, 'perPaid': 500}, 'support': {'perRes': 40}, 'billing': {'perClose': 250}, 'process': {'perRev': 40}, 'cpa': {'perFiled': 400}}
RATE_LABELS = {'caller': ('Agents', {'perConv': 'per lead converted to a case', 'perPaid': 'per paying client'}), 'support': ('Support', {'perRes': 'per ticket resolved'}),
               'billing': ('Billing', {'perClose': 'per closing (paid in full)'}), 'process': ('Process', {'perRev': 'per file reviewed'}), 'cpa': ('CPA', {'perFiled': 'per return filed'})}
ST = {'pending': 'Waiting for approval', 'approved': 'Approved · paid with salary', 'rejected': 'Rejected'}
MAX_AMOUNT = 1_000_000


def month_label(month):
    from .payroll import month_label as f
    return f(month)


def month_list(now, n=7):
    from .payroll import month_list as f
    return f(now, n)


def rates():
    row = IncentiveRates.objects.first()
    out = copy.deepcopy(DEFAULT_RATES)
    for team, vals in (row.data if row else {}).items():
        if team in out:
            out[team].update({k: v for k, v in vals.items() if k in out[team]})
    return out


def approved_total(employee, month, rows=None):
    """`rows` = this person's approved incentives for the month, when already loaded."""
    return sum(i.amount for i in (Incentive.objects.filter(employee=employee, month=month, status='approved') if rows is None else rows))


def is_owner(user):
    return user.role == Role.OWNER


def stats(profile, since):
    """What this person did in the window, from the live records."""
    from billing.models import Invoice, Payment
    from cases.models import Case, CaseReview
    from filing.models import CaseFiling
    from tickets.models import Ticket
    r = profile.role
    if r == Role.CALLER:
        paying = Payment.objects.filter(at__gte=since, invoice__case__agent=profile).values('invoice__case').distinct().count()
        return {'perConv': Case.objects.filter(agent=profile, created_at__gte=since).count(), 'perPaid': paying}
    if r == Role.SUPPORT:
        return {'perRes': Ticket.objects.filter(owner=profile, closed_at__gte=since).count()}
    if r == Role.BILLING:
        closings = sum(1 for inv in Invoice.objects.filter(shared_by=profile).prefetch_related('payments')
                       if inv.balance <= 0 and any(p.at >= since for p in inv.payments.all()))
        return {'perClose': closings}
    if r == Role.PROCESS:
        return {'perRev': CaseReview.objects.filter(by=profile, at__gte=since).count()}
    if r == Role.CPA:
        return {'perFiled': CaseFiling.objects.filter(filed_by=profile, filed_at__gte=since).count()}
    return {}


def suggestions(now):
    since = now - timedelta(days=30)
    R = rates()
    out = []
    for e in Employee.objects.select_related('profile').exclude(status__in=['Exited', 'Terminated']):
        team = e.profile.role
        if team not in R:
            continue
        s = stats(e.profile, since)
        parts = [(s[k], R[team][k], label) for k, label in RATE_LABELS[team][1].items() if s.get(k)]
        amount = sum(n * rate for n, rate, _ in parts)
        if amount:
            out.append({'emp_id': e.emp_id, 'employee': e.profile.full_name, 'role': e.profile.get_role_display(), 'amount': amount,
                        'basis': ' + '.join(f'{n} {label} × ₹{rate:,}' for n, rate, label in parts)})
    return out


def row(i):
    return {'id': i.pk, 'emp_id': i.employee.emp_id, 'employee': i.employee.profile.full_name, 'role': i.employee.profile.get_role_display(), 'month': i.month, 'month_label': month_label(i.month),
            'type': i.type, 'amount': i.amount, 'reason': i.reason, 'by': i.by.full_name if i.by else '', 'at': i.created_at, 'status': i.status, 'status_label': ST[i.status],
            'auto': i.auto, 'approved_by': i.approved_by.full_name if i.approved_by else ''}


def months_for_adding(now):
    """The months a payment can be attached to: recent months and the running one."""
    return month_list(now, 4)


def clean(data, now, current=None):
    emp = Employee.objects.select_related('profile').filter(emp_id=str(data.get('employee') or '').upper()).first()
    if not emp:
        raise ValidationError('Choose the employee.')
    month = data.get('month')
    if month not in months_for_adding(now):
        raise ValidationError('Choose one of the last 4 months.')
    typ = data.get('type')
    if typ not in TYPES:
        raise ValidationError('Choose the type of incentive.')
    try:
        amount = int(Decimal(str(data.get('amount'))))
    except Exception:
        raise ValidationError('Enter the amount in rupees.')
    if not 1 <= amount <= MAX_AMOUNT:
        raise ValidationError(f'The amount must be between ₹1 and ₹{MAX_AMOUNT:,}.')
    reason = re.sub(r'\s+', ' ', str(data.get('reason') or '')).strip()
    if len(reason) < 3 or len(reason) > 200:
        raise ValidationError('Add the reason (a few words).')
    return emp, month, typ, amount, reason


def tell_owners(text):
    for o in Profile.objects.filter(role=Role.OWNER, status=Profile.Status.ACTIVE):
        Notification.objects.create(recipient=o, text=text)


class IncentivesView(APIView):
    def get(self, request):
        require_manager(request.user)
        now = timezone.now()
        months = months_for_adding(now)
        month = request.query_params.get('month') if request.query_params.get('month') in months else months[1] if len(months) > 1 else months[0]
        rows = [row(i) for i in Incentive.objects.filter(month=month).select_related('employee__profile', 'by', 'approved_by')]
        done = {(i.employee_id, i.month) for i in Incentive.objects.filter(month=month, auto=True)}
        ap = [r for r in rows if r['status'] == 'approved']
        pe = [r for r in rows if r['status'] == 'pending']
        sug = suggestions(now)
        for s in sug:
            s['added'] = any(r['emp_id'] == s['emp_id'] and r['auto'] for r in rows)
        staff = [{'emp_id': e.emp_id, 'name': e.profile.full_name, 'role': e.profile.get_role_display()} for e in Employee.objects.select_related('profile').exclude(status__in=['Exited', 'Terminated'])]
        return Response({'month': month, 'months': [{'key': m, 'label': month_label(m)} for m in months], 'rows': rows, 'types': TYPES, 'staff': staff, 'can_approve': is_owner(request.user),
                         'kpis': {'approved': sum(r['amount'] for r in ap), 'approved_n': len(ap), 'pending_n': len(pe), 'pending': sum(r['amount'] for r in pe), 'people': len({r['emp_id'] for r in ap}),
                                  'staff': len(staff), 'suggested': len(sug)},
                         'suggestions': sug, 'rates': rates(), 'rate_labels': {t: {'label': l, 'fields': f} for t, (l, f) in RATE_LABELS.items()}})

    def post(self, request):
        require_manager(request.user)
        now = timezone.now()
        emp, month, typ, amount, reason = clean(request.data, now)
        own = is_owner(request.user)
        i = Incentive.objects.create(employee=emp, month=month, type=typ, amount_enc=str(amount), reason=reason, by=request.user,
                                     status='approved' if own else 'pending', approved_by=request.user if own else None, approved_at=now if own else None,
                                     auto=bool(request.data.get('auto')))
        audit.record(request, 'hr.incentive', f'Added an incentive (₹{amount:,}, {typ})', f'{emp.emp_id} · {emp.profile.full_name} · {month}')
        if own:
            Notification.objects.create(recipient=emp.profile, text=f'You earned a {typ.lower()} of ₹{amount:,} for {month_label(month)}')
        else:
            tell_owners(f'Incentive for {emp.profile.full_name} (₹{amount:,}) needs approval')
        return Response(row(i), status=http.HTTP_201_CREATED)


class IncentiveView(APIView):
    def put(self, request, pk):
        require_manager(request.user)
        i = Incentive.objects.select_related('employee__profile').filter(pk=pk).first()
        if not i:
            raise ValidationError('That incentive was not found.')
        if i.status == 'approved' and not is_owner(request.user):
            raise PermissionDenied('Only the Owner can change an approved incentive.')
        emp, month, typ, amount, reason = clean(request.data, timezone.now(), i)
        i.employee, i.month, i.type, i.reason = emp, month, typ, reason
        i.amount = amount
        if i.status == 'rejected':
            i.status = 'pending'
        i.save()
        audit.record(request, 'hr.incentive', f'Edited an incentive (₹{amount:,}, {typ})', f'{emp.emp_id} · {emp.profile.full_name} · {month}')
        return Response(row(i))


class DecideView(APIView):
    """The Owner approves (it is then added to that month's pay) or rejects."""

    def post(self, request, pk):
        if not is_owner(request.user):
            raise PermissionDenied('Only the Owner can approve incentives.')
        i = Incentive.objects.select_related('employee__profile').filter(pk=pk).first()
        act = request.data.get('action')
        if not i or i.status != 'pending' or act not in ('approve', 'reject'):
            raise ValidationError('This incentive is not waiting for a decision.')
        from .models import Payslip
        if act == 'approve' and Payslip.objects.filter(employee=i.employee, month=i.month).exists():
            raise ValidationError(f'The payslip for {month_label(i.month)} was already sent, so this can no longer be added to it. Pick a later month.')
        i.status, i.approved_by, i.approved_at = ('approved' if act == 'approve' else 'rejected'), request.user, timezone.now()
        i.save()
        audit.record(request, 'hr.incentive', f'{"Approved" if act == "approve" else "Rejected"} an incentive (₹{i.amount:,})', f'{i.employee.emp_id} · {i.employee.profile.full_name} · {i.month}')
        if act == 'approve':
            Notification.objects.create(recipient=i.employee.profile, text=f'You earned a {i.type.lower()} of ₹{i.amount:,} for {month_label(i.month)}')
        elif i.by_id and i.by_id != request.user.pk:
            Notification.objects.create(recipient=i.by, text=f'The incentive for {i.employee.profile.full_name} (₹{i.amount:,}) was rejected')
        return Response(row(i))


class RatesView(APIView):
    def put(self, request):
        require_manager(request.user)
        data, current = request.data.get('rates'), rates()
        if not isinstance(data, dict):
            raise ValidationError('Send the rates.')
        for team, fields in DEFAULT_RATES.items():
            for k in fields:
                try:
                    v = int(Decimal(str((data.get(team) or {}).get(k, current[team][k]))))
                except Exception:
                    raise ValidationError('Enter every rate as a number.')
                if not 0 <= v <= 100000:
                    raise ValidationError('Each rate must be between ₹0 and ₹1,00,000.')
                current[team][k] = v
        IncentiveRates.objects.update_or_create(pk=1, defaults={'data': current, 'updated_by': request.user})
        audit.record(request, 'hr.incentive_rates', 'Changed the incentive rates', 'rates')
        return Response({'rates': current})
