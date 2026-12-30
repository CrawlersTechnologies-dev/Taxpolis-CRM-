from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('leads', '0006_lead_calls'),
    ]

    operations = [
        migrations.AddField(model_name='lead', name='old_file_nos', field=models.TextField(blank=True)),
    ]
