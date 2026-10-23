"""The lead sources and ID prefixes from the prototype's Lead IDs screen.

Every source starts at 1000 (e.g. MT-1000); the owner can change prefixes
and numbers later on the Lead IDs admin screen.
"""
from django.db import migrations

SOURCES = [
    ('Meta Ads (Facebook / Instagram)', 'MT'),
    ('Referral', 'REF'),
    ('Existing client', 'EX'),
    ('HubSpot', 'HUB'),
    ('Google Ads', 'GA'),
    ('Website form', 'WEB'),
    ('LinkedIn', 'LI'),
    ('Webinar', 'WB'),
    ('CSV import', 'IMP'),
    ('Walk-in / call', 'WI'),
    ('Portal sign-up', 'PS'),
]


def add_sources(apps, schema_editor):
    LeadSource = apps.get_model('leads', 'LeadSource')
    for order, (name, prefix) in enumerate(SOURCES):
        LeadSource.objects.get_or_create(prefix=prefix, defaults={'name': name, 'order': order, 'next_number': 1000})


class Migration(migrations.Migration):

    dependencies = [
        ('leads', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(add_sources, reverse_code=migrations.RunPython.noop),
    ]
