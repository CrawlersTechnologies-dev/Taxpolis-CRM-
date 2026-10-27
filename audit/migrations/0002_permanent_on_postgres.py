"""On PostgreSQL, make the database itself refuse to change or delete audit entries.

The app already refuses, but a trigger also stops raw SQL and anyone using a
database tool. (Someone who owns the database could still drop the trigger;
a separate database login for the app is a later hardening step. The hash
chain would still show the tampering.)
"""
from django.db import migrations

FUNCTION = """
CREATE OR REPLACE FUNCTION audit_entries_are_permanent() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'The audit log cannot be changed or deleted.';
END;
$$ LANGUAGE plpgsql;
"""
TRIGGERS = """
CREATE TRIGGER audit_no_update_delete BEFORE UPDATE OR DELETE ON audit_auditentry
    FOR EACH ROW EXECUTE FUNCTION audit_entries_are_permanent();
CREATE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit_auditentry
    FOR EACH STATEMENT EXECUTE FUNCTION audit_entries_are_permanent();
"""
DROP = """
DROP TRIGGER IF EXISTS audit_no_update_delete ON audit_auditentry;
DROP TRIGGER IF EXISTS audit_no_truncate ON audit_auditentry;
DROP FUNCTION IF EXISTS audit_entries_are_permanent();
"""


def add(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(FUNCTION)
        schema_editor.execute(TRIGGERS)


def remove(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(DROP)


class Migration(migrations.Migration):

    dependencies = [('audit', '0001_initial')]

    operations = [migrations.RunPython(add, remove)]
