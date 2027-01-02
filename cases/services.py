import re
from datetime import timedelta
from decimal import Decimal, DecimalException
from django.db import transaction
from django.utils import timezone

from accounts.models import Profile, Role
from work.models import Notification, Task
from work.notify import tell
from .models import OPTIONAL_DOCS, CpaFirm, DocField, CpaFirmMember, Case, CaseDocument, CaseEvent, CaseQuote, CaseReview, CaseStatus, DocStatus

DOC_LIBRARY = [
    'W-2',
    'Passport / visa (I-797)',
    '1098 mortgage',
    '1099-INT / 1099-DIV',
    'India rental income statement',
    'India bank balances (FBAR)',
    'Business P&L',
    '1099-NEC',
    'Prior-year return',
    'Health insurance form 1095-A',
]


def library_names():
    """The documents agents can pick from: the active document fields (or the built-in list if none have been set up)."""
    names = list(DocField.objects.filter(active=True, kind='file').values_list('name', flat=True))
    return names or DOC_LIBRARY


def docs_for_return(return_type: str):
    """Initial checklist of documents for a return type: every active field that is added to all links, or to this kind of return."""
    fields = DocField.objects.filter(active=True, kind='file')
    if not fields.exists():  # nothing set up yet: the built-in rules
        docs = ['W-2', 'Passport / visa (I-797)']
        if 'FBAR' in return_type:
            docs.append('India bank balances (FBAR)')
        if 'Business' in return_type:
            docs.extend(['Business P&L', '1099-NEC'])
        return docs + ['Prior-year return']
    return [f.name for f in fields if applies(f, return_type)]


def applies(field, return_type):
    """Is this field added to a new link for this return type by itself?"""
    return field.auto == 'all' or (field.auto == 'tags' and any(re.search(re.escape(t), return_type or '', re.I) for t in field.tags))


def add_link_questions(case):
    """The questions from Admin → Document fields that apply to this case's return type, copied onto the case for the client to answer."""
    from .models import CaseQuestion
    for i, f in enumerate(f for f in DocField.objects.filter(active=True).exclude(kind='file') if applies(f, case.return_type)):
        try:
            help_text = f.help.format(year=case.tax_year, prev=case.tax_year - 1)
        except (KeyError, IndexError, ValueError):  # a stray { in the help text: show it as written
            help_text = f.help
        CaseQuestion.objects.create(case=case, field=f, label=f.name, kind=f.kind, help=help_text,
                                    options=list(f.options), required=f.required, order=i)


def is_optional(name):
    """Whether a document of this name may stay missing: its field says so (or, with no field, the built-in list does)."""
    field = DocField.objects.filter(name__iexact=name, kind='file').first()
    return (not field.required) if field else name.lower() in OPTIONAL_DOCS


def help_for(name, year):
    field = DocField.objects.filter(name__iexact=name, kind='file').first()
    return field.help.format(year=year, prev=year - 1) if field and field.help else None


def accepted_types(name):
    """The file types allowed for a document (every type when it has no field of its own)."""
    field = DocField.objects.filter(name__iexact=name, kind='file').first()
    return set(field.accept) if field and field.accept else {'PDF', 'JPG', 'PNG'}



@transaction.atomic
def clean_doc_names(names):
    """The agent's chosen documents: trimmed, no repeats, short names, at most 30."""
    out = []
    for n in names or []:
        n = re.sub(r'\s+', ' ', str(n)).strip()
        if n and len(n) <= 60 and n.lower() not in {x.lower() for x in out}:
            out.append(n)
    return out[:30]


def get_or_create_case(lead, by, return_type='Federal + State', docs=None):
    """Finds or creates a case for a lead with its document checklist (the agent's choice, or the usual one for the return type)."""
    if hasattr(lead, 'case'):
        return lead.case, False

    case_id = Case.allocate_case_id()
    match = re.search(r'\d+', case_id)
    suffix = match.group(0) if match else '1000'
    ref_code = f'REF{suffix}'

    agent = lead.owner or (by if by.role == Role.CALLER else None)

    case = Case.objects.create(
        case_id=case_id,
        lead=lead,
        agent=agent,
        ref_code=ref_code,
        return_type=return_type,
        status=CaseStatus.LINK_SHARED,
        status_since=timezone.now(),
        old_file_nos=lead.old_file_nos,  # file numbers that came with the lead (an upload of existing clients)
    )

    # Initial checklist
    for name in (clean_doc_names(docs) or docs_for_return(return_type)):
        CaseDocument.objects.create(case=case, name=name, status=DocStatus.MISSING, optional=is_optional(name))
    add_link_questions(case)
    _onboarding_answers(case, lead)

    CaseEvent.objects.create(
        case=case,
        kind='link',
        text=f'Document link shared with {lead.name}',
        by=by,
        at=timezone.now(),
    )

    return case, True


