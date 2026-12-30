from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0011_phonevisibility_copy_ok'),
    ]

    operations = [
        migrations.AddField(
            model_name='phonevisibility',
            name='email_copy_ok',
            field=models.BooleanField(blank=True, null=True),
        ),
    ]
