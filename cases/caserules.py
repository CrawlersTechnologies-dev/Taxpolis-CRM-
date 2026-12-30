"""Admin → Case rules: switches the Owner controls for how cases move. Owner only.

Questionnaire: by default a new client's case waits for the completed questionnaire before the staff steps. The Owner can turn that off here
(and on again). Until the Owner chooses, STAFF_NEEDS_QUESTIONNAIRE in the server's .env decides. Returning clients (with old file numbers) never wait.
"""
import re

from django.conf import settings
from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from signin.staff import IsOwner

from .models import CaseRules


def current():
    return CaseRules.objects.get_or_create(pk=1)[0]


def questionnaire_required():
    """Does a new client's case have to wait for the completed questionnaire?"""
    chosen = CaseRules.objects.filter(pk=1).values_list('questionnaire_required', flat=True).first()
    return settings.STAFF_NEEDS_QUESTIONNAIRE if chosen is None else chosen


def snapshot():
    r = current()
    return {'questionnaire_required': questionnaire_required(), 'chosen': r.questionnaire_required is not None, 'default': bool(settings.STAFF_NEEDS_QUESTIONNAIRE),
            'return_kinds': return_kinds(), 'pay_link': r.default_pay_link, 'pay_link_locked': r.pay_link_locked, 'billing_fee_edit': r.billing_fee_edit, 'min_fee_on': r.min_fee_on,
            'changed_by': r.changed_by.full_name if r.changed_by else '', 'changed_at': r.changed_at}


SWITCHES = {  # key: (field, what it means when on, when off)
    'billing_fee_edit': ('billing_fee_edit', 'Billing can change the CPA’s fee', 'Billing can no longer change the CPA’s fee'),
    'min_fee_on': ('min_fee_on', 'The CPA’s minimum fee applies to Billing', 'The minimum fee no longer limits Billing'),
    'pay_link_locked': ('pay_link_locked', 'Payment link locked: Billing always sends the default link', 'Billing can change the payment link again'),
}


BUILT_IN_KINDS = [{'code': 'REG', 'label': 'A regular return'}, {'code': 'AMD', 'label': 'An amendment of an earlier return'}]


def return_kinds():
    """Every kind of return a file can be: the two built in, then the Owner's own (Admin → Case rules)."""
    extra = CaseRules.objects.filter(pk=1).values_list('return_kinds', flat=True).first() or []
    return BUILT_IN_KINDS + [k for k in extra if k.get('code') not in ('REG', 'AMD')]


def clean_return_kinds(value):
    """The Owner's list as saved: codes of 2 to 6 capital letters or digits, a label, no repeats. Raises ValueError."""
    if not isinstance(value, list) or len(value) > 20:
        raise ValueError('Send a list of up to 20 return kinds.')
    out, seen = [], {'REG', 'AMD'}
    for k in value:
        code = str((k or {}).get('code') or '').strip().upper()
        label = str((k or {}).get('label') or '').strip()[:60]
        if not re.fullmatch(r'[A-Z0-9]{2,6}', code):
            raise ValueError('Each code is 2 to 6 letters or digits, for example NEC or K1.')
        if code in seen:
            raise ValueError(f'{code} is already in the list.')
        if len(label) < 2:
            raise ValueError(f'Give {code} a name the team understands.')
        seen.add(code)
        out.append({'code': code, 'label': label})
    return out


def rule(key):
    """One of the switches above, read fresh (the Owner's change applies on the next request)."""
    return getattr(current(), SWITCHES[key][0])


def default_pay_link():
    """The Owner's default payment link (Admin → Case rules), or '' when none is set."""
    return CaseRules.objects.filter(pk=1).values_list('default_pay_link', flat=True).first() or ''


def clean_pay_link(value):
    """A payment link as it may be saved: empty, or one full https:// address. Raises ValueError with a plain reason."""
    link = str(value or '').strip()
    if not link:
        return ''
    if len(link) > 500 or not re.fullmatch(r'https://[^\s<>"]+\.[^\s<>"]+', link):
        raise ValueError('Paste the full payment link, starting with https:// (for example your Stripe, PayPal or QuickBooks link).')
    return link


class CaseRulesView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response(snapshot())

    def put(self, request):
        """Change the questionnaire rule, the default payment link, or both. Only the keys sent are changed."""
        r = current()
        changes = []
        if 'questionnaire_required' in request.data:
            on = request.data.get('questionnaire_required')
            if not isinstance(on, bool):
                return Response({'detail': 'Say whether the questionnaire is required.'}, status=http.HTTP_400_BAD_REQUEST)
            was = questionnaire_required()
            r.questionnaire_required = on
            changes.append(('Questionnaire is now ' + ('required before the staff steps' if on else 'not required before the staff steps'),
                            'Questionnaire rule' + ('' if was != on else ' (no change)')))
        if 'pay_link' in request.data:
            try:
                link = clean_pay_link(request.data.get('pay_link'))
            except ValueError as err:
                return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
            r.default_pay_link = link
            changes.append(('Default payment link ' + ('set' if link else 'removed'), link or 'none'))
        if 'return_kinds' in request.data:
            try:
                r.return_kinds = clean_return_kinds(request.data.get('return_kinds'))
            except ValueError as err:
                return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
            changes.append(('Return kinds updated', ', '.join(k['code'] for k in r.return_kinds) or 'only the built-in ones'))
        for key, (field, on_text, off_text) in SWITCHES.items():
            if key in request.data:
                on = request.data.get(key)
                if not isinstance(on, bool):
                    return Response({'detail': 'Send on or off.'}, status=http.HTTP_400_BAD_REQUEST)
                setattr(r, field, on)
                changes.append((on_text if on else off_text, key))
        if not changes:
            return Response({'detail': 'Nothing to change.'}, status=http.HTTP_400_BAD_REQUEST)
        r.changed_by, r.changed_at = request.user, timezone.now()
        r.save()
        for event, detail in changes:
            audit.record(request, 'admin.case_rules', event, detail)
        return Response(snapshot())
