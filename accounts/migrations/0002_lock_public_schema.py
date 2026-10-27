"""Left over from when the database was Supabase.

It used to hide Django's tables from Supabase's web API. We now use a plain
PostgreSQL, which has no such API, so this step does nothing. The file stays
so the migration history of older databases still lines up.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0001_initial'),
        ('admin', '0003_logentry_add_action_flag_choices'),
        ('auth', '0012_alter_user_first_name_max_length'),
        ('contenttypes', '0002_remove_content_type_name'),
        ('sessions', '0001_initial'),
    ]

    operations = []
