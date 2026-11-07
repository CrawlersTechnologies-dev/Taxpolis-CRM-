"""Login alerts: when a staff sign-in looks suspicious (or for every sign-in), tell the chosen people.

Alerts go out by email now. The WhatsApp text is built and saved with each alert; actually sending it needs a WhatsApp provider,
which is connected later, so those rows say "WhatsApp waiting for a provider". Only the network address is known, never a city."""
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from signin.models import AuthEvent
from signin.staff import IsOwner

from .models import LoginAlert, LoginAlertSettings
from .signins import FAILED_KINDS, OK_KIND, device

IST = ZoneInfo('Asia/Kolkata')
RULES = [('fail', 'Failed attempts', 'Several wrong codes in 30 minutes'),
         ('ip', 'New network address', 'An address this person has never signed in from'),
         ('device', 'New device', 'A phone or computer not seen before'),
         ('conc', 'Two places at once', 'Signed in again within 30 minutes from another address or device'),
         ('odd', 'Odd hours', 'Between 4 AM and 8 AM India time, when no shift runs')]
KEYS = [r[0] for r in RULES]
MAX_RECIPIENTS = 10
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
PHONE_RE = re.compile(r'^\+?[0-9 ()-]{7,20}$')


def flags_for(event, cfg):
    """What looks odd about this event, judged against that person's earlier sign-ins."""
    rules, flags = cfg.rules, []
    if event.kind != OK_KIND:
        if rules.get('fail') and event.email:
            n = AuthEvent.objects.filter(email=event.email, kind__in=FAILED_KINDS, at__gte=event.at - timedelta(minutes=30), at__lte=event.at).count()
            if n == cfg.fail_n:  # exactly when the limit is reached, so a long run of failures sends one alert
                flags.append(f'{n} failed attempts in 30 min')
        return flags
    if event.profile_id:
        prior = list(AuthEvent.objects.filter(profile_id=event.profile_id, kind=OK_KIND, at__lt=event.at).exclude(pk=event.pk))
        if prior:
            dev = device(event.user_agent)
            if rules.get('ip') and event.ip and event.ip not in {p.ip for p in prior}:
                flags.append('New network address')
            if rules.get('device') and dev not in {device(p.user_agent) for p in prior}:
                flags.append('New device')
            if rules.get('conc') and any(event.at - p.at < timedelta(minutes=30) and (p.ip != event.ip or device(p.user_agent) != dev) for p in prior):
                flags.append('Two places at once')
    hour = event.at.astimezone(IST).hour
    if rules.get('odd') and 4 <= hour < 8:
        flags.append(f'Odd hours ({event.at.astimezone(IST):%I:%M %p} IST)')
    return flags


def body_for(event, flags, test=False):
    """The WhatsApp-style message (also used as the email text)."""
    who = event.profile.full_name if event.profile else (event.email or 'Someone')
    ok = event.kind == OK_KIND
    head = '⚠️ *Taxpolis · Suspicious sign-in*' if flags else ('✅ *Taxpolis · Sign-in*' if ok else '❌ *Taxpolis · Failed sign-in*')
    lines = [('🧪 TEST MESSAGE\n' if test else '') + head, who, f'{"Signed in" if ok else "Wrong code"} · {event.at.astimezone(IST):%b %d, %I:%M %p} IST',
             f'🌐 From network address {event.ip or "unknown"} (no city lookup)', f'💻 {device(event.user_agent)}']
    if flags:
        lines += ['🚩 ' + ', '.join(flags), '', 'Not expected? Open Compliance → Sign-in monitor to review it.']
    return '\n'.join(lines)


def deliver(cfg, body, subject):
    """Email every active recipient that has an address. Returns (number emailed, number waiting for WhatsApp)."""
    sent = waiting = 0
    for r in cfg.recipients:
        if not r.get('on'):
            continue
        if r.get('phone'):
            waiting += 1
        if r.get('email'):
            try:
                send_mail(subject, body.replace('*', ''), settings.DEFAULT_FROM_EMAIL, [r['email']], fail_silently=False)
                sent += 1
            except Exception:
                pass
    return sent, waiting


def status_text(sent, waiting):
    parts = [f'Emailed {sent}' if sent else 'Not emailed']
    if waiting:
        parts.append(f'WhatsApp to {waiting} waiting for a provider')
    return ' · '.join(parts)


def check(event):
    """Called after every staff sign-in event. Never raises: a problem here must not stop anyone signing in."""
    try:
        if event.kind != OK_KIND and event.kind not in FAILED_KINDS:
            return None
        cfg = LoginAlertSettings.get()
        if not cfg.on or not any(r.get('on') for r in cfg.recipients):
            return None
        flags = flags_for(event, cfg)
        if not flags and not (cfg.mode == 'all' and event.kind == OK_KIND):
            return None
        body = body_for(event, flags)
        sent, waiting = deliver(cfg, body, 'Taxpolis · ' + ('suspicious sign-in' if flags else 'sign-in'))
        return LoginAlert.objects.create(event=event, person=event.profile, email=event.email, kind='sus' if flags else 'info', flags=flags, body=body,
                                         to=[r['name'] for r in cfg.recipients if r.get('on')], status=status_text(sent, waiting))
    except Exception:
        return None


