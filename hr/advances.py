"""Salary advances: asked for (or recorded by HR), approved, then taken back in equal parts from the payslips."""
from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from work.models import Notification

from . import calc
from .models import Advance, Employee, Payslip
from .views import get_employee, own_employee, require_manager


def months_between(a, b):
    return (int(b[:4]) - int(a[:4])) * 12 + (int(b[5:]) - int(a[5:]))


def next_month(now=None):
    d = calc.ist(now or timezone.now())
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    return f'{y}-{m:02d}'


def installment(a):
    return round(a.rupees / a.installments)


def due(employee, month, approved=None):
    """What the payslip for this month takes back for advances. `approved` = this person's approved advances, when already loaded."""
    total = 0
    for a in (Advance.objects.filter(employee=employee, status='Approved') if approved is None else approved):
        i = months_between(a.start_month, month)
        if 0 <= i < a.installments:
            total += installment(a)
    return total


def recovered(a):
    """Parts already taken back: one for each sent payslip in the recovery months."""
    months = {p.month for p in Payslip.objects.filter(employee=a.employee)}
    parts = sum(1 for m in months if 0 <= months_between(a.start_month, m) < a.installments)
    return min(a.rupees, parts * installment(a))


def state(a):
    return 'Closed' if a.status == 'Approved' and recovered(a) >= a.rupees else a.status


def row(a):
    return {'id': a.pk, 'ref': f'ADV-{a.pk}', 'employee': a.employee.profile.full_name, 'emp_id': a.employee.emp_id, 'amount': a.rupees, 'reason': a.reason,
            'installments': a.installments, 'part': installment(a), 'start_month': a.start_month, 'status': state(a), 'recovered': recovered(a) if a.status == 'Approved' else 0,
            'requested_at': a.requested_at, 'decided_at': a.decided_at, 'decided_by': a.decided_by.full_name if a.decided_by else None}


class AdvanceSerializer(serializers.Serializer):
    amount = serializers.IntegerField(min_value=500, max_value=1_000_000)
    reason = serializers.CharField(max_length=300)
    installments = serializers.ChoiceField(choices=[1, 2, 3, 4, 6])
    emp_id = serializers.CharField(required=False)


def validate_amount(e, amount):
    if amount > e.gross_amount * 2:
        raise ValidationError(f'An advance can be at most 2 months’ salary (₹{e.gross_amount * 2:,}).')
    if Advance.objects.filter(employee=e, status='Requested').exists():
        raise ValidationError('There is already an advance waiting for a decision.')


class AdvancesView(APIView):
    def get(self, request):
        require_manager(request.user)
        rows = [row(a) for a in Advance.objects.select_related('employee__profile', 'decided_by')]
        out = [r for r in rows if r['status'] == 'Approved']
        nxt = next_month()
        return Response({
            'rows': rows, 'next_month': nxt,
            'kpis': {'requests': sum(r['status'] == 'Requested' for r in rows), 'outstanding': sum(r['amount'] - r['recovered'] for r in out), 'active': len(out),
                     'recovered': sum(r['recovered'] for r in rows), 'next_recovery': sum(due(e, nxt) for e in Employee.objects.all())},
            'employees': [{'id': e.emp_id, 'name': e.profile.full_name} for e in Employee.objects.select_related('profile')],
        })

    def post(self, request):
        """HR records an advance that is already agreed: it starts as approved."""
        require_manager(request.user)
        s = AdvanceSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if 'emp_id' not in d:
            raise ValidationError({'emp_id': 'Choose an employee.'})
        e = get_employee(d['emp_id'])
        validate_amount(e, d['amount'])
        a = Advance.objects.create(employee=e, amount=str(d['amount']), reason=d['reason'].strip(), installments=d['installments'], start_month=next_month(),
                                   status='Approved', decided_by=request.user, decided_at=timezone.now())
        audit.record(request, 'hr.advance.record', 'Recorded a salary advance', f'ADV-{a.pk} · {e.profile.full_name}')
        return Response(row(a), status=http.HTTP_201_CREATED)


class AdvanceDecideView(APIView):
    def post(self, request, pk):
        require_manager(request.user)
        a = Advance.objects.select_related('employee__profile').filter(pk=pk).first()
        if not a:
            raise Http404
        if a.status != 'Requested':
            raise ValidationError('This request has already been decided.')
        ok = request.data.get('approve') is True
        a.status = 'Approved' if ok else 'Rejected'
        a.decided_by, a.decided_at = request.user, timezone.now()
        if ok:
            a.start_month = next_month()
        a.save()
        Notification.objects.create(recipient=a.employee.profile, text=f'Your salary advance request was {a.status.lower()}.')
        audit.record(request, 'hr.advance.decide', f'Salary advance {a.status.lower()}', f'ADV-{a.pk} · {a.employee.profile.full_name}')
        return Response(row(a))


class MyAdvanceView(APIView):
    def post(self, request):
        e = own_employee(request.user)
        s = AdvanceSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        validate_amount(e, d['amount'])
        a = Advance.objects.create(employee=e, amount=str(d['amount']), reason=d['reason'].strip(), installments=d['installments'], start_month=next_month())
        audit.record(request, 'hr.advance.request', 'Requested a salary advance', f'ADV-{a.pk}')
        return Response(row(a), status=http.HTTP_201_CREATED)
