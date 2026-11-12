"""Sample data for the real database.

Every row made here is marked as demo data by a fake address ending in
@demo.taxpolis.test, so `seed_demo --wipe` can remove exactly these rows and
never touches anything real. Each phase of the backend adds its own section.
"""
import random
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from accounts.models import Profile, Role
from billing.models import Invoice, Payment, Referral
from filing.models import CaseFiling, ClientInformed
from cases.models import Case, CaseDocument, CaseEvent, CaseQuote, CaseReview, CaseStatus, DocStatus
from cases import services as case_services
from compliance.models import Incident, Warning
from hr.models import Advance, Appraisal, Attendance, Employee, Letter, LeaveRequest, PunchRequest
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo
from chat.models import Channel, Member, Message
from esign.models import SignatureContact, SignatureRequest
from leads.models import Lead, LeadEvent, LeadSource, Status, Visa, US_STATES
from securedata.models import ProtectedDetails
from messaging.models import Article, ClientMessage, MessageTemplate, StrayMessage
from tickets.models import Ticket, TicketMessage
from inhouse.models import DUE_HOURS, InhouseMessage, InhouseTicket
from work.models import Notification, Task

DEMO_DOMAIN = 'demo.taxpolis.test'
STRAY_PREFIX = '155501'  # fictional 555-01xx numbers, so a wipe finds exactly the sample unknown WhatsApp numbers

STAFF = [
    ('Anita K.', Role.CALLER), ('Rahul M.', Role.CALLER), ('Priya S.', Role.CALLER), ('Vikram D.', Role.CALLER),
    ('Nandini P.', Role.PROCESS), ('Kiran B.', Role.BILLING), ('Farah S.', Role.SUPPORT),
    ('Meera Rao', Role.CPA), ('Suresh Iyer', Role.CPA), ('Sana R.', Role.COMPLIANCE), ('Asha T.', Role.HR),
]
NAMES = [
    'Aarav Mehta', 'Sneha Iyer', 'Karthik Rao', 'Divya Nair', 'Rohit Sharma', 'Ananya Reddy', 'Vivek Gupta', 'Meera Pillai',
    'Siddharth Jain', 'Pooja Desai', 'Arjun Menon', 'Kavya Hegde', 'Nikhil Patel', 'Shruti Kulkarni', 'Manish Verma',
    'Lakshmi Narayan', 'Tarun Shetty', 'Nisha Bhat', 'Harsh Agarwal', 'Rekha Joshi', 'Sameer Khan', 'Deepa Krishnan',
    'Varun Malhotra', 'Ishita Banerjee', 'Aditya Rao', 'Pallavi Singh', 'Gaurav Kapoor', 'Swati Nambiar', 'Mohan Das', 'Jyoti Shah',
]
STATES = ['California', 'Texas', 'New Jersey', 'Illinois', 'Washington', 'Massachusetts', 'Georgia', 'Florida', 'Virginia',
          'Arizona', 'Michigan', 'North Carolina', 'New York']
NOTES = ['Wants to file with FBAR for India accounts.', 'Moved states mid-year; two W-2s.', 'Has rental income in India.',
         'Asked for a callback after 6 PM.', 'Referred by a friend. Filing jointly.', 'First year in the US.', '']
STATUS_MIX = ([Status.NEW] * 30 + [Status.NO_ANSWER] * 15 + [Status.CALLBACK] * 10 + [Status.INTERESTED] * 15
              + [Status.NOT_INTERESTED] * 8 + [Status.WRONG] * 3 + [Status.DNC] * 4)


def is_demo_email(email):
    return (email or '').lower().endswith('@' + DEMO_DOMAIN)


def has_demo_data():
    return Profile.objects.filter(email__iendswith='@' + DEMO_DOMAIN).exists() or Lead.objects.filter(email_key__endswith='@' + DEMO_DOMAIN).exists()


@transaction.atomic
def wipe():
    """Remove only the demo rows. Cases, leads and demo staff."""
    Referral.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).delete()  # cases cannot go while invoices or referrals point at them
    Invoice.objects.filter(case__lead__email_key__endswith='@' + DEMO_DOMAIN).delete()
    Case.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).delete()
    StrayMessage.objects.filter(phone__startswith=STRAY_PREFIX).delete()  # sample unknown WhatsApp numbers
    from filing.models import PastFile
    PastFile.objects.filter(note='[sample]').delete()  # sample old-sheet files
    # Any chat with a demo person in it (the real Owner's chats with real colleagues are left alone).
    Channel.objects.filter(members__profile__email__iendswith='@' + DEMO_DOMAIN).distinct().delete()
    # Templates and articles made by demo staff (their rows would otherwise be left behind without an author).
    MessageTemplate.objects.filter(created_by__email__iendswith='@' + DEMO_DOMAIN).delete()
    Article.objects.filter(created_by__email__iendswith='@' + DEMO_DOMAIN).delete()
    Incident.objects.filter(owner__email__iendswith='@' + DEMO_DOMAIN).delete()
    leads = Lead.objects.filter(email_key__endswith='@' + DEMO_DOMAIN).delete()[0]
    people = Profile.objects.filter(email__iendswith='@' + DEMO_DOMAIN).delete()[0]
    return {'rows removed (leads and what hangs off them)': leads, 'rows removed (demo staff and what hangs off them)': people}


def _staff():
    out = []
    for i, (name, role) in enumerate(STAFF):
        email = f'{name.lower().replace(" ", ".").replace("..", ".").rstrip(".")}@{DEMO_DOMAIN}'
        out.append(Profile.objects.create(email=email, full_name=name, role=role, status=Profile.Status.ACTIVE))
    return out


