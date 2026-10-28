"""Leave: balances, requests, and approval with the peak-season rule (March and April: one person per team off per day)."""
from datetime import date, timedelta
from decimal import Decimal

from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.roleperms import has
from audit import core as audit
from work.models import Notification

from .models import LEAVE_QUOTA, TEAM_OF, Employee, LeaveRequest
from .views import own_employee, require_manager

PEAK_MONTHS = (3, 4)


def working_days(a, b):
    """Calendar days from a to b, not counting Sundays (the weekly off)."""
    n, d = 0, a
    while d <= b:
        n += d.weekday() != 6
        d += timedelta(days=1)
    return n


def is_peak(a, b):
    d = a
    while d <= b:
        if d.month in PEAK_MONTHS:
            return True
        d += timedelta(days=1)
    return False


def team_of(employee):
    return TEAM_OF.get(employee.designation, employee.designation)


def used(profile, kind, year):
    qs = LeaveRequest.objects.filter(profile=profile, kind=kind, status='approved', from_date__year=year)
    return sum((r.days for r in qs), Decimal(0))


def balances(profile, year):
    return [{'kind': k, 'quota': q, 'used': float(used(profile, k, year)), 'left': float(q - used(profile, k, year))} for k, q in LEAVE_QUOTA.items()]


def clash(employee, a, b, exclude=None):
    """How many teammates are already off on the busiest day of a..b, and how many people are on the team."""
    team = team_of(employee)
    mates = [e.profile_id for e in Employee.objects.select_related('profile') if team_of(e) == team and e.pk != employee.pk]
    others = LeaveRequest.objects.filter(profile_id__in=mates, status='approved', from_date__lte=b, to_date__gte=a)
    if exclude:
        others = others.exclude(pk=exclude)
    busiest, d = 0, a
    others = list(others)
    while d <= b:
        busiest = max(busiest, sum(1 for r in others if r.from_date <= d <= r.to_date))
        d += timedelta(days=1)
    return busiest, len(mates)


def row(r, extra=None):
    out = {'id': r.pk, 'kind': r.kind, 'from': r.from_date, 'to': r.to_date, 'half': r.half, 'days': float(r.days), 'reason': r.reason,
           'status': r.status, 'at': r.created_at}
    return {**out, **(extra or {})}


class RequestSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=list(LEAVE_QUOTA))
    from_date = serializers.DateField()
    to_date = serializers.DateField()
    half = serializers.BooleanField(required=False, default=False)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=300)


class LeaveView(APIView):
    def get(self, request):
        me = None
        if has(request.user, 'mod.hr') and Employee.objects.filter(profile=request.user).exists():
            me = Employee.objects.get(profile=request.user)
        out = {'is_manager': has(request.user, 'mod.hrmgr'), 'quota': LEAVE_QUOTA, 'peak_months': list(PEAK_MONTHS), 'has_record': bool(me)}
        year = timezone.localdate().year
        out['balances'] = balances(request.user, year) if me else []
        out['mine'] = [row(r) for r in LeaveRequest.objects.filter(profile=request.user)[:30]] if me else []
        if out['is_manager']:
            pending = []
            for r in LeaveRequest.objects.filter(status='pending').select_related('profile', 'profile__employee').order_by('created_at'):
                emp = getattr(r.profile, 'employee', None)
                busiest, size = clash(emp, r.from_date, r.to_date, exclude=r.pk) if emp else (0, 0)
                peak = is_peak(r.from_date, r.to_date)
                pending.append(row(r, {'name': r.profile.full_name, 'peak': peak, 'clash': busiest, 'team_size': size, 'blocked': peak and busiest >= 1}))
            out['pending'] = pending
        return Response(out)

    def post(self, request):
        e = own_employee(request.user)
        s = RequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        a, b = d['from_date'], d['to_date']
        if b < a:
            raise ValidationError('The end date is before the start date.')
        if d['half'] and a != b:
            raise ValidationError('A half-day is for a single day.')
        if a < timezone.localdate() - timedelta(days=7):
            raise ValidationError('Leave can’t be requested more than a week after the fact.')
        days = Decimal('0.5') if d['half'] else Decimal(working_days(a, b))
        if days == 0:
            raise ValidationError('That range is only week-offs.')
        if LeaveRequest.objects.filter(profile=request.user, status__in=['pending', 'approved'], from_date__lte=b, to_date__gte=a).exists():
            raise ValidationError('You already have leave on some of those days.')
        left = LEAVE_QUOTA[d['kind']] - used(request.user, d['kind'], a.year)
        if days > left:
            raise ValidationError(f'Only {left} {d["kind"]} leave days are left this year.')
        r = LeaveRequest.objects.create(profile=request.user, kind=d['kind'], from_date=a, to_date=b, half=d['half'], days=days, reason=d.get('reason', ''))
        audit.record(request, 'hr.leave.request', 'Requested leave', f'{d["kind"]} · {a} to {b}')
        return Response(row(r), status=http.HTTP_201_CREATED)


class LeaveDecideView(APIView):
    def post(self, request, pk):
        require_manager(request.user)
        r = LeaveRequest.objects.select_related('profile').filter(pk=pk).first()
        if not r:
            raise Http404
        if r.status != 'pending':
            raise ValidationError('This request has already been decided.')
        ok = request.data.get('approve') is True
        if ok:
            emp = Employee.objects.filter(profile=r.profile).first()
            if emp and is_peak(r.from_date, r.to_date) and clash(emp, r.from_date, r.to_date, exclude=r.pk)[0] >= 1:
                raise ValidationError('Peak season: someone from this team is already off on one of those days. Reject it or ask for other dates.')
            left = LEAVE_QUOTA[r.kind] - used(r.profile, r.kind, r.from_date.year)
            if r.days > left:
                raise ValidationError(f'Only {left} {r.kind} leave days are left for them this year.')
        r.status = 'approved' if ok else 'rejected'
        r.decided_by, r.decided_at = request.user, timezone.now()
        r.save(update_fields=['status', 'decided_by', 'decided_at'])
        Notification.objects.create(recipient=r.profile, text=f'Your {r.kind} leave ({r.from_date:%b %d}{"" if r.from_date == r.to_date else " to " + r.to_date.strftime("%b %d")}) was {r.status}.')
        audit.record(request, 'hr.leave.decide', f'Leave {r.status}', f'{r.profile.full_name} · {r.kind} · {r.from_date} to {r.to_date}')
        return Response(row(r))
