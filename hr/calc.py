"""Attendance and break arithmetic. All dates are India time."""
import math
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from .models import TEAM_OF, Attendance, BreakPolicy, ShiftTeam

IST = ZoneInfo('Asia/Kolkata')
GRACE = 10  # minutes after the shift start before someone counts as late


def ist(dt):
    return dt.astimezone(IST)


def month_key(d):
    return f'{d.year}-{d.month:02d}'


def current_month(now=None):
    return month_key(ist(now or timezone.now()))


def effective_start(employee):
    """Their own shift start, or their team's."""
    if not employee:
        return None
    if employee.shift_start:
        return employee.shift_start
    team = ShiftTeam.objects.filter(team=TEAM_OF.get(employee.designation, '')).first()
    return team.start if team else None


def late_minutes_at(employee, when):
    return shift_day_and_late(employee, when)[1]


def shift_day_and_late(employee, now):
    """The shift day a clock-in belongs to, and how many minutes late it is.

    With a shift start set, the nearest occurrence of that time (within 12 hours) is the shift, so a night shift
    that starts at 6:30 PM and runs past midnight stays on one day."""
    local = ist(now)
    start = effective_start(employee)
    if not start:
        return local.date(), 0
    candidates = [datetime.combine(local.date() + timedelta(days=d), start, tzinfo=IST) for d in (-1, 0, 1)]
    nearest = min(candidates, key=lambda c: abs(c - local))
    late = max(0, int((local - nearest).total_seconds() // 60) - GRACE) if local > nearest else 0
    return nearest.date(), late


def day_break(row, now):
    """Break minutes for a day, counting a break that is still running."""
    mins = row.break_minutes
    if row.break_started:
        mins += max(0, int((now - row.break_started).total_seconds() // 60))
    return mins


def worked_minutes(row, now):
    end = row.clock_out or now
    return max(0, int((end - row.clock_in).total_seconds() // 60) - day_break(row, now))


def month_rows(profile, month):
    year, mon = int(month[:4]), int(month[5:])
    return Attendance.objects.filter(profile=profile, date__year=year, date__month=mon)


STALE_HOURS = 20  # a day still open this long after clock-in was forgotten


def close_stale(now=None):
    """Close days nobody clocked out of. An automatic idle break that was still running is dropped (it would otherwise grow for ever
    and be counted as break time in the pay), and the day ends at a normal length. Returns how many were closed."""
    now = now or timezone.now()
    n = 0
    for row in Attendance.objects.filter(clock_out__isnull=True, clock_in__lt=now - timedelta(hours=STALE_HOURS)):
        row.break_started, row.break_kind = None, ''
        row.clock_out = min(now, row.clock_in + timedelta(hours=9) + timedelta(minutes=row.break_minutes))
        row.auto_closed = True
        row.save(update_fields=['break_started', 'break_kind', 'clock_out', 'auto_closed'])
        n += 1
    return n


def month_rows_bulk(employees, month):
    """{profile id: that person's attendance rows for the month}, for many people in one query."""
    year, mon = int(month[:4]), int(month[5:])
    out = {e.profile_id: [] for e in employees}
    for row in Attendance.objects.filter(profile_id__in=list(out), date__year=year, date__month=mon):
        out[row.profile_id].append(row)
    return out


def break_month(employee, month=None, now=None, policy=None, rows=None, stale_closed=False):
    """Extra-break use and any penalty for one person in one month.
    For a list of people, pass `rows` (from month_rows_bulk) and `stale_closed=True` after one close_stale(), so it costs no extra queries."""
    now = now or timezone.now()
    if not stale_closed:
        close_stale(now)
    policy = policy or BreakPolicy.get()
    month = month or current_month(now)
    rows = list(month_rows(employee.profile, month)) if rows is None else rows
    per_day = [day_break(r, now) for r in rows]
    over = sum(max(0, b - policy.daily) for b in per_day)
    allow = employee.break_extra if employee.break_extra is not None else policy.extra
    beyond = max(0, over - allow)
    gross = employee.gross_amount
    lop = math.ceil(beyond / policy.block) * 0.5 if policy.mode == 'lop' and beyond else 0
    ded = round(gross / 30 * lop) if policy.mode == 'lop' else round(beyond * gross / (26 * 9 * 60))
    return {'days': len(rows), 'used': sum(per_day), 'over': over, 'allow': allow, 'left': max(0, allow - over), 'beyond': beyond,
            'lop': lop, 'penalty': ded if beyond else 0, 'custom': employee.break_extra is not None}


_ASK = object()


def live_statuses(employees, now):
    """{employee id: live_status} for many people with two queries instead of two or three each."""
    ids = [e.profile_id for e in employees]
    today = ist(now).date()
    open_rows = {}
    for row in Attendance.objects.filter(profile_id__in=ids, clock_out__isnull=True).order_by('clock_in'):
        open_rows[row.profile_id] = row  # the latest clock-in wins, as .order_by('-clock_in').first() did
    came_today = set(Attendance.objects.filter(profile_id__in=ids, date=today).values_list('profile_id', flat=True))
    return {e.pk: live_status(e, now, open_row=open_rows.get(e.profile_id), came_today=e.profile_id in came_today) for e in employees}


def live_status(employee, now, open_row=_ASK, came_today=None):
    """online, break, late, off (not clocked in or already out) or absent (shift has started and nobody clocked in).
    `open_row` and `came_today` are passed in by live_statuses() for lists of people."""
    today = ist(now).date()
    if open_row is _ASK:
        open_row = Attendance.objects.filter(profile=employee.profile, clock_out__isnull=True).order_by('-clock_in').first()
    if open_row:
        if open_row.break_started:
            return 'break', open_row
        return ('late' if open_row.late_minutes else 'online'), open_row
    if came_today if came_today is not None else Attendance.objects.filter(profile=employee.profile, date=today).exists():
        return 'off', None
    start = effective_start(employee)
    local = ist(now)
    if start and local.weekday() != 6 and local >= datetime.combine(local.date(), start, tzinfo=IST) + timedelta(minutes=60):
        return 'absent', None
    return 'off', None
