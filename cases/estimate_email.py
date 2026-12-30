"""The estimate email as the client sees it: the same blue-header tables as the preview, not only plain text.

The message Billing edits stays the plain-text part of the email (and what the timeline shows). The HTML part is built here from
the saved estimate, never from anything the browser sends, so nobody can slip their own HTML into a client email. Where the plain
tables Billing left in the message are found, they are swapped for the formatted tables; the rest of the message keeps their words.
"""
from html import escape

HEADS = ['Tax planning estimation', 'Tax estimate', 'Amended return estimate', 'Prior year estimate', 'Business return estimate', 'State return estimate']
BLUE, RED, GREEN, LINE = '#068EF1', '#d92d20', '#067647', '#e4e7ec'


def _num(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def money(value):
    """Same as the screen's fa(): $12,332, $12.50, and amounts due in brackets: ($232)."""
    v = _num(value)
    a = abs(v)
    s = f'${a:,.0f}' if a == int(a) else f'${a:,.2f}'
    return f'({s})' if v < 0 else s


def total(table):
    return sum(_num(r.get('a')) for r in table.get('rows') or [])


def total_label(value):
    return 'Total Due' if value < 0 else 'Total Refund'


def full_head(table):
    head = table.get('head') or HEADS[0]
    return head + (' – ' + table['title'] if table.get('title') else '')


def plain_tables(tables):
    """The tables exactly as the Send screen writes them into the message."""
    out = []
    for t in tables:
        rows = '\n'.join(f"{r.get('p', '')}: {money(r.get('a'))}" for r in t.get('rows') or [])
        out.append(f"{full_head(t).upper()}\n{rows}\n{total_label(total(t))}: {money(total(t))}")
    return '\n\n'.join(out)


def html_tables(tables):
    """Each estimate as a bordered table like the client's own sheet: a blue title row, Particulars and Amount columns, and the total."""
    edge = f'border:1px solid #98a2b3;'
    cell = f'{edge}padding:7px 12px;'
    parts = []
    for t in tables:
        T = total(t)
        rows = ''.join(
            f'<tr><td style="{cell}">{escape(str(r.get("p", "")))}</td>'
            f'<td style="{cell}text-align:right;{"color:" + RED + ";" if _num(r.get("a")) < 0 else ""}">{escape(money(r.get("a")))}</td></tr>'
            for r in t.get('rows') or [])
        parts.append(
            '<table role="presentation" cellpadding="0" cellspacing="0" '
            'style="border-collapse:collapse;font-family:Arial,Helvetica,sans-serif;font-size:14px;margin:0 0 16px;min-width:320px;max-width:520px;width:100%">'
            f'<tr><td colspan="2" style="{edge}background:{BLUE};color:#ffffff;font-weight:700;padding:9px 12px;text-align:center;text-transform:uppercase;letter-spacing:.3px">{escape(full_head(t))}</td></tr>'
            f'<tr><td style="{cell}font-weight:700;background:#f2f4f7">Particulars</td><td style="{cell}font-weight:700;background:#f2f4f7;text-align:right">Amount</td></tr>'
            f'{rows}'
            f'<tr><td style="{cell}font-weight:700">{total_label(T)}</td>'
            f'<td style="{cell}text-align:right;font-weight:700;color:{RED if T < 0 else GREEN}">{escape(money(T))}</td></tr></table>')
    return ''.join(parts)


def _text_html(text):
    """Plain text as HTML: lines starting with •, - or * become a bullet list (the points under the estimate), the rest keeps its line breaks."""
    import re
    out, bullets = [], []
    for line in escape(text).split('\n'):
        m = re.match(r'^\s*(?:•|-|\*)\s+(.*)', line)
        if m:
            bullets.append(f'<li>{m.group(1)}</li>')
            continue
        if bullets:
            out.append('<ul style="margin:6px 0 10px 18px;padding:0">' + ''.join(bullets) + '</ul>')
            bullets = []
        out.append(line + '<br>')
    if bullets:
        out.append('<ul style="margin:6px 0 10px 18px;padding:0">' + ''.join(bullets) + '</ul>')
    return ''.join(out)


def build_html(tables, body):
    """The HTML part for this message, or None when Billing rewrote the tables (then the email goes as their plain text only)."""
    block = plain_tables(tables)
    if not tables or block not in body:
        return None
    before, after = body.split(block, 1)
    return ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.55;color:#101828">'
            f'{_text_html(before)}{html_tables(tables)}{_text_html(after)}</div>')
