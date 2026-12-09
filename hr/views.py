from datetime import timedelta

from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from accounts.roleperms import has
from audit import core as audit
from work.models import Notification

from . import calc
from .models import BREAK_KINDS, DESIGNATIONS, STATUSES, TEAM_OF, Attendance, BreakPolicy, Employee, LeaveRequest, PunchRequest, ShiftTeam

DAY = timedelta(days=1)
SHORT_DAY_MINUTES = 8 * 60
DEFAULT_DESIGNATION = {Role.CALLER: 'Calling agent', Role.PROCESS: 'Document process executive', Role.BILLING: 'Billing executive', Role.SUPPORT: 'Client support executive',
                       Role.CPA: 'Tax preparer (CPA)', Role.COMPLIANCE: 'Compliance officer', Role.HR: 'HR executive', Role.OWNER: 'Owner'}


def require_manager(user):
    if not has(user, 'mod.hrmgr'):
        raise PermissionDenied('Only HR can open this screen.')


def own_employee(user):
    if not has(user, 'mod.hr'):
        raise PermissionDenied('Your role can’t use attendance.')
    e = Employee.objects.filter(profile=user).first()
    if not e:
        # Everyone on the team can clock in. HR adds the salary and other details later; until then there is no payslip for them.
        e = Employee.objects.create(profile=user, designation=DEFAULT_DESIGNATION.get(user.role, 'Executive'), status='Active', join_date=timezone.localdate())
    return e


def get_employee(emp_id):
    e = Employee.objects.select_related('profile').filter(emp_id=emp_id.upper()).first()
    if not e:
        raise Http404
    return e


def brief(e, now, month=None):
    b = calc.break_month(e, month=month, now=now)
    return {'id': e.emp_id, 'profile_id': e.profile_id, 'name': e.profile.full_name, 'email': e.profile.email, 'role': e.profile.role,
            'designation': e.designation, 'status': e.status, 'join_date': e.join_date,
            'break': {k: b[k] for k in ('used', 'over', 'allow', 'left', 'beyond', 'custom')}}


class EmployeeSerializer(serializers.Serializer):
    profile_id = serializers.IntegerField(required=False)
    designation = serializers.ChoiceField(choices=DESIGNATIONS, required=False)
    status = serializers.ChoiceField(choices=STATUSES, required=False)
    join_date = serializers.DateField(required=False)
    gross = serializers.IntegerField(min_value=1, max_value=10_000_000, required=False)
    bank_name = serializers.CharField(required=False, allow_blank=True, max_length=80)
    bank_last4 = serializers.RegexField(r'^\d{4}$', required=False, allow_blank=True)
    shift_start = serializers.TimeField(required=False, allow_null=True)


class EmployeeListView(APIView):
    def get(self, request):
        require_manager(request.user)
        now = timezone.now()
        have = Employee.objects.select_related('profile')
        left = (Profile.objects.filter(status='active').exclude(role__in=[Role.CLIENT]).exclude(employee__isnull=False).order_by('full_name'))
        return Response({
            'employees': [brief(e, now) for e in have],
            'not_set_up': [{'id': p.pk, 'name': p.full_name, 'role': p.role} for p in left],
            'designations': DESIGNATIONS, 'statuses': STATUSES,
        })

    def post(self, request):
        require_manager(request.user)
        s = EmployeeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        for key in ('profile_id', 'designation', 'join_date', 'gross'):
            if key not in d:
                raise ValidationError({key: 'This is required.'})
        p = Profile.objects.filter(pk=d['profile_id'], status='active').exclude(role=Role.CLIENT).first()
        if not p or Employee.objects.filter(profile=p).exists():
            raise ValidationError('That person is not available to set up.')
        e = Employee.objects.create(profile=p, designation=d['designation'], status=d.get('status', 'Probation'), join_date=d['join_date'],
                                    gross=str(d['gross']), bank_name=d.get('bank_name', ''), bank_last4=d.get('bank_last4', ''), shift_start=d.get('shift_start'))
        audit.record(request, 'hr.employee.add', 'Set up an employee record', f'{e.emp_id} · {p.full_name}')
        return Response({'id': e.emp_id}, status=http.HTTP_201_CREATED)


def detail(e, now, viewer):
    rows = list(calc.month_rows(e.profile, calc.current_month(now)))
    b = calc.break_month(e, now=now)
    return {
        **brief(e, now), 'bank_name': e.bank_name, 'bank_last4': e.bank_last4, 'gross': e.gross_amount,
        'shift_start': e.shift_start.strftime('%H:%M') if e.shift_start else None,
        'present_days': len(rows), 'late_days': sum(1 for r in rows if r.late_minutes), 'penalty': b['penalty'], 'lop': b['lop'],
        'break_full': b,
        'recent': [{'date': r.date, 'in': r.clock_in, 'out': r.clock_out, 'late': r.late_minutes, 'break': calc.day_break(r, now),
                    'worked': calc.worked_minutes(r, now), 'auto_closed': r.auto_closed} for r in Attendance.objects.filter(profile=e.profile)[:10]],
    }


