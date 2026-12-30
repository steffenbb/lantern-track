from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0100_user_users_user_silo_pr_dce192_idx_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="silotitle",
            name="brands",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="silotitle",
            name="brands_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
