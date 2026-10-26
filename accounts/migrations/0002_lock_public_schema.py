"""Keep Django's tables out of Supabase's Data API (see accounts/dblock.py).

The same lock now also runs after every migrate; this migration did it first.
"""
from django.db import migrations

from accounts.dblock import LOCK_SQL, needs_lock


def lock_public_schema(apps, schema_editor):
    # Only Supabase Postgres has these roles; SQLite and a plain PostgreSQL skip this.
    if needs_lock(schema_editor.connection):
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