@transaction.atomic
def add_document_request(case, name: str, by):
    """Add another document to the case checklist."""
    name = name.strip()
    doc, created = CaseDocument.objects.get_or_create(
        case=case, name=name, defaults={'status': DocStatus.MISSING, 'optional': is_optional(name)}
    )
    if created:
        CaseEvent.objects.create(
            case=case,
            kind='docs',
            text=f'Document requested: {name}',
            by=by,
            at=timezone.now(),
        )
    return doc


@transaction.atomic
def review_document(case, doc_id: int, ok: bool, remark: str = ''):
    """Process review: approve or flag an individual document."""
    doc = case.docs.get(pk=doc_id)
    doc.status = DocStatus.APPROVED if ok else DocStatus.REJECTED
    doc.remark = '' if ok else remark.strip()
    doc.save(update_fields=['status', 'remark'])
    return doc


@transaction.atomic
def approve_all_uploaded(case):
    """Approve all documents currently in uploaded state."""
    case.docs.filter(status=DocStatus.UPLOADED).update(status=DocStatus.APPROVED, remark='')


def _require_questionnaire_complete(case, action='Case not advanced'):
    from questionnaire.services import is_complete, load, missing, prefill

    from .caserules import questionnaire_required

    # Returning clients (the case has old file numbers) carry on without it: the client's decision. The Owner can turn the rule off (Admin → Case rules).
    # The agent may also skip the details with a reason (Take details → Skip details); the team then fills them in.
    if questionnaire_required() and not (case.old_file_nos or '').strip() and not case.details_skip and not is_complete(case):
        answers = {**prefill(case), **load(case)}
        count = len(missing(answers))
        remaining = f'{count} required answer{"s" if count != 1 else ""} remain'
        raise ValueError(f'{action}: the questionnaire is incomplete ({remaining}). Complete all required questions, '
                         'or skip the details with a reason (Take details → Skip details), then try again.')


@transaction.atomic
def external_documents_received(case, by):
    """Mark missing documents as received from WhatsApp/email/in person, and submit for review."""
    _require_questionnaire_complete(case)
    for doc in case.docs.filter(status=DocStatus.MISSING):
        safe_name = re.sub(r'\W+', '_', doc.name).lower() + '.pdf'
        doc.status = DocStatus.UPLOADED
        doc.file = safe_name
        doc.version = max(1, doc.version + 1)
        doc.uploaded_at = timezone.now()
        doc.via = 'WhatsApp / email'
        doc.save()

    case.status = CaseStatus.SUBMITTED
    case.status_since = timezone.now()
    case.save(update_fields=['status', 'status_since'])

    CaseEvent.objects.create(
        case=case,
        kind='submit',
        text='Documents received from external sources; sent for review',
        by=by,
        at=timezone.now(),
    )

    # Task for the Process team
    Task.objects.create(
        title=f'Document review: {case.lead.name}',
        role=Role.PROCESS,
        lead=case.lead,
        due_at=timezone.now() + timedelta(days=1),
    )
    tell(f'{case.lead.name} sent to Process by {by.full_name} · documents received from WhatsApp / email', case.lead, roles=[Role.PROCESS, Role.OWNER], skip=by)
    return case


def link_review_on():
    """Owner's switch (Document fields): documents from the link wait for the agent before Process sees them. On unless switched off."""
    from visibility.models import Rule
    row = Rule.objects.filter(key='flow').first()
    return bool((row.data if row else {}).get('link_review', True))


LINK_REVIEW_TASK = 'Review documents and send to Process: '


