from django.http import Http404
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .permissions import can_edit_details, can_use_full_details, lead_for


class SaveSerializer(serializers.Serializer):
    ssn = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=20)
    bank_routing = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=20)
    bank_account = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=30)
    bank_name = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=80)
    bank_account_type = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=10)
    pay_method = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=20)
    pay_amount = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=20)
    pay_date = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=10)
    pay_same_account = serializers.BooleanField(required=False)
    pay_bank_name = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=80)
    pay_account_type = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=10)
    pay_routing = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=20)
    pay_account = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=30)


class RevealSerializer(serializers.Serializer):
    field = serializers.CharField(max_length=20)
    reason = serializers.CharField(allow_blank=True, max_length=200)
    member = serializers.IntegerField(required=False, allow_null=True)


def get_lead(request, lead_id):
    lead = lead_for(request.user, lead_id)
    if not lead:
        raise Http404  # we don't say whether it exists
    return lead


class ProtectedDetailsView(APIView):
    """GET: what is on file, masked (last 4 digits only). PUT: save or clear details."""

    def get(self, request, lead_id):
        lead = get_lead(request, lead_id)
        return Response(services.summary(lead, request.user, can_use_full_details(request.user), can_edit_details(request.user)))

    def put(self, request, lead_id):
        lead = get_lead(request, lead_id)
        services.require_full_access(request.user, can_edit_details(request.user), 'add or change SSN or bank details')
        s = SaveSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.save(lead, request.user, request, s.validated_data)
        return Response(services.summary(lead, request.user, can_use_full_details(request.user), True))


class RevealView(APIView):
    """POST {field, reason}: one full value, in plain text. Logged first; never cached."""

    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        services.require_full_access(request.user, can_use_full_details(request.user))
        s = RevealSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        value = services.reveal(lead, s.validated_data['field'], request.user, request, s.validated_data['reason'], s.validated_data.get('member'))
        response = Response({'value': value})
        response['Cache-Control'] = 'no-store'
        return response


class ChequeView(APIView):
    """PUT: the client wants the refund by paper cheque (address, how they asked). DELETE: back to direct deposit."""

    def put(self, request, lead_id):
        from cases.models import Case, CaseEvent
        from accounts.models import Profile, Role
        from work.models import Notification
        lead = get_lead(request, lead_id)
        d = request.data
        _, was = services.set_cheque(lead, request.user, request, d.get('address'), d.get('via'), d.get('note'))
        case = Case.objects.filter(lead=lead).first()
        if case:
            from django.utils import timezone
            CaseEvent.objects.create(case=case, kind='payment', by=request.user, at=timezone.now(),
                                     text=('Paper cheque address updated' if was else f"Client requested refund by paper cheque ({d.get('via')})") + f' · {lead.name}')
        if not was:
            for p in Profile.objects.filter(role__in=[Role.BILLING, Role.SUPPORT, Role.CPA], status=Profile.Status.ACTIVE):
                Notification.objects.create(recipient=p, text=f'{lead.name} wants the refund by paper cheque', lead=lead)
        return Response(services.summary(lead, request.user, can_use_full_details(request.user), can_edit_details(request.user)))

    def delete(self, request, lead_id):
        from cases.models import Case, CaseEvent
        from django.utils import timezone
        lead = get_lead(request, lead_id)
        services.clear_cheque(lead, request.user, request)
        case = Case.objects.filter(lead=lead).first()
        if case:
            CaseEvent.objects.create(case=case, kind='payment', by=request.user, at=timezone.now(), text='Refund switched back to direct deposit · bank details needed' if not services.has_refund_destination(getattr(lead, 'protected', None)) else 'Refund switched back to direct deposit')
        return Response(services.summary(lead, request.user, can_use_full_details(request.user), can_edit_details(request.user)))


class FamilyView(APIView):
    """POST: add the spouse or a dependent. PUT / DELETE on /family/<id>: change or remove one. Needs the "Add or change" switch."""

    def _summary(self, request, lead):
        return Response(services.summary(lead, request.user, can_use_full_details(request.user), can_edit_details(request.user)))

    def post(self, request, lead_id, member_id=None):
        lead = get_lead(request, lead_id)
        services.require_full_access(request.user, can_edit_details(request.user), 'add or change family details')
        services.save_member(lead, request.user, request, request.data, member_id)
        return self._summary(request, lead)

    put = post

    def delete(self, request, lead_id, member_id):
        lead = get_lead(request, lead_id)
        services.require_full_access(request.user, can_edit_details(request.user), 'remove family details')
        services.delete_member(lead, request.user, request, member_id)
        return self._summary(request, lead)
