from datetime import timedelta

from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit

from .models import CATEGORIES, Warning
from .permissions import can_manage

REPEAT_LIMIT = 3  # this many warnings in 90 days alerts the Owner and HR


def count_90(person, now=None):
    now = now or timezone.now()
    return Warning.objects.filter(person=person, created_at__gte=now - timedelta(days=90)).exclude(severity='Notice').count()


def row(w, counts):
    return {
        'id': w.warning_id, 'person': {'id': w.person_id, 'name': w.person.full_name, 'role': w.person.role},
        'severity': w.severity, 'category': w.category, 'reason': w.reason, 'by': w.issued_by.full_name if w.issued_by else None,
        'at': w.created_at, 'acknowledged_at': w.acknowledged_at, 'reply': w.reply, 'in_90_days': counts.get(w.person_id, 0),
    }


class IssueSerializer(serializers.Serializer):
    person_id = serializers.IntegerField()
    severity = serializers.ChoiceField(choices=Warning.Severity.values)
    category = serializers.ChoiceField(choices=CATEGORIES)
    reason = serializers.CharField(min_length=8, max_length=2000, error_messages={'min_length': 'Write what happened and what you expect.'})


class AckSerializer(serializers.Serializer):
    reply = serializers.CharField(required=False, allow_blank=True, max_length=1000)


class WarningListView(APIView):
    def get(self, request):
        if not can_manage(request.user):
            raise PermissionDenied('Only Compliance can see all warnings.')
        now = timezone.now()
        rows = list(Warning.objects.select_related('person', 'issued_by'))
        counts = {}
        for w in rows:
            if w.severity != 'Notice' and w.created_at >= now - timedelta(days=90):
                counts[w.person_id] = counts.get(w.person_id, 0) + 1
        staff = Profile.objects.exclude(role__in=[Role.CLIENT, Role.OWNER]).filter(status='active').order_by('full_name')
        return Response({
            'warnings': [row(w, counts) for w in rows],
            'staff': [{'id': p.id, 'name': p.full_name, 'role': p.role} for p in staff],
            'categories': CATEGORIES,
        })

    def post(self, request):
        if not can_manage(request.user):
            raise PermissionDenied('Only Compliance can issue warnings.')
        s = IssueSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        person = Profile.objects.filter(pk=d['person_id']).exclude(role=Role.CLIENT).first()
        if not person or person.pk == request.user.pk:
            raise Http404
        w = Warning.objects.create(person=person, severity=d['severity'], category=d['category'], reason=d['reason'].strip(), issued_by=request.user)
        n = count_90(person)
        repeated = d['severity'] != 'Notice' and n >= REPEAT_LIMIT
        kind = d['severity'].lower()
        audit.record(request, 'compliance.warning', f'Issued a {kind}', f"{w.warning_id} · {person.full_name} · {d['category']}", result='alert')
        if repeated:
            audit.record(request, 'compliance.warning.repeat', f'{REPEAT_LIMIT} warnings in 90 days: Owner and HR to be told',
                         f'{person.full_name} · {n} in 90 days', result='alert')
        return Response({'id': w.warning_id, 'in_90_days': n, 'alerted': repeated}, status=http.HTTP_201_CREATED)


class MyWarningsView(APIView):
    """What the signed-in person has been sent: shown as banners on their home page."""

    def get(self, request):
        mine = Warning.objects.filter(person=request.user, acknowledged_at__isnull=True).select_related('issued_by')
        return Response([{'id': w.warning_id, 'severity': w.severity, 'category': w.category, 'reason': w.reason,
                          'by': w.issued_by.full_name if w.issued_by else None, 'at': w.created_at} for w in mine])


class AcknowledgeView(APIView):
    def post(self, request, warning_id):
        w = Warning.objects.filter(warning_id=warning_id.upper(), person=request.user).first()
        if not w:
            raise Http404
        if not w.acknowledged_at:
            s = AckSerializer(data=request.data)
            s.is_valid(raise_exception=True)
            w.acknowledged_at = timezone.now()
            w.reply = s.validated_data.get('reply', '').strip()
            w.save(update_fields=['acknowledged_at', 'reply'])
            audit.record(request, 'compliance.ack', f'Acknowledged a {w.severity.lower()}', w.warning_id)
        return Response(status=http.HTTP_204_NO_CONTENT)
