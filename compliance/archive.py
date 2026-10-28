from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from chat.models import Message as ChatMessage
from messaging.models import ClientMessage
from securedata.scan import sensitive_kind

from . import scan
from .permissions import can_manage

LIMIT = 100
SCOPES = ('all', 'client', 'chat')
CHANNEL_LABEL = {'email': 'Email', 'whatsapp': 'WhatsApp', 'sms': 'SMS'}


def alerts(rule_list, channel, text):
    found = scan.matches(rule_list, channel, text)
    out = [r.label for r in found]
    if sensitive_kind(text):
        out.append('Sensitive data')
    return out, [r.pattern for r in found]


def client_rows(q, rule_list):
    qs = ClientMessage.objects.select_related('lead', 'by').order_by('-at', '-id')
    if q:
        qs = qs.filter(body__icontains=q) | qs.filter(subject__icontains=q) | qs.filter(lead__name__icontains=q)
        qs = qs.order_by('-at', '-id')
    for m in qs[:LIMIT]:
        text = (m.subject + ' - ' if m.subject else '') + m.body
        flags, patterns = alerts(rule_list, m.channel, text)
        yield {'source': 'client', 'key': f'c{m.pk}', 'channel': CHANNEL_LABEL.get(m.channel, m.channel), 'at': m.at,
               'who': (m.by.full_name if m.by else 'System') if m.direction == 'out' else m.lead.name,
               'client': m.lead.name, 'text': text, 'alerts': flags, 'patterns': patterns}


def chat_rows(q, rule_list):
    qs = ChatMessage.objects.select_related('by', 'channel').prefetch_related('channel__members__profile').order_by('-at', '-id')
    if q:
        qs = qs.filter(text__icontains=q)
    for m in qs[:LIMIT]:
        ch = m.channel
        title = ch.name if ch.kind == 'group' else ' & '.join(sorted(x.profile.full_name for x in ch.members.all()))
        flags, patterns = alerts(rule_list, 'chat', m.text)
        yield {'source': 'chat', 'key': f't{m.pk}', 'channel': 'Team chat', 'at': m.at, 'who': m.by.full_name if m.by else 'System',
               'client': title, 'text': m.text, 'alerts': flags, 'patterns': patterns}


class ArchiveView(APIView):
    """Every client message and every team chat, searchable and read-only. Looking at the team chats is written to the audit log."""

    def get(self, request):
        if not can_manage(request.user):
            raise PermissionDenied('Only Compliance can open the message archive.')
        q = request.query_params.get('q', '').strip()[:100]
        scope = request.query_params.get('scope', 'all')
        if scope not in SCOPES:
            scope = 'all'
        rule_list = scan.rules()
        rows = []
        if scope in ('all', 'client'):
            rows += list(client_rows(q, rule_list))
        if scope in ('all', 'chat'):
            rows += list(chat_rows(q, rule_list))
            audit.record(request, 'compliance.archive.chat', 'Opened the private team chat archive', f'search {"used" if q else "not used"}', result='alert')
        rows.sort(key=lambda r: r['at'], reverse=True)
        return Response({'items': rows[:LIMIT], 'limit': LIMIT, 'searched': bool(q)})
