import re


def digits(value):
    return re.sub(r'\D', '', str(value or ''))


def last4(value):
    return digits(value)[-4:]


def mask_ssn(last_four):
    return f'•••-••-{last_four}' if last_four else ''


def mask_number(last_four):
    return f'••••{last_four}' if last_four else ''


def format_ssn(nine_digits):
    d = digits(nine_digits)
    return f'{d[:3]}-{d[3:5]}-{d[5:]}' if len(d) == 9 else d
