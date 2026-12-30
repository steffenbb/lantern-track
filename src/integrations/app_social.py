"""The apps' list editor and friends hub on Lantern Track.

The website's own rules decide (lists.models.CustomList: the owner and the
collaborators edit a list, only the owner deletes it or changes who is on
it; friends.services: requests, friendships, what friends see). Routes under
/api/app/v1/ (bearer APP_API_SECRET, ``user=`` as in integrations.app_api;
JSON bodies name the user ``silo_username``). Lists come as
app_more._list_json (with ``role`` owner / collaborator / viewer / smart,
``members``, ``can_delete`` and ``can_manage``).

Lists
``GET lists/<id>/info?user=``
    One list (own, shared with the user, or a friend's the user may see).
``POST lists/<id>/edit`` ``{"silo_username", "name"?, "description"?}``
    Rename or describe it (owner or collaborator). 403 ``not_editable``.
``POST lists/<id>/delete`` ``{"silo_username"}``
    Owner only (403 ``not_owner``); the website's delete.
``POST lists/<id>/leave`` ``{"silo_username"}``
    A collaborator leaves a shared list (400 ``owner_cannot_leave``).
``POST lists/<id>/move`` ``{"silo_username", "content_id", "position"}``
    Put a title at a place in the list's own order (0 is first). The list's
    order is CustomListItem.position; titles added later come first.
``POST lists/<id>/collaborators`` ``{"silo_username", "username", "add"}``
    Owner only: add or remove someone (any active user, as the website's
    form; the apps offer friends and the people search). Answers the list.

Friends
``GET friends/hub?user=``
    ``{"friends": [person], "incoming": [request], "outgoing": [request],
    "inbox": [recommendation], "sent": [recommendation], "unseen"}``; a
    person is ``{"username", "name", "avatar", "match"?}``, a request
    ``{"id", "user": person, "at"}``, a recommendation ``{"id", "card",
    "from"?, "to"?, "note", "at", "seen", "thanked", "dismissed"}``.
``GET friends/user/<username>?user=``
    A friend's page: ``{"friend", "shares", "match", "common", "counts",
    "watching": [card], "recent": [{"card", "score", "episode"}],
    "both_liked": [card], "both_planned": [card], "lists": [list]}``. 404
    ``unknown_friend`` for anyone who is not a friend.
``GET users/search?user=&q=``
    Users by name (friends.services.search): ``{"items": [person + "state"]}``
    with state none / friends / sent / received.
``POST friends/request`` ``{"silo_username", "username"}`` → ``{"state"}``
``POST friends/answer`` ``{"silo_username", "id", "accept"}`` → ``{"ok", "state"}``
``POST friends/remove`` ``{"silo_username", "username"}`` → ``{"ok"}``
``POST recommendations/<id>`` ``{"silo_username", "action"}``
    For the one it was sent to: ``seen``, ``dismiss`` (off Home), ``restore``
    and ``thanks`` (tells the sender, once). The sender may ``withdraw`` it.

The home page gets a row ``friend_recs`` ("Anbefalet af venner", or
"Mette anbefaler" when one friend sent them all) at serve time
(with_friend_recs): the titles friends recommended, not dismissed, newest
first, each card with ``recommendation`` ``{"id", "from", "note", "at"}``.
"""

import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from integrations import app_api, app_more

logger = logging.getLogger(__name__)

FRIEND_RECS_ROW = "friend_recs"
FRIEND_RECS_SHOWN = 12
FRIEND_RECS_AT = 1  # after the first of the page's own rows
INBOX_SHOWN = 60
FRIEND_ROW_SHOWN = 20
LIKED_SCORE = 7
NAME_MOST = 255
DESCRIPTION_MOST = 2000


def _err(code, status):
    return app_api._error(code, status)


def _posted(request):
    """(body, user) of a POST naming the user, or (None, error response)."""
    body = app_api._body(request)
    if body is None:
        return None, _err("invalid_json", 400)
    user = app_api.body_user(body)
    if user is None:
        return None, _err("unknown_user", 404)
    return body, user


def _iso(value):
    return value.isoformat() if value else None


