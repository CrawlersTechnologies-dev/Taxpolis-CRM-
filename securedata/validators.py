from rest_framework.exceptions import ValidationError

from .masking import digits


def clean_ssn(value):
    """A 9-digit SSN or ITIN, digits only. Rejects numbers the SSA never issues."""
    d = digits(value)
    if len(d) != 9:
        raise ValidationError('An SSN or ITIN has 9 digits.')
    area, group, serial = d[:3], d[3:5], d[5:]
    if area in ('000', '666') or group == '00' or serial == '0000':
        raise ValidationError('That is not a valid SSN or ITIN.')
    return d


def clean_routing(value):
    """A 9-digit US bank routing (ABA) number, with its checksum."""
    d = digits(value)
    if len(d) != 9:
        raise ValidationError('A routing number has 9 digits.')
    n = [int(c) for c in d]
    if (3 * (n[0] + n[3] + n[6]) + 7 * (n[1] + n[4] + n[7]) + (n[2] + n[5] + n[8])) % 10 != 0:
        raise ValidationError('That routing number does not look right. Check it and try again.')
    return d


def clean_account(value):
    d = digits(value)
    if not 4 <= len(d) <= 17:
        raise ValidationError('A bank account number has 4 to 17 digits.')
    return d
