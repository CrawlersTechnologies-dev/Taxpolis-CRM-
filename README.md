# Taxpolis CRM: backend

Django + Django REST Framework (APIs only) with PostgreSQL. The screens live in the separate frontend repo (`Taxpolis-CRM_Frontend`).

## Run it on a laptop

```
python -m venv .venv
.venv\Scripts\activate            (Windows)    or   source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env             then fill in the values (see below)
python manage.py migrate
python manage.py runserver 8001
```

Tests: `python manage.py test`

## Settings (`.env`, never committed)

Copy `.env.example` to `.env`. Secrets go only there. Never commit it and never paste it in chat or tickets.
`FIELD_ENCRYPTION_KEYS` protects SSN, bank and salary data: **back it up outside the server. Losing it loses that data.**

## Going live

Read `GO-LIVE.md` in this repo, in order. Its paths say `backend/` and `frontend/`: in these two repos, `backend/` means this repo's root and `frontend/` means the frontend repo.
Run `python manage.py go_live_check` on the server before opening it to anyone.

## For the client's test (no outside services)

- `TWILIO_MODE=off` (the fake phone is blocked in production), and leave the Stripe and WhatsApp keys empty: those features show "not connected".
- Google sign-in and an email sender are still needed (staff sign in with Google plus an emailed code; clients get an emailed code).
- Use a NEW secret key and a NEW encryption key on the server. Never reuse the laptop's.
- `DEV_VIEW_AS=false` in production.