class EmployeeDetailView(APIView):
    def get(self, request, emp_id):
        require_manager(request.user)
        e = get_employee(emp_id)
        audit.record(request, 'hr.salary.view', 'Opened an employee record with salary details', f'{e.emp_id} · {e.profile.full_name}')
        return Response(detail(e, timezone.now(), request.user))

    def patch(self, request, emp_id):
        require_manager(request.user)
        e = get_employee(emp_id)
        s = EmployeeSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        changed = []
        for field in ('designation', 'status', 'join_date', 'bank_name', 'bank_last4', 'shift_start'):
            if field in d:
                setattr(e, field, d[field])
                changed.append(field)
        if 'gross' in d:
            e.gross = str(d['gross'])
            changed.append('salary')
        if not changed:
            raise ValidationError('Nothing to save.')
        e.save()
        audit.record(request, 'hr.employee.edit', 'Edited an employee record', f'{e.emp_id} · {e.profile.full_name} · {", ".join(changed)}')
        return Response(detail(e, timezone.now(), request.user))


# ---- breaks ----

class PolicySerializer(serializers.Serializer):
    daily = serializers.IntegerField(min_value=0, max_value=480)
    extra = serializers.IntegerField(min_value=0, max_value=2400)
    mode = serializers.ChoiceField(choices=['lop', 'deduct'])
    block = serializers.ChoiceField(choices=[30, 60, 120])


def policy_json(p):
    return {'daily': p.daily, 'extra': p.extra, 'mode': p.mode, 'block': p.block}


class BreaksView(APIView):
    def get(self, request):
        require_manager(request.user)
        now = timezone.now()
        policy = BreakPolicy.get()
        rows = []
        people = list(Employee.objects.select_related('profile'))
        calc.close_stale(now)
        month_rows = calc.month_rows_bulk(people, calc.current_month(now))
        for e in people:
            b = calc.break_month(e, now=now, policy=policy, rows=month_rows[e.profile_id], stale_closed=True)
            rows.append({'id': e.emp_id, 'name': e.profile.full_name, **b})
        rows.sort(key=lambda r: -r['over'])
        return Response({'policy': policy_json(policy), 'rows': rows, 'month': calc.current_month(now)})

    def put(self, request):
        require_manager(request.user)
        s = PolicySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        p = BreakPolicy.get()
        for k, v in s.validated_data.items():
            setattr(p, k, v)
        p.save()
        audit.record(request, 'hr.breaks.policy', 'Changed the break policy', f'{p.daily} min daily · {p.extra} min extra monthly · {p.mode}')
        return Response(policy_json(p))


class AllowanceView(APIView):
    def put(self, request, emp_id):
        require_manager(request.user)
        e = get_employee(emp_id)
        s = serializers.IntegerField(min_value=0, max_value=2400)
        value = s.run_validation(request.data.get('minutes'))
        e.break_extra = None if value == BreakPolicy.get().extra else value
        e.save(update_fields=['break_extra'])
        audit.record(request, 'hr.breaks.allowance', 'Changed a break allowance', f'{e.emp_id} · {e.profile.full_name} · {value} min')
        return Response(status=http.HTTP_204_NO_CONTENT)


class BreakNotifyView(APIView):
    def post(self, request, emp_id):
        require_manager(request.user)
        e = get_employee(emp_id)
        b = calc.break_month(e)
        text = (f'Break reminder: you have crossed your extra break allowance by {b["beyond"]} min this month.' if b['beyond']
                else f'Break reminder: you have used {b["over"]} of {b["allow"]} extra break minutes this month.')
        Notification.objects.create(recipient=e.profile, text=text)
        audit.record(request, 'hr.breaks.notify', 'Sent a break reminder', f'{e.emp_id} · {e.profile.full_name}')
        return Response(status=http.HTTP_204_NO_CONTENT)


# ---- live board ----

