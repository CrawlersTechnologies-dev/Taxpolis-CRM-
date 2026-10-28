from datetime import timedelta

from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from leads.models import LeadEvent
from messaging.models import ClientMessage

from . import scan
from .models import Review
from .permissions import can_manage

WINDOW_DAYS = 60
LIMIT = 200
KINDS = ('email', 'note')


def hit_fields(rule_list, channel, text):
    found = scan.matches(rule_list, channel, text)
    return {'hits': [r.label for r in found], 'hit_patterns': [r.pattern for r in found]}


def items(rule_list):
    """Staff emails to clients, and the notes agents wrote about their calls (the dialer, with real recordings, comes later)."""
    since = timezone.now() - timedelta(days=WINDOW_DAYS)
    out = []
    for m in ClientMessage.objects.filter(channel='email', direction='out', at__gte=since).select_related('lead', 'by').order_by('-at')[:LIMIT]:
        text = (m.subject + ' - ' if m.subject else '') + m.body
        out.append({'kind': 'email', 'ref': m.pk, 'at': m.at, 'by_id': m.by_id, 'by': m.by.full_name if m.by else 'System', 'lead_id': m.lead.lead_id,
                    'lead': m.lead.name, 'text': text, **hit_fields(rule_list, 'email', text)})
    for e in LeadEvent.objects.filter(kind='remark', at__gte=since).select_related('lead', 'by').order_by('-at')[:LIMIT]:
        out.append({'kind': 'note', 'ref': e.pk, 'at': e.at, 'by_id': e.by_id, 'by': e.by.full_name if e.by else 'System', 'lead_id': e.lead.lead_id,
                    'lead': e.lead.name, 'text': e.text, **hit_fields(rule_list, 'call', e.text)})
    out.sort(key=lambda i: i['at'], reverse=True)
    out = out[:LIMIT]
    reviews = {(r.kind, r.ref): r for r in Review.objects.select_related('by')}
    for i in out:
        r = reviews.get((i['kind'], i['ref']))
        i['review'] = {'status': r.status, 'note': r.note, 'by': r.by.full_name if r.by else None, 'at': r.at} if r else None
        i['state'] = r.status if r else ('open' if i['hits'] else None)
    return out


class ReviewListView(APIView):
    def get(self, request):
        if not can_manage(request.user):
            raise PermissionDenied('Only Compliance can open call and email review.')
        rule_list = scan.rules()
        rows = items(rule_list)
        return Response({
            'items': rows,
            'kpis': {'emails': sum(i['kind'] == 'email' for i in rows), 'notes': sum(i['kind'] == 'note' for i in rows),
                     'open': sum(i['state'] == 'open' for i in rows), 'violations': sum(i['state'] == 'violation' for i in rows)},
            'rules': [r.label for r in rule_list],
            'calls_connected': False,
        })


class VerdictSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=['violation', 'clean'])
    note = serializers.CharField(required=False, allow_blank=True, max_length=300)


class ReviewVerdictView(APIView):
    def post(self, request, kind, ref):
        if not can_manage(request.user):
            raise PermissionDenied('Only Compliance can review.')
        if kind not in KINDS:
            raise Http404
        if kind == 'email':
            exists = ClientMessage.objects.filter(pk=ref, channel='email', direction='out').exists()
        else:
            exists = LeadEvent.objects.filter(pk=ref, kind='remark').exists()
        if not exists:
            raise Http404
        s = VerdictSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        Review.objects.update_or_create(kind=kind, ref=ref, defaults={'status': d['status'], 'note': d.get('note', '').strip(), 'by': request.user, 'at': timezone.now()})
        label = 'Recorded a violation' if d['status'] == 'violation' else 'Reviewed and cleared'
        audit.record(request, 'compliance.review', f'{label} ({kind})', f'{kind}:{ref}', result='alert' if d['status'] == 'violation' else 'ok')
        return Response(status=http.HTTP_204_NO_CONTENT)
