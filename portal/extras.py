"""Client portal extras: add a document any time before filing, the inbox of emails and ticket replies, and previous years."""
import re
from datetime import timedelta

from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from cases.models import Case, CaseDocument, CaseEvent, CaseStatus, DocStatus
from doclinks import services as doc_services
from filing.models import PastFile
from messaging.models import ClientMessage
from securedata.scan import sensitive_kind
from tickets.models import Ticket, TicketMessage
from work.models import Notification

from .data import IsClient, MAX_TICKETS_PER_HOUR, own_cases, own_leads, own_tickets
from .models import InboxSeen

MAX_FILES = 10
MAX_NAME = 60
ADD_BEFORE = (CaseStatus.FILED, CaseStatus.CLOSED)


def needs_action(case):
    """The filing that is waiting for the client: sign, pay, upload, or send documents again."""
    sig = getattr(case, 'signature', None)
    return (case.status == CaseStatus.ESIGN and bool(sig) and sig.status == 'sent') or case.status in (CaseStatus.INVOICED, CaseStatus.LINK_SHARED, CaseStatus.RESUBMISSION)


# ---------- add a document ----------
class AddDocumentView(APIView):
    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]
    parser_classes = [MultiPartParser]

    def post(self, request, case_id):
        case = own_cases(request.user).filter(case_id=case_id.upper()).first()
        if not case:
            raise Http404
        if case.status in ADD_BEFORE:
            raise ValidationError('Your return is already filed. Tell our support team if you have something more to send.')
        name = re.sub(r'\s+', ' ', str(request.data.get('name') or '')).strip()
        note = str(request.data.get('note') or '').strip()[:200]
        files = request.FILES.getlist('files')
        if len(name) < 2 or len(name) > MAX_NAME:
            raise ValidationError(f'Type the document name (up to {MAX_NAME} characters).')
        if sensitive_kind(name) or sensitive_kind(note):
            raise ValidationError('Please don’t type an SSN or account number here.')
        if not files:
            raise ValidationError('Attach at least one file.')
        if len(files) > MAX_FILES:
            raise ValidationError(f'You can send up to {MAX_FILES} files at once.')
        for f in files:  # check every file first, so a bad one leaves nothing half-saved
            if f.size > doc_services.MAX_BYTES:
                raise ValidationError(f'“{f.name}” is over 10 MB.')
            if f.size == 0:
                raise ValidationError(f'“{f.name}” is empty.')
            doc_services.sniff(doc_services.clean_name(f.name), f.read(2048))
            f.seek(0)
        if case.docs.filter(added_by_client=True).count() + len(files) > doc_services.MAX_CLIENT_DOCS * 2:
            raise ValidationError('You have added a lot of documents. Please tell our support team before adding more.')
        with transaction.atomic():
            for i, f in enumerate(files, 1):
                label = name if len(files) == 1 else f'{name} · {i} of {len(files)}'
                doc = CaseDocument.objects.create(case=case, name=label, status=DocStatus.MISSING, optional=True, added_by_client=True, remark=note)
                doc_services.save_file(doc, f, source='portal', by=None, via='Client portal', request=request)
                if note:
                    CaseDocument.objects.filter(pk=doc.pk).update(remark=note)
            text = f'{case.lead.name} added {len(files)} files for “{name}”' if len(files) > 1 else f'{case.lead.name} added “{name}”'
            text += f' · {note}' if note else ''
            CaseEvent.objects.create(case=case, kind='docs', text=text + ' (from the portal)', by_client=True)
            if case.status not in (CaseStatus.LINK_SHARED, CaseStatus.RESUBMISSION):  # after submitting, the team should look at it
                who = {case.agent, case.review_cpa, case.exec_cpa} - {None}
                from accounts.models import Profile, Role
                if case.status == CaseStatus.SUBMITTED:
                    who |= set(Profile.objects.filter(role=Role.PROCESS, status=Profile.Status.ACTIVE))
                for p in who:
                    Notification.objects.create(recipient=p, lead=case.lead, text=f'{text} after submitting · check it')
        audit.record(request, 'portal.add_doc', f'Client added {len(files)} file(s) from the portal', f'{case.case_id} · {name}')
        return Response({'added': len(files), 'name': name}, status=http.HTTP_201_CREATED)