@transaction.atomic
def seed(lead_count=120):
    rng = random.Random(42)
    now = timezone.now()
    staff = _staff()
    demo_agents = [p for p in staff if p.role == Role.CALLER]
    real = list(Profile.objects.exclude(email__iendswith='@' + DEMO_DOMAIN).filter(status__in=['active', 'invited']))
    real_agents = [p for p in real if p.role == Role.CALLER]
    owner = next((p for p in real if p.role == Role.OWNER), None)
    sources = list(LeadSource.objects.filter(prefix__in=['MT', 'REF', 'WEB', 'GA', 'HUB', 'LI']))
    weights = [8, 3, 3, 2, 2, 1]
    visas = [v for v, _ in Visa.choices]

    # The agents who get leads: the demo agents, plus every real agent so a real sign-in has something to work.
    agents = demo_agents + real_agents
    created = []
    for n in range(lead_count):
        name = NAMES[n % len(NAMES)] + ('' if n < len(NAMES) else f' {chr(65 + n // len(NAMES))}.')
        status = rng.choice(STATUS_MIX)
        unassigned = rng.random() < 0.08
        owner_agent = None if unassigned else (real_agents[n % len(real_agents)] if real_agents and n % 10 == 0 else rng.choice(demo_agents))
        age_days = rng.random() * 28
        when = now - timedelta(days=age_days)
        lead = Lead.objects.create(
            name=name, email=f'{name.lower().replace(" ", ".").replace("..", ".").rstrip(".")}{n}@{DEMO_DOMAIN}',
            phone=f'408555{100 + n:04d}'[-10:], visa=rng.choice(visas), state=rng.choice(STATES),
            source=rng.choices(sources, weights)[0], owner=owner_agent, status=status,
            callback_at=(now + timedelta(hours=rng.choice([-5, -2, 1, 6, 26]))) if status == Status.CALLBACK else None,
            consent_call=status != Status.DNC, consent_whatsapp=rng.random() > 0.15, notes=rng.choice(NOTES),
            created_by=owner or (agents[0] if agents else None),
        )
        touched = when + timedelta(hours=rng.random() * 40) if status != Status.NEW else when
        Lead.objects.filter(pk=lead.pk).update(created_at=when, last_touch_at=min(touched, now))
        LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.CREATED, text='Lead created (sample data)', by=owner)
        if owner_agent:
            LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.ASSIGNED, text=f'Assigned to {owner_agent.full_name}', by=owner)
        if status != Status.NEW:
            LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.STATUS, text=f'Status set to {Status(status).label}', by=owner_agent)
        LeadEvent.objects.filter(lead=lead).update(at=when + timedelta(minutes=5))
        if owner_agent and status == Status.NEW:
            Task.objects.create(title=f'First call: {lead.name}', assignee=owner_agent, due_at=when + timedelta(days=1), lead=lead)
        created.append(lead)

    # Seed sample cases across workflow stages for Phase D
    interested = [l for l in created if l.status in (Status.INTERESTED, Status.CALLBACK, Status.CLIENT)][:8]
    cpas = [p for p in staff if p.role == Role.CPA]
    process_staff = next((p for p in staff if p.role == Role.PROCESS), staff[0])
    return_types = ['Federal + State', 'Federal + FBAR', 'Federal + State + FATCA', 'Federal + Business']

    for idx, lead in enumerate(interested):
        case_id = f'TX-{4101 + idx}'
        ref_code = f'REF{2101 + idx}'
        ret = return_types[idx % len(return_types)]

        if idx in (0, 1):  # Submitted for Process review
            case = Case.objects.create(
                case_id=case_id, lead=lead, agent=lead.owner, ref_code=ref_code,
                return_type=ret, status=CaseStatus.SUBMITTED, round=(2 if idx == 1 else 1),
                status_since=now - timedelta(hours=3 + idx * 8),
            )
            for dname in case_services.docs_for_return(ret):
                CaseDocument.objects.create(
                    case=case, name=dname, status=DocStatus.UPLOADED, file=f'{dname.lower().replace(" ", "_")}.pdf',
                    version=1, uploaded_at=now - timedelta(hours=4 + idx * 8)
                )
            CaseEvent.objects.create(case=case, kind='submit', text='Client submitted documents', by_client=True, at=now - timedelta(hours=3 + idx * 8))
            Task.objects.create(title=f'Document review: {lead.name}', role=Role.PROCESS, lead=lead, due_at=now + timedelta(days=1))
        elif idx == 2:  # Returned to agent
            case = Case.objects.create(
                case_id=case_id, lead=lead, agent=lead.owner, ref_code=ref_code,
                return_type=ret, status=CaseStatus.RETURNED, round=1,
                status_since=now - timedelta(hours=14),
            )
            docs = case_services.docs_for_return(ret)
            for d_idx, dname in enumerate(docs):
                is_rej = (d_idx == 0)
                CaseDocument.objects.create(
                    case=case, name=dname, status=(DocStatus.REJECTED if is_rej else DocStatus.UPLOADED),
                    file=f'{dname.lower().replace(" ", "_")}.pdf', version=1, uploaded_at=now - timedelta(days=1),
                    remark=('Image cropped or blurry. Upload every page.' if is_rej else '')
                )
            CaseReview.objects.create(
                case=case, round=1, by=process_staff, result='returned', remarks='Please get clearer scan of W-2',
                rejected_docs=[docs[0]], at=now - timedelta(hours=14)
            )
            CaseEvent.objects.create(case=case, kind='review', text='Returned to agent: Please get clearer scan of W-2', by=process_staff, at=now - timedelta(hours=14))
            if lead.owner:
                Task.objects.create(title=f'Correct documents returned by Process: {lead.name}', assignee=lead.owner, lead=lead, due_at=now + timedelta(hours=4))
        elif idx == 3:  # Resubmission
            case = Case.objects.create(
                case_id=case_id, lead=lead, agent=lead.owner, ref_code=ref_code,
                return_type=ret, status=CaseStatus.RESUBMISSION, round=2,
                status_since=now - timedelta(hours=6),
            )
            for dname in case_services.docs_for_return(ret):
                CaseDocument.objects.create(case=case, name=dname, status=DocStatus.MISSING)
            CaseEvent.objects.create(case=case, kind='agent', text='Client contacted by Phone call; resubmission requested', by=lead.owner, at=now - timedelta(hours=6))
        elif idx == 4:  # CPA review
            case = Case.objects.create(
                case_id=case_id, file_no=f'TP-{idx + 1:04d}', lead=lead, agent=lead.owner,
                review_cpa=cpas[0] if cpas else None, ref_code=ref_code, return_type=ret,
                status=CaseStatus.CPA_REVIEW, round=1, status_since=now - timedelta(days=1),
            )
            for dname in case_services.docs_for_return(ret):
                CaseDocument.objects.create(case=case, name=dname, status=DocStatus.APPROVED, file=f'{dname.lower().replace(" ", "_")}.pdf', version=1, uploaded_at=now - timedelta(days=2))
            CaseReview.objects.create(case=case, round=1, by=process_staff, result='approved', remarks='Documents verified.', at=now - timedelta(days=1))
            CaseEvent.objects.create(case=case, kind='review', text=f'Verified by {process_staff.full_name} and forwarded to {cpas[0].full_name if cpas else "CPA"}', by=process_staff, at=now - timedelta(days=1))
            if cpas:
                Task.objects.create(title=f'Prepare quotation: {lead.name} ({case.file_no})', assignee=cpas[0], lead=lead, due_at=now + timedelta(days=2))
        else:  # Link shared
            case = Case.objects.create(
                case_id=case_id, lead=lead, agent=lead.owner, ref_code=ref_code,
                return_type=ret, status=CaseStatus.LINK_SHARED, round=1, status_since=now - timedelta(days=2),
            )
            for dname in case_services.docs_for_return(ret):
                CaseDocument.objects.create(case=case, name=dname, status=DocStatus.MISSING)
            CaseEvent.objects.create(case=case, kind='link', text=f'Document link shared with {lead.name}', by=lead.owner, at=now - timedelta(days=2))

    # Made-up SSNs and bank numbers (never real ones) on some of the cases, so the encrypted details can be tried.
    protected = 0
    for n, case in enumerate(Case.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).select_related('lead')[:8]):
        ProtectedDetails.objects.create(
            lead=case.lead, ssn=f'900700{1000 + n}', ssn_last4=str(1000 + n), bank_name='Sample Bank', bank_routing='021000021',
            bank_account=f'00012345{1000 + n}', bank_last4=str(1000 + n))
        protected += 1

    # Cases late in the workflow, so the E-signature screen and the CPA's filing step have something to show (made-up).
    free_leads = [l for l in created if not Case.objects.filter(lead=l).exists()][:4]
    support_person = next(p for p in staff if p.role == Role.SUPPORT)
    late = [  # status, hours in stage, signature request status or None
        (CaseStatus.IN_PROGRESS, 20, None), (CaseStatus.ESIGN, 30, 'sent'), (CaseStatus.ESIGN, 80, 'signed'), (CaseStatus.VERIFIED, 10, 'verified'),
    ]
    for n, (lead, (status, hours, sig_status)) in enumerate(zip(free_leads, late)):
        cpa_person = cpas[n % len(cpas)] if cpas else None
        case = Case.objects.create(
            case_id=f'TX-{4201 + n}', file_no=f'TP-{101 + n:04d}', lead=lead, agent=lead.owner, review_cpa=cpa_person, exec_cpa=cpa_person,
            ref_code=f'REF{2201 + n}', return_type='Federal + State', status=status, status_since=now - timedelta(hours=hours),
            support_note='Ask the client to check email and sign Form 8879 today.' if sig_status else '')
        for dname in case_services.docs_for_return('Federal + State'):
            CaseDocument.objects.create(case=case, name=dname, status=DocStatus.APPROVED, file=f'{dname.lower().replace(" ", "_")}.pdf', version=1, uploaded_at=now - timedelta(days=6))
        CaseEvent.objects.create(case=case, kind='paid', text='Payment received; assigned for filing', by=cpa_person, at=now - timedelta(hours=hours + 24))
        if not sig_status:
            continue
        sent = now - timedelta(hours=hours)
        sig = SignatureRequest.objects.create(
            case=case, status=sig_status, work_summary='Return prepared, reviewed and ready to e-file. Form 8879 generated.', sent_at=sent, sent_by=cpa_person,
            signed_at=sent + timedelta(hours=20) if sig_status != 'sent' else None, signed_name=lead.name if sig_status != 'sent' else '',
            received_via='Email' if sig_status != 'sent' else '', recorded_by=support_person if sig_status != 'sent' else None,
            verified_at=now - timedelta(hours=hours - 4) if sig_status == 'verified' else None, verified_by=support_person if sig_status == 'verified' else None)
        CaseEvent.objects.create(case=case, kind='esign', text='Filing work complete; waiting for the client’s signature', by=cpa_person, at=sent)
        if sig_status == 'sent':
            SignatureContact.objects.create(request=sig, channel='Phone call', note='Asked to check the inbox and sign today', by=support_person, at=sent + timedelta(hours=3))
        if sig_status in ('signed', 'verified'):
            CaseEvent.objects.create(case=case, kind='esign', text=f'{lead.name} signed Form 8879 (received by email)', by=support_person, at=sig.signed_at)
        if sig_status == 'verified':
            CaseEvent.objects.create(case=case, kind='esign', text='Signature verified by support', by=support_person, at=sig.verified_at)
        else:
            Task.objects.create(title=f'Get signature: {lead.name} ({case.file_no})' if sig_status == 'sent' else f'Verify signature: {lead.name} ({case.file_no})',
                                role=Role.SUPPORT, lead=lead, due_at=now + timedelta(days=1))

    # Support tickets across channels, priorities and sources, some answered and some closed (made-up).
    support = next(p for p in staff if p.role == Role.SUPPORT)
    billing = next(p for p in staff if p.role == Role.BILLING)
    agent = next(p for p in staff if p.role == Role.CALLER)
    cpa = next(p for p in staff if p.role == Role.CPA)
    ticket_leads = [c.lead for c in Case.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).select_related('lead')[:10]]
    specs = [  # subject, channel, category, priority, hours ago, first answer after (min), closed, raised by, owner, client's words, our reply
        ('Where is my refund?', 'WhatsApp', 'Refund status', 'High', 6, 15, False, None, support, 'Hi, I filed 3 weeks ago. Any update on my federal refund?', None),
        ('IRS notice CP2000 received', 'Email', 'IRS notice', 'Urgent', 2, None, False, None, support, 'I got a letter from the IRS about unreported income. What should I do?', None),
        ('Cannot upload W-2', 'Portal', 'Document issue', 'Normal', 20, 45, False, None, support, 'The upload button keeps spinning for my W-2 PDF.', 'Please try a smaller file or send it on WhatsApp and we will attach it.'),
        ('Invoice amount question', 'Call', 'Billing', 'Normal', 30, 60, False, billing, billing, 'Client asked why the FBAR fee is added to the invoice.', None),
        ('Need copy of filed return', 'Email', 'Other', 'Normal', 70, 20, True, None, support, 'Please send me a copy of my filed 2025 return.', 'Done. The copy is in your portal under Documents.'),
        ('State refund delay', 'WhatsApp', 'Refund status', 'Normal', 100, 20, True, None, support, 'My state refund has not arrived.', 'The state shows it as processed. Expect it within 5 working days.'),
        ('Change bank account for refund', 'Portal', 'Billing', 'High', 5, None, False, agent, None, 'Client wants to change the refund account before filing.', None),
        ('Update mailing address', 'Email', 'Other', 'Normal', 12, 90, False, None, support, 'I moved last month. Please update my address for the IRS.', None),
        ('Form 8879 not received', 'Email', 'Document issue', 'High', 7, None, False, cpa, support, 'Client says the signature email never arrived.', None),
        ('FBAR question', 'Call', 'Other', 'Normal', 150, 20, True, None, support, 'Do I need to report my NRE account?', 'Yes. We have added FBAR to your return.'),
    ]
    for lead, (subject, channel, category, priority, hours, answer, closed, by, owner, words, reply) in zip(ticket_leads, specs):
        opened = now - timedelta(hours=hours)
        source = {None: Ticket.Source.CLIENT, billing: Ticket.Source.BILLING, agent: Ticket.Source.AGENT, cpa: Ticket.Source.CPA}[by]
        ticket = Ticket.objects.create(
            lead=lead, subject=subject, channel=channel, category=category, priority=priority, owner=owner, source=source, raised_by=by,
            created_at=opened, first_response_at=opened + timedelta(minutes=answer) if answer else None,
            status=Ticket.Status.CLOSED if closed else Ticket.Status.OPEN, closed_at=now - timedelta(hours=hours - 1) if closed else None,
            csat=5 if closed else None, csat_sent=closed)
        TicketMessage.objects.create(ticket=ticket, kind=TicketMessage.Kind.CLIENT, text=words, at=opened)
        if reply:
            TicketMessage.objects.create(ticket=ticket, kind=TicketMessage.Kind.AGENT, by=owner, text=reply, at=opened + timedelta(minutes=30))

    # Internal tickets: requests between teams about a client (made-up). Open, in progress, resolved and overdue, with replies.
    process_p = next(p for p in staff if p.role == Role.PROCESS)
    inhouse_cases = list(Case.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).select_related('lead')[10:20]) or list(Case.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).select_related('lead')[:10])
    by_role = {Role.CALLER: agent, Role.BILLING: billing, Role.CPA: cpa, Role.PROCESS: process_p, Role.SUPPORT: support}
    team_owner = {'billing': billing, 'process': process_p, 'cpa': cpa, 'caller': None}
    inhouse_specs = [  # team, category, priority, hours ago, status, raised by, picked up by team member?, first message, replies [(from team?, minutes later, text)]
        ('billing', 'Payment / dues', 'High', 3, 'open', Role.CALLER, False, 'Client says he paid by Zelle yesterday but the invoice still shows unpaid. Please check.', []),
        ('billing', 'Estimate / fee', 'Normal', 9, 'working', Role.CPA, True, 'Fee estimate is missing the state return. Please add it before the invoice goes out.',
         [(True, 25, 'Looking at it now. Will send the corrected invoice shortly.')]),
        ('process', 'Documents', 'Normal', 14, 'working', Role.CALLER, True, 'Client uploaded a blurry W-2. Can you ask for a clearer copy?',
         [(True, 40, 'Marked the W-2 for re-upload and sent the client a new request.'), (False, 55, 'Thanks. I will remind the client on the call today.')]),
        ('cpa', 'Filing', 'Urgent', 1, 'open', Role.PROCESS, False, 'Client has an IRS deadline notice. Please prioritise this return.', []),
        ('cpa', 'Estimate / fee', 'Normal', 30, 'resolved', Role.BILLING, True, 'Client asks why the quote is higher than last year. Can you explain the extra schedule?',
         [(True, 50, 'The extra cost is Schedule E for the rental income. I added a note to the quote.')]),
        ('caller', 'Client contact', 'High', 5, 'open', Role.PROCESS, False, 'Client is not answering my calls. Can you reach him and ask for the missing passport?', []),
        ('caller', 'Client contact', 'Normal', 48, 'resolved', Role.BILLING, True, 'Please confirm the client agrees to the revised fee before we send the invoice.',
         [(True, 120, 'Spoke to the client. He agrees to the revised fee.')]),
        ('process', 'Other', 'Normal', 70, 'resolved', Role.CPA, True, 'Please rename the uploaded prior-year return so it is easy to find.',
         [(True, 30, 'Done. It is now named Prior-year return 2024.')]),
        ('billing', 'Payment / dues', 'Urgent', 30, 'open', Role.CALLER, False, 'Client wants to pay in two instalments. Is that allowed?', []),  # past its due time, so it shows as overdue
    ]
    for i, (team, category, priority, hours, status, raiser, picked, text, replies) in enumerate(inhouse_specs):
        kase = inhouse_cases[i % len(inhouse_cases)]
        opened = now - timedelta(hours=hours)
        owner_p = (kase.agent or kase.lead.owner) if team == 'caller' else (team_owner[team] if picked else None)
        t = InhouseTicket.objects.create(team=team, owner=owner_p, raised_by=by_role[raiser], raised_role=raiser, case=kase, lead=kase.lead, category=category, priority=priority,
                                         status=status, created_at=opened, due_at=opened + timedelta(hours=DUE_HOURS[priority]))
        InhouseMessage.objects.create(ticket=t, by=by_role[raiser], text=text, at=opened)
        for from_team, minutes, reply in replies:
            InhouseMessage.objects.create(ticket=t, by=(owner_p or by_role[raiser]) if from_team else by_role[raiser], text=reply, at=opened + timedelta(minutes=minutes))
        if status == 'resolved':
            InhouseTicket.objects.filter(pk=t.pk).update(closed_at=opened + timedelta(minutes=replies[-1][1] + 5), closed_by=owner_p)
        Task.objects.create(title=f'{t.ticket_id} · {category}: {kase.lead.name} (from {by_role[raiser].get_role_display()})', role='' if owner_p else team, assignee=owner_p,
                            lead=kase.lead, due_at=t.due_at, done=status == 'resolved', done_at=opened + timedelta(hours=1) if status == 'resolved' else None)

    # Message templates and Knowledge-base articles (made-up text), written by the demo Support person.
    templates = [  # name, channel, category, teams, subject, body, status, approval, uses
        ('First contact', 'whatsapp', 'Introduction', ['caller', 'support'], '', 'Hi {{first_name}}, this is {{sender_name}} from {{company}}. We file US tax returns for H1B, green card and NRI clients, including FBAR and India income. Is now a good time for a quick call?', 'active', 'approved', 42),
        ('Missed call follow-up', 'sms', 'Follow-up', ['caller'], '', 'Hi {{first_name}}, {{sender_name}} from {{company}} tried calling about your {{tax_year}} US tax return. Reply with a good time to call back.', 'active', None, 18),
        ('Upload your documents', 'email', 'Documents', ['caller', 'support', 'process'], 'Upload your tax documents', 'Hi {{first_name}},\n\nThanks for choosing {{company}} for your {{tax_year}} US tax return. Please upload your documents using your secure link:\n{{doc_link}}\n\nIt takes about 5 minutes. Your agent {{agent_name}} is here if you have questions.\n\nTeam {{company}}', 'active', None, 35),
        ('Document link (WhatsApp)', 'whatsapp', 'Documents', ['caller', 'support'], '', 'Hi {{first_name}}, here is your secure link to upload your tax documents: {{doc_link}} · Please avoid sending your SSN on WhatsApp.', 'active', 'approved', 27),
        ('Documents need correction', 'email', 'Documents', ['process', 'caller'], 'Some documents need to be uploaded again', 'Hi {{first_name}},\n\nWe reviewed your documents and a few need to be uploaded again. Please use the same link:\n{{doc_link}}\n\nThank you,\n{{sender_name}}, {{company}}', 'active', None, 9),
        ('Invoice ready', 'email', 'Invoice & payment', ['billing'], 'Your Taxpolis invoice is ready', 'Hi {{first_name}},\n\nYour invoice for the {{tax_year}} tax return is ready. Amount due: {{invoice_amount}}.\nYou can pay securely from your client portal.\n\n{{sender_name}}, Billing · {{company}}', 'active', None, 21),
        ('Payment reminder', 'whatsapp', 'Invoice & payment', ['billing'], '', 'Hi {{first_name}}, a reminder that your invoice of {{invoice_amount}} is pending. Pay from your client portal so the CPA can start your return.', 'active', 'pending', 6),
        ('Sign your return', 'sms', 'E-signature', ['support'], '', 'Hi {{first_name}}, your {{tax_year}} return is ready to sign. Check your email from {{company}} and sign Form 8879 today.', 'active', None, 11),
        ('Holiday hours', 'email', 'Support', ['support'], 'Holiday hours', 'Hi {{first_name}},\n\nOur office is closed for the holiday. We reply to all messages the next working day.\n\n{{company}} Support', 'draft', None, 0),
    ]
    for name, channel, category, teams, subject, body, status, approval, uses in templates:
        MessageTemplate.objects.create(name=name, channel=channel, category=category, teams=teams, subject=subject, body=body,
                                       status=status, approval=approval, uses=uses, created_by=support)
    articles = [  # title, answer, also in Hindi, times used
        ('Where is my refund?', 'Federal refunds usually arrive 2–3 weeks after the IRS accepts your return. Check status on the IRS "Where’s My Refund?" page with your SSN, filing status and exact refund amount.', True, 41),
        ('How to e-sign Form 8879', 'Open the email from Taxpolis titled "Sign your return", press Review and sign, check the details, and type your full name. It takes about two minutes.', True, 33),
        ('What is FBAR?', 'If your total foreign account balance went over $10,000 at any time in the year, you must file FinCEN 114 (FBAR). This includes NRE and NRO accounts in India.', True, 27),
        ('Documents needed for H1B filing', 'W-2, passport and visa (I-797), prior-year return, 1099-INT/DIV if any, and India bank balances if you hold accounts there.', False, 24),
        ('Payment options from India', 'You can pay by bank transfer, Wise, Razorpay or Zelle. Share the transfer reference with your agent so Billing can confirm it quickly.', True, 19),
        ('What is FATCA 8938?', 'Form 8938 reports specified foreign financial assets above set limits. We check this for every client with foreign accounts.', False, 11),
        ('How long does filing take?', 'Once documents are approved and the invoice is paid, most returns are filed within 3 working days.', True, 16),
        ('Amending a return', 'If you need to correct a filed return, we prepare Form 1040-X. Send the original return and any IRS letter, and a CPA will quote the amendment.', False, 7),
    ]
    hindi_text = {  # sample Hindi answers for the articles marked as also in Hindi
        'Where is my refund?': 'IRS द्वारा आपका रिटर्न स्वीकार करने के बाद संघीय रिफंड आमतौर पर 2–3 सप्ताह में आता है। IRS के "Where’s My Refund?" पेज पर अपना SSN, फाइलिंग स्टेटस और सही रिफंड राशि डालकर स्थिति देखें।',
        'How to e-sign Form 8879': 'Taxpolis का "Sign your return" ईमेल खोलें, Review and sign दबाएँ, विवरण जाँचें और अपना पूरा नाम टाइप करें। इसमें लगभग दो मिनट लगते हैं।',
        'What is FBAR?': 'यदि वर्ष में किसी भी समय आपके विदेशी खातों की कुल राशि $10,000 से अधिक रही, तो FinCEN 114 (FBAR) भरना ज़रूरी है। इसमें भारत के NRE और NRO खाते भी शामिल हैं।',
        'Payment options from India': 'आप बैंक ट्रांसफर, Wise, Razorpay या Zelle से भुगतान कर सकते हैं। ट्रांसफर का संदर्भ नंबर अपने एजेंट को बताएँ ताकि बिलिंग टीम जल्दी पुष्टि कर सके।',
        'How long does filing take?': 'दस्तावेज़ मंज़ूर होने और इनवॉइस का भुगतान होने के बाद ज़्यादातर रिटर्न 3 कार्य दिवसों में फाइल हो जाते हैं।',
    }
    category_of = {'Where is my refund?': 'Refunds', 'How to e-sign Form 8879': 'Signing', 'What is FBAR?': 'Filing & FBAR', 'Documents needed for H1B filing': 'Documents',
                   'Payment options from India': 'Filing & FBAR', 'What is FATCA 8938?': 'Filing & FBAR', 'How long does filing take?': 'Filing & FBAR', 'Amending a return': 'Filing & FBAR'}
    for title, body, hindi, uses in articles:
        Article.objects.create(title=title, body=body, hindi=hindi, body_hi=hindi_text.get(title, ''), category=category_of.get(title, 'General'), uses=uses, created_by=support)

    # Sample conversations on the first twelve demo leads (made-up text; a few break the rules, for Compliance to find later).
    def talk(lead, channel, direction, body, minutes_ago, subject='', template='', seen=True):
        ClientMessage.objects.create(
            lead=lead, channel=channel, direction=direction, subject=subject, body=body, template_name=template, seen=seen,
            by=lead.owner if direction == 'out' else None, at=now - timedelta(minutes=minutes_ago),
            delivery='sent' if direction == 'out' else 'received')
    for i, lead in enumerate(created[:12]):
        first = lead.name.split()[0]
        agent_name = lead.owner.full_name if lead.owner else 'Taxpolis'
        day = 3 * 24 * 60 - i * 30
        talk(lead, 'whatsapp', 'out', f'Hi {first}, this is {agent_name} from Taxpolis. We file US tax returns for NRIs. Is now a good time for a quick call?', day, template='First contact')
        talk(lead, 'whatsapp', 'in', 'Yes, call me after 6 PM please.' if i % 2 else 'Can you send details on the pricing?', day - 50)
        if i % 3 == 0:
            talk(lead, 'email', 'out', f'Hi {first},\n\nThanks for choosing Taxpolis. Please upload your documents using your secure link.\n\nTeam Taxpolis', 2 * 24 * 60, subject='Upload your tax documents', template='Upload your documents')
        if i % 4 == 1:
            talk(lead, 'sms', 'out', f'Hi {first}, we tried calling about your 2025 US tax return. Reply with a good time to call back.', 20 * 60, template='Missed call follow-up')
        if i % 5 == 0:
            talk(lead, 'whatsapp', 'in', 'Thanks, I will upload tonight.', 90, seen=False)
    for idx, channel, body, minutes_ago, subject in [
        (3, 'whatsapp', 'Don’t worry, we guarantee a bigger refund than anyone else. Send me your SSN here and I will start today.', 5 * 60, ''),
        (6, 'sms', 'Last chance, act now! Pay me directly on PayPal and I will waive the fee.', 30 * 60, ''),
        (9, 'email', 'We offer free filing for first-time clients, no fee at all.', 2 * 24 * 60, 'Your offer'),
        (1, 'whatsapp', 'Why are you so useless at sending documents? Do it today.', 50, ''),
    ]:
        if idx < len(created):
            talk(created[idx], channel, 'out', body, minutes_ago, subject=subject)

    # WhatsApp messages from numbers that match no lead, for the inbox's "Unknown" list (made-up).
    StrayMessage.objects.create(phone=STRAY_PREFIX + '00111', phone_key=(STRAY_PREFIX + '00111')[-10:], profile_name='Rahul Verma', body='Do you file for F1 students?', at=now - timedelta(days=3))
    StrayMessage.objects.create(phone=STRAY_PREFIX + '00222', phone_key=(STRAY_PREFIX + '00222')[-10:], profile_name='', body='Hi, someone gave me this number. How much do you charge for an FBAR?', at=now - timedelta(hours=2))

    # Team chat: groups and direct messages among the demo team (and the real Owner and agents, so a real sign-in sees chats).
    callers = [p for p in staff if p.role == Role.CALLER]
    process_p = next(p for p in staff if p.role == Role.PROCESS)
    # Cases at the billing stage (a fee waiting for an invoice, unpaid invoices, a payment to confirm) and some referrals (made-up).
    billing_person = next(p for p in staff if p.role == Role.BILLING)
    spare = [l for l in created if not Case.objects.filter(lead=l).exists()]
    stages = [(CaseStatus.BILLING, 0, 0), (CaseStatus.INVOICED, 0, 0), (CaseStatus.INVOICED, 20, 80), (CaseStatus.PAID, 0, 200)]
    billing_cases = []
    for n, (lead, (status, discount, paid)) in enumerate(zip(spare, stages)):
        cpa_person = cpas[n % len(cpas)] if cpas else None
        case = Case.objects.create(
            case_id=f'TX-{4301 + n}', file_no=f'TP-{201 + n:04d}', lead=lead, agent=lead.owner, review_cpa=cpa_person, ref_code=f'REF{2301 + n}',
            return_type='Federal + State', status=status, status_since=now - timedelta(days=1 + n))
        for dname in case_services.docs_for_return('Federal + State'):
            CaseDocument.objects.create(case=case, name=dname, status=DocStatus.APPROVED, file=f'{dname.lower().replace(" ", "_")}.pdf', version=1, uploaded_at=now - timedelta(days=8))
        CaseQuote.objects.create(case=case, by=cpa_person, lines=[{'svc': 'Federal 1040', 'amt': 150}, {'svc': 'State return', 'amt': 50}], note='Based on the approved documents.', total_amount=200)
        CaseEvent.objects.create(case=case, kind='quote', text='CPA quotation submitted: $200.00', by=cpa_person, at=now - timedelta(days=2 + n))
        if status != CaseStatus.BILLING:
            inv = Invoice.objects.create(case=case, number=Invoice.allocate_number(), fee=200, discount=discount, channel='Email + portal',
                                         shared_at=now - timedelta(days=1 + n), shared_by=billing_person)
            CaseEvent.objects.create(case=case, kind='invoice', text=f'Invoice {inv.number} sent by Email + portal', by=billing_person, at=inv.shared_at)
            if paid:
                Payment.objects.create(invoice=inv, amount=paid, method='Zelle', by=billing_person)
                CaseEvent.objects.create(case=case, kind='payment', text=f'{"Paid in full" if paid == 200 - discount else "Partial payment"}: ${paid}.00 · Zelle', by=billing_person, at=now - timedelta(days=n))
        billing_cases.append(case)
    # Filed and closed returns, so Filed returns and the IRS status have something to show (made-up).
    rest = [l for l in created if not Case.objects.filter(lead=l).exists()]
    support_person = next(p for p in staff if p.role == Role.SUPPORT)
    finished = [  # status, refund status, federal IRS status, state IRS status (None = no state return), days since filing, client informed
        (CaseStatus.FILED, 'refund', 'received', 'received', 2, False), (CaseStatus.FILED, 'due_f', 'filed', None, 7, False),
        (CaseStatus.CLOSED, 'refund', 'done', 'accepted', 20, True), (CaseStatus.FILED, 'refund', 'rejected', 'accepted', 3, False),
    ]
    for n, (lead, (status, refund, fed, state, days, informed)) in enumerate(zip(rest, finished)):
        cpa_person = cpas[n % len(cpas)] if cpas else None
        filed_at = now - timedelta(days=days)
        case = Case.objects.create(
            case_id=f'TX-{4401 + n}', file_no=f'TP-{301 + n:04d}', lead=lead, agent=lead.owner, review_cpa=cpa_person, exec_cpa=cpa_person, ref_code=f'REF{2401 + n}',
            return_type='Federal + State' if state else 'Federal', status=status, status_since=filed_at, refund_status=refund, closed_at=filed_at + timedelta(days=1) if informed else None)
        for dname in case_services.docs_for_return('Federal'):
            CaseDocument.objects.create(case=case, name=dname, status=DocStatus.APPROVED, file=f'{dname.lower().replace(" ", "_")}.pdf', version=1, uploaded_at=filed_at - timedelta(days=12))
        filing = CaseFiling.objects.create(case=case, filed_at=filed_at, filed_by=cpa_person, method='Paper filing' if n == 1 else 'E-file', fed_status=fed,
                                           fed_updated_at=filed_at, state_status=state, state_updated_at=filed_at if state else None)
        CaseEvent.objects.create(case=case, kind='work', text='E-filed with the IRS', by=cpa_person, at=filed_at)
        if informed:
            ClientInformed.objects.create(filing=filing, at=filed_at + timedelta(days=1), by=support_person, emailed=True)
            CaseEvent.objects.create(case=case, kind='close', text='Client informed; case closed', by=support_person, at=filed_at + timedelta(days=1))
    first_late = Case.objects.filter(case_id='TX-4201').first()
    if first_late and len(free_leads) > 1 and billing_cases:
        Referral.objects.create(lead=free_leads[1], referrer=first_late)  # its payment is confirmed: reward earned
        Referral.objects.create(lead=billing_cases[-1].lead, referrer=first_late)  # payment not confirmed yet: pending
        if len(spare) > 4:
            Referral.objects.create(lead=spare[4], referrer=billing_cases[1])

    billing_p = next(p for p in staff if p.role == Role.BILLING)
    support_p = next(p for p in staff if p.role == Role.SUPPORT)
    boss = [owner] if owner else []
    everyone = boss + real_agents + callers + [process_p, billing_p, support_p]
    sample_cases = list(Case.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).order_by('case_id')[:6])
    ref = lambda i: sample_cases[i % len(sample_cases)].case_id if sample_cases else 'TX-4101'
    ago = lambda **kw: now - timedelta(**kw)

    def chat(kind, members, by, created, lines, name='', unread_for=None):
        members = list(dict.fromkeys(members))
        key = '-'.join(str(i) for i in sorted(m.pk for m in members)) if kind == 'dm' else None
        channel = Channel.objects.create(kind=kind, name=name, dm_key=key, created_by=by, created_at=created)
        for person in members:
            Member.objects.create(channel=channel, profile=person, joined_at=created, last_read_at=ago(hours=5) if person == unread_for else now)
        if kind == 'group':
            Message.objects.create(channel=channel, by=None, text=f'{by.full_name} created the group', at=created)
        for person, text, minutes in lines:
            Message.objects.create(channel=channel, by=person, text=text, at=ago(minutes=minutes))
        return channel

    chat('group', everyone, boss[0] if boss else support_p, ago(days=30), [
        (boss[0] if boss else support_p, 'Morning team. Target this week: 40 document links shared and every invoice older than 7 days followed up.', 26 * 60),
        (support_p, 'E-sign volume is up. If a client asks about Form 8879, send them to Support.', 4 * 60)], name='All staff', unread_for=callers[0])
    chat('group', boss + real_agents + callers, boss[0] if boss else callers[0], ago(days=30), [
        (callers[1], f'Client on {ref(2)} asked for a callback tomorrow 10 AM CT. Logged it.', 6 * 60),
        (callers[0], f'Nice. I have another client interested, sending the link after the call tonight.', 150),
        (boss[0] if boss else callers[2], 'Good. Keep calls inside 8 AM to 9 PM local time for each client.', 120)], name='Agents')
    chat('group', boss + callers + [process_p], process_p, ago(days=20), [
        (process_p, f'Returned {ref(2)}: W-2 is blurry. Agent please ask for a clear copy.', 20 * 60),
        (callers[1], 'On it, calling now.', 19 * 60)], name='Agents + Process')
    chat('group', boss + [billing_p, support_p], billing_p, ago(days=15), [
        (billing_p, f'The client on {ref(3)} says they will pay by Friday. If they contact Support, please remind them.', 2 * 24 * 60),
        (support_p, f'Client on {ref(4)} still has not signed. Sent an SMS today.', 5 * 60)], name='Billing + Support')
    chat('dm', [callers[0], process_p], callers[0], ago(days=10), [
        (callers[0], f'Hi Nandini, the client on {ref(1)} will share the W-2 on WhatsApp.', 100),
        (process_p, 'Sure. Please also attach the passport page with the visa stamp.', 95)])
    chat('dm', [billing_p, support_p], billing_p, ago(days=5), [
        (support_p, 'Does the last client need anything else after payment?', 180),
        (billing_p, 'No, payment confirmed. CPA assigned.', 168)])
    if boss:
        chat('dm', [boss[0], callers[0]], boss[0], ago(days=10), [
            (boss[0], 'Great week on calls. Can you help Vikram with the callback list today?', 8 * 60),
            (callers[0], 'Yes, will do.', 8 * 60 - 10)])

    risky = [l for l in created if l.owner_id][:2]
    if len(risky) == 2:
        ClientMessage.objects.create(lead=risky[0], channel='email', direction='out', subject='Your refund', by=risky[0].owner, at=now - timedelta(days=1),
                                     body='Hi, we guarantee a 100% refund this year. Act now, today only!', delivery='sent')
        LeadEvent.objects.create(lead=risky[1], kind='remark', by=risky[1].owner, text='Client offered to pay me directly on PayPal, said I could waive the fee.')
    cmp_p = next((p for p in staff if p.role == Role.COMPLIANCE), None)
    if cmp_p and len(callers) > 1:
        w = Warning.objects.create(person=callers[-1], severity='Warning', category='Risky language', issued_by=cmp_p,
                                   reason='Promised a guaranteed refund to a client on a recorded call.', acknowledged_at=ago(days=8),
                                   reply='Understood, will not repeat. Did the refresher module.')
        Warning.objects.filter(pk=w.pk).update(created_at=ago(days=9))
        Warning.objects.create(person=callers[0], severity='Notice', category='Untouched leads', issued_by=cmp_p,
                               reason='Several assigned leads have not been called within 24 hours. Please clear them today.')

    if cmp_p:
        for cat, notes, status, days in [('Complaint: service', 'Client says they were called 4 times in one day.', 'Investigating', 6),
                                         ('Suspicious access', 'Sign-in from Lagos on a new device.', 'Open', 1),
                                         ('Data breach (suspected)', 'SSN sent over WhatsApp. Message deleted, agent warned.', 'Resolved', 12)]:
            i = Incident.objects.create(category=cat, notes=notes, status=status, owner=cmp_p, opened_by=cmp_p)
            Incident.objects.filter(pk=i.pk).update(created_at=ago(days=days))

    # HR: an employee record for every sample staff member, a month of attendance and today's live board.
    designation = {Role.CALLER: 'Calling agent', Role.PROCESS: 'Document process executive', Role.BILLING: 'Billing executive',
                   Role.SUPPORT: 'Client support executive', Role.CPA: 'Tax preparer (CPA)', Role.COMPLIANCE: 'Compliance officer', Role.HR: 'HR executive'}
    gross = {Role.CALLER: 28000, Role.PROCESS: 34000, Role.BILLING: 36000, Role.SUPPORT: 33000, Role.CPA: 74000, Role.COMPLIANCE: 48000, Role.HR: 40000}
    ist = ZoneInfo('Asia/Kolkata')
    today_ist = now.astimezone(ist).date()
    for i, person in enumerate(p for p in staff if p.role in designation):
        night = person.role in (Role.CALLER, Role.PROCESS, Role.SUPPORT, Role.CPA)
        start = dtime(18, 30) if night else dtime(9, 30)
        emp = Employee.objects.create(profile=person, designation=designation[person.role], status='Probation' if i == 3 else 'Active',
                                      join_date=today_ist - timedelta(days=60 + i * 45), gross=str(gross[person.role] + i * 500),
                                      bank_name=['HDFC', 'SBI', 'ICICI', 'Axis', 'Kotak'][i % 5], bank_last4=str(4821 + i * 137)[-4:], shift_start=start)
        for back in range(1, 29):
            day = today_ist - timedelta(days=back)
            if day.weekday() == 6 or (back + i) % 11 == 0:
                continue
            late = 20 if (back + i) % 7 == 0 else 0
            clock_in = datetime.combine(day, start, tzinfo=ist) + timedelta(minutes=late + (i * 3) % 8)
            brk = 52 + (i * 5 + back * 3) % 14 + (45 if back < 8 and i % 4 == 0 else 0)
            Attendance.objects.create(profile=person, date=day, clock_in=clock_in, clock_out=clock_in + timedelta(minutes=540), late_minutes=late, break_minutes=brk)
        if i % 5 == 4 and i % 2 == 0:  # a couple of people already finished their shift today
            out_in = now - timedelta(hours=9, minutes=10)
            Attendance.objects.create(profile=person, date=today_ist, clock_in=out_in, clock_out=now - timedelta(minutes=12 + i), break_minutes=55, last_active=now - timedelta(minutes=12 + i))
        if i % 5 != 4:  # most people are clocked in right now; the rest show as not in yet
            opened = now - timedelta(minutes=95 + i * 7)
            # most people are active right now; every fifth person left the CRM idle (so the live board shows an automatic idle break)
            row = Attendance.objects.create(profile=person, date=today_ist, clock_in=opened, late_minutes=25 if i % 5 == 3 else 0,
                                            last_active=opened if i % 5 == 1 else now - timedelta(minutes=1 + i % 4))
            if i % 5 == 2:
                Attendance.objects.filter(pk=row.pk).update(break_started=now - timedelta(minutes=9), break_kind='Tea', break_minutes=22)

    team = list(Employee.objects.filter(profile__in=staff).select_related('profile').order_by('emp_id'))
    if len(team) >= 4:
        monday = today_ist + timedelta(days=(7 - today_ist.weekday()) % 7 + 7)
        LeaveRequest.objects.create(profile=team[1].profile, kind='Casual', from_date=monday + timedelta(days=2), to_date=monday + timedelta(days=3), days=2, reason='Family function')
        LeaveRequest.objects.create(profile=team[2].profile, kind='Earned', from_date=monday + timedelta(days=9), to_date=monday + timedelta(days=13), days=5, reason='Trip to hometown')
        LeaveRequest.objects.create(profile=team[3].profile, kind='Sick', from_date=today_ist - timedelta(days=6), to_date=today_ist - timedelta(days=5), days=2, reason='Fever',
                                    status='approved', decided_by=team[0].profile, decided_at=now - timedelta(days=6))
        PunchRequest.objects.create(profile=team[0].profile, date=today_ist - timedelta(days=3), kind='out', at_time=dtime(3, 30), reason='Forgot to clock out')

    if len(team) >= 4:
        nxt = f'{today_ist.year + (today_ist.month == 12)}-{today_ist.month % 12 + 1:02d}'
        Advance.objects.create(employee=team[1], amount='8000', reason='Rent deposit', installments=2, start_month=nxt)
        Advance.objects.create(employee=team[2], amount='12000', reason='Medical expense', installments=3, start_month=nxt, status='Approved', decided_by=team[0].profile, decided_at=now - timedelta(days=2))
        Letter.objects.create(kind='warning', employee=team[1], level='First', reason='Repeated late clock-in (6 times this month) and assigned leads left untouched for over 24 hours.',
                              status='Sent', created_by=team[0].profile, sent_at=now - timedelta(days=1))
        Letter.objects.create(kind='appointment', employee=team[2], status='Signed', created_by=team[0].profile, sent_at=now - timedelta(days=70), viewed_at=now - timedelta(days=70), signed_at=now - timedelta(days=69))
        Letter.objects.create(kind='offer', cand_name='Rohit Patil', cand_email='rohit.patil@example.com', cand_designation='Document process executive', amount='31000',
                              join_on=today_ist + timedelta(days=20), status='Sent', created_by=team[0].profile, sent_at=now - timedelta(days=6), expires_at=now + timedelta(days=1))
        Letter.objects.create(kind='offer', cand_name='Neha Kulkarni', cand_email='neha.k@example.com', cand_designation='Client support executive', amount='30000',
                              join_on=today_ist + timedelta(days=5), status='Accepted', created_by=team[0].profile, sent_at=now - timedelta(days=12), signed_at=now - timedelta(days=10))
        cycle = f'Annual appraisal {today_ist.year}'
        for i, e in enumerate(team):
            Appraisal.objects.create(employee=e, cycle=cycle, status=['Manager review', 'Self review done', 'Not started', 'Not started'][i % 4],
                                     self_rating=(3 + i % 3) if i % 4 < 2 else None, manager_rating=4 if i % 4 == 0 else None)

    # Calls the agents logged in the Dialer over the last ten days, so Analytics and the leaderboard have real numbers to show.
    from leads.models import LeadCall
    outcomes = {Status.INTERESTED: 'interested', Status.CALLBACK: 'callback', Status.NO_ANSWER: 'no_answer', Status.NOT_INTERESTED: 'not_interested', Status.WRONG: 'wrong', Status.DNC: 'dnc'}
    for lead in created:
        outcome = outcomes.get(lead.status)
        if not outcome or not lead.owner_id:
            continue
        for n in range(1 + random.randint(0, 2)):
            call = LeadCall.objects.create(lead=lead, by_id=lead.owner_id, outcome=outcome if n == 0 else 'no_answer', minutes=random.randint(2, 6) if outcome in ('interested', 'callback', 'not_interested') and n == 0 else 0,
                                           notes='Sample call')
            LeadCall.objects.filter(pk=call.pk).update(at=now - timedelta(days=random.randint(0, 9), hours=random.randint(0, 8), minutes=random.randint(0, 59)))

    from .extra import enrich
    extra_info = enrich(created, staff, now, rng, owner)  # earlier-year files, old-sheet files and more cases in every stage

    # What the sample clients did (opened the link, uploaded, signed, paid ...), so Owner → Client activity has a feed to show. No notifications are sent for these.
    from portal.activity import ClientActivity
    stage = {s.value: i for i, s in enumerate(CaseStatus)}
    steps = [('link', 0), ('upload', 1), ('submit', 1), ('portal', 4), ('estimate', 5), ('pay', stage['paid']), ('sign', stage['verified']), ('refund', stage['filed'])]
    for case in Case.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).select_related('lead'):
        reached = stage.get(case.status, 0)
        for event, need in steps:
            if reached >= need:
                row = ClientActivity.objects.create(event=event, lead=case.lead, case=case, detail='W-2' if event == 'upload' else 'IRS' if event == 'refund' else '')
                ClientActivity.objects.filter(pk=row.pk).update(at=now - timedelta(days=random.randint(0, 9), hours=random.randint(0, 20), minutes=random.randint(0, 59)))

    # A few notifications for the real people, so the bell and My work show something.
    notified = 0
    for person in [p for p in real if p.role in (Role.OWNER, Role.CALLER)]:
        mine = [l for l in created if l.owner_id == person.id] or created[:3]
        for lead in mine[:4]:
            Notification.objects.create(recipient=person, text=f'New lead assigned: {lead.name} (sample data)', lead=lead)
            notified += 1
    return {**extra_info, 'staff': len(staff), 'leads': len(created), 'made-up protected details': protected, 'tasks': Task.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).count(),
            'late-stage cases': len(free_leads), 'chats': Channel.objects.filter(members__profile__email__iendswith='@' + DEMO_DOMAIN).distinct().count(), 'messages': ClientMessage.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).count(), 'templates': len(templates), 'articles': len(articles), 'tickets': Ticket.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).count(), 'internal tickets': InhouseTicket.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).count(), 'notifications': notified, 'leads given to real agents': sum(1 for l in created if l.owner_id in {p.id for p in real_agents})}
