from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('cases', '0021_caserules_default_pay_link'),
    ]

    operations = [
        migrations.AddField(model_name='caserules', name='billing_fee_edit', field=models.BooleanField(default=True)),
        migrations.AddField(model_name='caserules', name='min_fee_on', field=models.BooleanField(default=True)),
        migrations.AddField(model_name='caserules', name='pay_link_locked', field=models.BooleanField(default=False)),
    ]
