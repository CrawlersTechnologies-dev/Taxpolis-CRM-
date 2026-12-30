import re
from django.db import models, transaction
from django.utils import timezone

from accounts.models import Profile


def current_tax_year():
    """The return being filed now covers last year (2026 -> 2025), and rolls over on 1 January by itself."""
    return timezone.localdate().year - 1


class FileTypeOption(models.Model):
    """A file type someone added (for example Schedule F or Form 5472), offered to everyone from then on."""

    name = models.CharField(max_length=40, unique=True)
    added_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)


class CaseStatus(models.TextChoices):
    # From prototype: ST in people.js
    LINK_SHARED = 'link_shared', 'Awaiting documents'
    SUBMITTED = 'submitted', 'In process review'
    RETURNED = 'returned', 'Returned to agent'
    RESUBMISSION = 'resubmission', 'Awaiting resubmission'
    CPA_REVIEW = 'cpa_review', 'CPA estimate'
    BILLING = 'billing', 'With Billing'
    INVOICED = 'invoiced', 'Awaiting payment'
    PAID = 'paid', 'Payment received'
    IN_PROGRESS = 'in_progress', 'CPA preparing documents'
    ESIGN = 'esign', 'Support · client signing'
    VERIFIED = 'verified', 'Signed · CPA to file'
    FILED = 'filed', 'Filed · Support to inform client'
    CLOSED = 'closed', 'Closed'


STATUS_STAGE_OWNER = {
    CaseStatus.LINK_SHARED: 'agent',
    CaseStatus.SUBMITTED: 'process',
    CaseStatus.RETURNED: 'agent',
    CaseStatus.RESUBMISSION: 'client',
    CaseStatus.CPA_REVIEW: 'cpa',
    CaseStatus.BILLING: 'billing',
    CaseStatus.INVOICED: 'client',
    CaseStatus.PAID: 'billing',
    CaseStatus.IN_PROGRESS: 'cpa',
    CaseStatus.ESIGN: 'support',
    CaseStatus.VERIFIED: 'cpa',
    CaseStatus.FILED: 'support',
    CaseStatus.CLOSED: None,
}

STATUS_STEP_NUMBER = {
    CaseStatus.LINK_SHARED: 2,
    CaseStatus.SUBMITTED: 3,
    CaseStatus.RETURNED: 3,
    CaseStatus.RESUBMISSION: 2,
    CaseStatus.CPA_REVIEW: 4,
    CaseStatus.BILLING: 5,
    CaseStatus.INVOICED: 6,
    CaseStatus.PAID: 6,
    CaseStatus.IN_PROGRESS: 7,
    CaseStatus.ESIGN: 8,
    CaseStatus.VERIFIED: 9,
    CaseStatus.FILED: 10,
    CaseStatus.CLOSED: 11,
}


class DocStatus(models.TextChoices):
    MISSING = 'missing', 'Not uploaded'
    UPLOADED = 'uploaded', 'Uploaded'
    APPROVED = 'approved', 'Approved'
    REJECTED = 'rejected', 'Needs correction'


class RefundStatus(models.TextChoices):
    REFUND = 'refund', 'Refund'
    DUE_F = 'due_f', 'Due · Federal'
    DUE_S = 'due_s', 'Due · State'
    DUE_B = 'due_b', 'Due · Federal + State'
    NIL = 'nil', 'Nil'


# What Billing marks after talking to a client about the estimate (the prototype's "Disposition" list).
BILL_DISPOSITIONS = {'interested': 'Interested', 'discussed': 'Discussed · thinking', 'callback': 'Call back', 'noanswer': 'No answer', 'willpay': 'Will pay on date',
                     'linksent': 'Payment link sent', 'estsent': 'Estimate sent', 'notint': 'Not interested', 'wrong': 'Wrong number', 'dnd': 'DND'}


