import re

from .models import ScanRule

DEFAULT_RULES = [
    ('Guaranteed refund promise', 'guarantee|100% refund|sure refund|assured refund', 'High', False),
    ('Asking for SSN over chat', 'send (me )?your (ssn|social)|your ssn is|social security number', 'High', True),
    ('Off-platform payment', 'paypal|cash app|venmo|pay me directly|my personal account', 'High', False),
    ('High-pressure wording', 'last chance|act now|limited time|today only', 'Medium', False),
    ('Rude or abusive language', 'stupid|idiot|shut up|useless', 'High', True),
    ('Fee waiver promise', 'free filing|no fee|waive the fee', 'Medium', False),
]
TEXT_CHANNELS = ('whatsapp', 'sms', 'chat')


def rules():
    """The watch list; the first time it is asked for, it is filled with the standard phrases."""
    if not ScanRule.objects.exists():
        ScanRule.objects.bulk_create([ScanRule(label=l, pattern=p, severity=s, text_only=t) for l, p, s, t in DEFAULT_RULES])
    return list(ScanRule.objects.filter(off=False))


def matches(rule_list, channel, text):
    """The rules that match this text on this channel."""
    found = []
    for r in rule_list:
        if r.text_only and channel not in TEXT_CHANNELS:
            continue
        try:
            if re.search(r.pattern, text or '', re.I):
                found.append(r)
        except re.error:
            continue
    return found


def hits(rule_list, channel, text):
    """Labels of the rules that match."""
    return [r.label for r in matches(rule_list, channel, text)]
