from datetime import timedelta
from unittest import mock

from django.utils import timezone

from . import invytra, whatsapp_retry
from .models import ClientMessage
from .test_whatsapp_send import WhatsAppSendingTests as Base


def down(status=502):
    return invytra.InvytraError('Invytra is down', 'ERROR', status=status)


class RetryTests(Base):
    """Invytra's server down (502/503/504 or Cloudflare 52x): tried again in the background with the same Idempotency-Key."""
    locals().update({name: None for name in dir(Base) if name.startswith('test_')})

    def setUp(self):
        super().setUp()
        self.started = mock.patch.object(whatsapp_retry, 'start').start()
        self.waits = []

    def first_send_fails(self, status=502):
        self.send_template.side_effect = down(status)
        with self.captureOnCommitCallbacks(execute=True):
            return self.send()

    def retry(self):
        message_id, attempt = self.started.call_args[0]
        whatsapp_retry.run(message_id, attempt, sleep=self.waits.append)
        return ClientMessage.objects.get(pk=message_id)

    def keys(self):
        return [c.kwargs['idempotency_key'] for c in self.send_template.call_args_list]

    def test_the_message_waits_as_trying_again(self):
        r = self.first_send_fails(520)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['delivery'], 'retrying')
        self.assertIn('don’t send it again', r.json()['error'])
        self.assertTrue(self.started.called)

    def test_a_later_try_gets_through_with_the_same_key(self):
        self.first_send_fails()
        self.send_template.side_effect = [down(503), {'wamid': 'wamid.OK'}]
        m = self.retry()
        self.assertEqual((m.delivery, m.error, m.external_id), ('sent', '', 'wamid.OK'))
        self.assertEqual(self.waits, [60, 60])
        self.assertEqual(len(self.keys()), 3)
        self.assertEqual(len(set(self.keys())), 1)  # never a second message

    def test_after_three_retries_it_is_marked_not_delivered(self):
        self.first_send_fails(504)
        m = self.retry()
        self.assertEqual((m.delivery, m.error), ('failed', 'Invytra is down'))
        self.assertEqual((len(self.waits), len(self.keys())), (3, 4))

    def test_a_different_refusal_during_a_retry_stops_at_once(self):
        self.first_send_fails()
        self.send_template.side_effect = invytra.InvytraError('Payment problem on the WhatsApp account', 'SEND_FAILED', status=422)
        m = self.retry()
        self.assertEqual((m.delivery, m.error, len(self.waits)), ('failed', 'Payment problem on the WhatsApp account', 1))

    def test_an_ordinary_refusal_is_not_retried(self):
        r = self.first_send_fails(422)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(self.started.called)

    def test_a_waiting_message_left_by_a_restart_is_given_up(self):
        self.first_send_fails()
        self.assertEqual(whatsapp_retry.give_up_stale(), 0)
        ClientMessage.objects.update(at=timezone.now() - timedelta(minutes=20))
        self.assertEqual(whatsapp_retry.give_up_stale(), 1)
        self.assertEqual(ClientMessage.objects.get().delivery, 'failed')
