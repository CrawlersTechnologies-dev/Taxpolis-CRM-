"""Admin → Document links: every secure upload link, with create, edit and turn-off.

Who may do what comes from the Roles screen (dl.view, dl.create, dl.edit, dl.delete); the Owner may do everything.
A link's secret is stored only as a hash, so an existing link can never be shown again: a "new URL" makes a fresh link and shows it once.
"""
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.roleperms import has
from audit import core as audit
from cases import services as case_services
from cases.models import Case, CaseDocument, CaseEvent, DocStatus
from leads.models import Lead

from . import services
from .models import DocLink

STATUSES = ['active', 'expired', 'done', 'off', 'none']
LABELS = {'active': 'Active', 'expired': 'Expired', 'done': 'Completed', 'off': 'Turned off', 'none': 'No link yet'}
DAYS = (7, 14, 30, 60)
RETURNS = ['1040', '1040 + State', '1040 + FBAR', '1040 + State + FBAR', '1040 + FBAR + FATCA', 'Business + 1040']


def allow(profile, right):
    if not has(profile, 'dl.' + right):
        raise PermissionDenied('Your role isn’t allowed to do this with document links.')


def state_of(case, link):
    """One word for where a case's upload link stands."""
    if not services.can_upload(case):
        return 'done'  # the documents were submitted, so the link has done its job
    if not link:
        return 'none'
    if link.revoked_at:
        return 'off'
    return 'active' if link.expires_at > timezone.now() else 'expired'


def row(case, link):
    docs = list(case.docs.all())
    return {'case_id': case.case_id, 'client': case.lead.name, 'return_type': case.return_type, 'status': state_of(case, link), 'case_status': case.get_status_display(),
            'agent': case.agent.full_name if case.agent else '', 'docs_total': len(docs), 'docs_uploaded': sum(1 for d in docs if d.status != DocStatus.MISSING),
            'created_at': link.created_at if link else None, 'created_by': link.created_by.full_name if link and link.created_by else '',
            'expires_at': link.expires_at if link else None, 'opens': link.opens if link else 0, 'last_opened_at': link.last_opened_at if link else None}


def rows():
    # Only the cases that have a link, or are still at the upload stage: a filed return has neither, so it is never loaded.
    cases = Case.objects.filter(Q(doc_links__isnull=False) | Q(status__in=services.UPLOAD_STATUSES)).distinct().select_related('lead', 'agent').prefetch_related('docs', 'doc_links__created_by').order_by('-created_at')
    out = []
    for c in cases:
        link = next(iter(c.doc_links.all()), None)  # newest first
        if link or services.can_upload(c):
            out.append(row(c, link))
    return out


def rights(profile):
    return {r: has(profile, 'dl.' + r) for r in ('create', 'edit', 'delete')}


class LinksView(APIView):
    def get(self, request):
        allow(request.user, 'view')
        data = rows()
        counts = {s: sum(1 for r in data if r['status'] == s) for s in STATUSES}
        counts['unopened'] = sum(1 for r in data if r['status'] == 'active' and not r['opens'])
        free = Lead.objects.filter(case__isnull=True).exclude(status='dnc').select_related('owner').order_by('name')[:200]
        return Response({'links': data, 'counts': counts, 'can': rights(request.user), 'labels': LABELS, 'days': DAYS, 'returns': RETURNS,
                         'library': case_services.library_names(),
                         'leads': [{'id': l.lead_id, 'name': l.name, 'visa': l.visa, 'agent': l.owner.full_name if l.owner else '', 'notes': l.notes} for l in free]})

    @transaction.atomic
    def post(self, request):
        """Make a case and a link for a lead that has none yet. The new URL is in the answer once."""
        allow(request.user, 'create')
        d = request.data
        lead = Lead.objects.filter(lead_id=str(d.get('lead_id', '')).upper(), case__isnull=True).exclude(status='dnc').first()
        if not lead:
            return Response({'detail': 'Pick a lead that has no document link yet.'}, status=http.HTTP_400_BAD_REQUEST)
        docs = case_services.clean_doc_names(d.get('docs'))
        if not docs:
            return Response({'detail': 'Pick at least one document.'}, status=http.HTTP_400_BAD_REQUEST)
        days = d.get('days', 14)
        if days not in DAYS or d.get('return_type') not in RETURNS:
            return Response({'detail': 'Pick a return type and an expiry.'}, status=http.HTTP_400_BAD_REQUEST)
        case, _ = case_services.get_or_create_case(lead, request.user, d['return_type'], docs=docs)
        link, url = services.create_link(case, request.user, request, days=days)
        return Response({'url': url, 'case_id': case.case_id, 'client': lead.name, 'client_email': lead.email, 'client_phone': lead.phone,
                         'agent_name': request.user.full_name}, status=http.HTTP_201_CREATED)


