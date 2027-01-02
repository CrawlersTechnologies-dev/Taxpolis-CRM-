import math
import re
from datetime import timedelta

from django.db.models import Count, OuterRef, Q, Subquery
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

import xlsxio

from audit import core as audit

from . import contacts, importer, referred, services
from messaging.bulk import can_message_all as message_all
from accounts import phones

from .models import US_STATES, Lead, LeadEvent, LeadSource, Status, Visa
from .permissions import access_text, actions_for, can, can_see_source, scope, visible_leads
from .serializers import (
    SETTABLE_STATUSES, AssignSerializer, LeadDetailSerializer, LeadEditSerializer, LeadIdSerializer,
    LeadListSerializer, LeadWriteSerializer, SecondAgentSerializer, StatusSerializer, TextSerializer, person,
)

LOST = [Status.NOT_INTERESTED, Status.WRONG, Status.DNC]
EXPORT_MAX = 10000


def export_xlsx(request, rows):
    """Phone numbers follow the same hiding rule as the list for the person downloading. Recorded in the audit log."""
    rows = list(rows[:EXPORT_MAX])
    labels = dict(Status.choices)
    data = [[l.lead_id, l.old_file_nos, l.name, phones.shown(l.phone), phones.shown(l.alt_phone) if l.alt_phone else '', l.email, l.visa, l.state,
             labels.get(l.status, l.status), l.owner.full_name if l.owner else 'Unassigned', l.source.name if l.source else '',
             timezone.localtime(l.last_touch_at).strftime('%Y-%m-%d') if l.last_touch_at else '', (l.latest_remark or '')[:300],
             timezone.localtime(l.created_at).strftime('%Y-%m-%d')] for l in rows]
    head = ['Lead ID', 'File no', 'Name', 'Mobile', 'Alternate mobile', 'Email', 'Visa', 'State', 'Status', 'Agent', 'Source', 'Last touch', 'Latest remark', 'Added on']
    audit.record(request, 'lead.export', f'Downloaded {len(rows)} leads as Excel', request.GET.get('status') or 'active leads')
    resp = HttpResponse(xlsxio.build(head, data, title='Leads'), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="taxpolis_leads_{timezone.localdate().isoformat()}.xlsx"'
    return resp
# A lead whose case has gone past "document link shared" has moved on: it is a case now, worked from Cases (the prototype's "Moved to Cases").
MOVED = Q(case__isnull=False) & ~Q(case__status='link_shared')
PAGE_SIZES = [25, 50, 100]


def require(profile, action, lead=None):
    if not can(profile, action, lead):
        raise PermissionDenied('Your role can’t do this.')


def about(lead):
    return f'{lead.lead_id} · {lead.name}'


def get_lead(request, lead_id):
    """A lead this person may see, or 404 (we don't say whether it exists)."""
    base = visible_leads(request.user, Lead.objects.select_related('owner', 'source', 'created_by'))
    return get_object_or_404(base, lead_id=lead_id.upper())


def duplicate_response(err):
    return Response({'detail': f'Duplicate of {err.existing.lead_id} ({err.existing.name}). '
                               'Leads are matched by phone and email.',
                     'duplicate_of': err.existing.lead_id}, status=http.HTTP_409_CONFLICT)


class LeadListView(APIView):
    """GET: leads this person may see, searched, filtered and paged.
    POST: add a lead (Owner)."""

    def get(self, request):
        require(request.user, 'view')
        p = request.query_params
        latest = LeadEvent.objects.filter(lead=OuterRef('pk'), kind='remark').order_by('-at').values('text')[:1]
        base = visible_leads(request.user, Lead.objects.select_related('owner', 'source', 'referral').annotate(latest_remark=Subquery(latest))).exclude(MOVED)

        q = p.get('q', '').strip()
        tokens = [t for t in re.split(r'[\s,;]+', q.lower()) if t]
        if tokens and all(re.fullmatch(r'[a-z]+-\d*', t) for t in tokens):  # pasted lead IDs (MT-1024, WEB-355) or a prefix (MT-)
            ids = Q()
            for t in tokens:
                ids |= Q(lead_id__iexact=t) if t[-1].isdigit() else Q(lead_id__istartswith=t)
                if t[-1].isdigit():
                    ids |= Q(old_file_nos__icontains=t)  # or a file number (TP-0359)
            base = base.filter(ids)
        elif q:
            match = Q(name__icontains=q) | Q(email__icontains=q) | Q(alt_email__icontains=q) | Q(lead_id__icontains=q) | Q(old_file_nos__icontains=q)
            digits = ''.join(c for c in q if c.isdigit())
            if phones.can_see_full():
                match |= Q(phone__icontains=q) | Q(alt_phone__icontains=q)
                if len(digits) >= 4:
                    match |= Q(phone_key__contains=digits) | Q(alt_phone_key__contains=digits)
            base = base.filter(match)
        if p.get('agent') == 'none':
            base = base.filter(owner__isnull=True)
        elif p.get('agent', '').isdigit():
            base = base.filter(owner_id=int(p['agent']))
        if p.get('source') and can_see_source(request.user):
            base = base.filter(source__prefix=p['source'])
        if p.get('fileno') == 'with':
            base = base.exclude(old_file_nos='')
        elif p.get('fileno') == 'without':
            base = base.filter(old_file_nos='')
        if p.get('visa'):
            base = base.filter(visa=p['visa'])
        if p.get('state'):
            base = base.filter(state=p['state'])
        added = {'today': timedelta(days=1), '7': timedelta(days=7), '30': timedelta(days=30)}.get(p.get('added'))
        if added:
            base = base.filter(created_at__gte=timezone.now() - added)
        if p.get('stale') == '1':
            base = base.filter(status=Status.NEW, owner__isnull=False,
                               last_touch_at__lt=timezone.now() - timedelta(hours=24))

        # Lost leads (not interested, wrong number, DNC) only show when asked for by
        # status; "lost" picks all three, like the prototype's filter.
        active = base.exclude(status__in=LOST)
        statuses = set()
        for s in p.get('status', '').split(','):
            statuses |= set(LOST) if s == 'lost' else {s} if s in Status.values else set()
        rows = base.filter(status__in=statuses) if statuses else active

        # Counts for the Filters panel's status list, before the status filter.
        by_status = base.aggregate(
            active=Count('id', filter=~Q(status__in=LOST)), lost=Count('id', filter=Q(status__in=LOST)),
            **{s: Count('id', filter=Q(status=s)) for s in ['new', 'no_answer', 'callback', 'interested']},
        )
        if p.get('count_only') == '1':
            return Response({'total': rows.count(), 'by_status': by_status})
        rows = rows.order_by('-created_at', '-id')  # newest first, like the prototype
        if p.get('export') == 'xlsx':
            # The list as filtered now (e.g. Status: Lost) as an Excel file, to keep a record or clean it out of the next upload.
            require(request.user, 'assign')
            return export_xlsx(request, rows)
        if p.get('ids_only') == '1':
            # Every matching lead, for "Select all N matching leads" before assigning.
            require(request.user, 'assign')
            return Response({'lead_ids': list(rows.values_list('lead_id', flat=True)[:10000])})

        size = int(p['page_size']) if p.get('page_size', '').isdigit() and int(p['page_size']) in PAGE_SIZES else 50
        total = rows.count()
        pages = max(1, math.ceil(total / size))
        page = min(max(1, int(p['page'])) if p.get('page', '').isdigit() else 1, pages)
        results = rows[(page - 1) * size:page * size]

        return Response({
            'results': LeadListSerializer(results, many=True, context={'request': request}).data,
            'total': total, 'page': page, 'pages': pages, 'page_size': size,
            'by_status': by_status,
            'counts': {
                'all': by_status['active'],
                'callback': by_status['callback'],
                'interested': by_status['interested'],
                'moved': visible_leads(request.user, Lead.objects.filter(MOVED)).count(),
            },
            'can': {**actions_for(request.user), 'ref_add': referred.allowed(request.user), 'message_all': message_all(request.user)},
        })

    def post(self, request):
        require(request.user, 'add')
        s = LeadWriteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            lead = services.create_lead(request.user, dict(s.validated_data))
        except services.DuplicateLead as err:
            return duplicate_response(err)
        audit.record(request, 'lead.create', 'Added a lead', about(lead))
        lead = get_lead(request, lead.lead_id)
        return Response(LeadDetailSerializer(lead, context={'request': request}).data, status=http.HTTP_201_CREATED)


class LeadDetailView(APIView):
    """GET: one lead with its activity. PATCH: edit its details (Owner)."""

    def get(self, request, lead_id):
        lead = get_lead(request, lead_id)
        audit.record(request, 'lead.view', 'Viewed a lead', about(lead))
        return Response(LeadDetailSerializer(lead, context={'request': request}).data)

    def patch(self, request, lead_id):
        lead = get_lead(request, lead_id)
        require(request.user, 'edit', lead)
        s = LeadEditSerializer(lead, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        changed_alt = any(k in s.validated_data and s.validated_data[k] != getattr(lead, k) for k in ('alt_phone', 'alt_email'))
        if changed_alt:  # the alternate contact has its own switch on the Roles screen
            require(request.user, 'alt_edit', lead)
        try:
            services.update_details(lead, request.user, dict(s.validated_data))
        except services.DuplicateLead as err:
            return duplicate_response(err)
        audit.record(request, 'lead.edit', 'Edited lead details', about(lead))
        return Response(LeadDetailSerializer(get_lead(request, lead_id), context={'request': request}).data)

    def delete(self, request, lead_id):
        """The Owner removes a lead completely (a test lead, junk, a mistake). A lead that already has a case can't go: the case is
        the tax record (documents, invoice, filing). The name typed back must match, so it is never done by a slip."""
        from accounts.models import Role
        if request.user.role != Role.OWNER:
            raise PermissionDenied('Only the Owner (Admin) can delete a lead.')
        lead = get_lead(request, lead_id)
        case = getattr(lead, 'case', None)
        if case is not None:
            raise ValidationError(f'{lead.name} has case {case.case_id}. A lead with a case is the client’s tax record and can’t be deleted; mark it Not interested instead.')
        if (request.data.get('confirm') or '').strip().lower() != lead.name.strip().lower():
            raise ValidationError('Type the client’s name exactly to confirm.')
        what = about(lead)
        from django.db import transaction
        with transaction.atomic():
            lead.delete()
        audit.record(request, 'lead.delete', 'Deleted a lead completely', what, result='alert')
        return Response(status=http.HTTP_204_NO_CONTENT)


class LeadAltContactView(APIView):
    """The alternate mobile and email. Anyone who can see the lead can read them (masked like the main number);
    changing them needs the "Add / update alternate mobile and email" switch (the Owner always may)."""

    def get(self, request, lead_id):
        lead = get_lead(request, lead_id)
        return Response({'alt_phone': phones.shown(lead.alt_phone), 'alt_email': lead.alt_email, 'can_edit': can(request.user, 'alt_edit', lead)})

    def put(self, request, lead_id):
        lead = get_lead(request, lead_id)
        require(request.user, 'alt_edit', lead)
        try:
            sent = request.data  # a value that is not sent stays as it is; an empty one removes it
            alt_phone, alt_email = contacts.clean_alt(sent['alt_phone'] if 'alt_phone' in sent else lead.alt_phone,
                                                      sent['alt_email'] if 'alt_email' in sent else lead.alt_email, lead.phone, lead.email)
        except contacts.AltProblem as err:
            return Response({err.field: [err.message], 'detail': err.message}, status=http.HTTP_400_BAD_REQUEST)
        try:
            services.set_alt_contact(lead, request.user, alt_phone, alt_email)
        except services.DuplicateLead as err:
            return duplicate_response(err)
        audit.record(request, 'lead.alt_contact', 'Updated the alternate contact', about(lead))
        return Response({'alt_phone': phones.shown(lead.alt_phone), 'alt_email': lead.alt_email, 'can_edit': True})


class LeadStatusView(APIView):
    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        require(request.user, 'status', lead)
        s = StatusSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.set_status(lead, request.user, s.validated_data['status'], s.validated_data.get('callback_at'),
                            s.validated_data.get('note', ''))
        audit.record(request, 'lead.status', 'Changed lead status', f"{about(lead)} → {s.validated_data['status']}")
        return Response(LeadDetailSerializer(get_lead(request, lead_id), context={'request': request}).data)


class LeadOutsideHoursView(APIView):
    """The caller chose "Call anyway" outside 8 AM to 9 PM in the client's time zone: write it to the audit log (and the lead's history)."""

    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        local = re.sub(r'[^A-Za-z0-9: ]', '', str(request.data.get('local', '')))[:30]
        audit.record(request, 'call.outside_hours', 'Call outside calling hours', f'{about(lead)} · client time {local}' if local else about(lead), result='alert')
        LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.EDITED, by=request.user,
                                 text=f'{request.user.full_name} called outside calling hours' + (f' (client time {local})' if local else ''))
        return Response({'logged': True})


class LeadNotesView(APIView):
    """The lead's Remarks text (what the agent knows about the client): anyone who may add remarks may edit it."""

    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        require(request.user, 'remark', lead)
        text = str(request.data.get('notes', '')).strip()
        if len(text) > 2000:
            raise ValidationError('Remarks can be up to 2,000 characters.')
        lead.notes = text
        lead.last_touch_at = timezone.now()
        lead.save(update_fields=['notes', 'last_touch_at'])
        LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.EDITED, by=request.user, text='Remarks updated')
        audit.record(request, 'lead.notes', 'Updated the lead remarks', about(lead))
        return Response(LeadDetailSerializer(get_lead(request, lead_id), context={'request': request}).data)


