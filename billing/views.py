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

    def run(self, request, case_id, action):
        if request.user.role not in (Role.BILLING, Role.OWNER):
            raise PermissionDenied('Only Billing can do this.')
        case = get_case(request, case_id)
        try:
            action(case)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, self.audit_action, self.audit_event, case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class ShareInvoiceView(BillingAction):
    audit_action = 'billing.invoice'
    audit_event = 'Sent the invoice'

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

    def post(self, request, case_id):
        return self.run(request, case_id, lambda c: services.remind(c, request.user))


class ConfirmPaymentView(BillingAction):
    audit_action = 'billing.confirm'
    audit_event = 'Confirmed payment and assigned the CPA'

    def post(self, request, case_id):
        cpa = Profile.objects.filter(pk=request.data.get('cpa'), role=Role.CPA).first()
        return self.run(request, case_id, lambda c: services.confirm_payment(c, cpa, request.user))
