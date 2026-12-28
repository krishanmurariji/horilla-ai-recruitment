"""
Mark one mailbox primary where none is. Saving the edit form with "Primary mailbox" unticked used to clear the
flag on the only mailbox, and sending and the Sign in button then found no mailbox.
"""

from django.db import migrations


def ensure_a_primary_mailbox(apps, schema_editor):
    Model = apps.get_model("outlook_auth", "AzureApi")
    if Model.objects.exists() and not Model.objects.filter(is_primary=True).exists():
        first = Model.objects.order_by("pk").first()
        Model.objects.filter(pk=first.pk).update(is_primary=True)


class Migration(migrations.Migration):
    dependencies = [("outlook_auth", "0007_azureapi_reauth_state")]

    operations = [migrations.RunPython(ensure_a_primary_mailbox, migrations.RunPython.noop)]
