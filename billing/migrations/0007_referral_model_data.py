from django.db import migrations

OLD_HEAD = 'Refer friends, file for free'


def to_new_model(apps, schema_editor):
    """The client's new model replaces the old reward amount and milestone offers: keep one fee-refund offer at the Nth friend."""
    Rule, Offer = apps.get_model('billing', 'ReferralRule'), apps.get_model('billing', 'ReferralOffer')
    for r in Rule.objects.all():
        if r.friend_off == 0:
            r.friend_off = 20
        if r.headline == OLD_HEAD:
            r.headline, r.sub = 'Refer 5 friends, get your Taxpolis fee back', 'After 5, earn $20 to $100 for every friend who files with us.'
        r.save()
    n = (Rule.objects.first().fee_back_at if Rule.objects.exists() else 5)
    Offer.objects.all().delete()  # the old milestone offers were only ever tracked by hand
    Offer.objects.create(n=n, type='refund', value=0, on=True)


class Migration(migrations.Migration):
    dependencies = [('billing', '0006_referral_model_rework')]
    operations = [migrations.RunPython(to_new_model, migrations.RunPython.noop)]