class LeadRemarkView(APIView):
    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        require(request.user, 'remark', lead)
        s = TextSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.add_remark(lead, request.user, s.validated_data['text'])
        audit.record(request, 'lead.remark', 'Added a remark', about(lead))
        return Response(LeadDetailSerializer(get_lead(request, lead_id), context={'request': request}).data)


class LeadNotifyView(APIView):
    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        require(request.user, 'notify', lead)
        if not lead.owner:
            raise PermissionDenied('This lead has no agent yet.')
        s = TextSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.notify_agent(lead, request.user, s.validated_data['text'])
        audit.record(request, 'lead.notify', 'Notified the lead’s agent', about(lead))
        return Response(LeadDetailSerializer(get_lead(request, lead_id), context={'request': request}).data)


class LeadSecondAgentView(APIView):
    """Name a second agent who helps on the lead, or remove them (agent: null)."""

    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        require(request.user, 'assign', lead)
        s = SecondAgentSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        agent = s.validated_data['agent']
        if agent and agent.id == lead.owner_id:
            raise ValidationError({'agent': 'Pick someone other than the main agent.'})
        services.set_second_agent(lead, request.user, agent)
        audit.record(request, 'lead.second_agent', 'Changed the second agent', f"{about(lead)} → {agent.full_name if agent else 'none'}")
        return Response(LeadDetailSerializer(get_lead(request, lead_id), context={'request': request}).data)