@transaction.atomic
def client_submit(case, by_client=True):
    """Client pressed Submit on the upload portal. With the review switch on, the submission stays with the agent first."""
    _require_questionnaire_complete(case)
    if by_client and link_review_on() and case.status in (CaseStatus.LINK_SHARED, CaseStatus.RESUBMISSION):
        now = timezone.now()
        case.docs_in_at = now
        case.docs_in_count = case.docs.exclude(status=DocStatus.MISSING).count()
        case.save(update_fields=['docs_in_at', 'docs_in_count'])
        CaseEvent.objects.create(case=case, kind='submit', by_client=True, at=now,
                                 text='Client submitted documents from the link · waiting for the agent to review' + (f' · round {case.round}' if case.round > 1 else ''))
        if case.agent:
            Task.objects.create(title=LINK_REVIEW_TASK + case.lead.name, assignee=case.agent, lead=case.lead, due_at=now + timedelta(hours=4))
            Notification.objects.create(recipient=case.agent, text=f'{case.lead.name} uploaded documents · review them and send to Process', lead=case.lead)
        else:
            for owner in Profile.objects.filter(role=Role.OWNER, status=Profile.Status.ACTIVE):
                Notification.objects.create(recipient=owner, text=f'{case.lead.name} uploaded documents · no agent assigned', lead=case.lead)
        from portal.activity import record
        record('submit', case.lead, case)
        return case
    case.status = CaseStatus.SUBMITTED
    case.status_since = timezone.now()
    case.save(update_fields=['status', 'status_since'])

    CaseEvent.objects.create(
        case=case,
        kind='submit',
        text='Client submitted documents',
        by_client=True,
        at=timezone.now(),
    )

    Task.objects.create(
        title=f'Document review: {case.lead.name}',
        role=Role.PROCESS,
        lead=case.lead,
        due_at=timezone.now() + timedelta(days=1),
    )
    tell(f'{case.lead.name} submitted documents' + (' (resubmission)' if case.round > 1 else ''), case.lead,
         roles=[Role.PROCESS, Role.OWNER], people=[case.agent])
    return case


def _clear_docs_in(case):
    case.docs_in_at, case.docs_in_count = None, 0
    case.save(update_fields=['docs_in_at', 'docs_in_count'])
    Task.objects.filter(lead=case.lead, done=False, title__startswith=LINK_REVIEW_TASK).update(done=True, done_at=timezone.now())


@transaction.atomic
def agent_send_to_process(case, by):
    """The agent checked what the client sent from the link and moves the file to Process."""
    _require_questionnaire_complete(case)
    if not case.docs_in_at:
        raise ValueError('There are no new documents from the client waiting for review.')
    _clear_docs_in(case)
    case.status = CaseStatus.SUBMITTED
    case.status_since = timezone.now()
    case.save(update_fields=['status', 'status_since'])
    CaseEvent.objects.create(case=case, kind='agent', text='Agent reviewed the client’s documents and sent them to Process', by=by, at=timezone.now())
    Task.objects.create(title=f'Document review: {case.lead.name}', role=Role.PROCESS, lead=case.lead, due_at=timezone.now() + timedelta(days=1))
    tell(f'{case.lead.name} sent to Process by {by.full_name}', case.lead, roles=[Role.PROCESS, Role.OWNER], skip=by)
    return case


@transaction.atomic
def reopen_for_client(case, by, note):
    """The agent saw a problem and lets the client send again; nothing has gone to Process."""
    if not case.docs_in_at:
        raise ValueError('There are no new documents from the client waiting for review.')
    _clear_docs_in(case)
    CaseEvent.objects.create(case=case, kind='agent', text='Agent asked the client to send documents again' + (f': {note}' if note else ''), by=by, at=timezone.now())
    return case


def firm_for(cpa):
    """The firm whose file number series a CPA's files use: their own firm, or the default firm."""
    link = CpaFirmMember.objects.filter(profile=cpa).select_related('firm').first()
    return link.firm if link else CpaFirm.objects.filter(is_default=True).first()


def _number_of(file_no, prefix):
    head, _, tail = (file_no or '').partition('-')
    return int(tail) if head == prefix and tail.isdigit() else None


def next_file_no(firm):
    """The next free file number in a firm's series (never one already used, even if the saved counter was set lower)."""
    if not firm:
        return Case.allocate_file_no()
    used = [n for n in (_number_of(f, firm.prefix) for f in Case.objects.filter(file_no__startswith=firm.prefix + '-').values_list('file_no', flat=True)) if n]
    return f'{firm.prefix}-{max([firm.next_number] + [n + 1 for n in used]):04d}'


