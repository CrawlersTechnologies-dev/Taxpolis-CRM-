"""Admin → Lead IDs: the places leads come from. Each source gives its leads an ID like MT-1000."""
import re

from django.db.models import Count
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from signin.staff import IsOwner

from .models import LeadSource

PREFIX = re.compile(r'^[A-Z]{1,6}$')


def source_json(s):
    return {'id': s.pk, 'name': s.name, 'prefix': s.prefix, 'next_number': s.next_number, 'next_id': f'{s.prefix}-{s.next_number}', 'leads': getattr(s, 'n', 0)}


def clean(data, current=None):
    """The checked name, prefix and next number, or (None, error message)."""
    name, prefix = str(data.get('name', '')).strip(), str(data.get('prefix', '')).strip().upper()
    try:
        raw = data.get('next_number')
        number = 1000 if raw in (None, '') else int(raw)
    except (TypeError, ValueError):
        return None, 'The next number must be a whole number.'
    if not name or len(name) > 80 or not PREFIX.match(prefix):
        return None, 'Enter a name and a prefix of 1 to 6 letters.'
    if number < 1 or number > 99999999:
        return None, 'The next number must be 1 or more.'
    others = LeadSource.objects.exclude(pk=current.pk) if current else LeadSource.objects.all()
    if others.filter(prefix=prefix).exists():
        return None, f'{prefix} is already used by another source.'
    if others.filter(name__iexact=name).exists():
        return None, f'There is already a source called {name}.'
    return (name, prefix, number), None


class LeadSourcesView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response({'sources': [source_json(s) for s in LeadSource.objects.annotate(n=Count('leads'))]})

    def post(self, request):
        values, error = clean(request.data)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        name, prefix, number = values
        s = LeadSource.objects.create(name=name, prefix=prefix, next_number=number, order=LeadSource.objects.count())
        audit.record(request, 'admin.lead_source', 'Added a lead source', f'{name} → {prefix}')
        return Response(source_json(s), status=http.HTTP_201_CREATED)


class LeadSourceView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def put(self, request, pk):
        s = LeadSource.objects.filter(pk=pk).first()
        if not s:
            return Response({'detail': 'Source not found.'}, status=http.HTTP_404_NOT_FOUND)
        values, error = clean(request.data, s)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        s.name, s.prefix, s.next_number = values
        s.save()
        audit.record(request, 'admin.lead_source', 'Changed a lead source', f'{s.name} → {s.prefix}-{s.next_number}')
        s = LeadSource.objects.annotate(n=Count('leads')).get(pk=s.pk)
        return Response(source_json(s))
