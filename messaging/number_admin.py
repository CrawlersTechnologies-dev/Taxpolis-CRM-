"""Admin → WhatsApp numbers: the Owner says which team sends from which business number (and so sees its replies)."""
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from signin.staff import IsOwner

from . import invytra, numbers
from .models import WhatsAppNumber

TEAMS = [(r.value, r.label) for r in Role if r not in (Role.OWNER, Role.CLIENT)]


def snapshot():
    saved = {n.phone: n for n in numbers.rows()}
    live, problem = [], ''
    if invytra.configured():
        try:
            live = invytra.numbers()
        except invytra.InvytraError as error:
            problem = error.message
    else:
        problem = 'WhatsApp is not connected: add the Invytra key first.'
    out, seen = [], set()
    for n in live:
        phone = invytra.digits(n.get('phone') or n.get('displayPhone'))
        seen.add(phone)
        row = saved.get(phone)
        out.append({'phone': phone, 'display': n.get('displayPhone') or '+' + phone, 'name': n.get('name') or '', 'status': n.get('status') or '',
                    'label': row.label if row else '', 'teams': row.teams if row else [], 'is_default': bool(row and row.is_default), 'in_invytra': True})
    for phone, row in saved.items():  # saved but not (or no longer) listed by Invytra
        if phone not in seen:
            out.append({'phone': phone, 'display': '+' + phone, 'name': '', 'status': '', 'label': row.label, 'teams': row.teams,
                        'is_default': row.is_default, 'in_invytra': False})
    return {'numbers': out, 'teams': [{'key': k, 'label': l} for k, l in TEAMS], 'problem': problem, 'set_up': bool(saved)}


class WhatsAppNumbersView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response(snapshot())

    def put(self, request):
        """Save the whole setting. An empty list switches it off (Invytra picks the sending number, everyone sees every chat)."""
        items = request.data.get('numbers')
        if not isinstance(items, list):
            return Response({'detail': 'Send the list of numbers.'}, status=http.HTTP_400_BAD_REQUEST)
        valid = {k for k, _ in TEAMS}
        clean, used, defaults = [], {}, 0
        for item in items:
            phone = invytra.digits(item.get('phone'))
            teams = [t for t in dict.fromkeys(item.get('teams') or [])]
            if not phone:
                return Response({'detail': 'A number is missing.'}, status=http.HTTP_400_BAD_REQUEST)
            if any(t not in valid for t in teams):
                return Response({'detail': 'Choose teams from the list.'}, status=http.HTTP_400_BAD_REQUEST)
            for t in teams:
                if t in used:
                    return Response({'detail': f'{dict(TEAMS)[t]} is on two numbers. A team can send from one number only.'}, status=http.HTTP_400_BAD_REQUEST)
                used[t] = phone
            defaults += bool(item.get('is_default'))
            clean.append({'phone': phone, 'label': str(item.get('label') or '').strip()[:60], 'teams': teams, 'is_default': bool(item.get('is_default'))})
        if clean and defaults != 1:
            return Response({'detail': 'Choose one number as the default: teams not named on any number use it.'}, status=http.HTTP_400_BAD_REQUEST)
        known = {invytra.digits(n.get('phone') or n.get('displayPhone')): n.get('id', '') for n in _live()}
        keep = [c['phone'] for c in clean]
        WhatsAppNumber.objects.exclude(phone__in=keep).delete()
        for c in clean:
            WhatsAppNumber.objects.update_or_create(phone=c['phone'], defaults={**c, 'invytra_id': known.get(c['phone'], '')})
        summary = ' · '.join(f"+{c['phone']}: {', '.join(dict(TEAMS)[t] for t in c['teams']) or 'no team'}{' (default)' if c['is_default'] else ''}" for c in clean) or 'switched off'
        audit.record(request, 'admin.whatsapp_numbers', 'Changed which team sends from which WhatsApp number', summary)
        return Response(snapshot())


def _live():
    try:
        return invytra.numbers() if invytra.configured() else []
    except invytra.InvytraError:
        return []