def claim_file_no(file_no):
    """A file number was given to a case: move that firm's counter past it."""
    for firm in CpaFirm.objects.select_for_update():
        n = _number_of(file_no, firm.prefix)
        if n and n >= firm.next_number:
            firm.next_number = n + 1
            firm.save(update_fields=['next_number'])


@transaction.atomic
def correct_file_no(case, value):
    """Fix a mistyped current file number. It must be new, valid and unused; it is also dropped from the old-numbers list if it was there."""
    from .filetypes import OLD_NO_RE, old_list, set_old_nos
    no = str(value or '').strip().upper()
    if not OLD_NO_RE.match(no):
        raise ValueError(f'"{no}" is not a valid file number (letters, digits, - and /, 3 to 24 characters).')
    if no == case.file_no:
        return no
    if Case.objects.exclude(pk=case.pk).filter(file_no=no).exists():
        raise ValueError(f'File number {no} is already used by another file.')
    case.file_no = no
    case.save(update_fields=['file_no'])
    claim_file_no(no)
    if no in old_list(case):
        set_old_nos(case, [x for x in old_list(case) if x != no])
    return no


@transaction.atomic
def approve_case(case, cpa: Profile, by: Profile, file_no: str = None):
    """Process team approves all documents and forwards to CPA for quoting."""
    _require_questionnaire_complete(case)
    if case.docs.filter(status=DocStatus.REJECTED).exists():
        raise ValueError('Cannot approve case with flagged/rejected documents.')
    if case.docs.filter(status=DocStatus.MISSING, optional=False).exists():
        raise ValueError('Cannot approve case with missing documents.')

    file_no = (file_no or case.file_no or next_file_no(firm_for(cpa))).strip().upper()
    conflict = Case.objects.exclude(pk=case.pk).filter(file_no=file_no).exists()
    if conflict:
        raise ValueError(f'File number {file_no} is already used by another file.')

    back = case.cpa_back
    case.file_no = file_no
    claim_file_no(file_no)
    case.review_cpa = cpa
    case.status = CaseStatus.CPA_REVIEW
    case.status_since = timezone.now()
    case.cpa_back = None
    case.save(update_fields=['file_no', 'review_cpa', 'status', 'status_since', 'cpa_back'])
    if back:
        CaseEvent.objects.create(case=case, kind='review', text=f'Re-checked after the CPA’s remarks · back to {cpa.full_name}', by=by, at=timezone.now())
        if cpa.pk != back.get('by_id') and back.get('by_id'):
            Notification.objects.create(recipient_id=back['by_id'], text=f'{case.lead.name} was re-checked and given to {cpa.full_name}', lead=case.lead)

    CaseReview.objects.create(
        case=case,
        round=case.round,
        by=by,
        result='approved',
        remarks='Documents verified.',
        rejected_docs=[],
        at=timezone.now(),
    )

    CaseEvent.objects.create(
        case=case,
        kind='review',
        text=f'Verified by {by.full_name} and forwarded to {cpa.full_name}',
        by=by,
        at=timezone.now(),
    )

    # Complete Process tasks
    Task.objects.filter(lead=case.lead, role=Role.PROCESS, done=False).update(
        done=True, done_at=timezone.now()
    )

    # Assign task & notification to CPA
    Task.objects.create(
        title=f'Prepare quotation: {case.lead.name} ({case.file_no})',
        assignee=cpa,
        lead=case.lead,
        due_at=timezone.now() + timedelta(days=2),
    )
    Notification.objects.create(
        recipient=cpa,
        text=f'New case assigned for quote: {case.lead.name} ({case.file_no})',
        lead=case.lead,
    )
    tell(f'{case.lead.name} documents approved · sent to {cpa.full_name}', case.lead, roles=[Role.OWNER], skip=by)
    return case


