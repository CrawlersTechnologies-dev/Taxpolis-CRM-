import hashlib
import hmac
import io
import json
import time
import urllib.error
from unittest import mock

from django.test import SimpleTestCase, override_settings

from . import invytra

KEY = 'inv_TESTKEY_not_real'
SECRET = 'whsec_test_secret'
ON = override_settings(INVYTRA_API_KEY=KEY, INVYTRA_WEBHOOK_SECRET=SECRET, INVYTRA_NUMBER='918012345678',
                       INVYTRA_API_URL='https://invytra.test/api/v1')


class Reply:
    """A stand-in for what urlopen gives back."""

    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def refusal(status, code, message='x', retry_after=None):
    headers = {'Retry-After': str(retry_after)} if retry_after else {}
    return urllib.error.HTTPError('https://invytra.test', status, 'err', headers, io.BytesIO(json.dumps({'error': {'code': code, 'message': message}}).encode()))


def sent(fake):
    """The request the code tried to send: (url, method, headers, body)."""
    req = fake.call_args[0][0]
    headers = {k.lower(): v for k, v in req.header_items()}
    return req.full_url, req.get_method(), headers, json.loads(req.data) if req.data else None


@ON
class SendingTests(SimpleTestCase):
    def test_a_template_goes_out_in_the_documented_shape(self):
        with mock.patch('urllib.request.urlopen', return_value=Reply({'data': {'id': 'cm1', 'wamid': 'wamid.1'}})) as fake:
            out = invytra.send_template('+91 98765-43210', 'invoice_ready', 'en', {1: 'Ravi', 2: '$40'},
                                        header_media_url='https://files.test/a.pdf', first_name='Ravi', opt_in=True, idempotency_key='invoice-8812')
        url, method, headers, body = sent(fake)
        self.assertEqual((url, method), ('https://invytra.test/api/v1/whatsapp/messages', 'POST'))
        self.assertEqual(headers['authorization'], f'Bearer {KEY}')
        self.assertEqual(headers['idempotency-key'], 'invoice-8812')
        self.assertEqual(body, {
            'to': '919876543210', 'from': '918012345678', 'type': 'template',
            'template': {'name': 'invoice_ready', 'language': 'en', 'variables': {'1': 'Ravi', '2': '$40'}, 'headerMediaUrl': 'https://files.test/a.pdf'},
            'contact': {'firstName': 'Ravi', 'optIn': True}})
        self.assertEqual(out['wamid'], 'wamid.1')

    def test_opt_in_is_only_sent_when_it_is_really_true(self):
        with mock.patch('urllib.request.urlopen', return_value=Reply({'data': {}})) as fake:
            invytra.send_template('919876543210', 'hello', opt_in=None)
        self.assertNotIn('contact', sent(fake)[3])

    def test_text_and_file_shapes(self):
        with mock.patch('urllib.request.urlopen', return_value=Reply({'data': {}})) as fake:
            invytra.send_text('919876543210', 'Thanks, we have the documents.', reply_to='wamid.9')
            text = sent(fake)[3]
            invytra.send_file('919876543210', 'https://files.test/r.pdf', 'document', 'receipt.pdf', 'Your receipt')
            media = sent(fake)[3]
        self.assertEqual((text['type'], text['text'], text['replyTo']), ('text', 'Thanks, we have the documents.', 'wamid.9'))
        self.assertEqual(media['media'], {'type': 'document', 'url': 'https://files.test/r.pdf', 'fileName': 'receipt.pdf', 'caption': 'Your receipt'})

    def test_lookups_use_get_and_the_phone_digits(self):
        with mock.patch('urllib.request.urlopen', return_value=Reply({'data': {'optedOut': False, 'windowOpenUntil': None}})) as fake:
            state = invytra.contact_state('+91 98765 43210')
        url, method, _, body = sent(fake)
        self.assertEqual((url, method, body), ('https://invytra.test/api/v1/whatsapp/contacts/919876543210', 'GET', None))
        self.assertFalse(state['optedOut'])
        with mock.patch('urllib.request.urlopen', return_value=Reply({'data': []})) as fake:
            invytra.templates()
        self.assertEqual(sent(fake)[0], 'https://invytra.test/api/v1/whatsapp/templates?status=approved')