# ---------- inbox ----------
def inbox_items(user):
    leads = own_leads(user)
    items = []
    for m in ClientMessage.objects.filter(lead__in=leads, channel='email', direction='out', delivery='sent').order_by('-at')[:30]:
        items.append({'kind': 'mail', 'id': f'm{m.pk}', 'at': m.at, 'title': m.subject or '(no subject)', 'body': m.body[:600]})
    for t in own_tickets(user).prefetch_related('messages__by'):
        agent_msgs = [m for m in t.messages.all() if m.kind == TicketMessage.Kind.AGENT]
        for m in agent_msgs:
            items.append({'kind': 'reply', 'id': f'r{m.pk}', 'at': m.at, 'title': f'Reply on {t.ticket_id} · {t.category or "Request"}', 'body': m.text[:600], 'ticket': t.ticket_id})
        if t.status == Ticket.Status.CLOSED:
            items.append({'kind': 'resolved', 'id': f'c{t.pk}', 'at': t.closed_at or t.created_at, 'title': f'Ticket {t.ticket_id} resolved', 'body': t.resolution or 'Our support team closed your request.', 'ticket': t.ticket_id})
    return sorted(items, key=lambda i: i['at'], reverse=True)[:40]


class InboxView(APIView):
    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def get(self, request):
        items = inbox_items(request.user)
        seen = InboxSeen.objects.filter(profile=request.user).values_list('at', flat=True).first()
        for i in items:
            i['new'] = seen is None or i['at'] > seen
        return Response({'items': items, 'unread': sum(1 for i in items if i['new'])})

    def post(self, request):
        InboxSeen.objects.update_or_create(profile=request.user, defaults={'at': timezone.now()})
        return Response({'ok': True})


# ---------- previous years ----------
def previous_years(user):
    """Returns filed in earlier years: closed cases in the CRM, and files brought in from the old sheet (matched by the client's email)."""
    out = []
    current = own_cases(user).exclude(status=CaseStatus.CLOSED).first()
    for c in own_cases(user).filter(status=CaseStatus.CLOSED).prefetch_related('docs', 'filing_record'):
        if current and c.tax_year >= current.tax_year:
            continue
        f = getattr(c, 'filing_record', None)
        out.append({'year': c.tax_year, 'file_no': c.file_no or c.case_id, 'return_type': c.return_type, 'filed': f.filed_at if f else c.closed_at, 'refund': c.refund_status,
                    'docs': [d.name for d in c.docs.all() if d.file], 'source': 'taxpolis'})
    emails = [e for e in own_leads(user).values_list('email_key', flat=True) if e]
    have = {o['file_no'] for o in out}
    for p in PastFile.objects.filter(email__in=emails) if emails else []:
        if p.file_no in have or (current and p.year >= current.tax_year):
            continue
        out.append({'year': p.year, 'file_no': p.file_no, 'return_type': {'REG': '1040', 'AMD': '1040-X (amendment)'}.get(p.kind, p.kind), 'filed': p.filed_on, 'refund': p.refund or None, 'docs': [], 'source': 'archive'})
    return sorted(out, key=lambda o: o['year'], reverse=True)


class PreviousYearsView(APIView):
    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def get(self, request):
        return Response({'years': previous_years(request.user), 'older': [str(y) for y in range(timezone.localdate().year - 3, timezone.localdate().year - 8, -1)], 'what': ASK_WHAT})


ASK_WHAT = ['Filed return copy', 'Documents I sent', 'Both']


class AskOlderYearView(APIView):
    """The client asks for an older year: it becomes a help request for Support."""

    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def post(self, request):
        year, what = str(request.data.get('year') or ''), request.data.get('what')
        if not re.fullmatch(r'20\d\d', year) or what not in ASK_WHAT:
            raise ValidationError('Choose the tax year and what you need.')
        lead = own_leads(request.user).filter(case__isnull=False).first() or own_leads(request.user).first()
        if not lead:
            raise Http404
        if own_tickets(request.user).filter(created_at__gt=timezone.now() - timedelta(hours=1)).count() >= MAX_TICKETS_PER_HOUR:
            raise ValidationError('You have raised several requests in the last hour. Please wait a little.')
        t = Ticket.objects.create(lead=lead, subject=f'Older year request · {year} · {what}', channel='Portal', category='Other', priority='Normal', source=Ticket.Source.CLIENT, raised_by=request.user)
        TicketMessage.objects.create(ticket=t, kind=TicketMessage.Kind.CLIENT, text=f'Please share my {what.lower()} for tax year {year}.', at=t.created_at)
        audit.record(request, 'portal.ticket', 'Client asked for an older year', f'{t.ticket_id} · {lead.name}')
        return Response({'ticket': t.ticket_id}, status=http.HTTP_201_CREATED)