class LiveBoardView(APIView):
    def get(self, request):
        require_manager(request.user)
        now = timezone.now()
        from . import attrules
        attrules.sweep_all(now)
        today = calc.ist(now).date()
        rows = []
        from leads.models import LeadCall
        from tickets.models import Ticket
        start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
        calls = {}
        for by in LeadCall.objects.filter(at__gte=start).values_list('by_id', flat=True):
            calls[by] = calls.get(by, 0) + 1
        tickets = {}
        for o in Ticket.objects.filter(status='open', owner__isnull=False).values_list('owner_id', flat=True):
            tickets[o] = tickets.get(o, 0) + 1
        on_leave = set(LeaveRequest.objects.filter(status='approved', from_date__lte=today, to_date__gte=today).values_list('profile_id', flat=True))
        people = list(Employee.objects.select_related('profile'))
        live = calc.live_statuses(people, now)
        for e in people:
            status, row = live[e.pk]
            if not row and status in ('off', 'absent') and e.profile_id in on_leave:
                status = 'leave'  # approved leave today, and not on the clock
            idle = bool(row and row.break_started and row.break_kind == attrules.IDLE_KIND)
            done = None
            if not row:  # not on the clock: did they clock out today, or never come in?
                done = Attendance.objects.filter(profile=e.profile, date=today, clock_out__isnull=False).order_by('-clock_out').first()
            # what the board shows: a break they took, an automatic idle break (CRM left open or closed), clocked out, or not in
            state = 'idle' if idle else 'out' if done else 'notin' if status == 'off' else status  # 'leave' stays 'leave'
            seen = (max(row.last_active or row.clock_in, row.clock_in) if row else done.clock_out if done else None)
            rows.append({'id': e.emp_id, 'name': e.profile.full_name, 'designation': e.designation, 'team': e.profile.get_role_display(), 'status': status, 'state': state,
                         'clock_in': row.clock_in if row else done.clock_in if done else None, 'clock_out': done.clock_out if done else None,
                         'break_kind': row.break_kind if row and row.break_started else '', 'break_since': row.break_started if row and row.break_started else None,
                         'last_seen': seen, 'worked_minutes': calc.worked_minutes(row or done, now) if (row or done) else 0,
                         'break_minutes': calc.day_break(row or done, now) if (row or done) else 0, 'profile_id': e.profile_id,
                         'activity': (f'{calls.get(e.profile_id, 0)} call{"" if calls.get(e.profile_id, 0) == 1 else "s"} today' if e.profile.role == Role.CALLER else f'{tickets.get(e.profile_id, 0)} open ticket{"" if tickets.get(e.profile_id, 0) == 1 else "s"}' if e.profile.role == Role.SUPPORT else '')})
        counts = {s: sum(1 for r in rows if r['status'] == s) for s in ('online', 'break', 'late', 'absent', 'off', 'leave')}
        counts.update({s: sum(1 for r in rows if r['state'] == s) for s in ('idle', 'out', 'notin')})
        counts['working'] = counts['online'] + counts['late']
        counts['on_break'] = sum(1 for r in rows if r['state'] == 'break')  # a break they started (tea, lunch), not an automatic idle one
        return Response({'rows': rows, 'counts': counts, 'total': len(rows), 'at': now})


class NudgeView(APIView):
    """HR sends a person who is absent or not in a reminder in their notification bell."""

    def post(self, request):
        require_manager(request.user)
        person = Profile.objects.filter(pk=request.data.get('profile'), status='active').first()
        if not person or not Employee.objects.filter(profile=person).exists():
            raise ValidationError('Choose an employee.')
        Notification.objects.create(recipient=person, text=f'{request.user.full_name} (HR) is asking: are you coming in today? Please clock in or tell HR.')
        audit.record(request, 'hr.nudge', 'Sent an attendance reminder', person.full_name)
        return Response({'ok': True}, status=http.HTTP_201_CREATED)


# ---- my attendance ----

def shift_text(e):
    start = calc.effective_start(e)
    if not start:
        return None
    team = ShiftTeam.objects.filter(team=TEAM_OF.get(e.designation, '')).first()
    fmt = lambda t: t.strftime('%I:%M %p').lstrip('0')
    return f'{fmt(start)} - {fmt(team.end)}' if team and not e.shift_start else fmt(start)


def recent_days(e, now):
    pending = set(PunchRequest.objects.filter(profile=e.profile, status='pending').values_list('date', flat=True))
    out = []
    for r in Attendance.objects.filter(profile=e.profile)[:14]:
        worked = calc.worked_minutes(r, now)
        out.append({'date': r.date, 'in': r.clock_in, 'out': r.clock_out, 'break': calc.day_break(r, now), 'worked': worked, 'late': r.late_minutes,
                    'short': bool(r.clock_out) and worked < SHORT_DAY_MINUTES, 'note': r.note, 'correction_pending': r.date in pending})
    return out


def shift_done(e, now):
    day, _ = calc.shift_day_and_late(e, now)
    return Attendance.objects.filter(profile=e.profile, date=day, clock_out__isnull=False).exists()


