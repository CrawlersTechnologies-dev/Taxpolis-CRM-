"""Global search for staff: leads, cases and tickets, only the ones this person may open.

Phone numbers are searched only by people who may see full numbers, so a search can never reveal a hidden number."""
import re

from django.db.models import Q
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts import phones
from accounts.models import Role
from cases.models import Case
from cases.permissions import visible_cases_queryset
from leads.models import Lead
from leads.permissions import can, visible_leads
from tickets.models import Ticket
from tickets.permissions import visible_tickets

LIMIT = 6
MIN_CHARS = 2


class SearchView(APIView):
    def get(self, request):
        user = request.user
        if user.role == Role.CLIENT:
            raise PermissionDenied('Search is for the team.')
        q = re.sub(r'\s+', ' ', request.query_params.get('q', '')).strip()[:60]
        out = {'q': q, 'leads': [], 'cases': [], 'tickets': []}
        if len(q) < MIN_CHARS:
            return Response(out)
        digits = re.sub(r'\D', '', q)
        by_phone = len(digits) >= 7 and phones.can_see_full()

        if user.role == Role.OWNER or can(user, 'view'):
            lq = Q(name__icontains=q) | Q(lead_id__icontains=q) | Q(email__icontains=q)
            if by_phone:
                lq |= Q(phone_key=digits[-10:]) | Q(alt_phone_key=digits[-10:])
            for l in visible_leads(user, Lead.objects.filter(lq).select_related('owner')).order_by('-created_at')[:LIMIT]:
                out['leads'].append({'id': l.lead_id, 'title': l.name, 'sub': f'{l.lead_id} · {l.get_status_display()}' + (f' · {l.owner.full_name}' if l.owner else ''), 'route': 'lead/' + l.lead_id})

        cq = Q(case_id__icontains=q) | Q(file_no__icontains=q) | Q(lead__name__icontains=q) | Q(old_file_nos__icontains=q)
        for c in visible_cases_queryset(user, Case.objects.filter(cq).select_related('lead')).order_by('-created_at')[:LIMIT]:
            out['cases'].append({'id': c.case_id, 'title': c.lead.name, 'sub': f'{c.file_no or c.case_id} · {c.get_status_display()}', 'route': 'case/' + c.case_id})

        tq = Q(ticket_id__icontains=q) | Q(subject__icontains=q) | Q(lead__name__icontains=q)
        for t in visible_tickets(user, Ticket.objects.filter(tq).select_related('lead')).order_by('-created_at')[:LIMIT]:
            out['tickets'].append({'id': t.ticket_id, 'title': t.subject, 'sub': f'{t.ticket_id} · {t.lead.name} · {t.get_status_display()}', 'route': 'ticket/' + t.ticket_id})
        return Response(out)
