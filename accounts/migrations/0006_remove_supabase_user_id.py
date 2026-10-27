from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0005_remove_is_active'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='profile',
            name='supabase_user_id',
        ),
    ]
