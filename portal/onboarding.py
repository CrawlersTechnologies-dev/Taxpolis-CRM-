"""The step-by-step client sign-up (onboarding): the answers a new client gives before their email is confirmed.

They hold no SSN, bank or salary details: only choices (marital status, visa, which kinds of income and expenses they had).
They are kept on the sign-up, shown to staff on the lead, and fill the tax questionnaire in advance when the case opens,
so the agent and the client do not ask or type them twice.
"""
import re

from leads.models import US_STATES, Visa



def years():
    """The current tax year first, then the two before it (moves on by itself every 1 January)."""
    from cases.models import current_tax_year
    now = current_tax_year()
    return [str(now), str(now - 1), str(now - 2)]


MARITAL = {'single': 'Single', 'married': 'Married', 'married_kids': 'Married with children or dependents',
           'divorced': 'Divorced or legally separated', 'widowed': 'Widowed'}
IMMIGRATION = {'visa': 'U.S. visa holder', 'green_card': 'Green card holder', 'citizen': 'U.S. citizen', 'nri': 'Living outside the U.S. (NRI)'}
VISA_TYPES = ['H1B', 'H4 EAD', 'H4 / L2', 'OPT / F-1']
TIN = {'yes': 'Has an SSN or ITIN', 'no': 'No SSN or ITIN yet', 'unsure': 'Not sure'}
INCOME = {
    'w2': 'Job wages (W-2)', 'interest': 'Bank or CD interest (1099-INT)', 'dividends': 'Stock dividends (1099-DIV)',
    'stocks': 'Sold stocks, crypto or property (1099-B)', 'retirement': 'Retirement, pension or HSA payouts (1099-R)',
    'rental': 'Rental property income', 'business': 'Freelance or side business (1099-NEC)',
    'india_income': 'Income in India (salary, rent, interest)', 'india_accounts': 'India bank or demat accounts over $10,000 in total',
    'other': 'Other income',
}
EXPENSES = {
    'ira_hsa': 'IRA, HSA or 529 contributions', 'rent': 'Rent paid', 'mortgage': 'Home loan (mortgage) interest',
    'tuition': 'Tuition or education fees', 'student_loan': 'Student loan interest', 'child_care': 'Child or dependent care',
    'charity': 'Donations to charity', 'medical': 'Medical bills', 'ev_solar': 'Electric car, solar or energy saving',
    'estimated': 'Estimated tax payments already made', 'none': 'None of these',
}
RATINGS = {'love': 'Loved it', 'better': 'Could be better', 'hate': 'Didn’t like it'}

# How the answers land in the tax questionnaire (questionnaire/schema.py). Only "yes" is filled in; the rest stays for the client or agent.
Q_VISA = {'H1B': 'H-1B', 'H4 EAD': 'H-4', 'H4 / L2': 'H-4', 'OPT / F-1': 'F-1 / OPT', 'Green card': 'Green card', 'US citizen': 'US citizen', 'NRI': 'Other'}
Q_MARITAL = {'single': 'Single', 'married': 'Married', 'married_kids': 'Married', 'divorced': 'Divorced', 'widowed': 'Widowed'}
Q_YES = {'interest': ['interest'], 'dividends': ['dividends'], 'stocks': ['stocks'], 'retirement': ['ira'], 'rental': ['rental_business'],
         'business': ['business_income'], 'india_income': ['foreign_income'], 'india_accounts': ['foreign_accounts'],
         'ira_hsa': ['ira', 'hsa', 'plan_529'], 'mortgage': ['mortgage'], 'tuition': ['education'], 'student_loan': ['student_loan'],
         'charity': ['charity'], 'medical': ['medical'], 'ev_solar': ['ev', 'energy']}


class Invalid(ValueError):
    pass


def _pick(value, allowed, label):
    if value not in allowed:
        raise Invalid(f'Choose your {label}.')
    return value


