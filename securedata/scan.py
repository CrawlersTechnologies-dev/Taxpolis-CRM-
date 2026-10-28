"""Spot text that must not travel in messages: SSNs and long account or card numbers.

Used wherever staff type free text that a client may see (ticket replies now, WhatsApp, SMS and
email later). It only looks; it never stores or shows the number it found.
"""
import re

_SSN = re.compile(r'(?<!\d)\d{3}[- ]\d{2}[- ]\d{4}(?!\d)|(?<![\d+])\d{9}(?!\d)')
# Account and card numbers run 12 to 17 digits. A leading "+" means a phone number with its country
# code (e.g. +91 98765 43210), which is fine to send.
_LONG_NUMBER = re.compile(r'(?<![\d+])(?:\d[ -]?){11,16}\d(?!\d)')


def sensitive_kind(text):
    """'SSN' or 'account number' if the text seems to contain one, else None."""
    text = text or ''
    if _SSN.search(text):
        return 'SSN'
    if _LONG_NUMBER.search(text):
        return 'account number'
    return None
