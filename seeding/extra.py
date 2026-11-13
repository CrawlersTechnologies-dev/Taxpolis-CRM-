"""More sample data, so every screen has history to show: earlier-year files and old-sheet files for returning clients, more cases in every stage
(amendments, extensions, file types, partly paid invoices, filed returns in every IRS state, closed files), billing notes, referral rewards,
incentives and ticket ratings. Everything is made up and uses the demo e-mail domain, so a wipe removes it with the rest."""
from datetime import timedelta

from accounts.models import Profile, Role
from billing.models import Invoice, Payment, Referral, ReferralAsk
from cases import services as case_services
from cases.models import Case, CaseDocument, CaseEvent, CaseQuote, CaseReview, CaseStatus, DocStatus, current_tax_year
from filing.models import CaseFiling, ClientInformed, PastFile
from hr.models import Employee, Incentive
from leads.models import Lead, LeadEvent, LeadSource, Status
from securedata.models import ProtectedDetails
from tickets.models import Ticket
from work.models import Task

DEMO_DOMAIN = 'demo.taxpolis.test'
SAMPLE_NOTE = '[sample]'  # marks old-sheet rows made by the seed, so a wipe finds exactly these

FIRST = ['Aditi', 'Bharat', 'Charu', 'Dinesh', 'Esha', 'Farhan', 'Gita', 'Hemant', 'Indira', 'Jatin', 'Kriti', 'Lokesh', 'Madhu', 'Naveen', 'Omkar', 'Padma', 'Qasim', 'Radhika',
         'Sandeep', 'Tanvi', 'Uday', 'Vimala', 'Waqar', 'Yamini', 'Zubin', 'Anjali', 'Bhavesh', 'Chitra', 'Deepak', 'Eshwar']
LAST = ['Iyer', 'Nair', 'Menon', 'Pillai', 'Reddy', 'Rao', 'Shah', 'Desai', 'Kapoor', 'Gupta', 'Joshi', 'Mishra', 'Bose', 'Sen', 'Das', 'Khan']
STATES = ['California', 'Texas', 'New Jersey', 'Illinois', 'Washington', 'Massachusetts', 'Georgia', 'Florida', 'Virginia']
TYPES = [['Standard'], ['Itemized'], ['Standard', 'Schedule E (rental)'], ['1040-NR'], ['Business (LLC / S-Corp / C-Corp / Sch C)'], ['Itemized', 'Schedule E (rental)'], []]


def _slug(name):
    return name.lower().replace(' ', '.')