@transaction.atomic
def return_case(case, remarks: str, by: Profile):
    """Process team returns case to agent with remarks about flagged documents."""
    remarks = remarks.strip()
    if not remarks:
        raise ValueError('Add remarks explaining what needs to be corrected.')

    rejected_docs = list(case.docs.filter(status=DocStatus.REJECTED).values_list('name', flat=True))
    if not rejected_docs:
        raise ValueError('Flag at least one document before returning.')
    back = case.cpa_back
    if back and 'CPA' not in remarks:  # the agent sees what the CPA asked for
        remarks = f"{remarks} (CPA {back['by']}: {back['remarks']})"

    case.status = CaseStatus.RETURNED
    case.status_since = timezone.now()
    case.save(update_fields=['status', 'status_since'])

    CaseReview.objects.create(
        case=case,
        round=case.round,
        by=by,
        result='returned',
        remarks=remarks,
        rejected_docs=rejected_docs,
        at=timezone.now(),
    )

    CaseEvent.objects.create(
        case=case,
        kind='review',
        text=f'Returned to agent: {remarks}',
        by=by,
        at=timezone.now(),
    )

    # Complete Process tasks
    Task.objects.filter(lead=case.lead, role=Role.PROCESS, done=False).update(
        done=True, done_at=timezone.now()
    )

    # Assign follow-up task to Agent
    if case.agent:
        Task.objects.create(
            title=f'Correct documents returned by Process: {case.lead.name}',
            assignee=case.agent,
            lead=case.lead,
            due_at=timezone.now() + timedelta(hours=4),
        )
        Notification.objects.create(
            recipient=case.agent,
            text=f'Case returned by Process: {case.lead.name} ({remarks})'[:300],
            lead=case.lead,
        )
    tell(f'{case.lead.name} returned to the agent: {remarks}', case.lead, roles=[Role.OWNER], skip=by)
    return case


@transaction.atomic
def request_resubmission(case, note: str, channel: str, by: Profile):
    """Agent contacted client; requests resubmission for next review round."""
    case.round += 1
    case.status = CaseStatus.RESUBMISSION
    case.status_since = timezone.now()
    case.save(update_fields=['round', 'status', 'status_since'])

    CaseEvent.objects.create(
        case=case,
        kind='agent',
        text=f'Client contacted by {channel}; resubmission requested · {note}',
        by=by,
        at=timezone.now(),
    )

    # Complete agent's return correction task
    if case.agent:
        Task.objects.filter(lead=case.lead, assignee=case.agent, done=False).update(
            done=True, done_at=timezone.now()
        )
    return case


@transaction.atomic
def _optional_money(value, label):
    if value in (None, ''):
        return None
    try:
        amount = Decimal(str(value)).quantize(Decimal('0.01'))
    except (ValueError, TypeError, DecimalException):
        raise ValueError(f'Enter a valid {label}.')
    if amount < 0 or amount > 1000000:
        raise ValueError(f'Enter a valid {label}.')
    return amount


def submit_quotation(case, lines: list, note: str, by: Profile, fee_min=None, fee_max=None, last_fee=None):
    """CPA submits quotation for tax filing services, advancing case to Billing."""
    _require_questionnaire_complete(case)
    if not lines or not isinstance(lines, list):
        raise ValueError('Provide at least one quote service line.')

    cleaned_lines = []
    total = Decimal('0')
    for l in lines:
        svc = str(l.get('svc', '')).strip()
        if not svc:
            raise ValueError('Each line needs a service description.')
        try:
            amt = Decimal(str(l.get('amt', 0)))
        except (ValueError, TypeError, DecimalException):
            raise ValueError(f'Invalid amount for {svc}.')
        if amt <= 0:
            raise ValueError(f'Amount for {svc} must be greater than zero.')
        cleaned_lines.append({'svc': svc, 'amt': float(amt)})
        total += amt

    fee_min, fee_max, last_fee = _optional_money(fee_min, 'minimum fee'), _optional_money(fee_max, 'maximum fee'), _optional_money(last_fee, 'last year fee')
    if fee_max is not None and fee_max <= 0:
        raise ValueError('Enter a valid maximum fee.')
    if fee_min is not None and fee_max is not None and fee_min > fee_max:
        raise ValueError('The minimum fee can’t be more than the maximum fee.')
    if fee_min is not None and total < fee_min:
        raise ValueError('The estimation fee is below the minimum fee.')
    if fee_max is not None and total > fee_max:
        raise ValueError('The estimation fee is above the maximum fee.')

    quote, _ = CaseQuote.objects.update_or_create(
        case=case,
        defaults={
            'by': by,
            'lines': cleaned_lines,
            'note': note.strip(),
            'total_amount': total,
            'fee_min': fee_min, 'fee_max': fee_max, 'last_fee': last_fee,
        }
    )

    case.status = CaseStatus.BILLING
    case.status_since = timezone.now()
    case.save(update_fields=['status', 'status_since'])

    CaseEvent.objects.create(
        case=case,
        kind='quote',
        text=f'CPA quotation submitted: ${total:,.2f}',
        by=by,
        at=timezone.now(),
    )

    # Complete CPA quotation task
    Task.objects.filter(lead=case.lead, assignee=by, done=False).update(
        done=True, done_at=timezone.now()
    )

    # Create task for Billing team
    Task.objects.create(
        title=f'Review invoice and share link: {case.lead.name} ({case.file_no or case.case_id})',
        role=Role.BILLING,
        lead=case.lead,
        due_at=timezone.now() + timedelta(days=1),
    )
    tell(f'Quotation for {case.lead.name} ready for billing review', case.lead, roles=[Role.BILLING, Role.OWNER], skip=by)

    return quote