class LeadIdView(APIView):
    """Change a lead's ID, e.g. to match an old file number (Owner)."""

    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        require(request.user, 'edit_id', lead)
        s = LeadIdSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        old_id = lead.lead_id
        services.change_lead_id(lead, request.user, s.validated_data['lead_id'])
        audit.record(request, 'lead.id_change', 'Changed a lead ID', f"{old_id} → {s.validated_data['lead_id']}")
        return Response(LeadDetailSerializer(get_lead(request, s.validated_data['lead_id']),
                                             context={'request': request}).data)


class LeadAssignView(APIView):
    """Assign one or many leads to an agent (Owner)."""

    def post(self, request):
        require(request.user, 'assign')
        s = AssignSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        ids = [i.upper() for i in s.validated_data['lead_ids']]
        leads = list(visible_leads(request.user, Lead.objects.filter(lead_id__in=ids)).select_related('owner'))
        missing = sorted(set(ids) - {l.lead_id for l in leads})
        if missing:
            return Response({'detail': f'Not found: {", ".join(missing[:10])}'}, status=http.HTTP_404_NOT_FOUND)
        agent = s.validated_data['agent']
        changed = services.assign(leads, agent, request.user)
        audit.record(request, 'lead.assign', 'Assigned leads', f'{changed} lead(s) → {agent.full_name}')
        return Response({'assigned': changed, 'agent': person(agent)})


