"""Give the Supabase test users a CRM Profile and role. Safe to run again.

Run from backend/:  .venv\\Scripts\\python.exe scripts\\seed_test_profiles.py
Test accounts only. Real staff get their Profile from the owner (invites, later).
"""
import os
import sys
from pathlib import Path

import django

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.db import connection  # noqa: E402

from accounts.models import Profile, Role  # noqa: E402

TEST_USERS = [
    ('owner@gmail.com', 'Test Owner', Role.OWNER),
    ('caller@gmail.com', 'Test Agent', Role.CALLER),
]

for email, full_name, role in TEST_USERS:
    with connection.cursor() as cur:
        cur.execute('select id from auth.users where lower(email) = lower(%s)', [email])
        row = cur.fetchone()
    if not row:
        print(f'- {email}: no Supabase user with this email, skipped')
        continue
    profile, created = Profile.objects.update_or_create(
        supabase_user_id=row[0],
        defaults={'email': email, 'full_name': full_name, 'role': role, 'is_active': True},
    )
    print(f'- {email}: {"created" if created else "updated"} as {profile.get_role_display()}')
