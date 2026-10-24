"""Copy the old on/off switch into the new status, and lowercase emails."""
from django.db import migrations


def copy_status(apps, schema_editor):
    Profile = apps.get_model('accounts', 'Profile')
    for p in Profile.objects.all():
        p.status = 'active' if p.is_active else 'deactivated'
        p.email = p.email.strip().lower()
        p.save(update_fields=['status', 'email'])


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0003_profile_status'),
    ]

    operations = [
        migrations.RunPython(copy_status, reverse_code=migrations.RunPython.noop),
    ]