def person_json(person, match=None):
    from friends import services

    found = {
        "username": person.username,
        "name": services.display_name(person),
        "avatar": None,
    }
    if match is not None:
        found["match"] = match
    return found


# Lists ----------------------------------------------------------------------------


def _editable_list(user, list_id):
    """(list, None) when the user may edit it, else (None, error response)."""
    if list_id in app_more.SMART_LISTS:
        return None, _err("not_editable", 403)
    custom_list = app_more._custom_list(user, list_id)
    if custom_list is None:
        return None, _err("unknown_list", 404)
    if not custom_list.user_can_edit(user):
        return None, _err("not_editable", 403)
    return custom_list, None


@app_api._guarded
@require_GET
def list_info_view(request, list_id):
    """One list, as in lists?user= (smart lists too)."""
    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    if list_id in app_more.SMART_LISTS:
        return JsonResponse(app_more._list_json(user, smart=list_id))
    custom_list = app_more._custom_list(user, list_id, read=True)
    if custom_list is None:
        return _err("unknown_list", 404)
    return JsonResponse(app_more._list_json(user, custom_list))


@app_api._guarded
@require_POST
def list_edit_view(request, list_id):
    """Rename or describe a list, as the website's edit form (without collaborators)."""
    from lists.forms import get_list_update_form

    body, user = _posted(request)
    if body is None:
        return user
    custom_list, error = _editable_list(user, list_id)
    if error is not None:
        return error
    changes = {}
    if "name" in body:
        name = str(body.get("name") or "").strip()[:NAME_MOST]
        if not name:
            return _err("bad_value", 400)
        changes["name"] = name
    if "description" in body:
        changes["description"] = str(body.get("description") or "").strip()[
            :DESCRIPTION_MOST
        ]
    reparse_prompt = False
    new_prompt = None
    if "ai_prompt" in body and custom_list.is_ai:
        new_prompt = str(body.get("ai_prompt") or "").strip()[:400]
        if not new_prompt:
            return _err("bad_value", 400)
        if new_prompt != custom_list.ai_prompt:
            reparse_prompt = True
    if changes:
        # The website's form keeps the collaborators as they are
        form = get_list_update_form(custom_list, user, changes)
        if not form.is_valid():
            return _err("bad_value", 400)
        form.save()
    extra_fields = []
    rebuild = False
    if (
        "show_on_home" in body
        and isinstance(body.get("show_on_home"), bool)
        and custom_list.show_on_home != body["show_on_home"]
    ):
        custom_list.show_on_home = body["show_on_home"]
        extra_fields.append("show_on_home")
        rebuild = True
    if "name" in changes and custom_list.show_on_home:
        rebuild = True
    if reparse_prompt and new_prompt is not None:
        custom_list.ai_prompt = new_prompt
        extra_fields.append("ai_prompt")
        if custom_list.show_on_home:
            rebuild = True
    if extra_fields:
        custom_list.save(update_fields=extra_fields)
    if reparse_prompt:
        from app import ai_lists

        try:
            ai_lists.refresh_ai_list(custom_list, user=user, reparse=True)
        except Exception:
            logger.warning(
                "Failed to refresh AI list %s after prompt edit",
                custom_list.id,
                exc_info=True,
            )
    if rebuild:
        app_api.react(custom_list.owner)
        for member in custom_list.collaborators.all():
            app_api.react(member)
    return JsonResponse(app_more._list_json(user, custom_list))


@app_api._guarded
@require_POST
def list_delete_view(request, list_id):
    """Delete a list: its owner only."""
    body, user = _posted(request)
    if body is None:
        return user
    custom_list, error = _editable_list(user, list_id)
    if error is not None:
        return error
    if not custom_list.user_can_delete(user):
        return _err("not_owner", 403)
    show_on_home = bool(getattr(custom_list, "show_on_home", False))
    custom_list.delete()
    if show_on_home:
        app_api.react(user)
    return JsonResponse({"ok": True})


