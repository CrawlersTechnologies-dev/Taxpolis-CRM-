"""List Supabase login users next to their CRM Profile (role). Read-only.

Run from backend/:  .venv\\Scripts\\python.exe scripts\\list_users.py
Prints emails, user ids and roles only. No passwords or tokens.
"""
import os
import sys
from pathlib import Path

import django

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.db import connection  # noqa: E402

from accounts.models import Profile  # noqa: E402

with connection.cursor() as cur:
    cur.execute(
        'select u.id, u.email, u.email_confirmed_at is not null, u.last_sign_in_at, '
        "(select count(*) from auth.mfa_factors f where f.user_id = u.id and f.status = 'verified') "
        'from auth.users u order by u.created_at'
    )
    users = cur.fetchall()

all_profiles = list(Profile.objects.all())
by_supabase = {p.supabase_user_id: p for p in all_profiles if p.supabase_user_id}
print(f'Supabase login users: {len(users)}   CRM Profiles: {len(all_profiles)}')
print('Password sign-in (Supabase):')
for uid, email, confirmed, last_in, factors in users:
    p = by_supabase.pop(uid, None)
    role = f'{p.role} ({p.status})' if p else 'NO PROFILE'
    two_factor = 'on' if factors else 'not set up'
    print(f'- {email}  id={uid}  confirmed={confirmed}  last_sign_in={last_in or "never"}  '
          f'two-factor={two_factor}  role={role}')
print('Google sign-in (no Supabase user):')
for p in all_profiles:
    if not p.supabase_user_id:
        google = 'linked' if p.google_sub else 'not linked yet'
        print(f'- {p.email}  role={p.role} ({p.status})  Google account {google}')
for p in by_supabase.values():
    print(f'- Profile whose Supabase user is gone: {p.email} ({p.role})')
