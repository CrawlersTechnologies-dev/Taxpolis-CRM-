"""The tax questionnaire: one list of questions used to draw the form, check the answers and show them to staff.

Field kinds: text, textarea, date, email, tel, select, yesno (optionally with a details box), money, list (repeatable rows).
A field with `sensitive` holds an SSN / ITIN: it is never sent back to the browser in full.
`show_if` is (other field, value): the question only applies when that answer matches.
"""

VISAS = ['H-1B', 'H-4', 'L-1', 'F-1 / OPT', 'J-1', 'Green card', 'US citizen', 'Other']
MARITAL = ['Single', 'Married', 'Divorced', 'Widowed']
RETURN_TYPES = ['1040 - U.S. Individual', '1040-NR - Nonresident Business']
YEARS = []  # filled by fresh_years(): the current tax year and three before it


def fresh_years(keep=None):
    """The tax years on offer, from today's date, so the list moves on by itself every 1 January (the same rule as
    cases.models.current_tax_year). Updated in place because the questions above hold this very list. `keep` adds a
    year an existing case already has (an older or late filing)."""
    from django.utils import timezone
    now = timezone.localdate().year - 1
    years = [str(y) for y in range(now, now - 4, -1)]
    if keep and str(keep) not in years:
        years.append(str(keep))
    YEARS[:] = years
    return YEARS




def f(key, label, kind='text', **kw):
    return {'key': key, 'label': label, 'kind': kind, **kw}


def yn(key, label, help='', required=True, detail='If yes, enter the amount and details'):
    return f(key, label, 'yesno', required=required, help=help, detail=detail)


