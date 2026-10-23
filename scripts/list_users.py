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

profiles = {p.supabase_user_id: p for p in Profile.objects.all()}
print(f'Supabase login users: {len(users)}   CRM Profiles: {len(profiles)}')
for uid, email, confirmed, last_in, factors in users:
    p = profiles.pop(uid, None)
    role = f'{p.role} ({"active" if p.is_active else "deactivated"})' if p else 'NO PROFILE'
    two_factor = 'on' if factors else 'not set up'
    print(f'- {email}  id={uid}  confirmed={confirmed}  last_sign_in={last_in or "never"}  '
          f'two-factor={two_factor}  role={role}')
for p in profiles.values():
    print(f'- Profile without a Supabase user: {p.email} ({p.role})')
