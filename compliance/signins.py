"""Sign-in monitor: every staff sign-in, and what looks odd about it. Built from the sign-in log (signin.AuthEvent).

Only the network address is used; no outside lookup turns it into a city. A sign-in is flagged when it comes from a
device or address that person has not used before, outside working hours (7 AM to 10 PM India time), or right after
failed attempts.
"""
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile
from audit import core as audit
from signin.models import AuthEvent

from .models import Incident, SigninReview
from .permissions import can_manage

IST = ZoneInfo('Asia/Kolkata')
WINDOW = timedelta(days=30)
LIMIT = 100
OK_KIND = AuthEvent.Kind.SIGNED_IN
FAILED_KINDS = [AuthEvent.Kind.GOOGLE_REJECTED, AuthEvent.Kind.OTP_WRONG, AuthEvent.Kind.OTP_EXPIRED,
                AuthEvent.Kind.OTP_LOCKED, AuthEvent.Kind.RATE_LIMITED, AuthEvent.Kind.TOTP_WRONG, AuthEvent.Kind.TOTP_LOCKED]
FAILED_BEFORE = 3  # this many failures in the hour before a success is worth a look


def device(ua):
    ua = ua or ''
    os_ = next((n for k, n in [('Windows', 'Windows'), ('Android', 'Android'), ('iPhone', 'iPhone'), ('iPad', 'iPad'), ('Mac OS', 'Mac'), ('Linux', 'Linux')] if k in ua), 'Unknown')
    br = next((n for k, n in [('Edg/', 'Edge'), ('OPR/', 'Opera'), ('Chrome/', 'Chrome'), ('Firefox/', 'Firefox'), ('Safari/', 'Safari')] if k in ua), 'browser')
    return f'{os_} · {br}'


def require(user):
    if not can_manage(user):
        raise PermissionDenied('Only Compliance can open the sign-in monitor.')


def build(now):
    """All sign-in and failed-attempt rows in the window, newest first, with their flags."""
    since = now - WINDOW
    events = list(AuthEvent.objects.filter(kind__in=[OK_KIND, *FAILED_KINDS]).select_related('profile').order_by('at', 'id'))
    reviews = {r.event_id: r for r in SigninReview.objects.select_related('by')}
    seen_devices, seen_ips, fails = {}, {}, {}
    rows = []
    for e in events:
        who = e.profile.full_name if e.profile else e.email
        row = {'id': e.pk, 'at': e.at, 'person_id': e.profile_id, 'person': who, 'role': e.profile.role if e.profile else None, 'email': e.email, 'ok': e.kind == OK_KIND,
               'what': e.get_kind_display(), 'ip': e.ip, 'device': device(e.user_agent), 'flags': [], 'review': None}
        if e.kind == OK_KIND and e.profile_id:
            dev, ip = row['device'], e.ip
            first = e.profile_id not in seen_devices
            flags = row['flags']
            if not first and dev not in seen_devices[e.profile_id]:
                flags.append('New device')
            if not first and ip and ip not in seen_ips[e.profile_id]:
                flags.append('New network address')
            ist = e.at.astimezone(IST)
            if not 7 <= ist.hour < 22:
                flags.append(f'Outside working hours ({ist:%I:%M %p} IST)')
            recent = [t for t in fails.get(e.email, []) if e.at - t <= timedelta(hours=1)]
            if len(recent) >= FAILED_BEFORE:
                flags.append(f'{len(recent)} failed attempts before')
            seen_devices.setdefault(e.profile_id, set()).add(dev)
            seen_ips.setdefault(e.profile_id, set()).add(ip)
        elif e.kind != OK_KIND:
            fails.setdefault(e.email, []).append(e.at)
        r = reviews.get(e.pk)
        if r:
            row['review'] = {'result': r.result, 'by': r.by.full_name if r.by else None, 'at': r.at}
        if e.at >= since:
            rows.append(row)
    rows.sort(key=lambda r: (r['at'], r['id']), reverse=True)
    return rows


class SigninListView(APIView):
    def get(self, request):
        from . import loginalerts
        require(request.user)
        now = timezone.now()
        rows = build(now)
        tests = {'sus': lambda x: x['flags'] and x['ok'] and not x['review'], 'fail': lambda x: not x['ok'],
                 'rev': lambda x: bool(x['review']), 'all': lambda x: True}
        f = request.query_params.get('filter', 'sus')
        if f not in tests:
            f = 'sus'
        week = now - timedelta(days=7)
        return Response({
            'rows': [r for r in rows if tests[f](r)][:LIMIT],
            'counts': {k: sum(1 for r in rows if t(r)) for k, t in tests.items()},
            'kpis': {'week': sum(1 for r in rows if r['ok'] and r['at'] >= week), 'failed': sum(1 for r in rows if not r['ok']),
                     'to_review': sum(1 for r in rows if tests['sus'](r)), 'people': len({r['email'] for r in rows if r['ok']})},
            'filter': f,
            'alerts': loginalerts.recent(),
        })


class ReviewSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=['ok', 'escalate'])
    note = serializers.CharField(required=False, allow_blank=True, max_length=500)


class SigninReviewView(APIView):
    def post(self, request, event_id):
        require(request.user)
        e = AuthEvent.objects.filter(pk=event_id, kind=OK_KIND).select_related('profile').first()
        if not e or not e.profile:
            raise Http404
        if SigninReview.objects.filter(event=e).exists():
            raise serializers.ValidationError('This sign-in has already been reviewed.')
        s = ReviewSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        name = e.profile.full_name
        if d['action'] == 'ok':
            SigninReview.objects.create(event=e, result='Confirmed with team member', by=request.user)
            audit.record(request, 'compliance.signin.review', 'Suspicious sign-in reviewed', f'{name} · {e.ip}')
            return Response(status=http.HTTP_204_NO_CONTENT)
        inc = Incident.objects.create(category='Suspicious access', status='Investigating', owner=request.user, opened_by=request.user,
                                      notes=(d.get('note', '').strip() or f'Sign-in by {name} from {e.ip} flagged by the monitor.'))
        SigninReview.objects.create(event=e, result=f'Escalated · {inc.incident_id}', by=request.user)
        audit.record(request, 'compliance.signin.escalate', 'Suspicious sign-in escalated', f'{name} · {inc.incident_id}', result='alert')
        return Response({'incident': inc.incident_id}, status=http.HTTP_201_CREATED)