class Case(models.Model):
    """A client tax-filing case from document request through filing and closure."""

    case_id = models.CharField(max_length=20, unique=True)
    file_no = models.CharField(max_length=30, unique=True, null=True, blank=True)
    lead = models.OneToOneField('leads.Lead', on_delete=models.PROTECT, related_name='case')
    tax_year = models.PositiveSmallIntegerField(default=current_tax_year)  # the return being filed now covers last year
    status = models.CharField(max_length=30, choices=CaseStatus.choices, default=CaseStatus.LINK_SHARED, db_index=True)
    status_since = models.DateTimeField(default=timezone.now, db_index=True)
    return_type = models.CharField(max_length=100, default='Federal + State')
    file_types = models.JSONField(default=list, blank=True)  # Standard, Itemized, ITIN (W-7)... set by Process or the CPA; empty = not set yet
    return_kind = models.CharField(max_length=6, default='REG')  # REG = the regular return, AMD = an amendment; more kinds can be added in Admin → Case rules
    extension_filed = models.BooleanField(default=False)  # the client's extension (Form 4868) has been filed
    bill_disposition = models.CharField(max_length=20, blank=True)  # what Billing last agreed with the client (see BILL_DISPOSITIONS); empty = not set
    bill_remarks = models.JSONField(default=list, blank=True)  # Billing's remarks on this file: [{by, text, at}], newest last
    bill_log = models.JSONField(default=list, blank=True)  # Billing's logged responses: [{st, note, next, by, at}], newest first
    bill_next_at = models.DateTimeField(null=True, blank=True)  # when Billing follows up next (from the last logged response)
    cpa_back = models.JSONField(null=True, blank=True)  # the CPA sent the file back to Process: who, why, remarks, documents, what they want done
    docs_in_at = models.DateTimeField(null=True, blank=True)  # the client submitted from the link and the agent has not yet sent it to Process
    docs_in_count = models.PositiveSmallIntegerField(default=0)
    old_file_nos = models.TextField(blank=True)  # earlier file numbers of this returning client, comma separated
    # The agent chose not to take the questionnaire, with a reason (for example a returning client whose details the team already has):
    # {'reason', 'by', 'at'}. The case then moves on without it and the team fills the details in. Empty = not skipped.
    details_skip = models.JSONField(null=True, blank=True)
    round = models.PositiveSmallIntegerField(default=1)

    agent = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='agent_cases')
    review_cpa = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='review_cpa_cases')
    exec_cpa = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='exec_cpa_cases')

    ref_code = models.CharField(max_length=30, blank=True)
    link_opened = models.DateTimeField(null=True, blank=True)
    support_note = models.TextField(blank=True)
    refund_status = models.CharField(max_length=20, choices=RefundStatus.choices, null=True, blank=True)

    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['status_since']

    def __str__(self):
        return f'{self.case_id} ({self.lead.name})'

    @property
    def stage_owner(self):
        return STATUS_STAGE_OWNER.get(self.status)

    @property
    def step_number(self):
        return STATUS_STEP_NUMBER.get(self.status, 2)

    @property
    def is_open(self):
        return self.status != CaseStatus.CLOSED

    @classmethod
    def allocate_case_id(cls):
        """Generates the next TX-41xx ID thread-safely."""
        with transaction.atomic():
            last = cls.objects.select_for_update().filter(case_id__startswith='TX-').order_by('-case_id').first()
            if not last:
                return 'TX-4101'
            match = re.search(r'\d+', last.case_id)
            num = int(match.group(0)) + 1 if match else 4101
            # Avoid any conflict if manual IDs were created
            while cls.objects.filter(case_id=f'TX-{num}').exists():
                num += 1
            return f'TX-{num}'

    @classmethod
    def allocate_file_no(cls):
        """Generates next TP-xxxx file number thread-safely."""
        with transaction.atomic():
            last = cls.objects.select_for_update().filter(file_no__startswith='TP-').order_by('-file_no').first()
            if not last or not last.file_no:
                return 'TP-0001'
            match = re.search(r'\d+', last.file_no)
            num = int(match.group(0)) + 1 if match else 1
            while cls.objects.filter(file_no=f'TP-{num:04d}').exists():
                num += 1
            return f'TP-{num:04d}'


OPTIONAL_DOCS = {'prior-year return'}  # documents that help but are not needed to go ahead


