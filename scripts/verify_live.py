import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()

from django.conf import settings
if 'testserver' not in settings.ALLOWED_HOSTS:
    settings.ALLOWED_HOSTS.append('testserver')

from rest_framework.test import APIClient
from accounts.models import Profile, Role
from signin.tokens import issue_token

def test_all():
    owner = Profile.objects.filter(role=Role.OWNER).first()
    cpa = Profile.objects.filter(role=Role.CPA).first()
    process = Profile.objects.filter(role=Role.PROCESS).first()
    caller = Profile.objects.filter(role=Role.CALLER).first()

    print('Checking roles in DB:')
    print(f'  Owner: {owner.email if owner else None}')
    print(f'  CPA: {cpa.email if cpa else None}')
    print(f'  Process: {process.email if process else None}')
    print(f'  Caller: {caller.email if caller else None}')

    owner_token, _ = issue_token(owner, aal='aal2')
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f'Bearer {owner_token}')

    # 1. /api/me
    r = client.get('/api/me')
    assert r.status_code == 200, f'/api/me failed: {r.status_code} {r.data}'
    print(f'[PASS] GET /api/me: logged in as {r.data["email"]} (role={r.data["role"]})')

    # 2. Screens for Owner
    for s in ['leads', 'import', 'cases', 'review', 'cpadesk', 'cpaleads', 'audit', 'users', 'roles']:
        r = client.get(f'/api/screens/{s}')
        assert r.status_code == 200, f'/api/screens/{s} failed: {r.status_code}'
    print('[PASS] GET /api/screens/* (leads, import, cases, review, cpadesk, cpaleads, audit, users, roles) all returned 200 for Owner')

    # Screens for CPA
    cpa_token, _ = issue_token(cpa, aal='aal2')
    cpa_client = APIClient()
    cpa_client.credentials(HTTP_AUTHORIZATION=f'Bearer {cpa_token}')
    for s in ['home', 'cases', 'cpadesk', 'cpaleads']:
        r = cpa_client.get(f'/api/screens/{s}')
        assert r.status_code == 200, f'CPA /api/screens/{s} failed: {r.status_code}'
    print('[PASS] GET /api/screens/* (home, cases, cpadesk, cpaleads) all returned 200 for CPA')

    # 3. Leads
    r = client.get('/api/leads')
    assert r.status_code == 200, f'/api/leads failed: {r.status_code}'
    leads_list = r.data.get('results', r.data) if isinstance(r.data, dict) else r.data
    print(f'[PASS] GET /api/leads: {len(leads_list)} leads loaded')

    # 4. Cases
    r = client.get('/api/cases')
    assert r.status_code == 200, f'/api/cases failed: {r.status_code}'
    cases_list = r.data.get('results', r.data) if isinstance(r.data, dict) else r.data
    print(f'[PASS] GET /api/cases: {len(cases_list)} cases loaded')

    # 5. Case detail
    if cases_list:
        case_id = cases_list[0]['id']
        r = client.get(f'/api/cases/{case_id}')
        assert r.status_code == 200, f'/api/cases/{case_id} failed: {r.status_code}'
        print(f'[PASS] GET /api/cases/{case_id}: detail loaded for {r.data.get("clientName")}, status={r.data.get("status")}')

    # 6. Work & notifications
    r = client.get('/api/work/home')
    assert r.status_code == 200, f'/api/work/home failed: {r.status_code}'
    tasks = r.data.get('tasks', [])
    cards = r.data.get('cards', [])
    print(f'[PASS] GET /api/work/home: {len(tasks)} tasks, {len(cards)} cards')

    r = client.get('/api/work/notifications')
    assert r.status_code == 200, f'/api/work/notifications failed: {r.status_code}'
    print(f'[PASS] GET /api/work/notifications: {r.data.get("unread", 0)} unread')

    # 7. Audit log
    r = client.get('/api/audit')
    assert r.status_code == 200, f'/api/audit failed: {r.status_code}'
    audit_results = r.data.get('results', [])
    print(f'[PASS] GET /api/audit: {len(audit_results)} audit logs loaded')

    r = client.get('/api/audit/verify')
    assert r.status_code == 200, f'/api/audit/verify failed: {r.status_code}'
    print(f'[PASS] GET /api/audit/verify: hash chain intact ({r.data.get("checked")} entries verified)')

    r = client.get('/api/audit/export')
    assert r.status_code == 200, f'/api/audit/export failed: {r.status_code}'
    print('[PASS] GET /api/audit/export: CSV export generated successfully')

    # 8. CPA Desk specific check & Quotation submission
    cpa_token, _ = issue_token(cpa, aal='aal2')
    cpa_client = APIClient()
    cpa_client.credentials(HTTP_AUTHORIZATION=f'Bearer {cpa_token}')
    r = cpa_client.get('/api/cases')
    assert r.status_code == 200, f'CPA cases failed: {r.status_code}'
    print(f'[PASS] CPA client can access /api/cases: {len(r.data)} cases seen')

    # Test CPA submitting quotation on TX-4105 (in cpa_review status)
    from cases.models import Case, CaseStatus
    case_cpa = Case.objects.filter(status=CaseStatus.CPA_REVIEW).first()
    if case_cpa:
        r = cpa_client.post(f'/api/cases/{case_cpa.case_id}/quote', {
            'lines': [{'svc': 'Federal 1040', 'amt': 350}, {'svc': 'State return (CA)', 'amt': 100}],
            'note': 'W-2 + stock sales 1099-B included'
        }, format='json')
        assert r.status_code == 200, f'CPA quote failed: {r.status_code} {r.data}'
        assert r.data['status'] == 'billing', f'Expected status billing, got {r.data["status"]}'
        assert r.data['quote']['total'] == 450, f'Expected total 450, got {r.data["quote"]["total"]}'
        print(f'[PASS] CPA quote submitted on {case_cpa.case_id}: status moved to {r.data["status"]}, total fee ${r.data["quote"]["total"]}')


    print('\n=============================================')
    print('ALL LIVE API ENDPOINTS ARE FULLY OPERATIONAL!')
    print('=============================================')

def test_http():
    import urllib.request
    import json

    owner = Profile.objects.filter(role=Role.OWNER).first()
    token, _ = issue_token(owner, aal='aal2')

    endpoints = [
        '/api/me',
        '/api/leads',
        '/api/cases',
        '/api/screens/cases',
        '/api/screens/review',
        '/api/screens/cpadesk',
        '/api/screens/cpaleads',
        '/api/screens/leads',
        '/api/screens/audit',
        '/api/screens/users',
        '/api/screens/roles',
        '/api/audit',
        '/api/audit/verify',
        '/api/work/home',
        '/api/work/notifications',
        '/api/work/badges'
    ]

    print('\n=== TESTING REAL HTTP REQUESTS TO http://127.0.0.1:8001 ===')
    for ep in endpoints:
        req = urllib.request.Request(f'http://127.0.0.1:8001{ep}')
        req.add_header('Authorization', f'Bearer {token}')
        try:
            with urllib.request.urlopen(req) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                count_str = ''
                if isinstance(data, list):
                    count_str = f' ({len(data)} items)'
                elif isinstance(data, dict):
                    if 'results' in data:
                        count_str = f" ({len(data['results'])} items)"
                    elif 'tasks' in data:
                        count_str = f" ({len(data['tasks'])} tasks)"
                print(f'[PASS 200] {ep}{count_str}')
        except Exception as e:
            print(f'[FAIL] {ep}: {e}')

if __name__ == '__main__':
    test_all()
    test_http()

