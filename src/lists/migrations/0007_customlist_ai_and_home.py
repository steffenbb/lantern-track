# Generated for AI lists and home screen pinning on CustomList.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("lists", "0006_customlistitem_position"),
    ]

    operations = [
        migrations.AddField(
            model_name="customlist",
            name="show_on_home",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="customlist",
            name="is_ai",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="customlist",
            name="ai_prompt",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="customlist",
            name="ai_filters",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="customlist",
            name="ai_limit",
            field=models.PositiveSmallIntegerField(default=30),
        ),
        migrations.AddField(
            model_name="customlist",
            name="ai_last_refreshed",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="customlist",
            name="ai_recent_ids",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