def my_state(e, now):
    from . import attrules
    attrules.sweep_user(e.profile, now)
    status, row = calc.live_status(e, now)
    month = calc.current_month(now)
    rows = calc.month_rows(e.profile, month)
    b = calc.break_month(e, now=now)
    p = BreakPolicy.get()
    return {
        'status': status, 'clock_in': row.clock_in if row else None, 'break_kind': row.break_kind if row and row.break_started else None,
        'break_started': row.break_started if row else None, 'break_minutes': calc.day_break(row, now) if row else 0,
        'worked_minutes': calc.worked_minutes(row, now) if row else 0,
        'shift_start': e.shift_start.strftime('%H:%M') if e.shift_start else None, 'shift': shift_text(e),
        'late_minutes': row.late_minutes if row else 0, 'recent': recent_days(e, now),
        'month': month, 'days': [{'date': r.date, 'late': r.late_minutes > 0, 'worked': calc.worked_minutes(r, now)} for r in rows],
        'break': {k: b[k] for k in ('used', 'over', 'allow', 'left', 'beyond', 'lop')},
        'policy': policy_json(p), 'today': calc.ist(now).date(), 'rules': attrules.rules_json(),
        'auto_break': bool(row and row.break_started and row.break_kind == attrules.IDLE_KIND),
        # Today's shift is finished (clocked in and out): the screens show "Shift completed" instead of a Clock in button.
        'shift_done': shift_done(e, now),
    }


class MyAttendanceView(APIView):
    def get(self, request):
        e = own_employee(request.user)
        return Response(my_state(e, timezone.now()))


class ClockInView(APIView):
    def post(self, request):
        e = own_employee(request.user)
        now = timezone.now()
        stale = Attendance.objects.filter(profile=request.user, clock_out__isnull=True).first()
        if stale:
            if now - stale.clock_in < timedelta(hours=20):
                raise ValidationError('You are already clocked in.')
            stale.clock_out = min(now, stale.clock_in + timedelta(hours=9) + timedelta(minutes=stale.break_minutes))
            stale.break_started = None
            stale.auto_closed = True
            stale.save(update_fields=['clock_out', 'break_started', 'auto_closed'])
        day, late = calc.shift_day_and_late(e, now)
        if Attendance.objects.filter(profile=request.user, date=day).exists():
            raise ValidationError('You have already worked today’s shift.')
        Attendance.objects.create(profile=request.user, date=day, clock_in=now, late_minutes=late, last_active=now)
        return Response(my_state(e, now), status=http.HTTP_201_CREATED)


def open_row(user):
    row = Attendance.objects.filter(profile=user, clock_out__isnull=True).first()
    if not row:
        raise ValidationError('You are not clocked in.')
    return row


def end_break(row, now):
    if row.break_started:
        row.break_minutes += max(1, int((now - row.break_started).total_seconds() // 60))
        row.break_started = None
        row.break_kind = ''


class ClockOutView(APIView):
    def post(self, request):
        e = own_employee(request.user)
        now = timezone.now()
        row = open_row(request.user)
        end_break(row, now)
        worked = calc.worked_minutes(Attendance(clock_in=row.clock_in, clock_out=now, break_minutes=row.break_minutes), now)
        reason = (request.data.get('reason') or '').strip()[:300]
        if worked < SHORT_DAY_MINUTES and not reason:
            raise ValidationError('That’s shorter than your 8-hour shift. Add a reason so your manager knows.')
        row.clock_out = now
        row.note = reason if worked < SHORT_DAY_MINUTES else ''
        row.save()
        if row.note:
            for hr_person in Profile.objects.filter(role__in=[Role.HR, Role.OWNER], status='active').exclude(pk=request.user.pk):
                Notification.objects.create(recipient=hr_person, text=f'{request.user.full_name} clocked out early: {row.note}'[:300])
            audit.record(request, 'hr.clock.early', 'Clocked out early', f'{e.emp_id} · {worked // 60}h {worked % 60:02d}m worked')
        return Response(my_state(e, now))


class BreakStartView(APIView):
    def post(self, request):
        e = own_employee(request.user)
        kind = request.data.get('kind')
        if kind not in BREAK_KINDS:
            raise ValidationError('Choose Lunch, Tea or Other.')
        row = open_row(request.user)
        if row.break_started:
            raise ValidationError('You are already on a break.')
        now = timezone.now()
        row.break_started, row.break_kind = now, kind
        row.save(update_fields=['break_started', 'break_kind'])
        return Response(my_state(e, now))


class BreakEndView(APIView):
    def post(self, request):
        e = own_employee(request.user)
        row = open_row(request.user)
        if not row.break_started:
            raise ValidationError('You are not on a break.')
        now = timezone.now()
        end_break(row, now)
        row.last_active = now
        row.save(update_fields=['break_minutes', 'break_started', 'break_kind', 'last_active'])
        return Response(my_state(e, now))