class LinkView(APIView):
    def delete(self, request, case_id):
        """Turn the link off (it can be turned back on, or replaced, while it has not expired)."""
        allow(request.user, 'delete')
        case = Case.objects.select_related('lead').filter(case_id=case_id.upper()).first()
        if not case or not services.current(case):
            return Response({'detail': 'This case has no document link.'}, status=http.HTTP_404_NOT_FOUND)
        services.revoke(case, request)
        return Response({'status': state_of(case, services.current(case))})

    def get(self, request, case_id):
        allow(request.user, 'view')
        case = Case.objects.select_related('lead', 'agent').prefetch_related('docs', 'doc_links').filter(case_id=case_id.upper()).first()
        if not case:
            return Response({'detail': 'Case not found.'}, status=http.HTTP_404_NOT_FOUND)
        link = next(iter(case.doc_links.all()), None)
        return Response({**row(case, link), 'first_opened_at': link.first_opened_at if link else None, 'email': case.lead.email,
                         'docs': [{'id': x.pk, 'name': x.name, 'status': x.status, 'via': x.via, 'optional': x.optional} for x in case.docs.all()]})

    @transaction.atomic
    def put(self, request, case_id):
        allow(request.user, 'edit')
        case = Case.objects.select_related('lead').filter(case_id=case_id.upper()).first()
        link = services.current(case) if case else None
        if not case or not link:
            return Response({'detail': 'This case has no document link to edit.'}, status=http.HTTP_404_NOT_FOUND)
        d, changes, url = request.data, [], None
        waiting = services.can_upload(case)
        if d.get('expires'):
            try:
                end = timezone.make_aware(datetime.combine(date.fromisoformat(d['expires']), time(23, 59)))
            except (ValueError, TypeError):
                return Response({'detail': 'Pick a valid expiry date.'}, status=http.HTTP_400_BAD_REQUEST)
            if end < timezone.now() or end > timezone.now() + timedelta(days=90):
                return Response({'detail': 'Choose an expiry between today and 90 days from now.'}, status=http.HTTP_400_BAD_REQUEST)
            if abs((end - link.expires_at).total_seconds()) > 12 * 3600:
                link.expires_at = end
                changes.append(f'expiry set to {end:%b} {end.day}')
        if 'active' in d:
            on = bool(d['active'])
            if on and link.revoked_at:
                if link.expires_at <= timezone.now():
                    return Response({'detail': 'The link has expired. Set a later expiry first, or make a new URL.'}, status=http.HTTP_400_BAD_REQUEST)
                link.revoked_at = None
                changes.append('turned on')
            elif not on and not link.revoked_at:
                link.revoked_at = timezone.now()
                changes.append('turned off')
        link.save(update_fields=['revoked_at', 'expires_at'])
        if waiting:
            remove = [x for x in (d.get('remove') or []) if isinstance(x, int)]
            gone = list(case.docs.filter(pk__in=remove, status=DocStatus.MISSING))
            if gone and case.docs.count() - len(gone) + len(case_services.clean_doc_names(d.get('add'))) < 1:
                return Response({'detail': 'Keep at least one document.'}, status=http.HTTP_400_BAD_REQUEST)
            for x in gone:
                x.delete()
            if gone:
                changes.append('removed ' + ', '.join(x.name for x in gone))
            for name in case_services.clean_doc_names(d.get('add')):
                if case.docs.filter(name__iexact=name).exists():
                    return Response({'detail': f'{name} is already requested.'}, status=http.HTTP_400_BAD_REQUEST)
                case_services.add_document_request(case, name, request.user)
                changes.append('requested ' + name)
        elif d.get('add') or d.get('remove'):
            return Response({'detail': 'The client already submitted these documents, so the request list is locked.'}, status=http.HTTP_400_BAD_REQUEST)
        if d.get('new_url'):
            if not waiting:
                return Response({'detail': 'This case is past the upload stage, so a new link isn’t needed.'}, status=http.HTTP_400_BAD_REQUEST)
            days = max(1, int((link.expires_at - timezone.now()).days)) if link.expires_at > timezone.now() else 14
            _, url = services.create_link(case, request.user, request, days=min(max(days, 7), 60))
            changes.append('new URL issued')
        if not changes:
            return Response({'changed': [], 'url': None})
        CaseEvent.objects.create(case=case, kind='link', text='Document link edited: ' + ' · '.join(changes), by=request.user, at=timezone.now())
        audit.record(request, 'doclink.edit', 'Edited a document link: ' + ' · '.join(changes), f'{case.case_id} · {case.lead.name}')
        return Response({'changed': changes, 'url': url})
