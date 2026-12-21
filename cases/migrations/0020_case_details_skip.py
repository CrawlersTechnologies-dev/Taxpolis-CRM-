from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('cases', '0019_case_rules'),
    ]

    operations = [
        migrations.AddField(
            model_name='case',
            name='details_skip',
            field=models.JSONField(blank=True, null=True),
        ),
    ]
