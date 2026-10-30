"""The Communications monitor: everything sent from Taxpolis (and what clients sent back), scanned for risky wording.

It brings together client emails, WhatsApp and SMS, agents' call notes, ticket replies and private team chats. The watch-list rules
are edited here; verdicts are shared with Call and email review (the same email or note has one verdict everywhere).
Reading the private team chats is written to the audit log as an alert, like the Message archive.
"""
import re
from datetime import timedelta

from django.http import Http404
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from chat.models import Message as ChatMessage
from leads.models import LeadEvent
from messaging.models import ClientMessage
from securedata.scan import sensitive_kind
from tickets.models import TicketMessage

from . import scan
from .models import Review, ScanRule
from .permissions import can_manage

WINDOW_DAYS = 60
PER_SOURCE = 150
LABEL = {'email': 'Email', 'whatsapp': 'WhatsApp', 'sms': 'SMS', 'note': 'Call', 'ticket': 'Ticket', 'chat': 'Team chat'}
SCAN_CHANNEL = {'note': 'call', 'ticket': 'email'}  # which scan channel a source counts as (chat-style rules apply to WhatsApp, SMS and chat)


def need_manage(user):
    if not can_manage(user):
        raise PermissionDenied('Only Compliance can open the Communications monitor.')


def found(rule_list, kind, text):
    rules = scan.matches(rule_list, SCAN_CHANNEL.get(kind, kind), text)
    hits = [{'id': r.pk, 'label': r.label, 'sev': r.severity} for r in rules]
    if sensitive_kind(text):
        hits.append({'id': 0, 'label': 'Sensitive data', 'sev': 'High'})
    return hits, [r.pattern for r in rules]


def rows(rule_list):
    since = timezone.now() - timedelta(days=WINDOW_DAYS)
    out = []

    def add(kind, ref, at, direction, by, to, frm, subject, body, go=None, internal=False):
        text = (subject + ' - ' if subject else '') + body
        hits, patterns = found(rule_list, kind, text)
        out.append({'key': f'{kind}:{ref}', 'kind': kind, 'ref': ref, 'ch': LABEL[kind], 'at': at, 'dir': direction, 'by_id': by.pk if by else None, 'by': by.full_name if by else '',
                    'to': to, 'from': frm, 'subject': subject, 'body': body, 'hits': hits, 'patterns': patterns, 'internal': internal, 'go': go})

    for m in ClientMessage.objects.filter(at__gte=since).select_related('lead', 'by').order_by('-at', '-id')[:PER_SOURCE * 3]:
        if m.channel not in ('email', 'whatsapp', 'sms'):
            continue
        out_msg = m.direction == 'out'
        add(m.channel, m.pk, m.at, 'out' if out_msg else 'in', m.by if out_msg else None, m.lead.name if out_msg else 'Taxpolis', None if out_msg else m.lead.name,
            m.subject or '', m.body, go='lead/' + m.lead.lead_id)
    for e in LeadEvent.objects.filter(kind='remark', at__gte=since).select_related('lead', 'by').order_by('-at')[:PER_SOURCE]:
        add('note', e.pk, e.at, 'out', e.by, e.lead.name, None, '', e.text, go='lead/' + e.lead.lead_id)
    for t in TicketMessage.objects.filter(at__gte=since).exclude(kind=TicketMessage.Kind.SYSTEM).select_related('ticket__lead', 'by').order_by('-at', '-id')[:PER_SOURCE]:
        staff = t.kind == TicketMessage.Kind.AGENT
        add('ticket', t.pk, t.at, 'out' if staff else 'in', t.by if staff else None, t.ticket.lead.name if staff else 'Taxpolis', None if staff else t.ticket.lead.name,
            t.ticket.subject, t.text, go='ticket/' + t.ticket.ticket_id)
    for m in ChatMessage.objects.filter(at__gte=since).exclude(by=None).select_related('by', 'channel').prefetch_related('channel__members__profile').order_by('-at', '-id')[:PER_SOURCE]:
        ch = m.channel
        title = ch.name if ch.kind == 'group' else ' & '.join(sorted(x.profile.full_name for x in ch.members.all()))
        add('chat', m.pk, m.at, 'out', m.by, title, None, '', m.text, internal=True)
    reviews = {(r.kind, r.ref): r for r in Review.objects.select_related('by')}
    for i in out:
        r = reviews.get((i['kind'], i['ref']))
        i['review'] = {'status': r.status, 'note': r.note, 'by': r.by.full_name if r.by else None, 'at': r.at} if r else None
        i['state'] = r.status if r else ('open' if i['hits'] else None)
    out.sort(key=lambda i: i['at'], reverse=True)
    return out


