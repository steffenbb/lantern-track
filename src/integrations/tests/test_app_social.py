"""The apps' list editor and friends hub (integrations.app_social)."""

from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from app.models import Movie, Status
from friends.models import Friendship, Recommendation
from integrations import app_social
from integrations.tests.test_app_api import AUTH, AppApiTestCase, title
from integrations.tests.test_app_more import movie_item
from lists.models import CustomList

ME = "Steffen"
PARENT = "family#Parent"
KID = "family#Kid"


def in_silo(*cids):
    """silo_catalog.find_many for titles f<n>: the given ones are in the user's Silo."""
    known = {("movie", "".join(ch for ch in c if ch.isdigit())): title(c) for c in cids}
    return patch(
        "integrations.silo_catalog.find_many",
        side_effect=lambda _user, keys: {k: known[k] for k in keys if k in known},
    )


class SocialTestCase(AppApiTestCase):
    def post_json(self, name, body, *args):
        return self.client.post(
            reverse(name, args=args), data=body, content_type="application/json", **AUTH
        )

    def befriend(self, one, other):
        Friendship.objects.create(
            from_user=one, to_user=other, status=Friendship.Status.ACCEPTED
        )


class ListEditorTests(SocialTestCase):
    def setUp(self):
        super().setUp()
        self.list = CustomList.objects.create(owner=self.me, name="Jul")
        self.list.collaborators.add(self.parent)
        for n in (1, 2, 3):
            self.list.add_item(movie_item(n, f"Film {n}"))

    def order(self, who=ME):
        with in_silo("f1", "f2", "f3"):
            row = self.get("app_api_list", str(self.list.id), user=who).json()
        return [c["id"] for c in row["items"]]

    def test_info_roles_and_members(self):
        mine = self.get("app_api_list_info", str(self.list.id), user=ME).json()
        self.assertEqual(mine["role"], "owner")
        self.assertTrue(mine["can_delete"])
        self.assertTrue(mine["can_manage"])
        self.assertEqual(
            [(m["username"], m["owner"]) for m in mine["members"]],
            [("sb", True), ("parent", False)],
        )
        theirs = self.get("app_api_list_info", str(self.list.id), user=PARENT).json()
        self.assertEqual(theirs["role"], "collaborator")
        self.assertTrue(theirs["editable"])
        self.assertFalse(theirs["can_delete"])
        self.assertFalse(theirs["can_manage"])
        self.assertEqual(theirs["owner"], "sb")
        smart = self.get("app_api_list_info", "smart-planning", user=ME).json()
        self.assertEqual(smart["role"], "smart")
        self.assertFalse(smart["editable"])

    def test_non_member_can_not_see_or_change_it(self):
        self.assertEqual(
            self.get("app_api_list_info", str(self.list.id), user=KID).status_code, 404
        )
        self.assertEqual(
            self.get("app_api_list", str(self.list.id), user=KID).status_code, 404
        )
        for name, body in (
            ("app_api_list_edit", {"name": "Mit"}),
            ("app_api_list_delete", {}),
            ("app_api_list_move", {"content_id": "f1", "position": 0}),
            ("app_api_list_collaborators", {"username": "kid"}),
            ("app_api_list_items", {"content_id": "f1", "add": False}),
        ):
            response = self.post_json(
                name, {"silo_username": KID, **body}, str(self.list.id)
            )
            self.assertEqual(response.status_code, 404, name)
        self.assertEqual(CustomList.objects.get(id=self.list.id).name, "Jul")
        self.assertEqual(self.list.items.count(), 3)

    def test_a_friend_sees_a_shared_list_read_only(self):
        self.befriend(self.me, self.kid)
        info = self.get("app_api_list_info", str(self.list.id), user=KID).json()
        self.assertEqual(info["role"], "viewer")
        self.assertFalse(info["editable"])
        self.assertEqual(len(self.order(KID)), 3)
        response = self.post_json(
            "app_api_list_edit",
            {"silo_username": KID, "name": "Mit"},
            str(self.list.id),
        )
        self.assertEqual(response.status_code, 404)
        self.kid_does_not_see_when_not_shared()

    def kid_does_not_see_when_not_shared(self):
        self.me.share_with_friends = False
        self.me.save(update_fields=["share_with_friends"])
        self.assertEqual(
            self.get("app_api_list_info", str(self.list.id), user=KID).status_code, 404
        )

    def test_rename_and_describe(self):
        response = self.post_json(
            "app_api_list_edit",
            {"silo_username": PARENT, "name": " Juleaften ", "description": "Hygge"},
            str(self.list.id),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.list.refresh_from_db()
        self.assertEqual(
            (self.list.name, self.list.description), ("Juleaften", "Hygge")
        )
        # The collaborators stay as they were
        self.assertEqual(list(self.list.collaborators.all()), [self.parent])
        blank = self.post_json(
            "app_api_list_edit", {"silo_username": ME, "name": "  "}, str(self.list.id)
        )
        self.assertEqual(blank.status_code, 400)

    def test_collaborator_can_not_delete_or_manage(self):
        response = self.post_json(
            "app_api_list_delete", {"silo_username": PARENT}, str(self.list.id)
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"error": "not_owner"})
        response = self.post_json(
            "app_api_list_collaborators",
            {"silo_username": PARENT, "username": "kid", "add": True},
            str(self.list.id),
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(CustomList.objects.filter(id=self.list.id).exists())

    def test_owner_deletes(self):
        response = self.post_json(
            "app_api_list_delete", {"silo_username": ME}, str(self.list.id)
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(CustomList.objects.filter(id=self.list.id).exists())

    def test_smart_lists_are_read_only(self):
        for name in ("app_api_list_edit", "app_api_list_delete", "app_api_list_move"):
            response = self.post_json(
                name, {"silo_username": ME, "name": "x"}, "smart-planning"
            )
            self.assertEqual(response.status_code, 403, name)

    def test_only_friends_can_be_added(self):
        refused = self.post_json(
            "app_api_list_collaborators",
            {"silo_username": ME, "username": "kid", "add": True},
            str(self.list.id),
        )
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(refused.json(), {"error": "not_friends"})
        self.assertFalse(self.list.collaborators.filter(id=self.kid.id).exists())
        # A request not answered yet is not enough either
        Friendship.objects.create(
            from_user=self.me, to_user=self.kid, status=Friendship.Status.PENDING
        )
        refused = self.post_json(
            "app_api_list_collaborators",
            {"silo_username": ME, "username": "kid", "add": True},
            str(self.list.id),
        )
        self.assertEqual(refused.status_code, 403)

    def test_collaborators_and_leaving(self):
        self.befriend(self.me, self.kid)
        added = self.post_json(
            "app_api_list_collaborators",
            {"silo_username": ME, "username": "kid", "add": True},
            str(self.list.id),
        ).json()
        self.assertEqual(
            [m["username"] for m in added["members"]], ["sb", "kid", "parent"]
        )
        removed = self.post_json(
            "app_api_list_collaborators",
            {"silo_username": ME, "username": "parent", "add": False},
            str(self.list.id),
        ).json()
        self.assertEqual([m["username"] for m in removed["members"]], ["sb", "kid"])
        unknown = self.post_json(
            "app_api_list_collaborators",
            {"silo_username": ME, "username": "nobody"},
            str(self.list.id),
        )
        self.assertEqual(unknown.status_code, 404)
        left = self.post_json(
            "app_api_list_leave", {"silo_username": KID}, str(self.list.id)
        )
        self.assertEqual(left.status_code, 200)
        self.assertFalse(self.list.collaborators.filter(id=self.kid.id).exists())
        owner = self.post_json(
            "app_api_list_leave", {"silo_username": ME}, str(self.list.id)
        )
        self.assertEqual(owner.status_code, 400)

    def test_order_by_hand(self):
        # Newest first until someone orders it
        self.assertEqual(self.order(), ["f3", "f2", "f1"])
        response = self.post_json(
            "app_api_list_move",
            {"silo_username": PARENT, "content_id": "f1", "position": 0},
            str(self.list.id),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.order(), ["f1", "f3", "f2"])
        self.post_json(
            "app_api_list_move",
            {"silo_username": ME, "content_id": "f1", "position": 99},
            str(self.list.id),
        )
        self.assertEqual(self.order(), ["f3", "f2", "f1"])
        # A title added later comes first; removing one keeps the order
        self.list.add_item(movie_item(4, "Film 4"))
        with in_silo("f1", "f2", "f3", "f4"):
            row = self.get("app_api_list", str(self.list.id), user=ME).json()
        self.assertEqual([c["id"] for c in row["items"]], ["f4", "f3", "f2", "f1"])
        self.post_json(
            "app_api_list_items",
            {"silo_username": ME, "content_id": "f2", "add": False},
            str(self.list.id),
        )
        with in_silo("f1", "f3", "f4"):
            row = self.get("app_api_list", str(self.list.id), user=ME).json()
        self.assertEqual([c["id"] for c in row["items"]], ["f4", "f3", "f1"])
        missing = self.post_json(
            "app_api_list_move",
            {"silo_username": ME, "content_id": "f2", "position": 0},
            str(self.list.id),
        )
        self.assertEqual(missing.status_code, 404)

    def test_request_cards_can_be_taken_off(self):
        self.list.add_item(movie_item(77, "Gone"))
        response = self.post_json(
            "app_api_list_items",
            {"silo_username": ME, "content_id": "request-movie-77", "add": False},
            str(self.list.id),
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.list.items.filter(media_id="77").exists())


class FriendsHubTests(SocialTestCase):
    def setUp(self):
        super().setUp()
        self.befriend(self.me, self.parent)

    def recommend(self, sender, receiver, tmdb_id, note=""):
        return Recommendation.objects.create(
            from_user=sender, to_user=receiver, item=movie_item(tmdb_id), note=note
        )

    def test_hub(self):
        Friendship.objects.create(from_user=self.kid, to_user=self.me)
        got = self.recommend(self.parent, self.me, 5, "Se den!")
        self.recommend(self.me, self.parent, 6)
        with in_silo("f5", "f6"):
            hub = self.get("app_api_friends_hub", user=ME).json()
        self.assertEqual([f["username"] for f in hub["friends"]], ["parent"])
        self.assertEqual([r["user"]["username"] for r in hub["incoming"]], ["kid"])
        self.assertEqual(hub["inbox"][0]["id"], str(got.id))
        self.assertEqual(hub["inbox"][0]["from"]["name"], "Parent")
        self.assertEqual(hub["inbox"][0]["note"], "Se den!")
        self.assertEqual(hub["inbox"][0]["card"]["id"], "f5")
        self.assertEqual(hub["sent"][0]["to"]["username"], "parent")
        self.assertEqual(hub["unseen"], 1)

    def test_recommendation_actions(self):
        rec = self.recommend(self.parent, self.me, 5)
        with patch("users.push.notify") as notify:
            for action in ("seen", "thanks", "thanks"):
                response = self.post_json(
                    "app_api_recommendation",
                    {"silo_username": ME, "action": action},
                    str(rec.id),
                )
                self.assertEqual(response.status_code, 200)
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[0], self.parent)
        rec.refresh_from_db()
        self.assertIsNotNone(rec.seen_at)
        self.assertIsNotNone(rec.thanked_at)
        self.post_json(
            "app_api_recommendation",
            {"silo_username": ME, "action": "dismiss"},
            str(rec.id),
        )
        rec.refresh_from_db()
        self.assertIsNotNone(rec.dismissed_at)
        # Someone else's recommendation is unknown
        stranger = self.post_json(
            "app_api_recommendation",
            {"silo_username": KID, "action": "seen"},
            str(rec.id),
        )
        self.assertEqual(stranger.status_code, 404)
        # The sender can only withdraw it
        sender = self.post_json(
            "app_api_recommendation",
            {"silo_username": PARENT, "action": "dismiss"},
            str(rec.id),
        )
        self.assertEqual(sender.status_code, 400)
        self.post_json(
            "app_api_recommendation",
            {"silo_username": PARENT, "action": "withdraw"},
            str(rec.id),
        )
        self.assertFalse(Recommendation.objects.filter(id=rec.id).exists())

    def test_friend_page(self):
        item = movie_item(5)
        Movie.objects.create(
            user=self.parent,
            item=item,
            status=Status.COMPLETED.value,
            score=9,
            end_date=timezone.now(),
        )
        Movie.objects.create(
            user=self.me,
            item=item,
            status=Status.COMPLETED.value,
            score=8,
            end_date=timezone.now(),
        )
        Movie.objects.create(
            user=self.parent, item=movie_item(6), status=Status.IN_PROGRESS.value
        )
        shared = CustomList.objects.create(owner=self.parent, name="Parents")
        with in_silo("f5", "f6"):
            page = self.get("app_api_friend", "parent", user=ME).json()
        self.assertEqual(page["friend"]["name"], "Parent")
        self.assertEqual([c["id"] for c in page["watching"]], ["f6"])
        self.assertEqual(page["recent"][0]["card"]["id"], "f5")
        self.assertEqual(page["recent"][0]["score"], 9.0)
        self.assertEqual([c["id"] for c in page["both_liked"]], ["f5"])
        self.assertEqual(page["counts"]["films"], 1)
        self.assertEqual([entry["id"] for entry in page["lists"]], [str(shared.id)])
        self.assertEqual(page["lists"][0]["role"], "viewer")
        # Not friends: nothing to see
        self.assertEqual(self.get("app_api_friend", "kid", user=ME).status_code, 404)

    def test_requests_and_search(self):
        found = self.get("app_api_people", user=ME, q="ki").json()["items"]
        self.assertEqual(
            [(p["username"], p["state"]) for p in found], [("kid", "none")]
        )
        with patch("users.push.notify"):
            sent = self.post_json(
                "app_api_friend_request", {"silo_username": ME, "username": "kid"}
            ).json()
        self.assertEqual(sent["state"], "sent")
        request = Friendship.objects.get(from_user=self.me, to_user=self.kid)
        # Only the one asked can answer
        wrong = self.post_json(
            "app_api_friend_answer",
            {"silo_username": ME, "id": request.id, "accept": True},
        )
        self.assertEqual(wrong.status_code, 404)
        with patch("users.push.notify"):
            answer = self.post_json(
                "app_api_friend_answer",
                {"silo_username": KID, "id": request.id, "accept": True},
            ).json()
        self.assertEqual(answer["state"], "friends")
        removed = self.post_json(
            "app_api_friend_remove", {"silo_username": KID, "username": "sb"}
        )
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(Friendship.objects.filter(id=request.id).exists())

    def test_home_row_of_recommendations(self):
        self.recommend(self.parent, self.me, 5, "Den er sjov")
        self.recommend(self.parent, self.me, 6)
        with in_silo("f5", "f6"):
            row = app_social.friend_recs_row(self.me)
        self.assertEqual(row["title"], "Parent anbefaler")
        self.assertEqual(row["style"], "friends")
        self.assertEqual([c["id"] for c in row["items"]], ["f6", "f5"])
        self.assertEqual(row["items"][1]["recommendation"]["note"], "Den er sjov")
        self.assertEqual(row["items"][1]["friends"][0]["name"], "Parent")
        self.assertIn("Den er sjov", row["items"][1]["because"])
        page = app_social.with_friend_recs(
            self.me, {"rows": [{"id": "foryou"}, {"id": "new"}]}
        )
        self.assertEqual(
            [r["id"] for r in page["rows"]], ["foryou", "friend_recs", "new"]
        )
        before = app_social.recs_marker(self.me)
        Recommendation.objects.filter(to_user=self.me).update(
            dismissed_at=timezone.now()
        )
        self.assertNotEqual(app_social.recs_marker(self.me), before)
        self.assertIsNone(app_social.friend_recs_row(self.me))
