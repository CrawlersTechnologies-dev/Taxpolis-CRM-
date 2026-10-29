"""Referral rewards: a client gives a friend their code; once the friend's payment is confirmed the referrer earns a reward.

Money is only ever *tracked* here (earned, then marked paid by Billing after they pay the person outside the CRM).
"""
from decimal import Decimal

from django.core.mail import send_mail
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from cases.models import Case, CaseStatus
from leads.views import get_lead

from .models import Referral, ReferralRule

CONFIRMED = {CaseStatus.IN_PROGRESS, CaseStatus.ESIGN, CaseStatus.VERIFIED, CaseStatus.FILED, CaseStatus.CLOSED}
NOT_ELIGIBLE = {'not_interested', 'dnc', 'wrong'}
MONEY_ROLES = (Role.BILLING, Role.OWNER)
SETTER_ROLES = (Role.BILLING, Role.OWNER, Role.CALLER)


def rule():
    return ReferralRule.objects.get_or_create(pk=1)[0]


def state_of(r):
    if r.paid_at:
        return 'paid'
    case = getattr(r.lead, 'case', None)
    if case and case.status in CONFIRMED:
        return 'earned'
    return 'not_eligible' if r.lead.status in NOT_ELIGIBLE else 'pending'


def reward(r, current):
    return r.paid_amount if r.paid_at else current.amount


def _money(v):
    return float(v)


class ReferralsView(APIView):
    """Billing's payouts screen: the rule, the totals, who referred whom."""

    def get(self, request):
        if request.user.role not in MONEY_ROLES:
            raise PermissionDenied('Only Billing can see referral payouts.')
        current = rule()
        refs = list(Referral.objects.select_related('lead', 'lead__case', 'referrer', 'referrer__lead').order_by('-created_at'))
        rows, groups = [], {}
        for r in refs:
            st = state_of(r)
            case = getattr(r.lead, 'case', None)
            row = {'lead_id': r.lead.lead_id, 'name': r.lead.name, 'referrer': r.referrer.lead.name, 'referrer_id': r.referrer.case_id, 'state': st,
                   'status_label': CaseStatus(case.status).label if case else r.lead.get_status_display(), 'amount': _money(reward(r, current))}
            rows.append(row)
            g = groups.setdefault(r.referrer.case_id, {'id': r.referrer.case_id, 'name': r.referrer.lead.name, 'code': r.referrer.ref_code,
                                                       'referred': 0, 'successful': 0, 'pending': 0.0, 'earned': 0.0, 'paid': 0.0})
            g['referred'] += 1
            if st in ('earned', 'paid'):
                g['successful'] += 1
            if st in ('pending', 'earned', 'paid'):
                g[st] += row['amount']
        total = lambda st: sum(x['amount'] for x in rows if x['state'] == st)
        return Response({'rule': {'amount': _money(current.amount), 'commission': _money(current.default_commission)},
                         'totals': {'earned': total('earned'), 'pending': total('pending'), 'paid': total('paid')},
                         'by_referrer': list(groups.values()), 'rows': rows})

    def put(self, request):
        """Billing / Owner change the reward amount and the default company commission."""
        if request.user.role not in MONEY_ROLES:
            raise PermissionDenied('Only Billing can change the referral rule.')
        try:
            amount, commission = Decimal(str(request.data.get('amount'))), Decimal(str(request.data.get('commission', 10)))
        except Exception:
            return Response({'detail': 'Enter the reward as a number.'}, status=http.HTTP_400_BAD_REQUEST)
        if not (0 <= amount <= 100000 and 0 <= commission <= 100):
            return Response({'detail': 'The reward must be 0 or more and the commission between 0 and 100.'}, status=http.HTTP_400_BAD_REQUEST)
        current = rule()
        current.amount, current.default_commission = amount.quantize(Decimal('0.01')), commission.quantize(Decimal('0.01'))
        current.save()
        audit.record(request, 'billing.referral_rule', f'Referral reward set to ${current.amount}')
        return Response({'amount': _money(current.amount), 'commission': _money(current.default_commission)})


class PayReferrerView(APIView):
    """Billing has paid this referrer outside the CRM: mark every reward they have earned as paid."""

    def post(self, request):
        if request.user.role not in MONEY_ROLES:
            raise PermissionDenied('Only Billing can mark rewards paid.')
        current = rule()
        with transaction.atomic():
            referrer = Case.objects.select_related('lead').filter(case_id=str(request.data.get('referrer', '')).upper()).first()
            earned = [r for r in Referral.objects.select_for_update().filter(referrer=referrer).select_related('lead', 'lead__case') if state_of(r) == 'earned'] if referrer else []
            if not earned:
                return Response({'detail': 'There is nothing earned to pay for this person.'}, status=http.HTTP_400_BAD_REQUEST)
            now = timezone.now()
            for r in earned:
                r.paid_at, r.paid_amount, r.paid_by = now, current.amount, request.user
                r.save(update_fields=['paid_at', 'paid_amount', 'paid_by'])
        total = current.amount * len(earned)
        audit.record(request, 'billing.referral_paid', f'Marked ${total:,.2f} of referral rewards paid', referrer.case_id)
        try:
            send_mail('Your Taxpolis referral reward', f'Hi {referrer.lead.name.split()[0]},\n\nThank you for referring friends to Taxpolis. '
                      f'Your referral reward of ${total:,.2f} has been paid.\n\nTeam Taxpolis', settings.DEFAULT_FROM_EMAIL, [referrer.lead.email], fail_silently=False)
            notified = True
        except Exception:
            notified = False
        return Response({'paid': _money(total), 'count': len(earned), 'notified': notified})


class LeadReferralView(APIView):
    """Who referred this lead. Set by the agent (their own lead), Billing or the Owner using the referrer's code."""

    def get(self, request, lead_id):
        lead = get_lead(request, lead_id)
        r = Referral.objects.select_related('referrer__lead').filter(lead=lead).first()
        return Response({'referrer': {'name': r.referrer.lead.name, 'code': r.referrer.ref_code, 'paid': bool(r.paid_at)} if r else None,
                         'can_set': request.user.role in SETTER_ROLES and not (r and r.paid_at)})

    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        if request.user.role not in SETTER_ROLES:
            raise PermissionDenied('Your role can’t do this.')
        code = str(request.data.get('code', '')).strip()
        referrer = Case.objects.select_related('lead').filter(ref_code__iexact=code).first() if code else None
        if not referrer:
            return Response({'detail': 'No client has that referral code.'}, status=http.HTTP_400_BAD_REQUEST)
        if referrer.lead_id == lead.pk:
            return Response({'detail': 'A client cannot refer themselves.'}, status=http.HTTP_400_BAD_REQUEST)
        existing = Referral.objects.filter(lead=lead).first()
        if existing and existing.paid_at:
            return Response({'detail': 'The reward for this referral was already paid.'}, status=http.HTTP_400_BAD_REQUEST)
        Referral.objects.update_or_create(lead=lead, defaults={'referrer': referrer, 'added_by': request.user})
        audit.record(request, 'billing.referral_set', f'Recorded {referrer.lead.name} as the referrer', f'{lead.lead_id} · {lead.name}')
        return self.get(request, lead_id)