SECTIONS = [
    {'id': 'personal', 'title': 'Tax filing & personal information', 'fields': [
        f('tax_year', 'Tax year', 'select', options=YEARS, required=True),
        f('return_type', 'Return type', 'select', options=RETURN_TYPES, required=True),
        f('first_name', 'First name', required=True),
        f('last_name', 'Last name', required=True),
        f('dob', 'Date of birth', 'date', required=True),
        f('ssn', 'SSN / ITIN number', sensitive=True, help='Stored encrypted. Only the people preparing your return can open it.'),
        f('visa', 'Visa category', 'select', options=VISAS),
        f('first_entry', 'First date of entry to the US', 'date'),
        f('occupation', 'Current occupation'),
        f('phone', 'Phone number', 'tel'),
        f('email', 'Email address', 'email'),
        f('street', 'Street address'),
        f('city', 'City'),
        f('state', 'State'),
        f('zip', 'ZIP / postal code'),
        f('country', 'Country'),
        f('in_address', 'Address in India (if you have one)'),
        f('in_city', 'City in India'),
        f('in_state', 'State in India'),
        f('in_pin', 'PIN code (India)'),
        f('marital', 'Marital status', 'select', options=MARITAL, required=True),
        f('marriage_date', 'Date of marriage', 'date', show_if=('marital', 'Married')),
    ]},
    {'id': 'spouse', 'title': 'Spouse details', 'show_if': ('marital', 'Married'), 'fields': [
        f('spouse_name', 'Spouse full name'),
        f('spouse_ssn', 'Spouse SSN / ITIN number', sensitive=True, help='If your spouse has none, tell your agent: an ITIN must be applied for.'),
        f('spouse_visa', 'Spouse visa category', 'select', options=VISAS),
        f('spouse_dob', 'Spouse date of birth', 'date'),
        f('spouse_occupation', 'Spouse current occupation'),
        f('spouse_entry', 'Spouse first date of entry to the US', 'date'),
    ]},
    {'id': 'dependents', 'title': 'Dependents', 'show_if': ('marital', 'not', 'Single'), 'fields': [
        yn('has_dependents', 'Do you have dependents?', detail=''),
        f('dependents', 'Dependents', 'list', show_if=('has_dependents', 'yes'), max_rows=10, add='Add dependent', fields=[
            f('name', 'Full name'), f('relationship', 'Relationship'), f('dob', 'Date of birth', 'date'),
            f('ssn', 'SSN / ITIN number', sensitive=True),
        ]),
    ]},
    {'id': 'health', 'title': 'Health insurance & residency', 'fields': [
        yn('health_insured', 'Are you covered by health insurance?'),
        f('health_period', 'Full year or part year?', 'select', options=['Full year', 'Part year']),
        yn('bought_insurance', 'Did you buy insurance through your employer or the Marketplace?', 'Send Form 1095-A if you were insured through the Marketplace.', required=False),
        f('residency', 'Residency details', 'list', max_rows=10, add='Add state / residency period', help='Add each state you lived in and the period.', fields=[
            f('state', 'State'), f('from', 'From', 'date'), f('to', 'To', 'date'),
        ]),
    ]},
    {'id': 'income', 'title': 'Income & tax questions', 'fields': [
        yn('stocks', 'Have you sold any stocks?'),
        yn('interest', 'Have you earned any interest income?'),
        yn('dividends', 'Do you have any dividend income?'),
        yn('rental_business', 'Do you have any rental or business income or expenses?', 'Include the type of business, such as LLC or C-Corp, in the details.'),
        yn('ira', 'Do you have any distributions or contributions from an IRA?'),
        yn('foreign_income', 'Have you earned any foreign income?', 'Describe the income in the details.'),
        yn('hsa', 'Do you have any distributions or contributions from an HSA?'),
        yn('charity', 'Have you made any charitable contributions?'),
        yn('mortgage', 'Have you paid any home mortgage interest?'),
        yn('ev', 'Have you purchased any hybrid or electric vehicle?'),
        yn('energy', 'Have you purchased any energy-saving equipment?'),
        yn('medical', 'Have you had any medical expenses?', 'List unreimbursed medical expenses only.'),
        yn('car_tax', 'Have you paid any car taxes?', 'Add the make, model and miles driven.'),
        yn('ct_vehicle_tax', 'Have you paid any motor vehicle tax in Connecticut?'),
        yn('plan_529', 'Did you contribute to a 529 college savings plan?'),
        yn('education', 'Have you had any education expenses?'),
        yn('student_loan', 'Have you paid any student loan interest?'),
        yn('foreign_accounts', 'Did you have $10,000 or more in foreign bank accounts at any time during the tax year?', 'This is needed for the FBAR review.'),
        yn('business_income', 'Do you have business income during the tax year?', 'You will be asked for a business income and expense sheet.'),
    ]},
    {'id': 'expenses', 'title': 'Expenses', 'fields': [
        f('exp_utilities', 'Any utilities (USD)', 'money'),
        f('exp_abroad', 'Money sent to India or another country (USD)', 'money'),
        f('exp_gas', 'Gas expenses (USD)', 'money'),
        f('exp_mobile', 'Mobile expenses (USD)', 'money'),
        f('exp_gadgets', 'Gadgets bought (USD)', 'money'),
        f('exp_rent', 'Rent paid (USD)', 'money'),
        f('exp_travel', 'Travel expenses (USD)', 'money'),
        f('exp_other', 'Others (USD)', 'money'),
        f('exp_total', 'Total expense you would like to report (USD)', 'money'),
    ]},
    {'id': 'extra', 'title': 'Anything else', 'fields': [
        f('comments', 'Any additional comments or notes', 'textarea'),
    ]},
]

# Every answer key a client may send, and the yes/no questions' detail box ("<key>_detail").
FIELDS = {x['key']: x for s in SECTIONS for x in s['fields']}


def applies(field_or_section, answers):
    cond = field_or_section.get('show_if')
    if not cond:
        return True
    if len(cond) == 3 and cond[1] == 'not':  # (field, 'not', value): applies unless the answer is that value
        return answers.get(cond[0]) != cond[2]
    return answers.get(cond[0]) == cond[1]


def required_keys(answers):
    """The questions that must be answered before the client can submit, given what they answered."""
    out = []
    for s in SECTIONS:
        if not applies(s, answers):
            continue
        for x in s['fields']:
            if x.get('required') and applies(x, answers):
                out.append(x['key'])
    return out


fresh_years()