def enrich(created, staff, now, rng, owner):
    """Add the extra sample data. `created` is the list of leads the main seed already made (left alone)."""
    ty = current_tax_year()
    by_role = lambda r: [p for p in staff if p.role == r]
    agents, cpas = by_role(Role.CALLER), by_role(Role.CPA)
    process, billing, support = by_role(Role.PROCESS)[0], by_role(Role.BILLING)[0], by_role(Role.SUPPORT)[0]
    sources = list(LeadSource.objects.filter(prefix__in=['MT', 'REF', 'WEB', 'GA', 'HUB', 'LI']))
    seq = {'n': 0}

    def lead(name, email=None, phone=None, agent=None, status=Status.CLIENT, days_ago=40):
        seq['n'] += 1
        n = seq['n']
        row = Lead.objects.create(
            name=name, email=email or f'{_slug(name)}.x{n}@{DEMO_DOMAIN}', phone=phone or f'41555{500 + n:05d}', visa=rng.choice(['H1B', 'Green card', 'OPT / F-1', 'H4 EAD', 'NRI']),
            state=rng.choice(STATES), source=rng.choice(sources), owner=agent or rng.choice(agents), status=status, consent_call=True, consent_whatsapp=True,
            notes=rng.choice(['Has rental income in India.', 'Filing jointly.', 'Two W-2s this year.', '', 'Wants FBAR filed too.']), created_by=owner or agents[0])
        Lead.objects.filter(pk=row.pk).update(created_at=now - timedelta(days=days_ago), last_touch_at=now - timedelta(days=rng.randint(0, 6)))
        LeadEvent.objects.create(lead=row, kind=LeadEvent.Kind.CREATED, text='Lead created (sample data)', by=owner)
        return row

    def docs(case, ret, status=DocStatus.APPROVED, days=9):
        for d in case_services.docs_for_return(ret):
            CaseDocument.objects.create(case=case, name=d, status=status, file=f'{d.lower().replace(" ", "_")}.pdf' if status != DocStatus.MISSING else '', version=1, uploaded_at=now - timedelta(days=days))

    def finance(case, fee, paid, discount=0, days=6, method='Zelle'):
        """A CPA estimate, an invoice, and payments (paid = 0 means unpaid)."""
        cpa = case.exec_cpa or case.review_cpa
        CaseQuote.objects.create(case=case, by=cpa, lines=[{'svc': 'Federal 1040', 'amt': round(fee * 0.6)}, {'svc': 'State return', 'amt': round(fee * 0.4)}], note='Based on the approved documents.',
                                 total_amount=fee, fee_min=round(fee * 0.9), fee_max=round(fee * 1.15))
        CaseEvent.objects.create(case=case, kind='quote', text=f'CPA quotation submitted: ${fee:.2f}', by=cpa, at=now - timedelta(days=days + 2))
        inv = Invoice.objects.create(case=case, number=Invoice.allocate_number(), fee=fee, discount=discount, channel='Email + portal', shared_at=now - timedelta(days=days), shared_by=billing)
        CaseEvent.objects.create(case=case, kind='invoice', text=f'Invoice {inv.number} sent by Email + portal', by=billing, at=inv.shared_at)
        if paid:
            p = Payment.objects.create(invoice=inv, amount=paid, method=method, by=billing)
            Payment.objects.filter(pk=p.pk).update(at=now - timedelta(days=max(0, days - 2)))
            CaseEvent.objects.create(case=case, kind='payment', text=f'{"Paid in full" if paid >= fee - discount else "Partial payment"}: ${paid:.2f} · {method}', by=billing, at=now - timedelta(days=max(0, days - 2)))
        return inv

    def filing(case, fed, state, days, informed, paper=False, refund='refund', close=False):
        filed_at = now - timedelta(days=days)
        f = CaseFiling.objects.create(case=case, filed_at=filed_at, filed_by=case.exec_cpa, method='Paper filing' if paper else 'E-file', fed_status=fed, fed_updated_at=filed_at,
                                      state_status=state, state_updated_at=filed_at if state else None)
        Case.objects.filter(pk=case.pk).update(refund_status=refund, closed_at=filed_at + timedelta(days=1) if close else None)
        CaseEvent.objects.create(case=case, kind='work', text='Filed on paper' if paper else 'E-filed with the IRS', by=case.exec_cpa, at=filed_at)
        if informed:
            ClientInformed.objects.create(filing=f, at=filed_at + timedelta(days=1), by=support, emailed=True)
        if close:
            CaseEvent.objects.create(case=case, kind='close', text='Client informed; case closed', by=support, at=filed_at + timedelta(days=1))

    def case(l, no, status, ret='Federal + State', cpa=None, file_no=True, year=None, days_in_stage=2, types=None, **over):
        cpa = cpa or rng.choice(cpas)
        return Case.objects.create(case_id=f'TX-{5000 + no}', file_no=f'TP-{600 + no:04d}' if file_no else None, lead=l, agent=l.owner, review_cpa=cpa if status != CaseStatus.LINK_SHARED else None,
                                   exec_cpa=cpa if status in ('in_progress', 'esign', 'verified', 'filed', 'closed', 'paid') else None, ref_code=f'REF{3000 + no}', return_type=ret,
                                   status=status, status_since=now - timedelta(days=days_in_stage, hours=no % 7), tax_year=year or ty, file_types=types if types is not None else rng.choice(TYPES), **over)

    # ---- returning clients: last year's closed file (with who handled it and what they paid), linked or waiting to be linked ----
    returning = []
    for i in range(7):
        name = f'{FIRST[i]} {LAST[i]}'
        old_agent, old_cpa = rng.choice(agents), rng.choice(cpas)
        email, phone = f'{_slug(name)}.ret@{DEMO_DOMAIN}', f'41555{900 + i:05d}'
        old_lead = lead(name, email=email, phone=phone, agent=old_agent, days_ago=400)
        old = Case.objects.create(case_id=f'TX-{3000 + i}', file_no=f'TP-{1800 + i:04d}', lead=old_lead, agent=old_agent, review_cpa=old_cpa, exec_cpa=old_cpa, ref_code=f'REF{1000 + i}',
                                  return_type='Federal + State', status='closed', status_since=now - timedelta(days=330), tax_year=ty - 1, file_types=['Standard'], refund_status='refund',
                                  closed_at=now - timedelta(days=330))
        finance(old, 240 + i * 15, 240 + i * 15, days=345)
        filing(old, 'done', 'accepted', 335, True, close=True)
        Case.objects.filter(pk=old.pk).update(status_since=now - timedelta(days=330), closed_at=now - timedelta(days=330), tax_year=ty - 1)
        returning.append((name, email, phone, old))

    # ---- old-sheet files (before the CRM): some match current clients, the rest are only in the archive ----
    for i, (name, email, phone, old) in enumerate(returning[:3]):  # same person, earlier year, from the old Google Sheet
        PastFile.objects.create(file_no=f'TP-{80 + i:04d}', name=name, email=email, phone=phone, kind='REG', year=ty - 2, file_type='Standard', filed_on=(now - timedelta(days=700)).date(),
                                refund='refund', agent_name=rng.choice(agents).full_name, note=SAMPLE_NOTE)
    for i in range(8):
        name = f'{FIRST[10 + i]} {LAST[(i * 3) % 16]}'
        PastFile.objects.create(file_no=f'TP-{10 + i:04d}', old_file_no='', lead_code=f'OLD-{100 + i}', name=name, email=f'{_slug(name)}.old@example.com', phone=f'41555{700 + i:05d}',
                                kind=['REG', 'REG', 'AMD', 'REG', 'NEC', 'REG', 'LLC', 'REG'][i], year=ty - 3 + (i % 2), file_type=['Standard', 'Itemized', 'Standard', '1040-NR', '', 'Standard', 'Business', 'Itemized'][i],
                                filed_on=(now - timedelta(days=1000 - i * 60)).date(), refund=['refund', 'due', 'refund', 'nil', 'refund', 'refund', 'due', 'refund'][i],
                                agent_name=rng.choice(agents).full_name, note=SAMPLE_NOTE)

    # ---- this year: more cases in every stage ----
    no = 0
    plan = [  # (status, how many)
        ('cpa_review', 3), ('billing', 3), ('invoiced', 3), ('paid', 2), ('in_progress', 3), ('esign', 2), ('verified', 2), ('filed', 6), ('closed', 7), ('submitted', 2), ('link_shared', 2)]
    rows = []
    # Which case number is which returning client. Two are 'submitted' files, so Process sees the Old file number box on them:
    # the first has last year's file already linked, the second shows it as a 'Possible old file' to add with one click.
    submitted_first = sum(n for st, n in plan[:plan.index(('submitted', 2))]) + 1
    at = {1: 0, 2: 1, 3: 2, 4: 3, submitted_first: 4, submitted_first + 1: 5, submitted_first + 3: 6}
    linked = {0, 2, 4}
    for status, count in plan:
        for k in range(count):
            no += 1
            name = f'{FIRST[(no * 7) % 30]} {LAST[(no * 5) % 16]}'
            if no in at:  # a returning client, in this year's file
                name, email, phone, old = returning[at[no]]
                l = lead(name, email=email.replace('.ret@', '.now@'), phone=phone[:-1] + str((int(phone[-1]) + 1) % 10), agent=old.agent)
            else:
                l = lead(name, days_ago=rng.randint(20, 60))
            ret = rng.choice(['Federal + State', 'Federal', 'Federal + FBAR', 'Federal + State + FBAR'])
            c = case(l, no, status, ret=ret, file_no=status not in ('submitted', 'link_shared'), days_in_stage=rng.randint(1, 8))
            if status in ('submitted',):
                docs(c, ret, DocStatus.UPLOADED, 1)
                CaseEvent.objects.create(case=c, kind='submit', text='Client submitted documents', by_client=True, at=now - timedelta(hours=5))
            elif status == 'link_shared':
                docs(c, ret, DocStatus.MISSING)
            else:
                docs(c, ret)
                CaseReview.objects.create(case=c, round=1, by=process, result='approved', remarks='Documents verified.', at=now - timedelta(days=12))
            if no in at and at[no] in linked:  # linked to last year's file; the others show as a "possible old file"
                Case.objects.filter(pk=c.pk).update(old_file_nos=returning[at[no]][3].file_no)
            if status == 'cpa_review':
                Task.objects.create(title=f'Prepare quotation: {l.name}', assignee=c.review_cpa, lead=l, due_at=now + timedelta(days=2))
            fee = 220 + (no * 13) % 190
            if status == 'billing':
                CaseQuote.objects.create(case=c, by=c.review_cpa, lines=[{'svc': 'Federal 1040', 'amt': round(fee * 0.6)}, {'svc': 'State return', 'amt': round(fee * 0.4)}], total_amount=fee,
                                         fee_min=round(fee * 0.9), fee_max=round(fee * 1.15), last_fee=fee - 20 if no % 2 else None)
            elif status == 'invoiced':
                finance(c, fee, [0, round(fee * 0.4), 0][k], discount=[0, 20, 0][k], days=[3, 6, 9][k])
            elif status == 'paid':
                finance(c, fee, fee, days=2)
            elif status in ('in_progress', 'esign', 'verified', 'filed', 'closed'):
                finance(c, fee, fee, days=14, method=rng.choice(['Zelle', 'Wise', 'Razorpay']))
            if status == 'filed':
                fed, state, days, informed, paper, refund = [('received', 'received', 2, False, False, 'refund'), ('filed', None, 8, False, True, 'due_f'), ('accepted', 'accepted', 5, True, False, 'refund'),
                                                             ('rejected', 'accepted', 4, False, False, 'refund'), ('filed', 'filed', 9, False, False, 'due_b'), ('accepted', None, 1, False, False, 'nil')][k]
                filing(c, fed, state, days, informed, paper, refund)
            if status == 'closed':
                filing(c, 'done', 'accepted' if k % 2 == 0 else None, 15 + k * 3, True, refund=['refund', 'refund', 'due_s', 'nil', 'refund', 'due_f', 'refund'][k], close=True)
            rows.append((status, c))

    # amendments, extensions and file types on a few of them
    for status, c in rows:
        if status == 'cpa_review':
            Case.objects.filter(pk=c.pk).update(return_kind='AMD' if c.case_id.endswith('3') or c.pk % 5 == 0 else 'REG', extension_filed=c.pk % 4 == 0)
    amended = [c for s, c in rows if s in ('billing', 'in_progress')][:2]
    for c in amended:
        Case.objects.filter(pk=c.pk).update(return_kind='AMD', extension_filed=True)

    # SSN / bank details (made up) on most of the new files, with a few left empty so the rule that blocks filing without an SSN can be seen
    for n, (status, c) in enumerate(rows):
        if n % 6 != 5:
            ProtectedDetails.objects.get_or_create(lead=c.lead, defaults=dict(ssn=f'9007{20000 + n}', ssn_last4=str(2000 + n)[-4:], bank_name='Sample Bank', bank_routing='021000021', bank_account=f'00098765{n:04d}', bank_last4=f'{n:04d}'[-4:]))

    # Billing's notes: what the client said, and a remark
    notes = [('estsent', 'Sent the estimate on WhatsApp.'), ('willpay', 'Will pay on Friday. Asked for the Zelle details again.'), ('callback', 'Asked to be called after 6 PM.'),
             ('discussed', 'Thinking about the fee. Compared with last year.'), ('noanswer', 'Called twice, no answer.')]
    for n, (status, c) in enumerate(s for s in rows if s[0] in ('billing', 'invoiced', 'paid')):
        key, text = notes[n % len(notes)]
        Case.objects.filter(pk=c.pk).update(bill_disposition=key, bill_remarks=[{'by': billing.full_name, 'text': text, 'at': int((now - timedelta(hours=3 + n)).timestamp() * 1000)}])

    # ---- referrals: friends who paid (rewards earned and paid), and agents asking clients to refer ----
    closed = [c for s, c in rows if s == 'closed']
    friends = [c for s, c in rows if s in ('paid', 'in_progress', 'esign')]
    for n, friend in enumerate(friends[:5]):
        ref = Referral.objects.create(lead=friend.lead, referrer=closed[n % len(closed)], added_by=friend.agent, via=['WhatsApp', 'Phone call', 'Email', 'In person', 'Client invite'][n])
        if n == 0:
            Referral.objects.filter(pk=ref.pk).update(paid_at=now - timedelta(days=3), paid_amount=40, paid_by=billing)
    for n, c in enumerate(closed[:5]):
        ReferralAsk.objects.create(case=c, by=c.agent, channel=['WhatsApp', 'Email', 'SMS', 'Phone call', 'WhatsApp'][n])

    # ---- HR: incentives (some waiting for the Owner, some approved), tied to the sample team ----
    month = f'{now.year}-{now.month:02d}'
    for n, emp in enumerate(Employee.objects.filter(profile__email__iendswith='@' + DEMO_DOMAIN).select_related('profile').order_by('emp_id')[:6]):
        Incentive.objects.create(employee=emp, month=month, type=['Conversion bonus', 'Quality bonus', 'Overtime', 'Referral bonus', 'Conversion bonus', 'Quality bonus'][n],
                                 amount_enc=str(1500 + n * 400), reason='Sample incentive for this month', by=by_role(Role.HR)[0] if by_role(Role.HR) else None,
                                 status=['approved', 'pending', 'approved', 'pending', 'rejected', 'approved'][n],
                                 approved_by=owner if owner and n in (0, 2, 5) else None, approved_at=now - timedelta(days=2) if n in (0, 2, 5) else None)

    # ---- tickets: more ratings from clients on closed tickets, so the support scorecard has a spread ----
    for n, t in enumerate(Ticket.objects.filter(status='closed', lead__email_key__endswith='@' + DEMO_DOMAIN)[:4]):
        Ticket.objects.filter(pk=t.pk).update(csat=[5, 4, 3, 5][n], csat_sent=True)

    return {'earlier-year files': len(returning), 'old-sheet files': PastFile.objects.filter(note=SAMPLE_NOTE).count(), 'more cases': len(rows)}