def clean(d):
    """The browser's answers, checked against the lists above. Raises Invalid with a message safe to show."""
    d = d if isinstance(d, dict) else {}
    out = {'tax_year': _pick(str(d.get('tax_year') or ''), years(), 'tax year'),
           'marital': _pick(d.get('marital'), MARITAL, 'marital status'),
           'immigration': _pick(d.get('immigration'), IMMIGRATION, 'immigration status')}
    if out['immigration'] == 'visa':
        out['visa_type'] = _pick(d.get('visa_type'), VISA_TYPES, 'visa type')
    country = re.sub(r'\s+', ' ', str(d.get('citizenship') or '')).strip()[:60]
    if out['immigration'] != 'citizen' and country:
        out['citizenship'] = country
    if out['immigration'] != 'nri':
        out['state'] = d.get('state') if d.get('state') in US_STATES else 'Other'
        out['moved_states'] = d.get('moved_states') is True
    if out['marital'] in ('married', 'married_kids'):
        if d.get('spouse_visa') in VISA_TYPES + ['Green card', 'US citizen', 'NRI']:
            out['spouse_visa'] = d['spouse_visa']
        if d.get('spouse_tin') in TIN:
            out['spouse_tin'] = d['spouse_tin']
    for key, allowed in (('income', INCOME), ('expenses', EXPENSES)):
        picked = [x for x in dict.fromkeys(d.get(key) or []) if x in allowed] if isinstance(d.get(key), list) else []
        out[key] = ['none'] if key == 'expenses' and 'none' in picked else picked
    if not out['income']:
        raise Invalid('Pick at least one kind of income.')
    return out


def lead_visa(a):
    """The lead's Visa value from the answers."""
    return {'visa': a.get('visa_type'), 'green_card': Visa.GREEN_CARD, 'citizen': Visa.CITIZEN, 'nri': Visa.NRI}.get(a.get('immigration')) or Visa.H1B


def questionnaire(a):
    """The tax questionnaire answers these choices already give."""
    if not a:
        return {}
    out = {'marital': Q_MARITAL.get(a.get('marital')), 'visa': Q_VISA.get(lead_visa(a))}
    if a.get('state') and a['state'] != 'Other':
        out['state'] = a['state']
    out['country'] = 'India' if a.get('immigration') == 'nri' else 'United States'
    if a.get('marital') == 'married_kids':
        out['has_dependents'] = 'yes'
    if a.get('spouse_visa'):
        out['spouse_visa'] = Q_VISA.get(a['spouse_visa'])
    for choice in a.get('income', []) + a.get('expenses', []):
        for key in Q_YES.get(choice, []):
            out[key] = 'yes'
    return {k: v for k, v in out.items() if v}


def readable(a, feedback=''):
    """[label, value] rows for staff (lead page, New sign-ups)."""
    if not a:
        return []
    rows = [['Tax year', a.get('tax_year', '')], ['Marital status', MARITAL.get(a.get('marital'), '')],
            ['Immigration status', IMMIGRATION.get(a.get('immigration'), '') + (f" · {a['visa_type']}" if a.get('visa_type') else '')]]
    if a.get('citizenship'):
        rows.append(['Country of citizenship', a['citizenship']])
    if a.get('state'):
        rows.append(['State on 31 Dec', a['state'] + (' · moved states during the year' if a.get('moved_states') else '')])
    if a.get('spouse_visa') or a.get('spouse_tin'):
        rows.append(['Spouse', ' · '.join(x for x in (a.get('spouse_visa'), TIN.get(a.get('spouse_tin'), '')) if x)])
    rows.append(['Income', ', '.join(INCOME[x] for x in a.get('income', []))])
    rows.append(['Expenses', ', '.join(EXPENSES[x] for x in a.get('expenses', [])) or 'Not answered'])
    if feedback:
        rows.append(['Sign-up experience', RATINGS.get(feedback, feedback)])
    return [r for r in rows if r[1]]
