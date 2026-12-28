from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('cases', '0020_case_details_skip'),
    ]

    operations = [
        migrations.AddField(
            model_name='caserules',
            name='default_pay_link',
            field=models.URLField(blank=True, max_length=500),
        ),
    ]
