from django.db import migrations

TOOLS, FORMS, HELP = 'Important tax tools', 'Popular tax forms', 'Need help?'
LINKS = [
    (TOOLS, 'IRS Online Account', 'https://www.irs.gov/your-account', 'user'),
    (TOOLS, 'Where’s My Refund?', 'https://www.irs.gov/wheres-my-refund', 'search'),
    (TOOLS, 'Get Your Tax Transcript', 'https://www.irs.gov/individuals/get-transcript', 'file'),
    (TOOLS, 'IRS Direct Pay', 'https://www.irs.gov/payments/direct-pay', 'receipt'),
    (TOOLS, 'Tax Withholding Estimator', 'https://www.irs.gov/individuals/tax-withholding-estimator', 'chart'),
    (TOOLS, 'Find an IRS Office', 'https://www.irs.gov/help/contact-your-local-irs-office', 'map'),
    (TOOLS, 'Authorized IRS E-File Providers', 'https://www.irs.gov/e-file-providers/authorized-irs-e-file-providers-for-individuals', 'shield'),
    (TOOLS, 'IRS Free File', 'https://www.irs.gov/filing/free-file-do-your-federal-taxes-for-free', 'file'),
    (TOOLS, 'IRS Forms & Instructions', 'https://www.irs.gov/forms-instructions', 'folder'),
    (TOOLS, 'Interactive Tax Assistant', 'https://www.irs.gov/help/ita', 'info'),
    (FORMS, 'Form 1040 · Individual Income Tax Return', 'https://www.irs.gov/pub/irs-pdf/f1040.pdf', 'file'),
    (FORMS, 'Form W-2 · Wage and Tax Statement', 'https://www.irs.gov/pub/irs-pdf/fw2.pdf', 'file'),
    (FORMS, 'Schedule 1 · Additional Income and Adjustments', 'https://www.irs.gov/pub/irs-pdf/f1040s1.pdf', 'file'),
    (FORMS, 'Schedule 2 · Additional Taxes', 'https://www.irs.gov/pub/irs-pdf/f1040s2.pdf', 'file'),
    (FORMS, 'Schedule 3 · Additional Credits and Payments', 'https://www.irs.gov/pub/irs-pdf/f1040s3.pdf', 'file'),
    (FORMS, 'Form 1040-X · Amended Return', 'https://www.irs.gov/forms-pubs/about-form-1040x', 'file'),
    (HELP, 'Contact Taxpolis', 'https://taxpolis.com/contact-us.php', 'mail'),
]


def add_defaults(apps, schema_editor):
    QuickLink = apps.get_model('quicklinks', 'QuickLink')
    if not QuickLink.objects.exists():
        QuickLink.objects.bulk_create([QuickLink(group=g, label=l, url=u, icon=i, order=n) for n, (g, l, u, i) in enumerate(LINKS)])


class Migration(migrations.Migration):

    dependencies = [('quicklinks', '0001_initial')]

    operations = [migrations.RunPython(add_defaults, migrations.RunPython.noop)]
