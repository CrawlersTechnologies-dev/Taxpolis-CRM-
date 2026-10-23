"""Check that Django's tables can't be read through Supabase's Data API.

Run from backend/:  .venv\\Scripts\\python.exe scripts\\check_data_api.py
Prints no keys or passwords.
"""
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

import django
from dotenv import dotenv_values

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.db import connection  # noqa: E402

frontend_env = dotenv_values(BACKEND.parent / 'frontend' / '.env')
url = frontend_env['VITE_SUPABASE_URL']
key = frontend_env['VITE_SUPABASE_PUBLISHABLE_KEY']

ok = True
for table in ['accounts_profile', 'auth_user', 'django_session', 'leads_lead', 'work_task']:
    req = urllib.request.Request(f'{url}/rest/v1/{table}?select=*&limit=1', headers={'apikey': key})
    try:
        with urllib.request.urlopen(req) as resp:
            print(f'{table} over the web: HTTP {resp.status} (OPEN)')
            ok = False
    except urllib.error.HTTPError as e:
        print(f'{table} over the web: HTTP {e.code} (refused)')

with connection.cursor() as cur:
    cur.execute(
        "select count(*) from information_schema.role_table_grants "
        "where table_schema = 'public' and grantee in ('anon', 'authenticated')"
    )
    grants = cur.fetchone()[0]
    cur.execute(
        "select count(*) from pg_tables where schemaname = 'public' and not rowsecurity"
    )
    no_rls = cur.fetchone()[0]
print('grants to browser roles on public tables:', grants)
print('public tables without Row Level Security:', no_rls)
ok = ok and grants == 0 and no_rls == 0
print('RESULT:', 'locked' if ok else 'NOT locked')
sys.exit(0 if ok else 1)
