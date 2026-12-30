import django.db.models.deletion
from django.db import migrations, models
from django.db.models import F


def approve_existing(apps, schema_editor):
    """Friends already in the CRM before approval existed stay callable."""
    apps.get_model('billing', 'Referral').objects.filter(approved_at__isnull=True).update(approved_at=F('created_at'))


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0012_phonevisibility_email_copy_ok'),
        ('billing', '0012_invoice_pay_link'),
    ]

    operations = [
        migrations.AddField(model_name='referral', name='approved_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='referral', name='approved_by', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='accounts.profile')),
        migrations.RunPython(approve_existing, migrations.RunPython.noop),
    ]
