import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from accounts import phones
from securedata.scan import sensitive_kind

from .models import Questionnaire
from .schema import FIELDS, SECTIONS, applies, fresh_years, required_keys

MASK = '•••-••-'
EXPENSE_LINES = ['exp_utilities', 'exp_abroad', 'exp_gas', 'exp_mobile', 'exp_gadgets', 'exp_rent', 'exp_travel', 'exp_other']
EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
LIMITS = {'text': 200, 'textarea': 2000, 'tel': 30, 'email': 120}


def load(case, cached=False):
    """The saved answers. `cached=True` uses the questionnaire already loaded with the case (the case list does this for every row);
    everything else asks the database, so it always sees the latest save."""
    if cached:
        try:
            q = case.questionnaire
        except Questionnaire.DoesNotExist:
            q = None
    else:
        q = Questionnaire.objects.filter(case=case).first()
    return json.loads(q.answers) if q and q.answers else {}


def prefill(case):
    """What we already know about the client, so they do not type it again."""
    lead = case.lead
    first, _, last = lead.name.partition(' ')
    ret = '1040-NR - Nonresident Business' if '1040-NR' in (case.return_type or '') else '1040 - U.S. Individual'
    return {k: v for k, v in {'tax_year': str(case.tax_year), 'return_type': ret, 'first_name': first, 'last_name': last.strip(),
                              'email': lead.email or '', 'phone': lead.phone or '', 'state': lead.state or ''}.items() if v}


def digits(text):
    return re.sub(r'\D', '', str(text or ''))


def mask_ssn(value):
    return MASK + digits(value)[-4:] if value else ''


def _date(value, label):
    try:
        d = date.fromisoformat(str(value))
    except ValueError:
        raise ValueError(f'{label}: enter a valid date.')
    if d.year < 1900 or d > date.today():
        raise ValueError(f'{label}: that date is not possible.')
    return d.isoformat()


def _money(value, label):
    try:
        d = Decimal(str(value).replace(',', '').replace('$', '').strip())
    except InvalidOperation:
        raise ValueError(f'{label}: enter a number.')
    if d < 0 or d > 10_000_000:
        raise ValueError(f'{label}: enter an amount between 0 and 10,000,000.')
    return str(d.quantize(Decimal('0.01')))


def _one(spec, value, old=None):
    """The checked value of one answer ('' to clear). Raises ValueError with a message for the client."""
    label, kind = spec['label'], spec['kind']
    if value is None or (isinstance(value, str) and not value.strip()):
        return ''
    if spec.get('sensitive'):
        if str(value).startswith('•'):
            return old or ''  # the masked placeholder came back unchanged: keep what is stored
        d = digits(value)
        if len(d) != 9:
            raise ValueError(f'{label}: an SSN or ITIN has 9 digits.')
        return d
    if kind in ('yesno',):
        if value not in ('yes', 'no'):
            raise ValueError(f'{label}: choose Yes or No.')
        return value
    if kind == 'select':
        if value not in spec['options']:
            raise ValueError(f'{label}: choose one of the options.')
        return value
    if kind == 'date':
        return _date(value, label)
    if kind == 'money':
        return _money(value, label)
    text = re.sub(r'[ \t]+', ' ', str(value)).strip()
    if len(text) > LIMITS.get(kind, 200):
        raise ValueError(f'{label}: that is too long.')
    if spec.get('key') == 'in_pin' and not re.fullmatch(r'\d{6}', text):
        raise ValueError(f'{label}: a PIN code has 6 digits.')
    if kind == 'email' and not EMAIL.match(text):
        raise ValueError(f'{label}: enter a valid email address.')
    if sensitive_kind(text):
        raise ValueError(f'{label}: please don’t type an SSN or account number here. Use the SSN field, or tell your agent on a secure call.')
    return text


def _rows(spec, value, old_rows):
    if not isinstance(value, list):
        raise ValueError(f'{spec["label"]}: not valid.')
    out = []
    for i, row in enumerate(value[:spec['max_rows']]):
        if not isinstance(row, dict):
            raise ValueError(f'{spec["label"]}: not valid.')
        old = old_rows[i] if i < len(old_rows) else {}
        clean = {s['key']: _one(s, row.get(s['key']), old.get(s['key'])) for s in spec['fields']}
        if any(clean.values()):
            out.append({k: v for k, v in clean.items() if v})
    return out


def clean(incoming, existing):
    """Merge the client's answers into what is saved. Returns (answers, errors{key: message})."""
    answers, errors = dict(existing), {}
    for key, value in (incoming or {}).items():
        spec = FIELDS.get(key)
        detail = key.endswith('_detail') and FIELDS.get(key[:-7], {}).get('kind') == 'yesno'
        try:
            if detail:
                answers[key] = _one({'label': 'Details', 'kind': 'text'}, value)
            elif not spec:
                continue
            elif spec['kind'] == 'list':
                answers[key] = _rows(spec, value, existing.get(key, []))
            else:
                answers[key] = _one(spec, value, existing.get(key))
        except ValueError as err:
            errors[key] = str(err)
    for key in [k for k in answers if k.endswith('_detail') and answers.get(k[:-7]) != 'yes']:
        answers[key] = ''  # a details box only counts when the answer is Yes
    return answers, errors


def missing(answers):
    return [k for k in required_keys(answers) if not answers.get(k)]


