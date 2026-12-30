"""Add a referred friend: a client gave a friend's details by phone, WhatsApp or email. The friend becomes a lead from the
Referral source and is credited to that client (a Referral row), so the reward rules apply when the friend pays."""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts import phones
from accounts.models import Role
from accounts.roleperms import has
from audit import core as audit
from billing.models import Referral
from cases.models import Case
from work.models import Notification

from . import services
from .models import LeadEvent, LeadSource
from .serializers import LeadWriteSerializer

VIA = ['Phone call', 'WhatsApp', 'Email', 'In person']


def allowed(profile):
    return profile.role == Role.OWNER or (profile.role in (Role.CALLER, Role.BILLING, Role.SUPPORT) and has(profile, 'lead.refAdd'))


class ReferrersView(APIView):
    """Clients to pick as the referrer: search by name, case ID, file number, referral code or email. Only name, code and a masked number go out."""

    def get(self, request):
        if not allowed(request.user):
            raise PermissionDenied('Your role can’t add referred friends.')
        q = request.query_params.get('q', '').strip()
        if len(q) < 2:
            return Response({'results': []})
        found = Case.objects.select_related('lead').filter(
            Q(lead__name__icontains=q) | Q(case_id__icontains=q) | Q(file_no__icontains=q) | Q(ref_code__iexact=q) | Q(lead__email__icontains=q)).order_by('lead__name')[:15]
        return Response({'results': [{'case_id': c.case_id, 'name': c.lead.name, 'code': c.ref_code, 'file_no': c.file_no, 'phone': phones.shown(c.lead.phone)} for c in found]})


class ReferredLeadView(APIView):
    def post(self, request):
        if not allowed(request.user):
            raise PermissionDenied('Your role can’t add referred friends. The Owner can switch this on in Roles & permissions.')
        d = request.data
        referrer = Case.objects.select_related('lead', 'agent').filter(case_id=str(d.get('referrer') or '').upper()).first()
        if not referrer:
            return Response({'detail': 'Choose the client who referred them.'}, status=http.HTTP_400_BAD_REQUEST)
        via = d.get('via') if d.get('via') in VIA else None
        if not via:
            return Response({'detail': 'Say how you got their details.'}, status=http.HTTP_400_BAD_REQUEST)
        s = LeadWriteSerializer(data={**{k: d.get(k) for k in ('name', 'phone', 'email', 'alt_phone', 'alt_email', 'visa', 'state') if d.get(k) not in (None, '')},
                                      'source': 'REF', 'notes': (str(d.get('notes') or '').strip() + f' (referred by {referrer.lead.name}, received by {via.lower()})').strip()})
        s.is_valid(raise_exception=True)
        data = dict(s.validated_data)
        # An agent keeps the friend. Billing and Support leave it with the referrer's agent, or unassigned for the Owner to assign.
        data['owner'] = request.user if request.user.role == Role.CALLER else referrer.agent
        if referrer.lead.pk and (data.get('phone') and services.phone_key(data['phone']) == referrer.lead.phone_key):
            return Response({'detail': 'That is the client’s own number. Enter the friend’s number.'}, status=http.HTTP_400_BAD_REQUEST)
        try:
            with transaction.atomic():
                lead = services.create_lead(request.user, data)
                approver = request.user.role in (Role.OWNER, Role.COMPLIANCE)  # their own additions need no second look
                Referral.objects.create(lead=lead, referrer=referrer, added_by=request.user, via=via,
                                        approved_at=timezone.now() if approver else None, approved_by=request.user if approver else None)
                LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.CREATED, by=request.user,
                                         text=f'Referred by {referrer.lead.name} · added by {request.user.full_name} ({via})')
        except services.DuplicateLead as err:
            return Response({'detail': f'Duplicate of {err.existing.lead_id} ({err.existing.name}). Leads are matched by phone and email.',
                             'duplicate_of': err.existing.lead_id}, status=http.HTTP_409_CONFLICT)
        from accounts.models import Profile
        if request.user.role not in (Role.OWNER, Role.COMPLIANCE):  # waiting for approval before anyone calls
            for o in Profile.objects.filter(role__in=(Role.OWNER, Role.COMPLIANCE), status=Profile.Status.ACTIVE):
                Notification.objects.create(recipient=o, text=f'Referred friend to approve: {lead.name} (from {referrer.lead.name}, added by {request.user.full_name})'
                                            + ('' if lead.owner_id else ' · needs an agent'), lead=lead)
        elif not lead.owner_id:
            for o in Profile.objects.filter(role=Role.OWNER, status=Profile.Status.ACTIVE):
                Notification.objects.create(recipient=o, text=f'New referred friend: {lead.name} (from {referrer.lead.name}) · needs an agent', lead=lead)
        audit.record(request, 'lead.referred_add', f'Added a referred friend (from {referrer.lead.name}, {via})', f'{lead.lead_id} · {lead.name}')
        return Response({'lead_id': lead.lead_id, 'name': lead.name, 'owner': lead.owner.full_name if lead.owner else None}, status=http.HTTP_201_CREATED)