def rule_json(r):
    return {'id': r.pk, 'label': r.label, 'pattern': r.pattern, 'severity': r.severity, 'text_only': r.text_only, 'off': r.off}


class CommsView(APIView):
    def get(self, request):
        need_manage(request.user)
        rule_list = scan.rules()
        data = rows(rule_list)
        audit.record(request, 'compliance.archive.chat', 'Opened the Communications monitor (includes private team chats)', result='alert')
        return Response({'items': data, 'rules': [rule_json(r) for r in ScanRule.objects.all()], 'window_days': WINDOW_DAYS, 'channels': list(LABEL.values())})


class CommsVerdictView(APIView):
    def post(self, request, kind, ref):
        need_manage(request.user)
        if kind not in LABEL:
            raise Http404
        exists = {'email': lambda: ClientMessage.objects.filter(pk=ref, channel='email'), 'whatsapp': lambda: ClientMessage.objects.filter(pk=ref, channel='whatsapp'),
                  'sms': lambda: ClientMessage.objects.filter(pk=ref, channel='sms'), 'note': lambda: LeadEvent.objects.filter(pk=ref, kind='remark'),
                  'ticket': lambda: TicketMessage.objects.filter(pk=ref).exclude(kind='sys'), 'chat': lambda: ChatMessage.objects.filter(pk=ref).exclude(by=None)}[kind]().exists()
        if not exists:
            raise Http404
        status, note = request.data.get('status'), str(request.data.get('note', '')).strip()[:300]
        if status not in ('violation', 'clean'):
            return Response({'detail': 'Choose violation or clear.'}, status=http.HTTP_400_BAD_REQUEST)
        Review.objects.update_or_create(kind=kind, ref=ref, defaults={'status': status, 'note': note, 'by': request.user, 'at': timezone.now()})
        audit.record(request, 'compliance.review', ('Recorded a violation' if status == 'violation' else 'Reviewed and cleared') + f' ({LABEL[kind]})', f'{kind}:{ref}',
                     result='alert' if status == 'violation' else 'ok')
        return Response(status=http.HTTP_204_NO_CONTENT)


# ---- the watch list ----

NESTED_QUANTIFIER = re.compile(r'\([^)]*[+*][^)]*\)\s*[+*{]')  # (a+)+ style patterns can make matching extremely slow


def clean_rule(d):
    label, pattern = str(d.get('label', '')).strip(), str(d.get('pattern', '')).strip()
    if not label or len(label) > 80:
        return None, 'Give the rule a name (up to 80 characters).'
    if not pattern or len(pattern) > 200:
        return None, 'Add the words to catch (up to 200 characters).'
    try:
        re.compile(pattern)
    except re.error:
        return None, 'Check the words: the pattern is not valid.'
    if NESTED_QUANTIFIER.search(pattern):
        return None, 'That pattern could make scanning very slow. Simplify it.'
    if d.get('severity', 'High') not in ('High', 'Medium'):
        return None, 'Pick High or Medium.'
    return {'label': label, 'pattern': pattern, 'severity': d.get('severity', 'High'), 'text_only': bool(d.get('text_only'))}, None


class RulesView(APIView):
    def get(self, request):
        need_manage(request.user)
        scan.rules()
        return Response({'rules': [rule_json(r) for r in ScanRule.objects.all()]})

    def post(self, request):
        need_manage(request.user)
        values, error = clean_rule(request.data)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        r = ScanRule.objects.create(**values)
        audit.record(request, 'compliance.rule', 'Added a risk rule', r.label)
        return Response({'rules': [rule_json(x) for x in ScanRule.objects.all()]}, status=http.HTTP_201_CREATED)


class RuleView(APIView):
    def put(self, request, pk):
        need_manage(request.user)
        r = ScanRule.objects.filter(pk=pk).first()
        if not r:
            raise Http404
        if set(request.data) == {'off'}:
            r.off = bool(request.data['off'])
            r.save(update_fields=['off'])
            audit.record(request, 'compliance.rule', 'Turned a risk rule ' + ('off' if r.off else 'on'), r.label)
        else:
            values, error = clean_rule(request.data)
            if error:
                return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
            for k, v in values.items():
                setattr(r, k, v)
            r.save()
            audit.record(request, 'compliance.rule', 'Changed a risk rule', r.label)
        return Response({'rules': [rule_json(x) for x in ScanRule.objects.all()]})

    def delete(self, request, pk):
        need_manage(request.user)
        r = ScanRule.objects.filter(pk=pk).first()
        if not r:
            raise Http404
        label = r.label
        r.delete()
        audit.record(request, 'compliance.rule', 'Deleted a risk rule', label)
        return Response({'rules': [rule_json(x) for x in ScanRule.objects.all()]})