def clean_recipients(data):
    if not isinstance(data, list) or len(data) > MAX_RECIPIENTS:
        raise ValidationError(f'Add at most {MAX_RECIPIENTS} recipients.')
    out = []
    for i, r in enumerate(data):
        name = re.sub(r'\s+', ' ', str((r or {}).get('name') or '')).strip()[:60]
        email = str((r or {}).get('email') or '').strip().lower()[:120]
        phone = str((r or {}).get('phone') or '').strip()[:20]
        if not name:
            raise ValidationError('Every recipient needs a name.')
        if not email and not phone:
            raise ValidationError(f'{name}: add an email or a WhatsApp number.')
        if email and not EMAIL_RE.match(email):
            raise ValidationError(f'{name}: that email address does not look right.')
        if phone and not PHONE_RE.match(phone):
            raise ValidationError(f'{name}: that number does not look right (use digits, spaces and an optional +).')
        out.append({'id': i + 1, 'name': name, 'email': email, 'phone': phone, 'on': bool((r or {}).get('on', True))})
    return out


def row(a):
    return {'id': a.pk, 'at': a.at, 'person': a.person.full_name if a.person else a.email, 'kind': a.kind, 'flags': a.flags, 'to': a.to, 'status': a.status, 'body': a.body}


def settings_json(cfg):
    return {'on': cfg.on, 'mode': cfg.mode, 'rules': {k: bool(cfg.rules.get(k)) for k in KEYS}, 'fail_n': cfg.fail_n, 'recipients': cfg.recipients,
            'rule_list': [{'key': k, 'label': l, 'hint': h} for k, l, h in RULES]}


def recent(limit=4):
    cfg = LoginAlertSettings.get()
    return {'on': cfg.on, 'mode': cfg.mode, 'to': [r['name'] for r in cfg.recipients if r.get('on')], 'rows': [row(a) for a in LoginAlert.objects.select_related('person')[:limit]]}


class LoginAlertsView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        cfg = LoginAlertSettings.get()
        now = timezone.now()
        log = LoginAlert.objects.select_related('person')
        day = log.filter(at__gte=now - timedelta(hours=24))
        return Response({'settings': settings_json(cfg), 'log': [row(a) for a in log[:50]],
                         'kpis': {'day': day.count(), 'day_sus': day.filter(kind='sus').count(), 'week': log.filter(at__gte=now - timedelta(days=7)).count(),
                                  'recipients': sum(1 for r in cfg.recipients if r.get('on'))}})

    def put(self, request):
        d = request.data
        if d.get('mode') not in ('sus', 'all'):
            raise ValidationError('Choose what to send.')
        rules = d.get('rules')
        if not isinstance(rules, dict):
            raise ValidationError('Send the rules.')
        try:
            fail_n = int(d.get('fail_n'))
        except (TypeError, ValueError):
            fail_n = 0
        if fail_n not in (2, 3, 5):
            raise ValidationError('Choose 2, 3 or 5 failed tries.')
        cfg = LoginAlertSettings.get()
        cfg.on, cfg.mode, cfg.fail_n = bool(d.get('on')), d['mode'], fail_n
        cfg.rules = {k: bool(rules.get(k)) for k in KEYS}
        cfg.recipients = clean_recipients(d.get('recipients'))
        cfg.updated_by = request.user
        cfg.save()
        audit.record(request, 'compliance.login_alerts', 'Changed the login alert settings',
                     f'{"on" if cfg.on else "off"} · {cfg.mode} · {sum(1 for r in cfg.recipients if r["on"])} recipients')
        return Response({'settings': settings_json(cfg)})


class TestAlertView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request):
        cfg = LoginAlertSettings.get()
        if not any(r.get('on') for r in cfg.recipients):
            raise ValidationError('Add a recipient and switch them on first.')
        fake = AuthEvent(kind=OK_KIND, email=request.user.email, profile=request.user, ip=audit.client_ip(request), user_agent=request.META.get('HTTP_USER_AGENT', '')[:300], at=timezone.now())
        body = body_for(fake, ['New device'], test=True)
        sent, waiting = deliver(cfg, body, 'Taxpolis · test login alert')
        a = LoginAlert.objects.create(event=None, person=request.user, email=request.user.email, kind='test', flags=[], body=body,
                                      to=[r['name'] for r in cfg.recipients if r.get('on')], status=status_text(sent, waiting))
        audit.record(request, 'compliance.login_alerts.test', 'Sent a test login alert', f'{sent} emailed')
        return Response(row(a), status=201)