CPA_BACK_WHY = ['Document missing', 'Document unclear or wrong', 'Document is for the wrong tax year', 'Need more information from the client',
                'File type or filing is wrong', 'Other']


@transaction.atomic
def cpa_send_back(case, by: Profile, why, remarks, doc_ids, other, want):
    """The CPA finds something missing or wrong before quoting and sends the file back to Process with remarks."""
    if case.status != CaseStatus.CPA_REVIEW:
        raise ValueError('Only a file waiting for the CPA\'s quote can be sent back.')
    remarks = str(remarks or '').strip()
    if why not in CPA_BACK_WHY:
        raise ValueError('Pick a reason.')
    if len(remarks) < 5:
        raise ValueError('Add remarks so Process knows what to fix.')
    if want not in ('agent', 'fix'):
        raise ValueError('Say what Process should do.')
    other = str(other or '').strip()[:200]
    docs = list(case.docs.filter(pk__in=[int(d) for d in (doc_ids or []) if str(d).isdigit()]))
    now = timezone.now()
    for d in docs:
        d.status, d.remark = DocStatus.REJECTED, remarks
        d.save(update_fields=['status', 'remark'])
    last = case.reviews.filter(result='approved').order_by('-at').first()
    to = last.by if last and last.by and last.by.role == Role.PROCESS and last.by.status != Profile.Status.DEACTIVATED else None
    case.cpa_back = {'by': by.full_name, 'by_id': by.pk, 'at': now.isoformat(), 'why': why, 'remarks': remarks, 'docs': [d.name for d in docs], 'other': other, 'want': want}
    case.status, case.status_since = CaseStatus.SUBMITTED, now
    case.save(update_fields=['cpa_back', 'status', 'status_since'])
    Task.objects.filter(lead=case.lead, assignee__role=Role.CPA, done=False).update(done=True, done_at=now)
    Task.objects.create(title=f'Re-check {case.lead.name} · sent back by {by.full_name} (CPA)', assignee=to, role=Role.PROCESS, lead=case.lead,
                        due_at=now + timedelta(hours=4 if want == 'agent' else 8))
    detail = f'{why}: {remarks}' + (f' · {", ".join(d.name for d in docs)}' if docs else '') + (f' · also needs: {other}' if other else '')
    CaseEvent.objects.create(case=case, kind='review', text=f'Sent back to Process by {by.full_name} (CPA) · {detail}', by=by, at=now)
    text = f'{by.full_name} (CPA) sent {case.lead.name} back to Process: {why} · {remarks}'
    for p in Profile.objects.filter(role__in=[Role.PROCESS, Role.OWNER], status=Profile.Status.ACTIVE):
        if to is None or p.pk == to.pk or p.role == Role.OWNER:
            Notification.objects.create(recipient=p, text=text[:300], lead=case.lead)
    return case


def _onboarding_answers(case, lead):
    """A client who signed up step by step already told us their marital status, visa and kinds of income: start their questionnaire with those."""
    import json
    from portal.models import Signup
    from portal.onboarding import questionnaire
    from questionnaire.models import Questionnaire
    su = Signup.objects.filter(lead=lead).only('answers').first()
    filled = questionnaire(su.answers) if su else {}
    if filled and not Questionnaire.objects.filter(case=case).exists():
        Questionnaire.objects.create(case=case, answers=json.dumps(filled))
