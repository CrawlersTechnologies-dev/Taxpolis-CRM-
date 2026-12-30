from rest_framework import serializers

from accounts import phones
from visibility import rules

from .models import Case, CaseDocument, CaseEvent, CaseReview


def to_ms(dt):
    """Convert datetime to millisecond Unix timestamp for JavaScript Date."""
    return int(dt.timestamp() * 1000) if dt else None


class CaseDocumentSerializer(serializers.ModelSerializer):
    t = serializers.SerializerMethodField()
    ver = serializers.IntegerField(source='version')
    stored = serializers.SerializerMethodField()  # true when the file itself is kept, so the screen can offer a download

    class Meta:
        model = CaseDocument
        fields = ['id', 'name', 'status', 'file', 'ver', 't', 'via', 'remark', 'stored']

    def get_stored(self, obj):
        return bool(obj.stored_files.all())  # .all() so a prefetch is used when the list loaded the files in one go

    def get_t(self, obj):
        return to_ms(obj.uploaded_at)


class CaseReviewSerializer(serializers.ModelSerializer):
    t = serializers.SerializerMethodField()
    by = serializers.SerializerMethodField()
    rejected = serializers.JSONField(source='rejected_docs')

    class Meta:
        model = CaseReview
        fields = ['round', 't', 'by', 'result', 'remarks', 'rejected']

    def get_t(self, obj):
        return to_ms(obj.at)

    def get_by(self, obj):
        return obj.by.full_name if obj.by else 'System'


class CaseEventSerializer(serializers.ModelSerializer):
    t = serializers.SerializerMethodField()
    by = serializers.SerializerMethodField()

    class Meta:
        model = CaseEvent
        fields = ['t', 'kind', 'text', 'by']

    def get_t(self, obj):
        return to_ms(obj.at)

    def get_by(self, obj):
        if obj.by_client:
            return 'client'
        return obj.by.full_name if obj.by else 'System'


class CaseDetailSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source='case_id')
    leadId = serializers.CharField(source='lead.lead_id')
    fileNo = serializers.CharField(source='file_no')
    clientName = serializers.CharField(source='lead.name')
    email = serializers.CharField(source='lead.email')
    phone = serializers.SerializerMethodField()
    altPhone = serializers.SerializerMethodField()
    altEmail = serializers.CharField(source='lead.alt_email', read_only=True)
    visa = serializers.CharField(source='lead.visa')
    state = serializers.CharField(source='lead.state')
    ret = serializers.CharField(source='return_type')
    statusSince = serializers.SerializerMethodField()
    agent = serializers.SerializerMethodField()
    agentId = serializers.IntegerField(source='agent_id', read_only=True)
    reviewCpa = serializers.SerializerMethodField()
    reviewCpaId = serializers.IntegerField(source='review_cpa_id', read_only=True)
    execCpa = serializers.SerializerMethodField()
    execCpaId = serializers.IntegerField(source='exec_cpa_id', read_only=True)
    docs = CaseDocumentSerializer(many=True, read_only=True)
    reviews = CaseReviewSerializer(many=True, read_only=True)
    history = CaseEventSerializer(many=True, read_only=True)
    quote = serializers.SerializerMethodField()
    est = serializers.SerializerMethodField()
    invoice = serializers.SerializerMethodField()
    esign = serializers.SerializerMethodField()
    filing = serializers.SerializerMethodField()
    irs = serializers.SerializerMethodField()
    refundSt = serializers.CharField(source='refund_status')
    supportNote = serializers.CharField(source='support_note')
    closedAt = serializers.SerializerMethodField()
    linkOpened = serializers.SerializerMethodField()
    refCode = serializers.CharField(source='ref_code')
    ssn4 = serializers.SerializerMethodField()
    fileTypes = serializers.JSONField(source='file_types', read_only=True)
    oldFileNos = serializers.SerializerMethodField()
    feeHidden = serializers.SerializerMethodField()
    prevFee = serializers.SerializerMethodField()
    irsMode = serializers.SerializerMethodField()
    docsIn = serializers.SerializerMethodField()
    taxYear = serializers.IntegerField(source='tax_year', read_only=True)
    family = serializers.SerializerMethodField()
    friendOff = serializers.SerializerMethodField()
    billingRules = serializers.SerializerMethodField()
    canChangeCpa = serializers.SerializerMethodField()
    cpaBack = serializers.JSONField(source='cpa_back', read_only=True)
    returnKind = serializers.CharField(source='return_kind', read_only=True)
    extensionFiled = serializers.BooleanField(source='extension_filed', read_only=True)
    billDisposition = serializers.CharField(source='bill_disposition', read_only=True)
    billRemarks = serializers.JSONField(source='bill_remarks', read_only=True)
    billLog = serializers.JSONField(source='bill_log', read_only=True)
    billNextAt = serializers.DateTimeField(source='bill_next_at', read_only=True)

    class Meta:
        model = Case
        fields = [
            'id', 'leadId', 'fileNo', 'clientName', 'email', 'phone', 'altPhone', 'altEmail', 'visa', 'state', 'ret',
            'status', 'statusSince', 'round', 'agent', 'agentId', 'reviewCpa', 'reviewCpaId', 'execCpa', 'execCpaId',
            'docs', 'reviews', 'history', 'quote', 'est', 'invoice', 'esign', 'filing', 'irs',
            'refundSt', 'supportNote', 'closedAt', 'linkOpened', 'refCode', 'ssn4', 'fileTypes', 'oldFileNos', 'feeHidden', 'prevFee', 'irsMode', 'docsIn', 'cpaBack', 'returnKind', 'extensionFiled', 'billDisposition', 'billRemarks', 'billLog', 'billNextAt', 'taxYear', 'family', 'friendOff', 'canChangeCpa', 'billingRules'
        ]

    def get_oldFileNos(self, obj):
        return [x for x in (obj.old_file_nos or '').split(',') if x]

    def get_phone(self, obj):
        return phones.shown(obj.lead.phone)

    def get_altPhone(self, obj):
        return phones.shown(obj.lead.alt_phone)

    def get_statusSince(self, obj):
        return to_ms(obj.status_since)

    def get_closedAt(self, obj):
        return to_ms(obj.closed_at)

    def get_linkOpened(self, obj):
        return to_ms(obj.link_opened)

    def get_agent(self, obj):
        return obj.agent.full_name if obj.agent else None

    def get_reviewCpa(self, obj):
        return obj.review_cpa.full_name if obj.review_cpa else None

    def get_execCpa(self, obj):
        return obj.exec_cpa.full_name if obj.exec_cpa else None

    def get_ssn4(self, obj):
        # The real last 4 digits, only if they were saved; never an invented number.
        details = getattr(obj.lead, 'protected', None)
        return (details.ssn_last4 if details and details.ssn_last4 else '')

    @staticmethod
    def _client_copy(q):
        if q.client_lines is None and not q.client_log:
            return None
        return {'lines': q.client_lines, 'note': q.client_note, 'fromRefund': q.from_refund, 'log': q.client_log[:5],
                'stale': q.client_lines is not None and q.client_base != q.lines}

    @staticmethod
    def _range(v):
        who = phones.viewer()
        return None if v is None or (who is not None and who.role in ('compliance', 'hr', 'process')) else float(v)

    @staticmethod
    def _sees(kind):
        who = phones.viewer()
        return who is None or rules.can_see_fee(who, kind)  # no viewer = server-side use (tests, jobs)

    def get_quote(self, obj):
        if not hasattr(obj, 'quote') or not obj.quote:
            return None
        if not self._sees('cur'):  # amounts are not sent at all
            return {'lines': [{'svc': l.get('svc'), 'amt': None} for l in obj.quote.lines], 'note': '', 'by': obj.quote.by.full_name if obj.quote.by else 'CPA', 'total': None,
                    'feeMin': self._range(obj.quote.fee_min), 'feeMax': self._range(obj.quote.fee_max), 'client': None}  # the range is for negotiating, so it stays visible
        return {
            'lines': obj.quote.lines,
            'note': obj.quote.note,
            'by': obj.quote.by.full_name if obj.quote.by else 'CPA',
            'total': float(obj.quote.total_amount),
            'feeMin': self._range(obj.quote.fee_min), 'feeMax': self._range(obj.quote.fee_max),
            'lastFee': float(obj.quote.last_fee) if obj.quote.last_fee is not None and self._sees('prev') else None,
            'client': self._client_copy(obj.quote),
        }

    def get_est(self, obj):
        """The CPA's tax planning estimate, every version. The fee follows the same rules as the quote's: teams that may not see fees get none."""
        who = phones.viewer()
        if who is not None and who.role not in ('owner', 'billing', 'cpa', 'support', 'caller'):
            return None
        from . import estimates
        vs = list(obj.estimates.all())
        sees_fee, sees_prev = self._sees('cur'), self._sees('prev')
        can = {'prepare': bool(who) and estimates.can_prepare(who, obj), 'revise': bool(who) and estimates.can_revise(who, obj), 'send': bool(who) and estimates.can_send(who, obj),
               'revise_fee': bool(who) and estimates.revises_fee(who), 'billing_revise': bool(who) and who.role == 'billing'}
        if not vs and not can['prepare']:
            return None
        sent = [{'v': s.version, 't': to_ms(s.at), 'by': s.by.full_name if s.by else '', 'ch': estimates.CHANNEL_LABEL.get(s.channel, s.channel)} for s in obj.estimate_sends.all()]
        from .estimate_files import listing
        files = listing(obj, who) if who is not None else None
        return {'can': can, 'sent': sent, 'files': files, 'versions': [{
            'v': e.version, 't': to_ms(e.at), 'by': e.by.full_name if e.by else 'CPA', 'tables': e.tables,
            'fee': float(e.fee) if sees_fee else None, 'feeMin': self._range(e.fee_min), 'feeMax': self._range(e.fee_max),
            'lastFee': float(e.last_fee) if e.last_fee is not None and sees_prev else None, 'lastRemarks': e.last_remarks if sees_prev else '',
            'details': e.details, 'note': e.note, 'chg': e.change_note} for e in vs]}

    def get_billingRules(self, obj):
        """The Owner's switches that shape Billing's panel (Admin → Case rules), for Billing and the Owner."""
        who = phones.viewer()  # the person the case is shown to
        if not who or who.role not in ('billing', 'owner'):
            return None
        r = self.context.get('_case_rules')
        if r is None:  # read once per request, not once per case in a list
            from .caserules import current
            r = self.context['_case_rules'] = current()
        return {'feeEdit': r.billing_fee_edit or who.role == 'owner', 'minFeeOn': r.min_fee_on,
                'payLinkLocked': r.pay_link_locked and who.role != 'owner', 'defaultPayLink': r.default_pay_link}

    def get_friendOff(self, obj):
        """The referral discount a referred friend will get on their first invoice, until the invoice is made."""
        if getattr(obj, 'invoice', None):
            return 0
        from billing.refmodel import friend_off_for
        return float(friend_off_for(obj.lead, cached=True))

    def get_canChangeCpa(self, obj):
        """May the person looking hand this file to another CPA? The Owner, or a role the Owner switched on."""
        from accounts.roleperms import has
        who = phones.viewer()
        return bool(who is not None and (who.role == 'owner' or has(who, 'case.cpaChange')))

    def get_family(self, obj):
        who = phones.viewer()
        if who is not None and who.role not in ('owner', 'billing', 'cpa', 'process', 'support'):
            return None
        from questionnaire.services import family_for
        return family_for(obj, cached=True)

    def get_docsIn(self, obj):
        return {'t': to_ms(obj.docs_in_at), 'n': obj.docs_in_count} if obj.docs_in_at else None

    def get_feeHidden(self, obj):
        return not self._sees('cur')

    def get_prevFee(self, obj):
        """What the client paid last year: the final total of a linked old file that is still in the CRM."""
        if not self._sees('prev'):
            return None
        for no in [x for x in (obj.old_file_nos or '').split(',') if x]:
            old = Case.objects.filter(file_no=no).select_related('invoice').first()
            inv = old and getattr(old, 'invoice', None)
            if inv:
                return {'amt': float(inv.fee) - float(inv.discount), 'src': f'TY{old.tax_year} · {no}'}
        q = getattr(obj, 'quote', None)
        if q and q.last_fee is not None:
            return {'amt': float(q.last_fee), 'src': 'noted by CPA'}
        return None

    def get_invoice(self, obj):
        inv = getattr(obj, 'invoice', None)
        if not inv:
            return None
        if not self._sees('cur'):
            return {'id': inv.number, 'sharedAt': to_ms(inv.shared_at), 'discount': None, 'reminders': inv.reminders, 'channel': inv.channel,
                    'payments': [{'amt': None, 'method': p.method, 't': to_ms(p.at)} for p in inv.payments.all()]}
        return {'id': inv.number, 'fee': float(inv.fee), 'sharedAt': to_ms(inv.shared_at), 'discount': float(inv.discount), 'reminders': inv.reminders,
                'channel': inv.channel, 'payLink': inv.pay_link, 'payments': [{'id': p.pk, 'card': bool(p.external_id), 'amt': float(p.amount), 'method': p.method, 't': to_ms(p.at)} for p in inv.payments.all()]}

    def get_esign(self, obj):
        sig = getattr(obj, 'signature', None)  # the esign app's request, if the CPA has sent one
        if not sig:
            return {'status': 'not_sent', 'contacts': []}
        return {
            'status': 'sent' if sig.status == 'sent' else 'signed', 'verified': sig.status == 'verified',
            'sentAt': to_ms(sig.sent_at), 'signedAt': to_ms(sig.signed_at), 'sig': sig.signed_name or None,
            'via': sig.received_via, 'locked': bool(sig.locked_at), 'wrongNames': sig.wrong_names,
            'contacts': [{'channel': c.channel, 'note': c.note, 't': to_ms(c.at), 'by': c.by.full_name if c.by else None}
                         for c in sig.contacts.all()],
        }

    def get_filing(self, obj):
        f = getattr(obj, 'filing_record', None)
        if not f:
            return None
        return {'t': to_ms(f.filed_at), 'on': f.filed_at.strftime('%b ') + str(f.filed_at.day), 'by': f.method, 'by_name': f.filed_by.full_name if f.filed_by else ''}

    def get_irsMode(self, obj):
        who = phones.viewer()
        return rules.irs_mode(who) if who else 'edit'

    def get_irs(self, obj):
        f = getattr(obj, 'filing_record', None)
        if not f or self.get_irsMode(obj) == 'none':
            return None
        return {'fed': {'st': f.fed_status, 't': to_ms(f.fed_updated_at)}, 'state': {'st': f.state_status, 't': to_ms(f.state_updated_at)} if f.state_status else None,
                'informed': [to_ms(i.at) for i in f.informed.all()]}
