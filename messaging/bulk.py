"""Message all: a team lead (or the Owner) sends one message to many clients at once. Every client is checked on their own:
consent, channel, do-not-call and sensitive numbers, exactly like a single message. Clients who can't get it are listed with why."""
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
 
from accounts.models import Role
from accounts.roleperms import effective
from audit import core as audit
from leads.models import Lead
from leads.permissions import visible_leads

from . import conversations
from .models import CHANNELS

MAX_AT_ONCE = 200


def can_message_all(profile):
    return profile.role == Role.OWNER or (profile.team_lead and effective(profile).get('comm.scope') == 'all')


class BulkSendView(APIView):
    def post(self, request):
        u = request.user
        if not can_message_all(u):
            raise PermissionDenied('Only team leads and the Owner can message many clients at once.')
        d = request.data
        ids = d.get('lead_ids')
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            raise ValidationError('Choose the clients to message.')
        if len(set(ids)) > MAX_AT_ONCE:
            raise ValidationError(f'You can message up to {MAX_AT_ONCE} clients at once.')
        channel, subject, body = d.get('channel'), str(d.get('subject') or '').strip(), str(d.get('body') or '').strip()
        if channel not in CHANNELS:
            raise ValidationError('Choose a channel.')
        if not body:
            raise ValidationError('Write a message.')
        if channel == 'email' and not subject:
            raise ValidationError('Add a subject.')
        leads = visible_leads(u, Lead.objects.select_related('owner').filter(lead_id__in=[i.upper() for i in set(ids)]))
        found = {l.lead_id: l for l in leads}
        sent, skipped = 0, []
        for lid in dict.fromkeys(i.upper() for i in ids):
            lead = found.get(lid)
            if not lead:
                skipped.append({'lead_id': lid, 'name': '', 'reason': 'Not found or not yours to message'})
                continue
            vars_ = conversations.variables_for(u, lead)
            fill = lambda text: conversations._TOKEN.sub(lambda m: vars_.get(m.group(1), m.group(0)), text)
            try:
                conversations.send(request, u, lead, channel, fill(subject), fill(body))
                sent += 1
            except (ValidationError, PermissionDenied) as err:
                detail = err.detail
                reason = ' '.join(str(x) for x in (detail if isinstance(detail, list) else [detail]))
                skipped.append({'lead_id': lead.lead_id, 'name': lead.name, 'reason': reason})
        audit.record(request, 'message.bulk', f'Message all: {sent} sent, {len(skipped)} skipped ({CHANNELS[channel]})', f'{len(ids)} clients')
        return Response({'sent': sent, 'skipped': skipped}, status=http.HTTP_200_OK)