@ON
class RefusalTests(SimpleTestCase):
    def send(self, error):
        with mock.patch('urllib.request.urlopen', side_effect=error):
            with self.assertRaises(invytra.InvytraError) as ctx:
                invytra.send_text('919876543210', 'hi')
        return ctx.exception

    def test_each_refusal_gets_a_plain_message_and_keeps_the_code(self):
        for status, code, words in [(422, 'WINDOW_CLOSED', '24 hours'), (409, 'OPTED_OUT', 'STOP'), (422, 'NO_CONSENT', 'agreed'),
                                    (401, 'UNAUTHORIZED', 'API key'), (409, 'NUMBER_NOT_CONNECTED', 'reconnected')]:
            err = self.send(refusal(status, code, 'Invytra wording'))
            self.assertEqual(err.code, code)
            self.assertIn(words, err.message)

    def test_a_rate_limit_says_how_long_to_wait(self):
        err = self.send(refusal(429, 'RATE_LIMITED', retry_after=12))
        self.assertEqual((err.code, err.retry_after), ('RATE_LIMITED', 12))

    def test_an_unknown_refusal_uses_invytras_own_words(self):
        err = self.send(refusal(502, 'SOMETHING_NEW', 'Meta said no'))
        self.assertEqual((err.code, err.message), ('SOMETHING_NEW', 'Meta said no'))

    def test_a_reason_in_any_shape_is_shown_and_never_thrown_away(self):
        def raw(status, body):
            return urllib.error.HTTPError('https://invytra.test', status, 'err', {}, io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode()))
        for body, shown in [({'error': 'Template not found on that number'}, 'Template not found on that number'),   # error as plain text
                            ({'message': 'Number is not connected'}, 'Number is not connected'),                      # message at the top
                            ({'error': {'message': 'Meta said no'}}, 'Meta said no'),                                  # no code
                            (b'Bad gateway from proxy', 'Bad gateway from proxy'),                                      # not JSON at all
                            ({}, 'error 500')]:                                                                         # nothing: still says something real
            err = self.send(raw(500, body))
            self.assertIn(shown, err.message, body)
            self.assertNotEqual(err.message, 'WhatsApp could not send this message.')

    def test_invytras_server_being_down_is_said_plainly(self):
        page = b'{"detail": "The origin web server returned an invalid or incomplete response to Cloudflare."}'
        for status, body in [(520, page), (502, b'<html>Bad gateway</html>'), (503, b'')]:
            err = self.send(urllib.error.HTTPError('https://invytra.test', status, 'err', {}, io.BytesIO(body)))
            self.assertIn(f'server problem right now (error {status})', err.message, body)
            self.assertNotIn('origin', err.message)

    def test_a_refused_send_keeps_metas_reason_and_code(self):
        err = self.send(refusal(422, 'SEND_FAILED', 'Payment problem on the WhatsApp account (Meta error 131042)'))
        self.assertEqual((err.code, err.message), ('SEND_FAILED', 'Payment problem on the WhatsApp account (Meta error 131042)'))

    def test_no_network_is_a_clear_message_without_the_key(self):
        err = self.send(urllib.error.URLError('down'))
        self.assertEqual(err.code, 'UNREACHABLE')
        self.assertNotIn(KEY, err.message)

    def test_without_a_key_nothing_is_sent(self):
        with override_settings(INVYTRA_API_KEY=''):
            self.assertFalse(invytra.configured())
            with mock.patch('urllib.request.urlopen') as fake:
                with self.assertRaises(invytra.InvytraError) as ctx:
                    invytra.send_text('919876543210', 'hi')
        fake.assert_not_called()
        self.assertEqual(ctx.exception.code, 'NOT_CONNECTED')


@ON
class SignatureTests(SimpleTestCase):
    BODY = b'{"id":"evt_1","event":"whatsapp.message.received"}'

    def header(self, body=None, secret=SECRET, stamp=None):
        stamp = str(int(stamp if stamp is not None else time.time()))
        mac = hmac.new(secret.encode(), stamp.encode() + b'.' + (body or self.BODY), hashlib.sha256).hexdigest()
        return f't={stamp},v1={mac}'

    def test_a_genuine_call_passes(self):
        self.assertTrue(invytra.verify_signature(self.BODY, self.header()))

    def test_a_changed_body_a_wrong_secret_or_a_missing_header_fails(self):
        self.assertFalse(invytra.verify_signature(self.BODY + b' ', self.header()))
        self.assertFalse(invytra.verify_signature(self.BODY, self.header(secret='other')))
        self.assertFalse(invytra.verify_signature(self.BODY, ''))
        self.assertFalse(invytra.verify_signature(self.BODY, 'nonsense'))
        self.assertFalse(invytra.verify_signature(self.BODY, 't=abc,v1=def'))

    def test_an_old_call_fails_even_with_a_good_signature(self):
        self.assertFalse(invytra.verify_signature(self.BODY, self.header(stamp=time.time() - 301)))
        self.assertTrue(invytra.verify_signature(self.BODY, self.header(stamp=time.time() - 200)))

    def test_with_no_secret_set_nothing_passes(self):
        with override_settings(INVYTRA_WEBHOOK_SECRET=''):
            self.assertFalse(invytra.verify_signature(self.BODY, self.header(secret='')))
