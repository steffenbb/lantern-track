from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class CalendarTokenMigrationTests(TransactionTestCase):
    """Tests for the migration that adds the calendar token."""

    def test_existing_calendar_links_keep_working(self):
        """Existing users keep their current token for the calendar."""
        executor = MigrationExecutor(connection)
        self.addCleanup(self.migrate_to_latest)

        executor.migrate([("users", "0103_silotitle_original_title_logo")])
        old_apps = executor.loader.project_state(
            [("users", "0103_silotitle_original_title_logo")]
        ).apps
        old_user = old_apps.get_model("users", "User")
        old_user.objects.create(username="one", token="token-one")
        old_user.objects.create(username="two", token="token-two")

        executor = MigrationExecutor(connection)
        executor.migrate([("users", "0104_user_calendar_token")])
        new_apps = executor.loader.project_state(
            [("users", "0104_user_calendar_token")]
        ).apps
        new_user = new_apps.get_model("users", "User")

        self.assertEqual(
            list(
                new_user.objects.order_by("username").values_list(
                    "token", "calendar_token"
                )
            ),
            [("token-one", "token-one"), ("token-two", "token-two")],
        )

    def migrate_to_latest(self):
        """Leave the database as the other tests expect it."""
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
