"""The estimate email carries the same formatted tables as the preview (built on the server from the saved estimate)."""
from django.test import SimpleTestCase

from .estimate_email import build_html, money, plain_tables

TABLES = [{'head': 'Tax planning estimation', 'title': 'TP', 'rows': [{'p': 'Federal', 'a': 12332}, {'p': 'State (Other)', 'a': 232}]},
          {'head': 'Tax estimate', 'title': '', 'rows': [{'p': 'Federal', 'a': -1500.5}, {'p': '<b>x</b>', 'a': '200'}]}]


def message(tables):
    return f'Hi Vivek,\n\nHere is your estimate:\n\n{plain_tables(tables)}\n\nThese are estimates.\nTaxpolis Billing'


class EstimateEmailTests(SimpleTestCase):
    def test_amounts_match_the_screen(self):
        self.assertEqual(money(12332), '$12,332')
        self.assertEqual(money(-232), '($232)')
        self.assertEqual(money(12.5), '$12.50')

    def test_tables_become_formatted_and_the_words_stay(self):
        html = build_html(TABLES, message(TABLES))
        self.assertIn('Hi Vivek,<br>', html)
        self.assertIn('background:#068EF1', html)
        self.assertIn('Tax planning estimation – TP', html)
        self.assertIn('Total Refund', html)
        self.assertIn('$12,564', html)
        self.assertIn('Total Due', html)
        self.assertIn('($1,300.50)', html)
        self.assertIn('Taxpolis Billing', html)

    def test_nothing_from_the_estimate_is_treated_as_html(self):
        html = build_html(TABLES, message(TABLES))
        self.assertIn('&lt;b&gt;x&lt;/b&gt;', html)
        self.assertNotIn('<b>x</b>', html)

    def test_rewritten_tables_send_plain_text_only(self):
        self.assertIsNone(build_html(TABLES, 'Hi, I wrote it my own way'))
        self.assertIsNone(build_html([], message([])))