class CaseDocument(models.Model):
    """An individual checklist document requested for a case."""

    case = models.ForeignKey(Case, on_delete=models.CASCADE, related_name='docs')
    name = models.CharField(max_length=150)
    status = models.CharField(max_length=20, choices=DocStatus.choices, default=DocStatus.MISSING, db_index=True)
    file = models.CharField(max_length=255, null=True, blank=True)
    version = models.PositiveSmallIntegerField(default=0)
    uploaded_at = models.DateTimeField(null=True, blank=True)
    via = models.CharField(max_length=60, blank=True)  # e.g. "WhatsApp / email"
    optional = models.BooleanField(default=False)  # does not hold up Submit or the Process review when still missing
    added_by_client = models.BooleanField(default=False)  # the client added it on the upload page
    remark = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f'{self.case.case_id} · {self.name} ({self.status})'


class CaseReview(models.Model):
    """One review round by the Process team."""

    case = models.ForeignKey(Case, on_delete=models.CASCADE, related_name='reviews')
    round = models.PositiveSmallIntegerField(default=1)
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    result = models.CharField(max_length=20, choices=[('approved', 'Approved'), ('returned', 'Returned')])
    remarks = models.TextField(blank=True)
    rejected_docs = models.JSONField(default=list, blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['round', 'at']

    def __str__(self):
        return f'{self.case.case_id} Round {self.round}: {self.result}'


class CaseEvent(models.Model):
    """One event in the case timeline."""

    case = models.ForeignKey(Case, on_delete=models.CASCADE, related_name='history')
    kind = models.CharField(max_length=30)  # link, submit, review, agent, quote, invoice, etc.
    text = models.TextField()
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    by_client = models.BooleanField(default=False)
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['at', 'id']

    def __str__(self):
        return f'{self.case.case_id}: {self.text}'


class CaseQuote(models.Model):
    """Quotation prepared by the CPA detailing service lines and fee estimate."""

    case = models.OneToOneField(Case, on_delete=models.CASCADE, related_name='quote')
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    lines = models.JSONField(default=list)  # list of {'svc': str, 'amt': float/int}
    note = models.TextField(blank=True)
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    fee_min = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)  # the lowest the client may be asked to pay
    fee_max = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)  # where the pitch starts
    last_fee = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)  # what the client paid last year, as the CPA knows it
    # Billing's version of the fee lines, the one the client sees. The CPA's lines above are never changed by it.
    client_lines = models.JSONField(null=True, blank=True)
    client_note = models.CharField(max_length=300, blank=True)
    from_refund = models.BooleanField(default=False)  # the Taxpolis fee is taken out of the refund
    client_base = models.JSONField(null=True, blank=True)  # the CPA's lines when the client version was made, to spot a later CPA change
    client_log = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.case.case_id} Quote: ${self.total_amount}'


