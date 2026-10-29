from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit
from cases.serializers import CaseDetailSerializer
from cases.views import get_case

from . import services


class BillingAction(APIView):
    """Billing and the Owner act on a case's invoice. Everyone else is refused."""

    after = None  # called with what the action returned, once it has succeeded

    def run(self, request, case_id, action):
        if request.user.role not in (Role.BILLING, Role.OWNER):
            raise PermissionDenied('Only Billing can do this.')
        case = get_case(request, case_id)
        try:
            result = action(case)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, self.audit_action, self.audit_event, case.case_id)
        sent = self.after(result) if self.after else None
        data = CaseDetailSerializer(get_case(request, case_id)).data
        if sent is not None:
            data['email_sent'] = sent
        return Response(data)


class ShareInvoiceView(BillingAction):
    audit_action = 'billing.invoice'
    audit_event = 'Sent the invoice'
    after = staticmethod(lambda inv: services.email_client(inv) if inv.channel.startswith('Email') else None)

    def post(self, request, case_id):
        return self.run(request, case_id, lambda c: services.share_invoice(c, request.data.get('discount'), request.data.get('channel'), request.user))


class RecordPaymentView(BillingAction):
    audit_action = 'billing.payment'
    audit_event = 'Recorded a payment'

    def post(self, request, case_id):
        return self.run(request, case_id, lambda c: services.record_payment(c, request.data.get('amount'), request.data.get('method'), request.user))


class RemindView(BillingAction):
    audit_action = 'billing.remind'
    audit_event = 'Sent a payment reminder'
    after = staticmethod(lambda inv: services.email_client(inv, reminder=True))

    def post(self, request, case_id):
        return self.run(request, case_id, lambda c: services.remind(c, request.user))


class ConfirmPaymentView(BillingAction):
    audit_action = 'billing.confirm'
    audit_event = 'Confirmed payment and assigned the CPA'

    def post(self, request, case_id):
        cpa = Profile.objects.filter(pk=request.data.get('cpa'), role=Role.CPA).first()
        return self.run(request, case_id, lambda c: services.confirm_payment(c, cpa, request.user))
