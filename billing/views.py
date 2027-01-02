import json
from decimal import Decimal

from django.conf import settings
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit
from cases.models import CaseStatus
from cases.serializers import CaseDetailSerializer
from cases.views import get_case

from portal import control
from portal.data import IsClient, own_cases

from . import services, stripe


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
        sent = self.after(result, request.user) if self.after else None
        data = CaseDetailSerializer(get_case(request, case_id)).data
        if sent is not None:
            data['email_sent'] = sent
        return Response(data)


class ShareInvoiceView(BillingAction):
    audit_action = 'billing.invoice'
    audit_event = 'Sent the invoice'
    after = staticmethod(lambda inv, by: services.email_client(inv, by=by) if inv.channel.startswith('Email') else None)

    def post(self, request, case_id):
        return self.run(request, case_id, lambda c: services.share_invoice(c, request.data.get('discount'), request.data.get('channel'), request.user,
                                                                          request.data.get('pay_link'), request.data.get('referral_discount', True)))


class PayLinkView(BillingAction):
    """Billing or the Owner changes the payment link of an invoice that is waiting for payment."""
    audit_action = 'billing.pay_link'
    audit_event = 'Changed the payment link'

    def post(self, request, case_id):
        return self.run(request, case_id, lambda c: services.set_pay_link(c, request.data.get('pay_link'), request.user))


class RecordPaymentView(BillingAction):
    audit_action = 'billing.payment'
    audit_event = 'Recorded a payment'

    def post(self, request, case_id):
        return self.run(request, case_id, lambda c: services.record_payment(c, request.data.get('amount'), request.data.get('method'), request.user))


class RemindView(BillingAction):
    audit_action = 'billing.remind'
    audit_event = 'Sent a payment reminder'
    after = staticmethod(lambda inv, by: services.email_client(inv, reminder=True, by=by))

    def post(self, request, case_id):
        return self.run(request, case_id, lambda c: services.remind(c, request.user))


class ConfirmPaymentView(BillingAction):
    audit_action = 'billing.confirm'
    audit_event = 'Confirmed payment and assigned the CPA'

    def post(self, request, case_id):
        cpa = Profile.objects.filter(pk=request.data.get('cpa'), role=Role.CPA).first()
        return self.run(request, case_id, lambda c: services.confirm_payment(c, cpa, request.user))


class PayView(APIView):
    """A signed-in client starts a card payment for their own invoice."""

    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def post(self, request):
        case = own_cases(request.user).filter(case_id=str(request.data.get('case', '')).upper()).first()
        invoice = getattr(case, 'invoice', None)
        if not control.section_on('fee') or not invoice or case.status != CaseStatus.INVOICED or invoice.balance <= 0:
            return Response({'detail': 'There is nothing to pay on this case.'}, status=http.HTTP_400_BAD_REQUEST)
        try:
            _, url = stripe.create_checkout(invoice)
        except stripe.StripeError as err:
            return Response({'detail': str(err)}, status=http.HTTP_503_SERVICE_UNAVAILABLE)
        audit.record(request, 'billing.pay_start', 'Client opened the card payment page', case.case_id)
        return Response({'url': url})


class StripeWebhookView(APIView):
    """Stripe's notice that a card payment finished. Open to the internet, so it trusts nothing except a valid signature."""

    authentication_classes = []
    permission_classes = []

    def post(self, request):
        if not stripe.verify_signature(request.body, request.META.get('HTTP_STRIPE_SIGNATURE', ''), settings.STRIPE_WEBHOOK_SECRET):
            return Response(status=http.HTTP_400_BAD_REQUEST)
        try:
            event = json.loads(request.body)
            kind, session = event['type'], event['data']['object']
        except (ValueError, KeyError, TypeError):
            return Response(status=http.HTTP_400_BAD_REQUEST)
        if kind in ('checkout.session.completed', 'checkout.session.async_payment_succeeded') and session.get('payment_status') == 'paid':
            number = (session.get('metadata') or {}).get('invoice') or session.get('client_reference_id') or ''
            amount = Decimal(int(session.get('amount_total') or 0)) / 100
            outcome = services.record_card_payment(number, amount, session.get('id', ''))
            audit.record(request, 'billing.card_payment', f'Card payment from Stripe: {outcome}', number, result='ok' if outcome in ('recorded', 'already recorded') else 'alert',
                         label='Stripe')
        return Response(status=http.HTTP_200_OK)


class FeeChangeView(APIView):
    """Billing (or the Owner) changes the estimation fee, inside the CPA's range, with a reason."""

    def post(self, request, case_id):
        if request.user.role not in (Role.BILLING, Role.OWNER):
            raise PermissionDenied('Only Billing can change the fee.')
        case = get_case(request, case_id)
        old = getattr(getattr(case, 'quote', None), 'total_amount', None)
        try:
            services.change_fee(case, request.data.get('fee'), request.data.get('reason'), request.user)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'billing.fee_change', 'Changed the estimation fee', f'{case.case_id} · ${old} to ${request.data.get("fee")}')
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class ClientCopyView(APIView):
    """Billing words the fee lines the client sees. POST saves, DELETE goes back to the CPA's version."""

    def _case(self, request, case_id):
        if request.user.role not in (Role.BILLING, Role.OWNER):
            raise PermissionDenied('Only Billing can edit what the client sees.')
        return get_case(request, case_id)

    def post(self, request, case_id):
        case = self._case(request, case_id)
        d = request.data
        try:
            services.edit_client_copy(case, d.get('lines'), d.get('note'), d.get('from_refund'), request.user)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'billing.client_copy', 'Edited the fee the client sees', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)

    def delete(self, request, case_id):
        case = self._case(request, case_id)
        try:
            services.reset_client_copy(case, request.user)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'billing.client_copy', 'Went back to the CPA version of the fee', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)