def uploaded_file(request):
    upload = request.FILES.get('file')
    if not upload:
        raise ValidationError({'file': 'Choose a CSV or Excel file.'})
    return upload


class LeadImportSampleView(APIView):
    """A small example CSV with the columns the importer understands."""

    def get(self, request):
        require(request.user, 'add')
        if request.query_params.get('type') == 'template':  # the demo Excel to fill in: example rows, dropdowns and a how-to sheet
            return xlsxio.response(importer.build_template(), 'taxpolis_leads_template.xlsx')
        if request.query_params.get('type') == 'xlsx':
            return xlsxio.response(xlsxio.build(importer.SAMPLE_ROWS[0], importer.SAMPLE_ROWS[1:], 'Leads'), 'taxpolis_leads_sample.xlsx')
        response = HttpResponse(importer.SAMPLE_CSV, content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="taxpolis_leads_sample.csv"'
        return response


class LeadImportPreviewView(APIView):
    """Check a CSV and say what would happen to each row. Saves nothing."""

    def post(self, request):
        require(request.user, 'add')
        try:
            return Response(importer.preview(uploaded_file(request)))
        except importer.CsvProblem as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)


class LeadImportView(APIView):
    """Import the new rows of a CSV. assign: '' (leave unassigned), 'split'
    (take turns between all agents) or an agent's id."""

    def post(self, request):
        require(request.user, 'add')
        choice = request.data.get('assign', '')
        assign_to = split = None
        if choice:
            require(request.user, 'assign')
            if choice == 'split':
                split = list(services.agents())
                if not split:
                    raise ValidationError({'assign': 'There are no agents to split between.'})
            else:
                assign_to = services.agents().filter(pk=int(choice) if str(choice).isdigit() else 0).first()
                if not assign_to:
                    raise ValidationError({'assign': 'Pick an active agent.'})
        try:
            result = importer.run_import(uploaded_file(request), request.user, assign_to, split)
        except importer.CsvProblem as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'lead.import', 'Imported leads from a CSV file', f"{result['imported']} added, {result['skipped']} skipped")
        return Response(result, status=http.HTTP_201_CREATED)


class LeadMetaView(APIView):
    """Lists the lead screens need: statuses, visas, states, sources, agents."""

    def get(self, request):
        require(request.user, 'view')
        show_agents = scope(request.user) == 'all' or can(request.user, 'assign')
        return Response({
            'statuses': [{'key': s.value, 'label': s.label} for s in Status],
            'settable_statuses': [{'key': s.value, 'label': s.label} for s in SETTABLE_STATUSES],
            'visas': [v.value for v in Visa],
            'states': US_STATES,
            'sources': [{'prefix': s.prefix, 'name': s.name} for s in LeadSource.objects.all()] if can_see_source(request.user) else [],
            'agents': [person(a) for a in services.agents()] if show_agents else [],
            'scope': scope(request.user),
            'can': {**actions_for(request.user), 'ref_add': referred.allowed(request.user)},
            'access_text': access_text(request.user),
        })
