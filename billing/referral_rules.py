"""Admin -> Referral rules: the client's reward model. The first N paid referrals earn the client their fee back (no cash); after that every
friend earns cash by friend type. The referred friend gets a fixed amount off their first invoice. Billing marks the fee refund as applied."""
from datetime import date
from decimal import Decimal, InvalidOperation

from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from cases.models import Case
from signin.staff import IsOwner

from .models import ReferralGrant
from .refmodel import TRIGGERS, TYPES, by_referrer, fee_offer, priced, rule


def live(current, today=None):
    today = today or timezone.localdate()
    return (not current.starts or current.starts <= today) and (not current.ends or today <= current.ends)


def snapshot():
    current = rule()
    offer = fee_offer()
    on_program = live(current)
    applied = {g.referrer_id: g for g in ReferralGrant.objects.filter(offer=offer).select_related('applied_by')}
    grants = []
    for rid, refs in by_referrer().items():
        ok = sum(1 for p in priced(refs, current).values() if p['state'] in ('earned', 'paid'))
        g = applied.get(rid)
        if (on_program and ok >= current.fee_back_at) or g:  # a refund already applied stays listed even if the programme later ends
            ref = refs[0].referrer
            grants.append({'referrer': ref.lead.name, 'referrer_id': ref.case_id, 'offer_id': offer.pk, 'label': 'Your Taxpolis fee refunded', 'n': current.fee_back_at, 'count': ok,
                           'applied': bool(g), 'applied_by': g.applied_by.full_name if g and g.applied_by else ''})
    return {
        'program': {'headline': current.headline, 'sub': current.sub, 'starts': current.starts, 'ends': current.ends, 'friend_off': float(current.friend_off), 'live': on_program},
        'model': {'fee_back_at': current.fee_back_at, 'rates': {'student': float(current.rate_student), 'pro': float(current.rate_pro), 'biz': float(current.rate_biz)},
                  'trigger': current.trigger, 'commission': float(current.default_commission)},
        'types': [{'key': k, 'label': l, 'desc': d} for k, l, d in TYPES],
        'triggers': [{'key': k, 'label': l} for k, l in TRIGGERS],
        'grants': grants,
    }


class ReferralRulesView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response(snapshot())


class ModelView(APIView):
    """Change the reward model: after how many paid referrals the fee is refunded, the cash rates by friend type, and when a friend counts."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def put(self, request):
        d = request.data
        try:
            n = int(d.get('fee_back_at'))
            rates = {k: Decimal(str((d.get('rates') or {}).get(k))) for k, _, _ in TYPES}
        except (TypeError, ValueError, InvalidOperation):
            return Response({'detail': 'Enter the number of referrals and the three rewards as numbers.'}, status=http.HTTP_400_BAD_REQUEST)
        trigger = d.get('trigger', rule().trigger)
        if not 1 <= n <= 100:
            return Response({'detail': 'The fee refund must come after between 1 and 100 referrals.'}, status=http.HTTP_400_BAD_REQUEST)
        if any(not 0 <= v <= 100000 for v in rates.values()):
            return Response({'detail': 'Each reward must be between $0 and $100,000.'}, status=http.HTTP_400_BAD_REQUEST)
        if trigger not in [t[0] for t in TRIGGERS]:
            return Response({'detail': 'Pick when a friend counts.'}, status=http.HTTP_400_BAD_REQUEST)
        current = rule()
        current.fee_back_at, current.trigger = n, trigger
        current.rate_student, current.rate_pro, current.rate_biz = (rates['student'].quantize(Decimal('0.01')), rates['pro'].quantize(Decimal('0.01')), rates['biz'].quantize(Decimal('0.01')))
        current.save()
        fee_offer()
        audit.record(request, 'admin.referral_rules', 'Changed the referral rewards', f'fee back at {n} · ${rates["student"]}/${rates["pro"]}/${rates["biz"]}')
        return Response(snapshot())


class ProgramView(APIView):
    """The headline and dates of the offer shown to clients, and what a referred friend gets."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def put(self, request):
        d = request.data
        headline, sub = str(d.get('headline', '')).strip(), str(d.get('sub', '')).strip()
        try:
            starts = date.fromisoformat(d['starts']) if d.get('starts') else None
            ends = date.fromisoformat(d['ends']) if d.get('ends') else None
            friend_off = Decimal(str(d.get('friend_off') or 0))
        except (ValueError, InvalidOperation):
            return Response({'detail': 'Enter valid dates and a number for the friend discount.'}, status=http.HTTP_400_BAD_REQUEST)
        if not headline or len(headline) > 120 or len(sub) > 200:
            return Response({'detail': 'Add a headline (up to 120 characters) and keep the line under it short.'}, status=http.HTTP_400_BAD_REQUEST)
        if starts and ends and ends < starts:
            return Response({'detail': 'The end date must be after the start date.'}, status=http.HTTP_400_BAD_REQUEST)
        if not 0 <= friend_off <= 10000:
            return Response({'detail': 'The friend discount must be 0 or more.'}, status=http.HTTP_400_BAD_REQUEST)
        current = rule()
        current.headline, current.sub, current.starts, current.ends, current.friend_off = headline, sub, starts, ends, friend_off.quantize(Decimal('0.01'))
        current.save()
        audit.record(request, 'admin.referral_rules', 'Changed the referral offer headline', headline)
        return Response(snapshot())


class ApplyGrantView(APIView):
    """Billing (or the Owner) marks the fee refund as given to the client."""

    def post(self, request):
        from accounts.models import Role
        if request.user.role not in (Role.OWNER, Role.BILLING):
            return Response({'detail': 'Only Billing can apply a reward.'}, status=http.HTTP_403_FORBIDDEN)
        grant = next((g for g in snapshot()['grants'] if g['referrer_id'] == str(request.data.get('referrer', '')).upper()), None)
        if not grant:
            return Response({'detail': 'This client has not reached the fee refund yet.'}, status=http.HTTP_400_BAD_REQUEST)
        if grant['applied']:
            return Response({'detail': 'This reward was already applied.'}, status=http.HTTP_400_BAD_REQUEST)
        case = Case.objects.get(case_id=grant['referrer_id'])
        ReferralGrant.objects.create(referrer=case, offer_id=grant['offer_id'], applied_by=request.user)
        audit.record(request, 'billing.referral_grant', f'Refunded the fee: {grant["label"]}', f'{case.case_id} · {case.lead.name}')
        return Response(snapshot())
