import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("base", "0001_initial"),
        ("vertex", "0016_hours_and_completed"),
    ]

    operations = [
        migrations.AddField(
            model_name="promotion",
            name="recommendation_type",
            field=models.CharField(
                choices=[("promotion", "Promotion"), ("hike", "Hike"), ("both", "Promotion and hike")],
                default="promotion", max_length=10, verbose_name="Type",
            ),
        ),
        migrations.AlterField(
            model_name="promotion",
            name="proposed_position",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+",
                to="base.jobposition", verbose_name="Proposed designation",
            ),
        ),
    ]
