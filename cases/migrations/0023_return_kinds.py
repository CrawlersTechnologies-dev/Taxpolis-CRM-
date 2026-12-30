from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('cases', '0022_caserules_billing_switches'),
    ]

    operations = [
        migrations.AlterField(model_name='case', name='return_kind', field=models.CharField(default='REG', max_length=6)),
        migrations.AddField(model_name='caserules', name='return_kinds', field=models.JSONField(blank=True, default=list)),
    ]
