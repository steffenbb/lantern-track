"""Remove watch records that repeat one viewing.

Silo's playback history reported a finished play again every 15 minutes while
it ran, and each sync stored every repeat as a new watch (fixed by the repeat
window in the Silo sync); one history import also ran twice on top of itself.
The owner reviewed the list in 0073_duplicate_watches.json (pairs of the
record to delete and the record of the same viewing that stays) before it was
run.

Each pair is checked again here and skipped unless both records still exist,
belong to the same user and title, lie within the repeat window, and the
deleted one carries no rating the kept one lacks. The deleted record's change
history is kept (a plain delete would cascade it away) and a "deleted" entry
is added to it.
"""

import json
from datetime import timedelta
from pathlib import Path

from django.db import migrations
from django.utils import timezone

PLAN = Path(__file__).with_name("0073_duplicate_watches.json")
WINDOW = {"movie": timedelta(hours=4), "episode": timedelta(hours=2)}
REASON = "Duplicate watch record of the same viewing"


def _owner(kind, record):
    if kind == "movie":
        return record.user_id
    return record.related_season.user_id


def _ok(kind, gone, kept):
    if gone.pk == kept.pk or gone.item_id != kept.item_id:
        return False
    if _owner(kind, gone) != _owner(kind, kept):
        return False
    if gone.end_date is None or kept.end_date is None:
        return False
    if abs(gone.end_date - kept.end_date) >= WINDOW[kind]:
        return False
    return kind != "movie" or gone.score is None or gone.score == kept.score


def _history_entry(historical, record, when):
    fields = {
        f.attname: getattr(record, f.attname)
        for f in historical._meta.concrete_fields
        if not f.attname.startswith("history_") and hasattr(record, f.attname)
    }
    return historical(
        **fields,
        history_date=when,
        history_type="-",
        history_change_reason=REASON,
    )


def remove_duplicate_watches(apps, _schema_editor, plan=None):
    """Delete the reviewed duplicate watch records that still check out."""
    if plan is None:
        plan = json.loads(PLAN.read_text())
    when = timezone.now()
    for kind, model_name in (("movie", "Movie"), ("episode", "Episode")):
        model = apps.get_model("app", model_name)
        historical = apps.get_model("app", f"Historical{model_name}")
        pairs = plan.get(kind) or []
        ids = {i for pair in pairs for i in pair}
        query = model.objects.filter(pk__in=ids)
        if kind == "episode":
            query = query.select_related("related_season")
        found = {r.pk: r for r in query}
        gone = []
        for delete_id, keep_id in pairs:
            record, kept = found.get(delete_id), found.get(keep_id)
            if record is None or kept is None or not _ok(kind, record, kept):
                continue
            gone.append(record)
        entries = [_history_entry(historical, r, when) for r in gone]
        model.objects.filter(pk__in=[r.pk for r in gone]).delete()
        # After the delete: with the live models it cascades a record's history
        historical.objects.bulk_create(entries)


class Migration(migrations.Migration):
    """Remove the reviewed duplicate watch records."""

    dependencies = [
        ("app", "0072_episode_app_episode_related_2150d3_idx_and_more"),
    ]

    operations = [
        migrations.RunPython(
            remove_duplicate_watches,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
