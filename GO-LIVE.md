# Going live: Taxpolis CRM

This is the checklist for moving from the laptop to a real server with real clients. Do it in order. Each step says **who** does it
(**You** = the project owner, **Dev** = whoever sets up the server) and **how to know it worked**.

Nothing here is done by the code alone: the server, the domain name and the outside accounts (Google, Stripe, email, WhatsApp) are yours to choose.

---

## 1. Decide and buy (You)

| Choice | What it needs | Notes |
|---|---|---|
| Server | A Linux machine (Ubuntu 22.04+) with 2 CPU / 4 GB RAM, or a managed host | Keep client data in the region your lawyers/CPA firm are happy with. |
| Domain | e.g. `crm.taxpolis.com` | Needs HTTPS (a free Let's Encrypt certificate is fine). |
| PostgreSQL | On the same server or a managed database | Daily backups on (step 5). |
| Email sender | An SMTP account that can send from your domain | Sign-in codes and client codes depend on it. |
| Google sign-in | The **public** OAuth client ID with your real address listed | Never a client secret. |
| Stripe (optional) | Live keys + a webhook to `https://<site>/api/…/stripe` | Test keys stay on the laptop. |
| WhatsApp / SMS (optional) | A provider (Meta Cloud API, Twilio, …) | The CRM already prepares the messages; sending is switched on once a provider is chosen. |

## 2. Prepare the server (Dev)

1. Install Python 3.12, PostgreSQL client tools, nginx (or the host's proxy), and Node 20 (only to build the screens).
2. Copy the project to `/srv/taxpolis`. Create the virtual environment and install: `pip install -r backend/requirements-prod.txt`.
3. Create the database and a database user that owns only that database.
4. Build the screens once: `cd frontend && npm ci && npm run build`. Serve the `frontend/dist` folder from nginx on the site address.
5. Proxy `/api/` to Django (gunicorn): `gunicorn config.wsgi:application --bind 127.0.0.1:8000 --workers 3`. Make it start on boot (systemd).
6. Make the proxy send `X-Forwarded-Proto: https` (the settings trust it) and let only ports 80/443 in.

## 3. The secrets file (Dev + You)

Create `backend/.env` **on the server only** (copy `.env.example`). Never commit it, never email it.

```
DJANGO_ENV=production
DJANGO_DEBUG=false
DJANGO_SECRET_KEY=<new long random value>
DJANGO_ALLOWED_HOSTS=crm.taxpolis.com
CORS_ALLOWED_ORIGINS=https://crm.taxpolis.com
PORTAL_URL=https://crm.taxpolis.com
DATABASE_URL=postgresql://…
AUTH_TOKEN_SIGNING_KEY=<48+ random characters>
GOOGLE_CLIENT_ID=…
FIELD_ENCRYPTION_KEYS=<a NEW Fernet key>
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend  (+ host, port, user, password, from)
DEV_VIEW_AS=false
```

**The encryption key is the one thing that can lose your data for ever.** Print it or save it in a password manager *outside the server*,
and keep a second copy somewhere else. The backups do not contain it on purpose.

## 4. First start and the readiness check (Dev)

```
python manage.py migrate
python manage.py add_staff            # creates the first Owner (the real person, with their Google address)
python manage.py go_live_check
```

`go_live_check` must end with **Ready to go live.** It checks the settings, migrations, an active Owner, no sample data and an intact audit log.
If it says `FIX`, fix that line and run it again. If sample data is still there: `python manage.py seed_demo --wipe`.

The server will not start at all in production mode while a setting is unsafe, and it tells you which one.

## 5. Backups (Dev)

* Run `backend/scripts/backup.sh` every night from cron (`30 2 * * *`). On Windows use `backup.ps1` with Task Scheduler.
* Set `BACKUP_GPG_RECIPIENT` so backups are encrypted before they are stored.
* Copy the backup folder to a **second place** (another server or cloud storage).
* **Test a restore once before going live**, on a spare database:
  `pg_restore --clean --no-owner -d <spare db> db-<stamp>.dump`, then `python manage.py verify_audit` and open a few records.
  A backup you have never restored is only a hope.

## 6. Scheduled jobs (Dev)

Run the housekeeping command every 10 minutes, and once each morning with the daily summary:

```
*/10 * * * *  cd /srv/taxpolis/backend && .venv/bin/python manage.py run_jobs
30 3 * * *    cd /srv/taxpolis/backend && .venv/bin/python manage.py run_jobs --daily      # 9:00 AM India time
15 3 * * 0    cd /srv/taxpolis/backend && .venv/bin/python manage.py verify_audit           # weekly audit-log check
```

It tells teams about overdue in-house tickets, closes attendance days people forgot to close, applies the idle break rule, and emails the Owner the daily summary (once a day).

## 7. Audit log protection

The audit log is already append-only: the app cannot change or delete entries, a database trigger on PostgreSQL refuses edits and deletes,
and every entry is chained to the previous one (`verify_audit` proves nothing was removed). For extra safety on the live database, give the
app's database user only the rights it needs (no `SUPERUSER`, no `CREATEDB`), and keep the admin (owner) database password for migrations only.

## 8. Turn things on, one by one (You)

1. Sign in as the Owner on the live address with Google + the emailed code. Then **set up the authenticator app** (Security menu) and make it required in Admin.
2. Invite staff (Admin → Users). Each signs in once and sets up their authenticator.
3. In Admin check: Roles & permissions, Phone visibility, Visibility rules, Referral rules, Lead IDs, Login alerts (add yourself, press *Send test message*).
4. Import the existing leads and past files (Admin → Sheet import).
5. Stripe: add live keys, press a small real test payment, refund it.
6. Pick a WhatsApp/SMS provider and tell the developer; the messages are already prepared.

## 9. Pilot (You + Dev)

* Start with **one team and 10–20 real clients** for one to two weeks. Keep the old process running in parallel.
* Each day: look at Compliance → Sign-in monitor, the audit log, and the Owner dashboard.
* Collect problems in one list; fix; then add the next team.
* Do not delete the old sheets until the whole season has run on the CRM.

## Rolling back / when something breaks

* Take a backup **before** every update. To update: pull the code, `pip install -r requirements-prod.txt`, `python manage.py migrate`, rebuild the screens, restart gunicorn, run `go_live_check`.
* If an update misbehaves: stop the site, restore the backup taken just before it, start the previous version.
* Lost the encryption key? Protected values (SSN, bank, salary) cannot be recovered. Everything else still works. This is why step 3 matters.