class EstimateFile(models.Model):
    """A file the CPA attaches to the estimate (a PDF of workings, a letter) for Billing to send to the client with it.
    Stored like client documents: encrypted on disk under a random name, with a fingerprint to prove it was not changed."""

    case = models.ForeignKey('Case', on_delete=models.CASCADE, related_name='estimate_files')
    blob = models.CharField(max_length=40, unique=True)
    original_name = models.CharField(max_length=200)
    mime = models.CharField(max_length=60)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    uploaded_by = models.ForeignKey('accounts.Profile', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['uploaded_at', 'id']


class CaseEstimate(models.Model):
    """One version of the CPA's tax planning estimate: up to six tables of expected refund (or amount due) per line, and the fee
    Taxpolis would charge. A revision is a new row; the earlier ones are kept so Billing can see what changed."""

    case = models.ForeignKey(Case, on_delete=models.CASCADE, related_name='estimates')
    version = models.PositiveSmallIntegerField()
    tables = models.JSONField(default=list)  # [{'head': str, 'title': str, 'rows': [{'p': str, 'a': number}]}]; refunds positive, amounts due negative
    fee = models.DecimalField(max_digits=10, decimal_places=2)  # the estimation fee Taxpolis charges
    last_fee = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    last_remarks = models.CharField(max_length=300, blank=True)
    details = models.TextField(blank=True)  # what the client still has to give before filing
    note = models.TextField(blank=True)  # note for Billing
    change_note = models.TextField(blank=True)  # what changed in this version (revisions only)
    fee_min = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    fee_max = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['version']
        constraints = [models.UniqueConstraint(fields=['case', 'version'], name='one_estimate_per_version')]

    def __str__(self):
        return f'{self.case.case_id} estimate v{self.version}'


class EstimateSent(models.Model):
    """The estimate (one version of it) went to the client: by which channel, who sent it and when."""

    case = models.ForeignKey(Case, on_delete=models.CASCADE, related_name='estimate_sends')
    version = models.PositiveSmallIntegerField()
    channel = models.CharField(max_length=10)  # whatsapp, email or sms
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['at', 'id']


class CpaFirm(models.Model):
    """A firm of CPAs. Each firm has its own file number series (prefix + number, like TP-0123)."""

    name = models.CharField(max_length=80, unique=True)
    prefix = models.CharField(max_length=4, unique=True)
    next_number = models.PositiveIntegerField(default=1)
    is_default = models.BooleanField(default=False)  # numbers files when Process receives them

    class Meta:
        ordering = ['-is_default', 'name']

    def __str__(self):
        return f'{self.name} ({self.prefix})'


class CpaFirmMember(models.Model):
    """Which firm a CPA works for (a CPA is in one firm at most)."""

    profile = models.OneToOneField(Profile, on_delete=models.CASCADE, related_name='cpa_firm_link')
    firm = models.ForeignKey(CpaFirm, on_delete=models.CASCADE, related_name='members')


class DocField(models.Model):
    """A document clients can be asked for (the list agents pick from in "Generate document link").

    `auto` says when it is added to a new link by itself: never, always, or for certain return types (`tags`, such as FBAR).
    Existing cases keep the documents they were already given; changes here apply to new links.
    """

    KINDS = [('file', 'Document upload'), ('text', 'Short text'), ('number', 'Number'), ('date', 'Date'), ('select', 'Dropdown')]

    name = models.CharField(max_length=60, unique=True)
    kind = models.CharField(max_length=10, choices=KINDS, default='file')  # a document to upload, or a question the client answers
    options = models.JSONField(default=list, blank=True)  # the choices of a dropdown question
    help = models.CharField(max_length=200, blank=True)  # may use {year} and {prev} for the tax year and the one before
    required = models.BooleanField(default=True)  # an optional document never holds up Submit
    auto = models.CharField(max_length=10, default='none')
    tags = models.JSONField(default=list, blank=True)
    accept = models.JSONField(default=list)  # file types allowed: PDF, JPG, PNG
    active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return self.name


class CaseQuestion(models.Model):
    """A question from Admin → Document fields that this case's upload link asks, and the client's answer.
    Copied when the link is made, so later changes to the field don't change what this client was asked."""

    case = models.ForeignKey(Case, on_delete=models.CASCADE, related_name='questions')
    field = models.ForeignKey(DocField, null=True, blank=True, on_delete=models.SET_NULL, related_name='asked')
    label = models.CharField(max_length=60)
    kind = models.CharField(max_length=10)
    help = models.CharField(max_length=200, blank=True)
    options = models.JSONField(default=list, blank=True)
    required = models.BooleanField(default=True)
    value = models.CharField(max_length=200, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.case_id}: {self.label}'


class CaseRules(models.Model):
    """Admin → Case rules (one row, id 1). The Owner's choices on how cases move; what is not set follows the server's .env."""

    # True: a new client's case waits for the completed questionnaire before the staff steps (Process review, estimate, and so on).
    # False: never wait. None: not chosen yet, so STAFF_NEEDS_QUESTIONNAIRE in the .env decides.
    questionnaire_required = models.BooleanField(null=True, blank=True)
    # The payment link Billing sends with an invoice when they don't paste one of their own (Stripe, PayPal, QuickBooks…). Empty = none.
    default_pay_link = models.URLField(max_length=500, blank=True)
    billing_fee_edit = models.BooleanField(default=True)  # Billing may change the CPA's fee (Change fee, and the fee in a revision)
    min_fee_on = models.BooleanField(default=True)  # the CPA's minimum fee is a floor for Billing's discount and fee changes
    pay_link_locked = models.BooleanField(default=False)  # Billing always sends the Owner's link and can't change it
    return_kinds = models.JSONField(default=list, blank=True)  # the Owner's extra return kinds: [{'code': 'NEC', 'label': '1099-NEC filing'}]
    changed_by = models.ForeignKey('accounts.Profile', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    changed_at = models.DateTimeField(null=True, blank=True)