@app_api._guarded
@require_POST
def list_leave_view(request, list_id):
    """A collaborator takes themselves off a shared list."""
    body, user = _posted(request)
    if body is None:
        return user
    custom_list = app_more._custom_list(user, list_id) if list_id.isdigit() else None
    if custom_list is None:
        return _err("unknown_list", 404)
    if custom_list.owner_id == user.id:
        return _err("owner_cannot_leave", 400)
    custom_list.collaborators.remove(user)
    return JsonResponse({"ok": True})


@app_api._guarded
@require_POST
def list_move_view(request, list_id):
    """Put a title at a place in the list's own order."""
    body, user = _posted(request)
    if body is None:
        return user
    custom_list, error = _editable_list(user, list_id)
    if error is not None:
        return error
    try:
        position = int(body.get("position"))
    except (TypeError, ValueError):
        return _err("bad_value", 400)
    key = app_more.content_key(body.get("content_id"))
    if key is None:
        return _err("unknown_title", 404)
    with transaction.atomic():
        entries = list(app_more.ordered_entries(custom_list).select_for_update())
        moving = app_more.list_entry(custom_list, key)
        if moving is None:
            return _err("not_on_list", 404)
        entries = [e for e in entries if e.id != moving.id]
        entries.insert(max(0, min(position, len(entries))), moving)
        changed = []
        for index, entry in enumerate(entries):
            if entry.position != index:
                entry.position = index
                changed.append(entry)
        type(moving).objects.bulk_update(changed, ["position"])
    return JsonResponse({"ok": True})


@app_api._guarded
@require_POST
def list_collaborators_view(request, list_id):
    """Add or remove a collaborator: the owner only."""
    body, user = _posted(request)
    if body is None:
        return user
    custom_list, error = _editable_list(user, list_id)
    if error is not None:
        return error
    if not custom_list.user_can_manage_collaborators(user):
        return _err("not_owner", 403)
    name = str(body.get("username") or "").strip()
    other = get_user_model().objects.filter(username=name, is_active=True).first()
    if other is None or other.id == custom_list.owner_id:
        return _err("unknown_person", 404)
    if body.get("add", True) is not False:
        from friends import services as friend_services

        # Only accepted friends can be added (removing anyone stays possible)
        if not friend_services.are_friends(user, other):
            return _err("not_friends", 403)
        custom_list.collaborators.add(other)
    else:
        custom_list.collaborators.remove(other)
    custom_list = app_more._custom_list(user, list_id)
    return JsonResponse(app_more._list_json(user, custom_list))


# Friends ---------------------------------------------------------------------------


def _cards_by_item(user, items):
    """{item id: card} for films and series (Silo cards, else request cards)."""
    items = [
        i
        for i in dict.fromkeys(items)
        if i.source == "tmdb" and i.media_type in ("movie", "tv")
    ]
    if not items:
        return {}
    return dict(
        zip((i.id for i in items), app_more._item_cards(user, items), strict=False)
    )


def _recommendation_json(rec, card, incoming):
    return {
        "id": str(rec.id),
        "card": card,
        "from": person_json(rec.from_user) if incoming else None,
        "to": None if incoming else person_json(rec.to_user),
        "note": rec.note or None,
        "at": _iso(rec.created_at),
        "seen": rec.seen_at is not None,
        "thanked": rec.thanked_at is not None,
        "dismissed": rec.dismissed_at is not None,
    }


def _request_json(friendship, user):
    return {
        "id": str(friendship.id),
        "user": person_json(friendship.other(user)),
        "at": _iso(friendship.created_at),
    }


@app_api._guarded
@require_GET
def hub_view(request):
    """Everything about friends in one answer: the apps' "Venner"."""
    from friends import services
    from friends.models import Recommendation

    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    friends = list(services.friends_of(user))
    inbox = list(
        Recommendation.objects.filter(to_user=user)
        .select_related("from_user", "item")
        .order_by("-created_at")[:INBOX_SHOWN]
    )
    sent = list(
        Recommendation.objects.filter(from_user=user)
        .select_related("to_user", "item")
        .order_by("-created_at")[:INBOX_SHOWN]
    )
    cards = _cards_by_item(user, [r.item for r in inbox + sent])
    mine = services._titles(user)
    rated = {
        f.id: [m for m in services._titles(f) if m.score is not None] for f in friends
    }
    return JsonResponse(
        {
            "friends": [
                person_json(
                    f, (services._taste(mine, rated[f.id]) or {}).get("percent")
                )
                for f in friends
            ],
            "incoming": [_request_json(f, user) for f in services.incoming(user)],
            "outgoing": [_request_json(f, user) for f in services.outgoing(user)],
            "inbox": [
                _recommendation_json(r, cards[r.item_id], True)
                for r in inbox
                if r.item_id in cards
            ],
            "sent": [
                _recommendation_json(r, cards[r.item_id], False)
                for r in sent
                if r.item_id in cards
            ],
            "unseen": sum(
                1
                for r in inbox
                if r.seen_at is None and r.dismissed_at is None and r.item_id in cards
            ),
        }
    )


