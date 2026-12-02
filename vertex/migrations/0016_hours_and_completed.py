from decimal import Decimal

import django.core.validators
from django.db import migrations, models


def existing_hours_are_billable(apps, schema_editor):
    """Until now a status update had one number of hours: it becomes the billable hours (the original Vertex did the same)."""
    StatusUpdate = apps.get_model("vertex", "StatusUpdate")
    StatusUpdate.objects.update(billable_hours=models.F("hours_spent"), non_billable_hours=Decimal("0"))


class Migration(migrations.Migration):
    dependencies = [("vertex", "0015_management_report")]

    operations = [
        migrations.AddField(
            model_name="statusupdate",
            name="billable_hours",
            field=models.DecimalField(
                decimal_places=1, default=8, max_digits=4, verbose_name="Billable hours",
                validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(24)],
            ),
        ),
        migrations.AddField(
            model_name="statusupdate",
            name="non_billable_hours",
            field=models.DecimalField(
                decimal_places=1, default=0, max_digits=4, verbose_name="Non-billable hours",
                validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(24)],
            ),
        ),
        migrations.AddField(
            model_name="projectcomment",
            name="hours",
            field=models.DecimalField(
                decimal_places=1, default=0, max_digits=4, verbose_name="Hours logged",
                validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(24)],
            ),
        ),
        migrations.AlterField(
            model_name="statusupdate",
            name="status",
            field=models.CharField(
                choices=[("on_track", "On track"), ("at_risk", "At risk"), ("blocked", "Blocked"), ("completed", "Completed")],
                default="on_track", max_length=10,
            ),
        ),
        migrations.RunPython(existing_hours_are_billable, migrations.RunPython.noop),
    ]
