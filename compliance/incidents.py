from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit

from .models import INCIDENT_CATEGORIES, INCIDENT_STATUSES, Incident
from .permissions import can_manage

DONE = ('Resolved', 'Closed')


def row(i):
    return {'id': i.incident_id, 'category': i.category, 'notes': i.notes, 'owner': {'id': i.owner_id, 'name': i.owner.full_name} if i.owner else None,
            'opened_by': i.opened_by.full_name if i.opened_by else None, 'status': i.status, 'at': i.created_at, 'closed_at': i.closed_at}


class CreateSerializer(serializers.Serializer):
    category = serializers.ChoiceField(choices=INCIDENT_CATEGORIES)
    notes = serializers.CharField(allow_blank=True, max_length=2000)
    owner_id = serializers.IntegerField()


class StatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=INCIDENT_STATUSES)


def require(user):
    if not can_manage(user):
        raise PermissionDenied('Only Compliance can work on incidents.')


class IncidentListView(APIView):
    def get(self, request):
        require(request.user)
        owners = Profile.objects.filter(role__in=[Role.OWNER, Role.COMPLIANCE], status='active').order_by('full_name')
        return Response({
            'incidents': [row(i) for i in Incident.objects.select_related('owner', 'opened_by')],
            'owners': [{'id': p.id, 'name': p.full_name} for p in owners],
            'categories': INCIDENT_CATEGORIES, 'statuses': INCIDENT_STATUSES,
        })

    def post(self, request):
        require(request.user)
        s = CreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        owner = Profile.objects.filter(pk=d['owner_id'], role__in=[Role.OWNER, Role.COMPLIANCE], status='active').first()
        if not owner:
            raise serializers.ValidationError('Choose an Owner or Compliance team member to look after it.')
        i = Incident.objects.create(category=d['category'], notes=d['notes'].strip(), owner=owner, opened_by=request.user)
        audit.record(request, 'compliance.incident', 'Logged an incident', f'{i.incident_id} · {i.category}', result='alert')
        return Response(row(i), status=http.HTTP_201_CREATED)


class IncidentStatusView(APIView):
    def post(self, request, incident_id):
        require(request.user)
        i = Incident.objects.filter(incident_id=incident_id.upper()).select_related('owner', 'opened_by').first()
        if not i:
            raise Http404
        s = StatusSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        new = s.validated_data['status']
        if new != i.status:
            old, i.status = i.status, new
            i.closed_at = timezone.now() if new in DONE else None
            i.save(update_fields=['status', 'closed_at'])
            audit.record(request, 'compliance.incident.status', f'Moved an incident from {old} to {new}', i.incident_id)
        return Response(row(i))