@app_api._guarded
@require_GET
def friend_view(request, username):
    """A friend's page: watching now, finished lately, what you both like, their lists."""
    from app.models import Episode, Movie, Status
    from friends import services

    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    friend = get_user_model().objects.filter(username=username).first()
    if friend is None or not services.are_friends(user, friend):
        return _err("unknown_friend", 404)
    lists = [
        app_more._list_json(user, entry["list"])
        for entry in services.friend_lists(user, friend)
    ]
    found = {
        "friend": person_json(friend),
        "shares": friend.share_with_friends,
        "match": None,
        "common": 0,
        "counts": None,
        "watching": [],
        "recent": [],
        "both_liked": [],
        "both_planned": [],
        "lists": lists,
    }
    if not friend.share_with_friends:
        return JsonResponse(found)
    titles = [
        m for m in services._titles(friend) if m.item.media_type in ("movie", "tv")
    ]
    mine = services._titles(user)
    rated = [m for m in titles if m.score is not None]
    taste = services._taste(mine, rated)
    if taste:
        found["match"], found["common"] = taste["percent"], taste["common"]
    completed = [m for m in titles if m.status == Status.COMPLETED.value]
    found["counts"] = {
        "films": sum(1 for m in completed if m.item.media_type == "movie"),
        "series": sum(1 for m in completed if m.item.media_type == "tv"),
        "episodes": Episode.objects.filter(related_season__user=friend).count(),
        "rated": len(rated),
        "average": round(sum(float(m.score) for m in rated) / len(rated), 1)
        if rated
        else None,
    }
    watching = sorted(
        (m for m in titles if m.status == Status.IN_PROGRESS.value),
        key=lambda m: m.created_at,
        reverse=True,
    )[:FRIEND_ROW_SHOWN]

    # Finished lately: films and the series of watched episodes, one each, newest first
    recent, seen = [], set()
    events = [
        (m.end_date, m.item, m.score, None)
        for m in Movie.objects.filter(user=friend, end_date__isnull=False)
        .select_related("item")
        .order_by("-end_date")[:FRIEND_ROW_SHOWN]
    ] + [
        (
            e.end_date,
            e.related_season.related_tv.item,
            e.related_season.related_tv.score,
            f"S{e.item.season_number}:E{e.item.episode_number}",
        )
        for e in Episode.objects.filter(
            related_season__user=friend, end_date__isnull=False
        )
        .select_related("item", "related_season__related_tv__item")
        .order_by("-end_date")[: FRIEND_ROW_SHOWN * 5]
    ]
    for _when, item, score, episode in sorted(events, key=lambda e: e[0], reverse=True):
        if item.id in seen:
            continue
        seen.add(item.id)
        recent.append((item, score, episode))
        if len(recent) >= FRIEND_ROW_SHOWN:
            break

    my_scores = {services._key(m): m.score for m in mine}
    my_planned = {services._key(m) for m in mine if m.status == Status.PLANNING.value}
    liked = sorted(
        (
            m
            for m in rated
            if m.score >= LIKED_SCORE
            and (my_scores.get(services._key(m)) or 0) >= LIKED_SCORE
        ),
        key=lambda m: -(float(m.score) + float(my_scores[services._key(m)])),
    )[:FRIEND_ROW_SHOWN]
    planned = [
        m
        for m in titles
        if m.status == Status.PLANNING.value and services._key(m) in my_planned
    ][:FRIEND_ROW_SHOWN]

    cards = _cards_by_item(
        user,
        [m.item for m in watching + liked + planned] + [r[0] for r in recent],
    )
    found["watching"] = [cards[m.item.id] for m in watching if m.item.id in cards]
    found["recent"] = [
        {
            "card": cards[item.id],
            "score": float(score) if score is not None else None,
            "episode": episode,
        }
        for item, score, episode in recent
        if item.id in cards
    ]
    found["both_liked"] = [cards[m.item.id] for m in liked if m.item.id in cards]
    found["both_planned"] = [cards[m.item.id] for m in planned if m.item.id in cards]
    return JsonResponse(found)


