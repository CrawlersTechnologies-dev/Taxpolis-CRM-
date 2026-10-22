"""Keep Django's tables out of Supabase's Data API.

Supabase grants its browser roles (anon, authenticated) access to tables in the
public schema, which makes them readable over the web with the publishable key.
Django is our only API, so those roles get no access to our tables, now or
later, and every table also has Row Level Security turned on as a second lock.
Django connects as the table owner, so it is not affected.
"""
from django.db import migrations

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
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t.tablename);
    END LOOP;
END $$;
"""


def lock_public_schema(apps, schema_editor):
    # Only Supabase Postgres has these roles. Tests use SQLite and skip this.
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(LOCK_SQL)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0001_initial'),
        # Run after Django's own tables exist so they are locked too.
        ('admin', '0003_logentry_add_action_flag_choices'),
        ('auth', '0012_alter_user_first_name_max_length'),
        ('contenttypes', '0002_remove_content_type_name'),
        ('sessions', '0001_initial'),
    ]

    operations = [
        # Reversing does not re-open the tables on purpose.
        migrations.RunPython(lock_public_schema, reverse_code=migrations.RunPython.noop),
    ]
