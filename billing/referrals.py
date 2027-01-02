"""Referral rewards: a client gives a friend their code; once the friend's payment is confirmed the referrer earns a reward.

Money is only ever *tracked* here (earned, then marked paid by Billing after they pay the person outside the CRM).
"""
from decimal import Decimal

from messaging import mailer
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

from .models import Referral
from .refmodel import TRIGGERS, TYPES, by_referrer, fee_offer, priced, rule, state_of  # noqa: F401

MONEY_ROLES = (Role.BILLING, Role.OWNER)
SETTER_ROLES = (Role.BILLING, Role.OWNER, Role.CALLER)


def _money(v):
    return float(v)


class ReferralsView(APIView):
    """Billing's payouts screen: the rule, the totals, who referred whom."""

    def get(self, request):
        if request.user.role not in MONEY_ROLES:
            raise PermissionDenied('Only Billing can see referral payouts.')
        current = rule()
        fee_offer()
        rows, groups = [], {}
        for rid, refs in by_referrer().items():
            priced_rows = priced(refs, current)
            for r in sorted(refs, key=lambda x: -x.pk):
                p = priced_rows[r.pk]
                case = getattr(r.lead, 'case', None)
                rows.append({'lead_id': r.lead.lead_id, 'name': r.lead.name, 'referrer': r.referrer.lead.name, 'referrer_id': r.referrer.case_id, 'state': p['state'],
                             'status_label': CaseStatus(case.status).label if case else r.lead.get_status_display(), 'amount': _money(p['amount']),
                             'ftype': p['ftype'], 'ftype_label': dict((k, l) for k, l, _ in TYPES)[p['ftype']], 'pos': p['pos'], 'fee_count': p['fee_count']})
            ref = refs[0].referrer
            ok = sum(1 for p in priced_rows.values() if p['state'] in ('earned', 'paid'))
            g = groups[ref.case_id] = {'id': ref.case_id, 'name': ref.lead.name, 'code': ref.ref_code, 'referred': len(refs), 'successful': ok,
                                       'fee_back': ok >= current.fee_back_at, 'pending': 0.0, 'earned': 0.0, 'paid': 0.0,
                                       'payout': str(getattr(ref.lead, 'payout_method', None) or '')}
            for r in refs:
                p = priced_rows[r.pk]
                if p['state'] in ('pending', 'earned', 'paid'):
                    g[p['state']] += _money(p['amount'])
        total = lambda st: sum(x['amount'] for x in rows if x['state'] == st)
        return Response({'rule': rule_json(current), 'totals': {'earned': total('earned'), 'pending': total('pending'), 'paid': total('paid')},
                         'by_referrer': list(groups.values()), 'rows': rows})

    def put(self, request):
        """Billing / Owner change when a referral counts and the default company commission. The rewards themselves are set by the Owner in Referral rules."""
        if request.user.role not in MONEY_ROLES:
            raise PermissionDenied('Only Billing can change the referral rule.')
        current = rule()
        try:
            commission = Decimal(str(request.data.get('commission', current.default_commission)))
        except Exception:
            return Response({'detail': 'Enter the commission as a number.'}, status=http.HTTP_400_BAD_REQUEST)
        trigger = request.data.get('trigger', current.trigger)
        if trigger not in [t[0] for t in TRIGGERS] or not 0 <= commission <= 100:
            return Response({'detail': 'Pick when a referral counts, and a commission between 0 and 100.'}, status=http.HTTP_400_BAD_REQUEST)
        current.default_commission, current.trigger = commission.quantize(Decimal('0.01')), trigger
        current.save()
        audit.record(request, 'billing.referral_rule', f'Referral commission {current.default_commission}%, counts when: {trigger}')
        return Response(rule_json(current))


def rule_json(current):
    return {'commission': _money(current.default_commission), 'trigger': current.trigger, 'fee_back_at': current.fee_back_at,
            'rates': {'student': _money(current.rate_student), 'pro': _money(current.rate_pro), 'biz': _money(current.rate_biz)}, 'friend_off': _money(current.friend_off)}


class PayReferrerView(APIView):
    """Billing has paid this referrer outside the CRM: mark every cash reward they have earned as paid.
    The first referrals (the fee refund) carry no cash; the fee refund itself is marked applied on Admin -> Referral rules."""

    def post(self, request):
        if request.user.role not in MONEY_ROLES:
            raise PermissionDenied('Only Billing can mark rewards paid.')
        current = rule()
        with transaction.atomic():
            referrer = Case.objects.select_related('lead').filter(case_id=str(request.data.get('referrer', '')).upper()).first()
            refs = list(Referral.objects.select_for_update().filter(referrer=referrer).select_related('lead', 'lead__case')) if referrer else []
            priced_rows = priced(refs, current)
            earned = [r for r in refs if priced_rows[r.pk]['state'] == 'earned' and priced_rows[r.pk]['amount'] > 0]
            if not earned:
                return Response({'detail': 'There is no cash reward to pay for this person yet.'}, status=http.HTTP_400_BAD_REQUEST)
            now = timezone.now()
            total = Decimal('0')
            pm = getattr(referrer.lead, 'payout_method', None)
            how = pm.method if pm else 'Paid outside the CRM'
            for r in earned:
                amt = priced_rows[r.pk]['amount']
                r.paid_at, r.paid_amount, r.paid_by, r.paid_method = now, amt, request.user, how
                r.save(update_fields=['paid_at', 'paid_amount', 'paid_by', 'paid_method'])
                total += amt
        audit.record(request, 'billing.referral_paid', f'Marked ${total:,.2f} of referral rewards paid', referrer.case_id)
        try:
            mailer.staff_mail(request.user, 'Your Taxpolis referral reward', f'Hi {referrer.lead.name.split()[0]},\n\nThank you for referring friends to Taxpolis. '
                              f'Your referral reward of ${total:,.2f} has been paid.\n\nTeam Taxpolis', [referrer.lead.email])
            notified = True
        except Exception:  # no mailbox of their own, or it refused: the payout is saved either way
            notified = False
        return Response({'paid': _money(total), 'count': len(earned), 'notified': notified, 'method': how})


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
