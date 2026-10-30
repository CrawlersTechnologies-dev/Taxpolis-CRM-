"""Admin → CPA firms: each firm has its own file number series, and the CPAs who belong to it. Owner only."""
import re

from django.db import transaction
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit
from signin.staff import IsOwner

from .models import Case, CaseStatus, CpaFirm, CpaFirmMember
from .services import next_file_no

PREFIX = re.compile(r'^[A-Z]{1,4}$')


def cpa_people():
    return Profile.objects.filter(role=Role.CPA).exclude(status=Profile.Status.DEACTIVATED).order_by('full_name')


def snapshot():
    firms = list(CpaFirm.objects.all())
    member_of = {m.profile_id: m.firm_id for m in CpaFirmMember.objects.all()}
    active = {f.pk: Case.objects.filter(file_no__startswith=f.prefix + '-').exclude(status=CaseStatus.CLOSED).count() for f in firms}
    return {
        'firms': [{'id': f.pk, 'name': f.name, 'prefix': f.prefix, 'next_number': f.next_number, 'next_file_no': next_file_no(f), 'default': f.is_default,
                   'cpas': [{'id': p.pk, 'name': p.full_name} for p in cpa_people() if member_of.get(p.pk) == f.pk], 'active': active[f.pk]} for f in firms],
        'cpas': [{'id': p.pk, 'name': p.full_name, 'firm': member_of.get(p.pk)} for p in cpa_people()],
    }


def clean(data, current=None):
    name, prefix = str(data.get('name', '')).strip(), str(data.get('prefix', '')).strip().upper()
    raw = data.get('next_number')
    try:
        number = 1 if raw in (None, '') else int(raw)
    except (TypeError, ValueError):
        return None, 'The next file number must be a whole number.'
    if not name or len(name) > 80 or not PREFIX.match(prefix):
        return None, 'Enter a firm name and a prefix of 1 to 4 letters.'
    if not 1 <= number <= 9999999:
        return None, 'The next file number must be 1 or more.'
    others = CpaFirm.objects.exclude(pk=current.pk) if current else CpaFirm.objects.all()
    if others.filter(prefix=prefix).exists():
        return None, f'{prefix} is already used by another firm.'
    if others.filter(name__iexact=name).exists():
        return None, f'There is already a firm called {name}.'
    members = data.get('cpas', [])
    valid = set(cpa_people().values_list('pk', flat=True))
    if not isinstance(members, list) or any(m not in valid for m in members):
        return None, 'Pick CPAs from the list.'
    return (name, prefix, number, set(members)), None


def set_members(firm, members):
    """Exactly these CPAs belong to this firm; a CPA ticked here leaves any other firm."""
    CpaFirmMember.objects.filter(firm=firm).exclude(profile_id__in=members).delete()
    for pk in members:
        CpaFirmMember.objects.update_or_create(profile_id=pk, defaults={'firm': firm})


class FirmsView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response(snapshot())

    @transaction.atomic
    def post(self, request):
        values, error = clean(request.data)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        name, prefix, number, members = values
        firm = CpaFirm.objects.create(name=name, prefix=prefix, next_number=number, is_default=not CpaFirm.objects.exists())
        set_members(firm, members)
        audit.record(request, 'admin.cpa_firm', 'Added a CPA firm', f'{name} · {prefix}')
        return Response(snapshot(), status=http.HTTP_201_CREATED)


class FirmView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    @transaction.atomic
    def put(self, request, pk):
        firm = CpaFirm.objects.select_for_update().filter(pk=pk).first()
        if not firm:
            return Response({'detail': 'Firm not found.'}, status=http.HTTP_404_NOT_FOUND)
        values, error = clean(request.data, firm)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        firm.name, firm.prefix, firm.next_number, members = values
        firm.save()
        set_members(firm, members)
        audit.record(request, 'admin.cpa_firm', 'Changed a CPA firm', f'{firm.name} · {firm.prefix}')
        return Response(snapshot())


class DefaultFirmView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    @transaction.atomic
    def post(self, request, pk):
        firm = CpaFirm.objects.filter(pk=pk).first()
        if not firm:
            return Response({'detail': 'Firm not found.'}, status=http.HTTP_404_NOT_FOUND)
        CpaFirm.objects.update(is_default=False)
        CpaFirm.objects.filter(pk=pk).update(is_default=True)
        audit.record(request, 'admin.cpa_firm', 'Made a CPA firm the default', firm.name)
        return Response(snapshot())
