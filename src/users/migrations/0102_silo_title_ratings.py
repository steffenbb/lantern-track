from django.db import migrations, models


class Migration(migrations.Migration):
    """Silo's IMDb, TMDB and Rotten Tomatoes ratings on Silo titles. Additive only."""

    dependencies = [
        ("users", "0101_silo_title_brands"),
    ]

    operations = [
        migrations.AddField(
            model_name="silotitle",
            name="imdb_rating",
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="silotitle",
            name="tmdb_rating",
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="silotitle",
            name="rt_critics",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="silotitle",
            name="rt_audience",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
    ]
