"""Keep Django's tables out of Supabase's Data API.

Supabase grants its browser roles (anon, authenticated) access to tables in the
public schema, which makes them readable over the web with the publishable key.
Django is our only API, so those roles get no access to our tables, now or
later, and every table also has Row Level Security turned on as a second lock.
Django connects as the table owner, so it is not affected.

Runs after every `migrate` (see AccountsConfig.ready), so new tables are
locked without anyone having to remember. Safe to run any number of times.
"""
from django.db import connections

LOCK_SQL = """
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    REVOKE ALL ON TABLES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    REVOKE ALL ON SEQUENCES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    REVOKE ALL ON FUNCTIONS FROM anon, authenticated;
DO $$
DECLARE t record;
BEGIN
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND NOT rowsecurity LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t.tablename);
    END LOOP;
END $$;
"""


def lock_after_migrate(sender, using='default', **kwargs):
    connection = connections[using]
    # Only Supabase Postgres has these roles. Tests use SQLite and skip this.
    if connection.vendor != 'postgresql':
        return
    with connection.cursor() as cursor:
        cursor.execute(LOCK_SQL)
