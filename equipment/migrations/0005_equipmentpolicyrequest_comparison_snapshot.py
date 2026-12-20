from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("equipment", "0004_policy_change_reason")]

    operations = [
        migrations.AddField(
            model_name="equipmentpolicyrequest",
            name="comparison_snapshot",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
