"""Admin → Referral rules: the reward rule, the offer shown to clients, and milestone offers ("refer 5 friends, file for free").

Everything here is tracking: Billing applies a milestone by hand (a discount in the invoice, or a payment outside the CRM) and marks it applied.
"""
from datetime import date
from decimal import Decimal, InvalidOperation

from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from cases.models import Case
from signin.staff import IsOwner

from .models import Referral, ReferralGrant, ReferralOffer
from .referrals import TRIGGERS, rule, state_of


def live(current, today=None):
    today = today or timezone.localdate()
    return (not current.starts or current.starts <= today) and (not current.ends or today <= current.ends)


def offer_json(o, earned=0):
    return {'id': o.pk, 'n': o.n, 'type': o.type, 'value': float(o.value), 'on': o.on, 'label': o.label(), 'earned': earned}


def successes(current):
    """How many friends each client has referred whose reward counts (earned or already paid): {referrer case id: n}."""
    out = {}
    for r in Referral.objects.select_related('lead', 'lead__case'):
        if state_of(r, current) in ('earned', 'paid'):
            out[r.referrer_id] = out.get(r.referrer_id, 0) + 1
    return out


def snapshot():
    current = rule()
    counts = successes(current)
    offers = list(ReferralOffer.objects.all())
    on_program = live(current)
    applied = {(g.referrer_id, g.offer_id): g for g in ReferralGrant.objects.select_related('applied_by')}
    cases = {c.pk: c for c in Case.objects.filter(pk__in=counts).select_related('lead')}
    grants = []
    for o in offers:
        if not o.on:
            continue
        for pk, n in counts.items():
            g = applied.get((pk, o.pk))
            if (on_program and n >= o.n) or g:  # an offer already applied stays listed even if the programme later ends
                grants.append({'referrer': cases[pk].lead.name, 'referrer_id': cases[pk].case_id, 'offer_id': o.pk, 'label': o.label(), 'n': o.n,
                               'applied': bool(g), 'applied_by': g.applied_by.full_name if g and g.applied_by else ''})
    return {
        'program': {'headline': current.headline, 'sub': current.sub, 'starts': current.starts, 'ends': current.ends, 'friend_off': float(current.friend_off), 'live': on_program},
        'rule': {'amount': float(current.amount), 'cap': float(current.cap), 'trigger': current.trigger, 'commission': float(current.default_commission)},
        'triggers': [{'key': k, 'label': l} for k, l in TRIGGERS],
        'types': [{'key': k, 'label': l} for k, l in ReferralOffer.TYPES],
        'offers': [offer_json(o, sum(1 for g in grants if g['offer_id'] == o.pk)) for o in offers],
        'grants': grants,
    }


def clean_offer(data, current=None):
    try:
        n = int(data.get('n'))
        value = Decimal(str(data.get('value') or 0))
    except (TypeError, ValueError, InvalidOperation):
        return None, 'Enter how many friends and the value as numbers.'
    kind = data.get('type')
    if not 1 <= n <= 100:
        return None, 'Friends needed must be between 1 and 100.'
    if kind not in dict(ReferralOffer.TYPES):
        return None, 'Pick a reward.'
    if kind in ('pct', 'cash') and value <= 0:
        return None, 'Enter the value.'
    if kind == 'pct' and value > 100:
        return None, 'A discount cannot be over 100%.'
    if kind in ('free', 'refund'):
        value = Decimal('0')
    clash = ReferralOffer.objects.filter(n=n, on=True)
    if current:
        clash = clash.exclude(pk=current.pk)
    if clash.exists():
        return None, f'There is already an offer at {n} friends.'
    return (n, kind, value.quantize(Decimal('0.01'))), None


class ReferralRulesView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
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


class OffersView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request):
        values, error = clean_offer(request.data)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        n, kind, value = values
        o = ReferralOffer.objects.create(n=n, type=kind, value=value)
        audit.record(request, 'admin.referral_rules', 'Added a referral offer', f'Refer {n} → {o.label()}')
        return Response(snapshot(), status=http.HTTP_201_CREATED)


class OfferView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def put(self, request, pk):
        o = ReferralOffer.objects.filter(pk=pk).first()
        if not o:
            return Response({'detail': 'Offer not found.'}, status=http.HTTP_404_NOT_FOUND)
        if set(request.data) == {'on'}:
            on = bool(request.data['on'])
            if on and ReferralOffer.objects.filter(n=o.n, on=True).exclude(pk=o.pk).exists():
                return Response({'detail': f'There is already an offer at {o.n} friends.'}, status=http.HTTP_400_BAD_REQUEST)
            o.on = on
            o.save(update_fields=['on'])
            audit.record(request, 'admin.referral_rules', 'Turned a referral offer ' + ('on' if on else 'off'), f'Refer {o.n} → {o.label()}')
            return Response(snapshot())
        values, error = clean_offer(request.data, o)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        o.n, o.type, o.value = values
        o.save()
        audit.record(request, 'admin.referral_rules', 'Changed a referral offer', f'Refer {o.n} → {o.label()}')
        return Response(snapshot())

    def delete(self, request, pk):
        o = ReferralOffer.objects.filter(pk=pk).first()
        if not o:
            return Response({'detail': 'Offer not found.'}, status=http.HTTP_404_NOT_FOUND)
        label = f'Refer {o.n} → {o.label()}'
        o.delete()  # rewards already applied are removed with it; the audit log keeps the record
        audit.record(request, 'admin.referral_rules', 'Deleted a referral offer', label)
        return Response(snapshot())


class ApplyGrantView(APIView):
    """Billing (or the Owner) marks a milestone as applied to the client."""

    def post(self, request):
        from accounts.models import Role
        if request.user.role not in (Role.OWNER, Role.BILLING):
            return Response({'detail': 'Only Billing can apply a reward.'}, status=http.HTTP_403_FORBIDDEN)
        grant = next((g for g in snapshot()['grants'] if g['referrer_id'] == str(request.data.get('referrer', '')).upper() and g['offer_id'] == request.data.get('offer')), None)
        if not grant:
            return Response({'detail': 'This client has not reached that offer.'}, status=http.HTTP_400_BAD_REQUEST)
        if grant['applied']:
            return Response({'detail': 'This reward was already applied.'}, status=http.HTTP_400_BAD_REQUEST)
        case = Case.objects.get(case_id=grant['referrer_id'])
        ReferralGrant.objects.create(referrer=case, offer_id=grant['offer_id'], applied_by=request.user)
        audit.record(request, 'billing.referral_grant', f'Applied a referral reward: {grant["label"]}', f'{case.case_id} · {case.lead.name}')
        return Response(snapshot())