@app_api._guarded
@require_GET
def people_view(request):
    """Find people by name, with how each stands to the user."""
    from friends import services

    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    return JsonResponse(
        {
            "items": [
                {**person_json(found["user"]), "state": found["state"]}
                for found in services.search(user, request.GET.get("q", ""))
            ]
        }
    )


@app_api._guarded
@require_POST
def friend_request_view(request):
    """Ask someone to be friends (accepted at once when they had asked)."""
    from friends import services
    from friends.models import Friendship

    body, user = _posted(request)
    if body is None:
        return user
    other = (
        get_user_model()
        .objects.filter(username=str(body.get("username") or ""), is_active=True)
        .first()
    )
    if other is None or other.id == user.id:
        return _err("unknown_person", 404)
    friendship = services.send_request(user, other)
    state = "none"
    if friendship is not None:
        state = "friends" if friendship.status == Friendship.Status.ACCEPTED else "sent"
    return JsonResponse({"state": state})


@app_api._guarded
@require_POST
def friend_answer_view(request):
    """Accept or decline a request sent to the user."""
    from friends import services
    from friends.models import Friendship

    body, user = _posted(request)
    if body is None:
        return user
    wanted = str(body.get("id") or "")
    friendship = (
        Friendship.objects.filter(
            id=int(wanted), to_user=user, status=Friendship.Status.PENDING
        ).first()
        if wanted.isdigit()
        else None
    )
    if friendship is None:
        return _err("unknown_request", 404)
    if body.get("accept") is True:
        services.accept(user, friendship)
        return JsonResponse({"ok": True, "state": "friends"})
    services.decline(user, friendship)
    return JsonResponse({"ok": True, "state": "none"})


@app_api._guarded
@require_POST
def friend_remove_view(request):
    """End a friendship, or take back a request the user sent."""
    from friends import services

    body, user = _posted(request)
    if body is None:
        return user
    other = (
        get_user_model()
        .objects.filter(username=str(body.get("username") or ""))
        .first()
    )
    if other is None or not services.remove(user, other):
        return _err("unknown_friend", 404)
    return JsonResponse({"ok": True})


@app_api._guarded
@require_POST
def recommendation_view(request, recommendation_id):
    """Seen, off Home, back on Home, thanks (to the receiver); withdraw (to the sender)."""
    from django.urls import reverse

    from friends import services
    from friends.models import Recommendation
    from users import push

    body, user = _posted(request)
    if body is None:
        return user
    action = str(body.get("action") or "")
    rec = (
        Recommendation.objects.filter(id=int(recommendation_id))
        .select_related("from_user", "to_user", "item")
        .first()
        if str(recommendation_id).isdigit()
        else None
    )
    if rec is None or user.id not in (rec.to_user_id, rec.from_user_id):
        return _err("unknown_recommendation", 404)
    if rec.from_user_id == user.id and rec.to_user_id != user.id:
        if action != "withdraw":
            return _err("bad_value", 400)
        rec.delete()
        return JsonResponse({"ok": True})
    now = timezone.now()
    if action == "seen":
        if rec.seen_at is None:
            rec.seen_at = now
            rec.save(update_fields=["seen_at"])
    elif action == "dismiss":
        rec.dismissed_at = now
        rec.seen_at = rec.seen_at or now
        rec.save(update_fields=["dismissed_at", "seen_at"])
    elif action == "restore":
        rec.dismissed_at = None
        rec.save(update_fields=["dismissed_at"])
    elif action == "thanks":
        if rec.thanked_at is None:
            rec.thanked_at = now
            rec.seen_at = rec.seen_at or now
            rec.save(update_fields=["thanked_at", "seen_at"])
            sender = rec.from_user
            try:
                with translation.override(sender.ui_language):
                    push.notify(
                        sender,
                        "friends",
                        _("%(name)s siger tak") % {"name": services.display_name(user)},
                        _("For tippet om %(title)s.") % {"title": rec.item.title},
                        reverse("friend_page", args=[user.username]),
                    )
            except Exception:
                logger.warning("Thanks push to %s", sender.id, exc_info=True)
    else:
        return _err("bad_value", 400)
    app_api.forget_pages(user)
    return JsonResponse({"ok": True})


