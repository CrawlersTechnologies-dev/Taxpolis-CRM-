"""Check /api/me against the real Supabase project, without signing in.

Run from backend/:  .venv\\Scripts\\python.exe scripts\\check_me_endpoint.py
"""
import os
import sys
from pathlib import Path

import django

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.test import Client  # noqa: E402

from accounts.authentication import jwks_client  # noqa: E402

keys = jwks_client().get_jwk_set().keys
print('public keys fetched from Supabase:', [f'{k.key_type} {k.algorithm_name}' for k in keys])

client = Client(HTTP_HOST='localhost')
r = client.get('/api/me')
print('/api/me with no token:', r.status_code, r.json()['detail'])
r = client.get('/api/me', HTTP_AUTHORIZATION='Bearer eyJhbGciOiJFUzI1NiJ9.e30.fake')
print('/api/me with a fake token:', r.status_code, r.json()['detail'])
