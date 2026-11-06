"""Knowledge base -> Book a CPA call. Slots are the same four times every Thursday in Central time (the same moment in India time is shown).
A CPA can be booked once per slot (the database refuses a second booking). The CPA is told, the case history notes it, and the client gets an email invite."""
from datetime import datetime, time, timedelta
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit
from cases.models import CaseEvent
from cases.views import get_case
from work.models import Notification

from .models import CpaCall
from .permissions import can_work

CT, IST = ZoneInfo('America/Chicago'), ZoneInfo('Asia/Kolkata')
SLOT_TIMES = [time(9, 0), time(10, 30), time(12, 0), time(14, 0)]
WEEKDAY = 3  # Thursday
WEEKS = 4


def slots(now=None):
    """The bookable slots: the next few Thursdays, four times each, never in the past."""
    now = now or timezone.now()
    today = now.astimezone(CT).date()
    d = today + timedelta(days=(WEEKDAY - today.weekday()) % 7)
    out = []
    for w in range(WEEKS):
        day = d + timedelta(weeks=w)
        times = []
        for t in SLOT_TIMES:
            at = datetime.combine(day, t, tzinfo=CT)
            if at > now:
                times.append(at.astimezone(dt_timezone.utc))
        if times:
            out.append((day, times))
    return out


def fmt_ct(at):
    return at.astimezone(CT).strftime('%I:%M %p CT').lstrip('0')


def fmt_ist(at):
    return at.astimezone(IST).strftime('%I:%M %p IST').lstrip('0')


def call_json(c):
    return {'id': c.pk, 'client': c.case.lead.name, 'case_id': c.case.case_id, 'cpa': c.cpa.full_name, 'cpa_id': c.cpa_id, 'starts_at': c.starts_at,
            'ct': c.starts_at.astimezone(CT).strftime('%a %b %d · ') + fmt_ct(c.starts_at), 'ist': fmt_ist(c.starts_at), 'by': c.booked_by.full_name if c.booked_by else '', 'status': c.status}


def can_book(user):
    return can_work(user) or user.role == Role.OWNER


class CallsView(APIView):
    def get(self, request):
        user = request.user
        qs = CpaCall.objects.filter(status='booked', starts_at__gte=timezone.now() - timedelta(hours=1)).select_related('case__lead', 'cpa', 'booked_by')
        if user.role == Role.CPA:
            qs = qs.filter(cpa=user)
        elif not can_book(user):
            raise PermissionDenied('You can’t see CPA call bookings.')
        out = {'upcoming': [call_json(c) for c in qs[:50]], 'can_book': can_book(user)}
        if out['can_book']:
            taken = {}
            for c in CpaCall.objects.filter(status='booked', starts_at__gte=timezone.now()):
                taken.setdefault(c.starts_at.isoformat(), []).append(c.cpa_id)
            out['days'] = [{'date': day.isoformat(), 'label': day.strftime('%A %b %d'),
                            'times': [{'at': t.isoformat(), 'ct': fmt_ct(t), 'ist': fmt_ist(t), 'taken': taken.get(t.isoformat(), [])} for t in times]} for day, times in slots()]
            out['cpas'] = [{'id': p.pk, 'name': p.full_name} for p in Profile.objects.filter(role=Role.CPA, status=Profile.Status.ACTIVE).order_by('full_name')]
        return Response(out)

    def post(self, request):
        if not can_book(request.user):
            raise PermissionDenied('Only the Support team can book CPA calls.')
        d = request.data
        case = get_case(request, str(d.get('case') or ''))
        cpa = Profile.objects.filter(pk=d.get('cpa') if str(d.get('cpa') or '').isdigit() else 0, role=Role.CPA, status=Profile.Status.ACTIVE).first()
        if not cpa:
            raise ValidationError('Choose a CPA.')
        try:
            at = datetime.fromisoformat(str(d.get('slot')).replace('Z', '+00:00'))
        except ValueError:
            raise ValidationError('Pick a slot.')
        if at.tzinfo is None or at.astimezone(dt_timezone.utc) not in [t for _, times in slots() for t in times]:
            raise ValidationError('That slot is not available. Pick one from the list.')
        try:
            with transaction.atomic():
                call = CpaCall.objects.create(case=case, cpa=cpa, starts_at=at.astimezone(dt_timezone.utc), booked_by=request.user)
        except IntegrityError:
            raise ValidationError(f'{cpa.full_name} is already booked at that time. Pick another slot or CPA.')
        when = f'{call_json(call)["ct"]} ({fmt_ist(call.starts_at)})'
        CaseEvent.objects.create(case=case, kind='case', text=f'CPA call booked with {cpa.full_name} · {when} · by {request.user.full_name}', by=request.user, at=timezone.now())
        Notification.objects.create(recipient=cpa, lead=case.lead, text=f'Call booked with {case.lead.name}: {when}')
        sent = False
        if case.lead.email:
            try:
                send_mail('Your Taxpolis call with your CPA', f'Hi {case.lead.name.split()[0]},\n\nYour call with {cpa.full_name} is booked for {when}.\n'
                          'If that time does not suit you, reply to this email or tell our support team.\n\nTeam Taxpolis', settings.DEFAULT_FROM_EMAIL, [case.lead.email], fail_silently=False)
                sent = True
            except Exception:  # noqa: BLE001
                sent = False
        audit.record(request, 'cpa_call.book', f'Booked a CPA call with {cpa.full_name}', f'{case.case_id} · {case.lead.name}')
        return Response({**call_json(call), 'invite_sent': sent}, status=http.HTTP_201_CREATED)


class CallView(APIView):
    def delete(self, request, pk):
        call = CpaCall.objects.select_related('case__lead', 'cpa').filter(pk=pk, status='booked').first()
        if not call:
            raise ValidationError('That booking was not found.')
        u = request.user
        if not (can_book(u) or call.cpa_id == u.pk):
            raise PermissionDenied('You can’t cancel this booking.')
        call.status = 'cancelled'
        call.save(update_fields=['status'])
        CaseEvent.objects.create(case=call.case, kind='case', text=f'CPA call with {call.cpa.full_name} cancelled by {u.full_name}', by=u, at=timezone.now())
        if call.cpa_id != u.pk:
            Notification.objects.create(recipient=call.cpa, lead=call.case.lead, text=f'Your call with {call.case.lead.name} on {call_json(call)["ct"]} was cancelled')
        audit.record(request, 'cpa_call.cancel', 'Cancelled a CPA call', f'{call.case.case_id} · {call.case.lead.name}')
        return Response({'ok': True})