def save(case, incoming):
    """Save (a draft of) the answers. Returns (questionnaire, errors). Nothing is saved when any answer is invalid."""
    fresh_years(case.tax_year)
    q = Questionnaire.objects.filter(case=case).first() or Questionnaire(case=case)
    # What we already knew (name, email, tax year...) counts as answered and is kept with the answers.
    existing = {**prefill(case), **(json.loads(q.answers) if q.answers else {})}
    answers, errors = clean(incoming, existing)
    if errors:
        return q, errors
    lines = [Decimal(answers[k]) for k in EXPENSE_LINES if answers.get(k)]
    if lines and not answers.get('exp_total'):
        answers['exp_total'] = str(sum(lines).quantize(Decimal('0.01')))  # no total typed: the sum of the lines
    before = family_state(existing)
    q.answers = json.dumps(answers, ensure_ascii=False)
    q.complete = not missing(answers)
    q.save()
    after_save(case, before)
    return q, {}


def is_complete(case):
    q = Questionnaire.objects.filter(case=case).first()
    return bool(q and q.complete)


def masked(answers):
    """The answers as the client's browser may see them: SSNs show only their last four digits."""
    out = {}
    for key, value in answers.items():
        spec = FIELDS.get(key)
        if spec and spec.get('sensitive'):
            out[key] = mask_ssn(value)
        elif spec and spec['kind'] == 'list':
            out[key] = [{k: (mask_ssn(v) if next((s for s in spec['fields'] if s['key'] == k), {}).get('sensitive') else v) for k, v in row.items()} for row in value]
        else:
            out[key] = value
    return out


def page(case):
    """What the upload page needs: the questions, the answers so far (SSNs masked) and what is still unanswered."""
    fresh_years(case.tax_year)
    saved = load(case)
    answers = {**prefill(case), **saved}
    return {'sections': [_section_json(s) for s in SECTIONS], 'answers': masked(answers), 'complete': is_complete(case),
            'missing': len(missing(answers)), 'family': family_state(answers)}


def _section_json(s):
    def field(x):
        return {k: (list(v) if isinstance(v, tuple) else [field(y) for y in v] if k == 'fields' else v) for k, v in x.items()}
    return {'id': s['id'], 'title': s['title'], 'show_if': list(s['show_if']) if s.get('show_if') else None, 'fields': [field(x) for x in s['fields']]}


def staff_view(case, reveal=False):
    """The answers laid out for the team, section by section. SSNs are masked unless `reveal`."""
    fresh_years(case.tax_year)
    q = Questionnaire.objects.filter(case=case).first()
    if not q or not q.answers:
        return None
    a = json.loads(q.answers)

    def shown(spec, v):
        if spec.get('sensitive'):
            return v if reveal else mask_ssn(v)
        if spec['kind'] == 'yesno':
            return 'Yes' if v == 'yes' else 'No'
        if spec['kind'] == 'money':
            return f'${Decimal(v):,.2f}'
        if spec['kind'] == 'tel':
            return phones.shown(v)
        return v

    sections = []
    for s in SECTIONS:
        if not applies(s, a):
            continue
        rows = []
        for x in s['fields']:
            if not applies(x, a) or not a.get(x['key']):
                continue
            if x['kind'] == 'list':
                for n, row in enumerate(a[x['key']], 1):
                    rows.append({'label': f'{x["label"]} {n}', 'value': ' · '.join(f'{sub["label"]}: {shown(sub, row[sub["key"]])}' for sub in x['fields'] if row.get(sub['key']))})
                continue
            value = shown(x, a[x['key']])
            if x['kind'] == 'yesno' and a.get(x['key'] + '_detail'):
                value += ' · ' + a[x['key'] + '_detail']
            rows.append({'label': x['label'], 'value': value})
        if rows:
            sections.append({'title': s['title'], 'rows': rows})
    return {'complete': q.complete, 'updated_at': q.updated_at, 'sections': sections}


# ---- family details: who needs an SSN / ITIN, and which are on file ----
def _has_tin(v):
    return len(digits(v)) == 9


def family_state(answers):
    """How complete the family numbers and addresses are. Counts only: no number ever leaves this function."""
    a = answers or {}
    married = a.get('marital') == 'Married'
    deps = [d for d in (a.get('dependents') or []) if d.get('name')] if a.get('marital') != 'Single' and a.get('has_dependents') == 'yes' else []
    need = 1 + (1 if married else 0) + len(deps)
    have = (1 if _has_tin(a.get('ssn')) else 0) + (1 if married and _has_tin(a.get('spouse_ssn')) else 0) + sum(1 for d in deps if _has_tin(d.get('ssn')))
    us = all(a.get(k) for k in ('street', 'city', 'state', 'zip'))
    return {'need': need, 'have': have, 'missing': max(0, need - have), 'us_address': us, 'india_address': bool(a.get('in_address')),
            'spouse': married, 'dependants': len(deps), 'complete': have >= need and us}


def family_for(case, cached=False):
    return family_state({**prefill(case), **load(case, cached)})


COLLECT_TASK = 'Collect SSN / ITIN: '


def after_save(case, before):
    """When the last missing number or the US address arrives, close Billing's task and tell Billing and the CPA."""
    from datetime import timedelta  # noqa: F401
    from django.utils import timezone
    from cases.models import CaseEvent
    from work.models import Notification, Task
    now_state = family_for(case)
    if now_state['complete'] and not before['complete']:
        Task.objects.filter(lead=case.lead, done=False, title__startswith=COLLECT_TASK).update(done=True, done_at=timezone.now())
        CaseEvent.objects.create(case=case, kind='sheet', by_client=True, at=timezone.now(),
                                 text=f'Client added family SSN / ITIN and addresses · {now_state["have"]} of {now_state["need"]} numbers')
        for who in {case.exec_cpa, case.review_cpa} - {None}:
            Notification.objects.create(recipient=who, text=f'{case.lead.name} added all family SSN / ITIN numbers', lead=case.lead)
