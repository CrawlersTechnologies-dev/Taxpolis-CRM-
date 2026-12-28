from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0011_payout_method'),
    ]

    operations = [
        migrations.AddField(
            model_name='invoice',
            name='pay_link',
            field=models.URLField(blank=True, max_length=500),
        ),
    ]
