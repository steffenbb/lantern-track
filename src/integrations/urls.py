from django.urls import path

from integrations import (
    app_api,
    app_more,
    app_social,
    app_wave3,
    book_api,
    book_bridge,
    silo_bridge,
    silo_views,
    views,
)

urlpatterns = [
    path("silo/title", silo_views.silo_title_panel, name="silo_title_panel"),
    path("silo/request", silo_views.silo_request_title, name="silo_request_title"),
    path("silo/oensker", silo_views.silo_my_requests, name="silo_my_requests"),
    path(
        "silo/liste/<int:list_id>", silo_views.list_silo_toggle, name="list_silo_toggle"
    ),
    path("silo/raekker", silo_views.silo_rows_toggle, name="silo_rows_toggle"),
    path("home/new-episodes", silo_views.home_new_episodes, name="home_new_episodes"),
    path("home/rate", silo_views.home_rate, name="home_rate"),
    path("home/new-seasons", silo_views.home_new_seasons, name="home_new_seasons"),
    path("home/because", silo_views.home_because, name="home_because"),
    path("home/popular", silo_views.home_popular, name="home_popular"),
    path("home/new-for-you", silo_views.home_new_for_you, name="home_new_for_you"),
    path("silo/beskeder", silo_views.silo_notifications, name="silo_notifications"),
    path("silo/beskeder/antal", silo_views.silo_unread_badge, name="silo_unread_badge"),
    path("import/trakt-oauth", views.trakt_oauth, name="trakt_oauth"),
    path(
        "import/trakt/private",
        views.import_trakt_private,
        name="import_trakt_private",
    ),
    path("import/trakt/public", views.import_trakt_public, name="import_trakt_public"),
    path("import/trakt/export", views.import_trakt_export, name="import_trakt_export"),
    path("import/simkl-oauth", views.simkl_oauth, name="simkl_oauth"),
    path(
        "import/simkl_private",
        views.import_simkl_private,
        name="import_simkl_private",
    ),
    path("import/mal", views.import_mal, name="import_mal"),
    path("import/anilist/oauth", views.anilist_oauth, name="import_anilist_oauth"),
    path(
        "import/anilist/private",
        views.import_anilist_private,
        name="import_anilist_private",
    ),
    path(
        "import/anilist/public",
        views.import_anilist_public,
        name="import_anilist_public",
    ),
    path("import/kitsu", views.import_kitsu, name="import_kitsu"),
    path("import/yamtrack", views.import_yamtrack, name="import_yamtrack"),
    path("import/hltb", views.import_hltb, name="import_hltb"),
    path("import/steam", views.import_steam, name="import_steam"),
    path("import/imdb", views.import_imdb, name="import_imdb"),
    path("import/goodreads", views.import_goodreads, name="import_goodreads"),
    path("import/netflix", views.import_netflix, name="import_netflix"),
    path("export/csv", views.export_csv, name="export_csv"),
    path(
        "webhook/jellyfin/<str:token>",
        views.jellyfin_webhook,
        name="jellyfin_webhook",
    ),
    path(
        "webhook/plex/<str:token>",
        views.plex_webhook,
        name="plex_webhook",
    ),
    path(
        "webhook/emby/<str:token>",
        views.emby_webhook,
        name="emby_webhook",
    ),
    path(
        "bridge/silo/users",
        silo_bridge.connected_users,
        name="silo_bridge_users",
    ),
    path(
        "bridge/silo/users/<int:user_id>/status",
        silo_bridge.report_status,
        name="silo_bridge_status",
    ),
    path(
        "bridge/silo/users/<int:user_id>/events",
        silo_bridge.relay_events,
        name="silo_bridge_events",
    ),
    path(
        "bridge/silo/users/<int:user_id>/sync",
        silo_bridge.request_sync,
        name="silo_bridge_sync",
    ),
    path(
        "bridge/books/progress",
        book_bridge.book_progress,
        name="book_bridge_progress",
    ),
    path(
        "bridge/books/silo-key",
        book_bridge.silo_key,
        name="book_bridge_silo_key",
    ),
    path(
        "bridge/books/plan",
        book_bridge.book_plan,
        name="book_bridge_plan",
    ),
    path("bridge/books/friends", book_api.friends, name="book_api_friends"),
    path("bridge/books/recommend", book_api.recommend, name="book_api_recommend"),
    path(
        "bridge/books/recommendations",
        book_api.recommendations,
        name="book_api_recommendations",
    ),
    path(
        "bridge/books/recommendations/<int:recommendation_id>/dismiss",
        book_api.dismiss_recommendation,
        name="book_api_dismiss",
    ),
    path("bridge/books/ratings", book_api.ratings, name="book_api_ratings"),
    path("bridge/books/finished", book_api.finished, name="book_api_finished"),
    path("bridge/books/adaptations", book_api.adaptations, name="book_api_adaptations"),
    path("bridge/people/active", book_api.people_active, name="book_api_people_active"),
    path(
        "bridge/people/follows", book_api.people_follows, name="book_api_people_follows"
    ),
    path(
        "bridge/people/authors", book_api.people_authors, name="book_api_people_authors"
    ),
    # The Android apps' server (lantern-tv-api): integrations.app_api
    path("api/app/v1/page", app_api.page_view, name="app_api_page"),
    path(
        "api/app/v1/page/version",
        app_api.page_version_view,
        name="app_api_page_version",
    ),
    path(
        "api/app/v1/collections/<str:collection_id>",
        app_more.collection_view,
        name="app_api_collection",
    ),
    path("api/app/v1/brands", app_more.brands_view, name="app_api_brands"),
    path(
        "api/app/v1/brands/<str:brand_id>",
        app_more.brand_view,
        name="app_api_brand",
    ),
    path("api/app/v1/tracking", app_more.tracking_view, name="app_api_tracking"),
    path("api/app/v1/watched", app_more.watched_view, name="app_api_watched"),
    path(
        "api/app/v1/continue/remove",
        app_more.continue_remove_view,
        name="app_api_continue_remove",
    ),
    path(
        "api/app/v1/follow-title",
        app_more.follow_title_view,
        name="app_api_follow_title",
    ),
    path("api/app/v1/friends", app_more.friends_view, name="app_api_friends"),
    path("api/app/v1/recommend", app_more.recommend_view, name="app_api_recommend"),
    path("api/app/v1/lists", app_more.lists_view, name="app_api_lists"),
    path("api/app/v1/lists/ai", app_more.ai_list_create_view, name="app_api_lists_ai"),
    path("api/app/v1/lists/<str:list_id>", app_more.list_view, name="app_api_list"),
    path(
        "api/app/v1/lists/<str:list_id>/refresh",
        app_more.ai_list_refresh_view,
        name="app_api_list_refresh",
    ),
    path(
        "api/app/v1/lists/<str:list_id>/items",
        app_more.list_items_view,
        name="app_api_list_items",
    ),
    path(
        "api/app/v1/lists/<str:list_id>/info",
        app_social.list_info_view,
        name="app_api_list_info",
    ),
    path(
        "api/app/v1/lists/<str:list_id>/edit",
        app_social.list_edit_view,
        name="app_api_list_edit",
    ),
    path(
        "api/app/v1/lists/<str:list_id>/delete",
        app_social.list_delete_view,
        name="app_api_list_delete",
    ),
    path(
        "api/app/v1/lists/<str:list_id>/leave",
        app_social.list_leave_view,
        name="app_api_list_leave",
    ),
    path(
        "api/app/v1/lists/<str:list_id>/move",
        app_social.list_move_view,
        name="app_api_list_move",
    ),
    path(
        "api/app/v1/lists/<str:list_id>/collaborators",
        app_social.list_collaborators_view,
        name="app_api_list_collaborators",
    ),
    path("api/app/v1/friends/hub", app_social.hub_view, name="app_api_friends_hub"),
    path(
        "api/app/v1/friends/user/<str:username>",
        app_social.friend_view,
        name="app_api_friend",
    ),
    path(
        "api/app/v1/friends/request",
        app_social.friend_request_view,
        name="app_api_friend_request",
    ),
    path(
        "api/app/v1/friends/answer",
        app_social.friend_answer_view,
        name="app_api_friend_answer",
    ),
    path(
        "api/app/v1/friends/remove",
        app_social.friend_remove_view,
        name="app_api_friend_remove",
    ),
    path("api/app/v1/users/search", app_social.people_view, name="app_api_people"),
    path(
        "api/app/v1/recommendations/<str:recommendation_id>",
        app_social.recommendation_view,
        name="app_api_recommendation",
    ),
    path("api/app/v1/calendar", app_more.calendar_view, name="app_api_calendar"),
    path("api/app/v1/surprise", app_more.surprise_view, name="app_api_surprise"),
    path("api/app/v1/stats", app_wave3.stats_view, name="app_api_stats"),
    path("api/app/v1/diary", app_wave3.diary_view, name="app_api_diary"),
    path("api/app/v1/wrapped", app_wave3.wrapped_view, name="app_api_wrapped"),
    path("api/app/v1/taste", app_wave3.taste_view, name="app_api_taste"),
    path("api/app/v1/recap", app_wave3.recap_view, name="app_api_recap"),
    path("api/app/v1/rows/<str:row_id>", app_api.row_view, name="app_api_row"),
    path(
        "api/app/v1/titles/<str:content_id>",
        app_api.title_view,
        name="app_api_title",
    ),
    path(
        "api/app/v1/titles/<str:content_id>/why",
        app_api.why_view,
        name="app_api_why",
    ),
    path("api/app/v1/feedback", app_api.feedback_view, name="app_api_feedback"),
    path("api/app/v1/events", app_api.events_view, name="app_api_events"),
    path("api/app/v1/search", app_api.search_view, name="app_api_search"),
    path("api/app/v1/search/suggest", app_api.suggest_view, name="app_api_suggest"),
    path(
        "api/app/v1/search/requestable",
        app_api.requestable_search_view,
        name="app_api_search_requestable",
    ),
    path("api/app/v1/mood", app_api.mood_view, name="app_api_mood"),
    path(
        "api/app/v1/catalog/visible",
        app_api.visible_view,
        name="app_api_visible",
    ),
    path(
        "api/app/v1/catalog/<str:media_type>",
        app_api.catalog_view,
        name="app_api_catalog",
    ),
    path(
        "api/app/v1/catalog/<str:media_type>/genres",
        app_api.genres_view,
        name="app_api_genres",
    ),
    path(
        "api/app/v1/people/<str:person_id>",
        app_api.person_view,
        name="app_api_person",
    ),
    path(
        "api/app/v1/people/<str:person_id>/follow",
        app_api.follow_view,
        name="app_api_follow",
    ),
    path(
        "api/app/v1/admin/rebuild",
        app_api.admin_rebuild_view,
        name="app_api_admin_rebuild",
    ),
    path(
        "api/app/v1/admin/status",
        app_api.admin_status_view,
        name="app_api_admin_status",
    ),
]

# The apps' wave 4 extras (integrations.app_extras), kept in a module of their own
from integrations import app_extras  # noqa: E402

urlpatterns += app_extras.urlpatterns
