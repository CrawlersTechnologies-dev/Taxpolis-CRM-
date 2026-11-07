"""Attendance rules: an idle person is put on a break, then clocked out; staff can be clocked in at sign-in and out at sign-out.

The browser sends a small "I'm active" signal while the person is working. Idle time is worked out from the last signal, and the
rules are applied later (when they return, or when anyone looks at the live board), so nothing depends on a timer running."""

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit

from . import calc
from .models import Attendance, AttendanceRules
from .views import end_break, my_state, own_employee, require_manager

IDLE_KIND = 'Idle'


def rules_json(r=None):
    r = r or AttendanceRules.get()
    return {'idle_break': r.idle_break, 'idle_out': r.idle_out, 'auto_in': r.auto_in, 'auto_out': r.auto_out}


def sweep_row(row, now, r=None):
    """Apply the idle rules to one open day. A break the person started themselves is left alone."""
    r = r or AttendanceRules.get()
    if row.clock_out or (row.break_started and row.break_kind != IDLE_KIND):
        return row
    last = max(row.last_active or row.clock_in, row.clock_in)
    idle = (now - last).total_seconds() / 60
    if r.idle_out and idle >= r.idle_out:
        # Gone for too long: the day ends when they were last active, and the idle stretch is not a break.
        row.break_started, row.break_kind = None, ''
        row.clock_out = last
        row.auto_closed = True
        row.note = f'Clocked out automatically after {r.idle_out} min idle'
        row.save(update_fields=['break_started', 'break_kind', 'clock_out', 'auto_closed', 'note'])
    elif r.idle_break and idle >= r.idle_break and not row.break_started:
        row.break_started, row.break_kind = last, IDLE_KIND
        row.save(update_fields=['break_started', 'break_kind'])
    return row


def sweep_all(now):
    """Used by the live board so people who walked away show as on a break or out."""
    r = AttendanceRules.get()
    if not (r.idle_break or r.idle_out):
        return
    for row in Attendance.objects.filter(clock_out__isnull=True):
        sweep_row(row, now, r)


def sweep_user(user, now):
    row = Attendance.objects.filter(profile=user, clock_out__isnull=True).first()
    if row:
        sweep_row(row, now)


class RulesView(APIView):
    def get(self, request):
        own_employee(request.user)
        return Response(rules_json())

    def put(self, request):
        require_manager(request.user)
        out = {}
        for k, lo, hi in (('idle_break', 5, 120), ('idle_out', 15, 480)):
            try:
                v = int(request.data.get(k))
            except (TypeError, ValueError):
                raise ValidationError('Enter the minutes as whole numbers.')
            if v != 0 and not lo <= v <= hi:
                raise ValidationError(f'Minutes must be 0 (off) or between {lo} and {hi}.')
            out[k] = v
        if out['idle_break'] and out['idle_out'] and out['idle_out'] <= out['idle_break']:
            raise ValidationError('Clock-out must come later than the automatic break.')
        for k in ('auto_in', 'auto_out'):
            if not isinstance(request.data.get(k), bool):
                raise ValidationError('Send on or off for the sign-in and sign-out switches.')
            out[k] = request.data[k]
        r = AttendanceRules.get()
        for k, v in out.items():
            setattr(r, k, v)
        r.updated_by = request.user
        r.save()
        audit.record(request, 'hr.attendance_rules', 'Changed the attendance rules',
                     f'break {r.idle_break} min · clock-out {r.idle_out} min · auto clock-in {"on" if r.auto_in else "off"} · auto clock-out {"on" if r.auto_out else "off"}')
        return Response(rules_json(r))


class ActivityView(APIView):
    """The browser says the person is working. If they were away long enough the rules apply first."""

    def post(self, request):
        e = own_employee(request.user)
        now = timezone.now()
        with transaction.atomic():
            row = Attendance.objects.select_for_update().filter(profile=request.user, clock_out__isnull=True).first()
            if row:
                sweep_row(row, now)
                if not row.clock_out:
                    if row.break_started and row.break_kind == IDLE_KIND:
                        end_break(row, now)
                    row.last_active = now
                    row.save(update_fields=['last_active', 'break_minutes', 'break_started', 'break_kind'])
        return Response(my_state(e, now))


class SessionStartView(APIView):
    """After a staff sign-in: clock the person in if the rule is on, otherwise say whether to ask them to."""

    def post(self, request):
        from .views import ClockInView
        e = own_employee(request.user)
        now = timezone.now()
        r = AttendanceRules.get()
        status, row = calc.live_status(e, now)
        state = my_state(e, now)
        if row:
            return Response({**state, 'auto_in_done': False, 'ask_clock_in': False})
        day, _ = calc.shift_day_and_late(e, now)
        if Attendance.objects.filter(profile=request.user, date=day).exists():
            return Response({**state, 'auto_in_done': False, 'ask_clock_in': False})  # already worked this shift
        if r.auto_in:
            Attendance.objects.create(profile=request.user, date=day, clock_in=now, late_minutes=calc.shift_day_and_late(e, now)[1], last_active=now)
            audit.record(request, 'hr.clock.auto_in', 'Clocked in automatically at sign-in', e.emp_id)
            return Response({**my_state(e, now), 'auto_in_done': True, 'ask_clock_in': False})
        return Response({**state, 'auto_in_done': False, 'ask_clock_in': True})


class SignOutCheckView(APIView):
    """Before sign-out: clock the person out if the rule is on, otherwise say they are still clocked in."""

    def post(self, request):
        e = own_employee(request.user)
        now = timezone.now()
        row = Attendance.objects.filter(profile=request.user, clock_out__isnull=True).first()
        if not row:
            return Response({'open': False, 'auto_out_done': False})
        if AttendanceRules.get().auto_out:
            end_break(row, now)
            row.clock_out = now
            row.note = 'Clocked out automatically at sign-out'
            row.save(update_fields=['clock_out', 'note', 'break_minutes', 'break_started', 'break_kind'])
            audit.record(request, 'hr.clock.auto_out', 'Clocked out automatically at sign-out', e.emp_id)
            return Response({'open': False, 'auto_out_done': True})
        return Response({'open': True, 'auto_out_done': False, 'state': my_state(e, now)})
