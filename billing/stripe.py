"""Card payments through Stripe Checkout (a page hosted by Stripe), using only the standard library.

Only the secret key and the webhook signing secret from backend/.env are used; neither is ever sent to the browser.
Both are optional: with no key the client portal simply shows no "Pay now" button and Billing records payments by hand.
"""
import base64
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

API = 'https://api.stripe.com/v1/checkout/sessions'
TOLERANCE_SECONDS = 300


class StripeError(Exception):
    pass


def configured():
    return bool(settings.STRIPE_SECRET_KEY)


def create_checkout(invoice):
    """A Stripe page where the client pays what is still owed on this invoice. Returns (session id, page address)."""
    if not configured():
        raise StripeError('Card payments are not switched on.')
    lead = invoice.case.lead
    cents = int((invoice.balance * 100).to_integral_value())
    form = {
        'mode': 'payment',
        'line_items[0][quantity]': '1',
        'line_items[0][price_data][currency]': 'usd',
        'line_items[0][price_data][unit_amount]': str(cents),
        'line_items[0][price_data][product_data][name]': f'Taxpolis tax filing · {invoice.number}',
        'success_url': f'{settings.PORTAL_URL}/?paid=1',
        'cancel_url': f'{settings.PORTAL_URL}/?paid=0',
        'client_reference_id': invoice.number,
        'metadata[invoice]': invoice.number,
        'payment_intent_data[metadata][invoice]': invoice.number,
    }
    if lead.email:
        form['customer_email'] = lead.email
    req = urllib.request.Request(API, data=urllib.parse.urlencode(form).encode(), method='POST', headers={
        'Authorization': 'Basic ' + base64.b64encode(f'{settings.STRIPE_SECRET_KEY}:'.encode()).decode(),
        'Content-Type': 'application/x-www-form-urlencoded',
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            data = json.loads(res.read())
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise StripeError('Could not reach the card payment page. Try again in a moment.')
    if not data.get('url') or not data.get('id'):
        raise StripeError('Could not start the card payment.')
    return data['id'], data['url']


def verify_signature(payload, header, secret, now=None):
    """True when `header` (the Stripe-Signature value) matches `payload` (the raw request body) and is recent."""
    if not secret or not header:
        return False
    try:
        parts = [p.split('=', 1) for p in header.split(',')]
        stamp = next(v for k, v in parts if k == 't')
        signatures = [v for k, v in parts if k == 'v1']  # any other scheme is ignored
        age = abs((now or time.time()) - int(stamp))
    except (StopIteration, ValueError):
        return False
    if age > TOLERANCE_SECONDS:
        return False
    expected = hmac.new(secret.encode(), f'{stamp}.'.encode() + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in signatures)
