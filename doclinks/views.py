from django.http import Http404, HttpResponse

from accounts import phones
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from cases import services as cases_services
from cases.models import CaseDocument, CaseEvent
from cases.permissions import visible_cases_queryset
from cases.views import get_case
from leads.permissions import can
from messaging.models import ClientMessage
from messaging.conversations import deliver_email
from securedata.crypto import DecryptionError

from questionnaire.services import is_complete

from . import services
from .models import StoredFile

# Documents hold SSNs and bank details, so only the people who work the case may download them.
DOWNLOAD_ROLES = (Role.OWNER, Role.PROCESS, Role.CPA, Role.CALLER, Role.SUPPORT)
DOC_LABEL = {'missing': 'Needed', 'uploaded': 'Received', 'approved': 'Approved', 'rejected': 'Please send again'}
# One line telling the client what to send (matched on the document name).
HINTS = {
    'w-2': 'From each employer for {year}. A clear photo or PDF.',
    'passport / visa (i-797)': 'Photo page and the current visa or I-797 approval notice.',
    'prior-year return': 'Your {prev} return, so the CPA can carry over numbers.',
    '1098 mortgage': 'Form 1098 from your lender for {year}.',
    '1099-int / 1099-div': 'Interest and dividend statements from your banks and brokers.',
    'india bank balances (fbar)': 'Highest balance during {year} for each India account, in rupees.',
    'india rental income statement': 'Rent received and expenses for {year}.',
    'business p&l': 'Income and expenses for {year}.',
    '1099-nec': 'Each 1099-NEC you received for {year}.',
    'health insurance form 1095-a': 'From the Marketplace, if you bought insurance there.',
}


# ---- the public upload page (no sign-in: the secret link is the key) ----

class PublicView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'upload_page'

    def link_or_error(self, token):
        try:
            return services.resolve(token), None
        except services.LinkInvalid as err:
            return None, Response({'detail': str(err)}, status=err.http_status)