# The home row ----------------------------------------------------------------------


def friend_recs_row(user):
    """The "Anbefalet af venner" row, or None when nothing waits."""
    from friends import services
    from friends.models import Recommendation

    recs = list(
        Recommendation.objects.filter(to_user=user, dismissed_at__isnull=True)
        .select_related("from_user", "item")
        .order_by("-created_at")[: FRIEND_RECS_SHOWN * 2]
    )
    cards = _cards_by_item(user, [r.item for r in recs])
    scores_by_pair = {}
    pairs_by_type = {}
    for rec in recs:
        if rec.item.media_type in services.TITLE_MODELS:
            pairs_by_type.setdefault(rec.item.media_type, []).append(
                (rec.from_user_id, rec.item_id)
            )
    for media_type, pairs in pairs_by_type.items():
        user_ids = {u for u, _i in pairs}
        item_ids = {i for _u, i in pairs}
        rows = (
            services.TITLE_MODELS[media_type]
            .objects.filter(
                user_id__in=user_ids, item_id__in=item_ids, score__isnull=False
            )
            .values_list("user_id", "item_id", "score")
        )
        for uid, iid, sc in rows:
            scores_by_pair[(media_type, uid, iid)] = float(sc)
    items, senders = [], []
    for rec in recs:
        card = cards.get(rec.item_id)
        if card is None or any(c["id"] == card["id"] for c in items):
            continue
        name = services.display_name(rec.from_user)
        senders.append(name)
        own = scores_by_pair.get((rec.item.media_type, rec.from_user_id, rec.item_id))
        items.append(
            {
                **card,
                "friends": [{"name": name, "rating": own}],
                "because": f"“{rec.note}” – {name}"
                if rec.note
                else _("%(name)s anbefaler") % {"name": name},
                "recommendation": {
                    "id": str(rec.id),
                    "from": person_json(rec.from_user),
                    "note": rec.note or None,
                    "at": _iso(rec.created_at),
                },
            }
        )
        if len(items) >= FRIEND_RECS_SHOWN:
            break
    if not items:
        return None
    names = list(dict.fromkeys(senders))
    title = (
        _("%(name)s anbefaler") % {"name": names[0]}
        if len(names) == 1
        else _("Anbefalet af venner")
    )
    return {
        "id": FRIEND_RECS_ROW,
        "kind": FRIEND_RECS_ROW,
        "style": "friends",
        "title": title,
        "items": items,
        "browsable": False,
    }


def with_friend_recs(user, page):
    """The home page with the friends' recommendations, read now (never kept with the page)."""
    try:
        row = friend_recs_row(user)
    except Exception:
        logger.warning("Friend recommendations for %s", user.id, exc_info=True)
        return page
    rows = [r for r in page.get("rows", []) if r.get("id") != FRIEND_RECS_ROW]
    if row is not None:
        rows.insert(min(FRIEND_RECS_AT, len(rows)), row)
    return {**page, "rows": rows}


def recs_marker(user):
    """Changes when a recommendation arrives or leaves Home (for the page version)."""
    from django.db.models import Count, Max

    from friends.models import Recommendation

    agg = Recommendation.objects.filter(
        to_user=user, dismissed_at__isnull=True
    ).aggregate(n=Count("id"), latest=Max("created_at"))
    return f"{agg['n'] or 0}:{_iso(agg['latest']) if agg['latest'] else ''}"
