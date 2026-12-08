"""Shifts per team, and requests to fix a missed clock-in or clock-out."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from work.models import Notification

from . import calc
from .models import TEAMS, Attendance, Employee, PunchRequest, ShiftTeam
from .views import own_employee, require_manager

CT = ZoneInfo('America/Chicago')
DEFAULT_SHIFTS = [('Calling agents', time(18, 30), time(3, 30), 'Mon-Fri'), ('Document process', time(18, 30), time(3, 30), 'Mon-Fri'),
                  ('Billing', time(9, 30), time(18, 30), 'Mon-Sat'), ('Support', time(18, 30), time(3, 30), 'Mon-Sat'),
                  ('CPA', time(20, 0), time(5, 0), 'Mon-Fri'), ('HR and admin', time(9, 30), time(18, 30), 'Mon-Sat')]


def shifts():
    if not ShiftTeam.objects.exists():
        ShiftTeam.objects.bulk_create([ShiftTeam(team=t, start=s, end=e, days=d) for t, s, e, d in DEFAULT_SHIFTS])
    return list(ShiftTeam.objects.all())


def clock(t):
    return datetime.combine(datetime(2000, 1, 1), t).strftime('%I:%M %p').lstrip('0')


def us_text(start, end):
    """The same shift in US Central time, worked out for today so daylight saving is right."""
    today = timezone.localdate()
    a = datetime.combine(today, start, tzinfo=calc.IST).astimezone(CT)
    b = datetime.combine(today, end, tzinfo=calc.IST).astimezone(CT)
    return f'{clock(a.time())} - {clock(b.time())} CT'


def punch_row(p):
    return {'id': p.pk, 'name': p.profile.full_name, 'date': p.date, 'kind': p.kind, 'time': p.at_time.strftime('%H:%M'), 'reason': p.reason,
            'status': p.status, 'at': p.created_at}


class ShiftSerializer(serializers.Serializer):
    team = serializers.ChoiceField(choices=TEAMS)
    start = serializers.TimeField()
    end = serializers.TimeField()
    days = serializers.ChoiceField(choices=['Mon-Fri', 'Mon-Sat', 'Mon-Sun'])


class ShiftsView(APIView):
    def get(self, request):
        require_manager(request.user)
        return Response({
            'shifts': [{'team': s.team, 'start': s.start.strftime('%H:%M'), 'end': s.end.strftime('%H:%M'), 'days': s.days,
                        'ist': f'{clock(s.start)} - {clock(s.end)} IST', 'us': us_text(s.start, s.end)} for s in shifts()],
            'punches': [punch_row(p) for p in PunchRequest.objects.filter(status='pending').select_related('profile').order_by('created_at')],
        })

    def put(self, request):
        require_manager(request.user)
        s = ShiftSerializer(data=request.data, many=True)
        s.is_valid(raise_exception=True)
        shifts()
        with transaction.atomic():
            for d in s.validated_data:
                ShiftTeam.objects.filter(team=d['team']).update(start=d['start'], end=d['end'], days=d['days'])
        audit.record(request, 'hr.shifts', 'Changed the team shifts', f'{len(s.validated_data)} teams')
        return self.get(request)


class PunchRequestView(APIView):
    def get(self, request):
        """The person's own correction requests, newest first."""
        own_employee(request.user)
        return Response({'rows': [punch_row(p) for p in PunchRequest.objects.filter(profile=request.user).order_by('-id')[:10]]})

    def post(self, request):
        own_employee(request.user)
        data = request.data
        s = serializers.DateField()
        date = s.run_validation(data.get('date'))
        kind = data.get('kind')
        if kind not in ('in', 'out'):
            raise ValidationError('Choose clock-in or clock-out.')
        at = serializers.TimeField().run_validation(data.get('time'))
        reason = (data.get('reason') or '').strip()
        if len(reason) < 5:
            raise ValidationError('Say why it was missed.')
        if date > timezone.localdate() or date < timezone.localdate() - timedelta(days=14):
            raise ValidationError('Choose a day in the last 14 days.')
        p = PunchRequest.objects.create(profile=request.user, date=date, kind=kind, at_time=at, reason=reason[:300])
        audit.record(request, 'hr.punch.request', 'Asked for a punch correction', f'{date} · clock-{kind}')
        return Response(punch_row(p), status=http.HTTP_201_CREATED)


class PunchDecideView(APIView):
    @transaction.atomic
    def post(self, request, pk):
        require_manager(request.user)
        p = PunchRequest.objects.select_for_update().select_related('profile').filter(pk=pk).first()
        if not p:
            raise Http404
        if p.status != 'pending':
            raise ValidationError('This request has already been decided.')
        ok = request.data.get('approve') is True
        if ok:
            when = datetime.combine(p.date, p.at_time, tzinfo=calc.IST)
            row = Attendance.objects.filter(profile=p.profile, date=p.date).first()
            if p.kind == 'in':
                emp = Employee.objects.filter(profile=p.profile).first()
                late = calc.late_minutes_at(emp, when) if emp else 0
                if row:
                    row.clock_in, row.late_minutes = when, late
                    row.save(update_fields=['clock_in', 'late_minutes'])
                else:
                    Attendance.objects.create(profile=p.profile, date=p.date, clock_in=when, late_minutes=late, clock_out=None, auto_closed=False)
            else:
                if not row:
                    raise ValidationError('There is no clock-in on that day to close.')
                if when <= row.clock_in:
                    when += timedelta(days=1)  # a night shift that ended after midnight
                row.clock_out, row.break_started = when, None
                row.save(update_fields=['clock_out', 'break_started'])
        p.status = 'approved' if ok else 'rejected'
        p.decided_by, p.decided_at = request.user, timezone.now()
        p.save(update_fields=['status', 'decided_by', 'decided_at'])
        Notification.objects.create(recipient=p.profile, text=f'Your punch correction for {p.date:%b %d} was {p.status}.')
        audit.record(request, 'hr.punch.decide', f'Punch correction {p.status}', f'{p.profile.full_name} · {p.date} · clock-{p.kind}')
        return Response(punch_row(p))
