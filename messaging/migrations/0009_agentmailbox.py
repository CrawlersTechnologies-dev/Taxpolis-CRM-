import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0011_phonevisibility_copy_ok'),
        ('messaging', '0008_alter_clientmessage_delivery'),
    ]

    operations = [
        migrations.CreateModel(
            name='AgentMailbox',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('email', models.EmailField(max_length=254)),
                ('name', models.CharField(blank=True, max_length=120)),
                ('host', models.CharField(max_length=200)),
                ('port', models.PositiveIntegerField(default=587)),
                ('security', models.CharField(choices=[('tls', 'STARTTLS (port 587)'), ('ssl', 'SSL (port 465)')], default='tls', max_length=3)),
                ('username', models.CharField(max_length=200)),
                ('password', models.TextField()),
                ('verified_at', models.DateTimeField(blank=True, null=True)),
                ('last_error', models.CharField(blank=True, max_length=300)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('profile', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='mailbox', to='accounts.profile')),
            ],
        ),
    ]