def page_json(link):
    case = link.case
    docs = [{'id': d.pk, 'name': d.name, 'status': d.status, 'label': DOC_LABEL[d.status], 'file': d.file or '', 'remark': d.remark if d.status in ('missing', 'rejected') else '',
             'optional': d.optional, 'added': d.added_by_client, 'hint': cases_services.help_for(d.name, case.tax_year) or HINTS.get(d.name.lower(), '').format(year=case.tax_year, prev=case.tax_year - 1),
             'accept': sorted(cases_services.accepted_types(d.name))}
            for d in case.docs.all()]
    return {'client': case.lead.name.split()[0], 'tax_year': case.tax_year, 'return_type': case.return_type, 'can_upload': services.can_upload(case),
            'docs': docs, 'needed': services.still_needed(case),
            'questions': [{'id': q.pk, 'label': q.label, 'kind': q.kind, 'help': q.help, 'options': q.options, 'required': q.required, 'value': q.value} for q in case.questions.all()],
            'questions_left': services.questions_left(case), 'questionnaire_complete': is_complete(case) or bool(case.details_skip), 'expires_at': link.expires_at, 'max_mb': services.MAX_BYTES // (1024 * 1024)}


class UploadPageView(PublicView):
    def get(self, request, token):
        link, err = self.link_or_error(token)
        if err:
            return err
        first = link.first_opened_at is None
        services.touch(link)
        if first:
            from portal.activity import record
            record('link', link.case.lead, link.case)
        return Response(page_json(link))


class UploadFileView(PublicView):
    throttle_scope = 'upload_file'

    def post(self, request, token, doc_id):
        link, err = self.link_or_error(token)
        if err:
            return err
        if int(request.META.get('CONTENT_LENGTH') or 0) > services.MAX_BYTES + 200_000:
            return Response({'detail': 'That file is over 10 MB.'}, status=http.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        case = link.case
        if not services.can_upload(case):
            raise ValidationError('These documents were already submitted. Your agent will contact you if anything is needed.')
        doc = case.docs.filter(pk=doc_id).first()
        if not doc:
            raise Http404
        if doc.status == 'approved':
            raise ValidationError('This document was already approved. Contact your agent if it needs changing.')
        uploaded = request.FILES.get('file')
        if not uploaded:
            raise ValidationError('Choose a file to upload.')
        services.check_type(doc, uploaded)
        services.save_file(doc, uploaded, source='link')
        audit.record(request, 'doclink.upload', 'Client uploaded a document', f'{case.case_id} · {doc.name}', user=None, label=f'Client · {case.lead.name}')
        return Response(page_json(services.resolve(token)))


class AddDocView(PublicView):
    throttle_scope = 'upload_file'

    def post(self, request, token):
        link, err = self.link_or_error(token)
        if err:
            return err
        doc = services.add_client_document(link.case, request.data.get('name'))
        audit.record(request, 'doclink.add_doc', 'Client added a document to send', f'{link.case.case_id} · {doc.name}', user=None, label=f'Client · {link.case.lead.name}')
        return Response(page_json(services.resolve(token)))


class AnswersView(PublicView):
    """The client answers the questions on their link (Admin → Document fields). Saved as they go; Submit needs the required ones."""
    throttle_scope = 'upload_file'

    def post(self, request, token):
        link, err = self.link_or_error(token)
        if err:
            return err
        changed = services.save_answers(link.case, request.data.get('answers'))
        if changed:
            audit.record(request, 'doclink.answers', 'Client answered link questions', f'{link.case.case_id} · {", ".join(changed)[:150]}', user=None, label=f'Client · {link.case.lead.name}')
        return Response(page_json(services.resolve(token)))


class UploadSubmitView(PublicView):
    throttle_scope = 'upload_file'

    def post(self, request, token):
        link, err = self.link_or_error(token)
        if err:
            return err
        services.submit(link.case)
        audit.record(request, 'doclink.submit', 'Client submitted documents', link.case.case_id, label=f'Client · {link.case.lead.name}')
        return Response(page_json(services.resolve(token)))


# ---- staff: make, send and turn off the link ----

def shares_of(case):
    return [e.text for e in case.history.filter(kind='link', text__startswith='Link sent by').order_by('at')][-6:]


def link_status(case):
    link = services.current(case)
    if not link:
        return {'exists': False, 'shares': shares_of(case)}
    return {'exists': True, 'shares': shares_of(case), 'live': link.live, 'created_at': link.created_at, 'expires_at': link.expires_at, 'opens': link.opens,
            'first_opened_at': link.first_opened_at, 'last_opened_at': link.last_opened_at, 'revoked': link.revoked_at is not None}


def require_link_right(user, case):
    if not (can(user, 'link', case.lead) or can(user, 'reshare', case.lead)):
        raise PermissionDenied('You can’t make a document link for this client.')


class StaffLinkView(APIView):
    def get(self, request, case_id):
        case = get_case(request, case_id)
        return Response({**link_status(case), 'can_make': can(request.user, 'link', case.lead) or can(request.user, 'reshare', case.lead)})

    def post(self, request, case_id):
        """Make a new link (the old one stops). The full link is in the answer once, and is never stored."""
        case = get_case(request, case_id)
        require_link_right(request.user, case)
        if not services.can_upload(case):
            raise ValidationError('This case is past the upload stage, so a document link isn’t needed.')
        link, url = services.create_link(case, request.user, request)
        agent = (case.agent.full_name if case.agent else request.user.full_name)
        return Response({**link_status(case), 'url': url, 'client_email': case.lead.email, 'client_name': case.lead.name, 'client_phone': phones.shown(case.lead.phone),
                         'agent_name': agent}, status=http.HTTP_201_CREATED)

    def delete(self, request, case_id):
        case = get_case(request, case_id)
        require_link_right(request.user, case)
        services.revoke(case, request)
        return Response(link_status(case))


class StaffLinkEmailView(APIView):
    """Email a link you have just made to the client. The link is sent in this request only; the server does not keep it."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        require_link_right(request.user, case)
        url = (request.data.get('url') or '').strip()
        link = services.current(case)
        if not link or not link.live or not url.startswith(services.url_for(link, '')):
            raise ValidationError('Make a new link first, then send it.')
        try:
            services.resolve(url.split('?upload=', 1)[1])
        except (services.LinkInvalid, IndexError):
            raise ValidationError('That link is not the current one. Make a new link and send that.')
        lead = case.lead
        if not lead.email:
            raise ValidationError('This client has no email address on file.')
        subject = 'Your secure link to upload your tax documents'
        body = (f'Hi {lead.name.split()[0]},\n\nPlease use this secure link to upload your documents for your {case.tax_year} tax return:\n\n{url}\n\n'
                f'The link works until {link.expires_at:%B %d}. Never send your SSN or bank details by email or chat.\n\nTeam Taxpolis')
        message = ClientMessage(lead=lead, channel='email', direction='out', subject=subject, body=body.replace(url, '[secure upload link]'), by=request.user,
                                template_name='Document link')
        try:
            deliver_email(lead, subject, body, sender=request.user)
        except Exception as error:
            from messaging.mailboxes import MailboxProblem
            message.delivery, message.error = ClientMessage.Delivery.FAILED, str(error)[:300]
            message.save()
            raise ValidationError((str(error) + ' ' if isinstance(error, MailboxProblem) else 'The email could not be delivered. ') + 'You can copy the link and send it yourself.')
        message.save()
        log_share(case, request.user, 'Email')
        audit.record(request, 'doclink.email', 'Emailed a document link', f'{case.case_id} · {lead.name}')
        return Response({'sent_to': lead.email, 'shares': shares_of(case)})


def log_share(case, by, channel):
    """One line on the case history: who sent the link, and how."""
    CaseEvent.objects.create(case=case, kind='link', text=f'Link sent by {channel} · {by.full_name}', by=by)


class StaffLinkSharedView(APIView):
    """The agent shared the link by WhatsApp or SMS from their own phone (or copied it): note it on the case."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        require_link_right(request.user, case)
        channel = request.data.get('channel')
        if channel not in ('WhatsApp', 'SMS', 'Copy'):
            raise ValidationError('Choose WhatsApp, SMS or Copy.')
        link = services.current(case)
        if not link or not link.live:
            raise ValidationError('Make a new link first.')
        if channel == 'Copy':
            return Response({'shares': shares_of(case)})
        log_share(case, request.user, channel)
        audit.record(request, 'doclink.shared', f'Shared a document link by {channel}', f'{case.case_id} · {case.lead.name}')
        return Response({'shares': shares_of(case)})


# ---- staff: download an uploaded file ----

class DownloadView(APIView):
    def get(self, request, doc_id):
        if request.user.role not in DOWNLOAD_ROLES:
            raise PermissionDenied('Your role can’t open client documents.')
        doc = CaseDocument.objects.select_related('case__lead').filter(pk=doc_id).first()
        if not doc or not visible_cases_queryset(request.user, type(doc.case).objects.filter(pk=doc.case_id)).exists():
            raise Http404
        stored = StoredFile.objects.filter(document=doc, version=int(request.query_params.get('version') or doc.version)).first()
        if not stored:
            raise Http404
        try:
            data = services.read_file(stored)
        except (FileNotFoundError, DecryptionError):
            audit.record(request, 'doc.download', 'A stored document could not be read', f'{doc.case.case_id} · {doc.name}', result='alert')
            raise Http404
        audit.record(request, 'doc.download', 'Downloaded a client document', f'{doc.case.case_id} · {doc.name} · v{stored.version}')
        response = HttpResponse(data, content_type=stored.content_type)
        response['Content-Disposition'] = f'attachment; filename="{stored.original_name}"'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'no-store'
        return response
