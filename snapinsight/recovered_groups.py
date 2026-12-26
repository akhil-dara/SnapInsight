"""What a recovered row is about.

The recovery stage reads every table of every SQLite database in the evidence.  On a phone, most of what it finds is
content the app downloaded to offer (publisher stories, Discover cards, lens lists, ads, map tiles) and the app's own
bookkeeping (caches, job queues, sync tokens, telemetry).  Those tables turn over constantly, so they dominate any
count of recovered rows while saying little about the person.  Every row is kept and counted; this module only decides
the order in which tables are listed, so the account holder's own data comes first.

The rules name a database by its file name and a table by its exact name.  A table without a rule follows its
database; a database without a rule is "other" and is listed straight after the account data, never out of sight.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

ACCOUNT, OTHER, APP, CATALOGUE = "account", "other", "app", "catalogue"
ORDER = (ACCOUNT, OTHER, APP, CATALOGUE)

GROUPS = {
    ACCOUNT: {"title": "Account data",
              "note": "People, conversations, Memories, stories, calls, notifications and what the account holder did "
                      "(what was watched, which map areas were opened)."},
    OTHER: {"title": "Not classified",
            "note": "Databases this version has no rule for. Listed here so that nothing is put out of sight."},
    APP: {"title": "App state",
          "note": "Settings, sync tokens, job queues, upload and cache bookkeeping, telemetry: what the app keeps for itself."},
    CATALOGUE: {"title": "Content catalogue",
                "note": "Content the app downloaded to offer: publisher stories, Discover cards, lens lists, ads. "
                        "It turns over constantly, so most recovered rows on a phone are of this kind. A row here shows what "
                        "the app fetched, not that anyone looked at it."},
}

# database file name -> (group of its tables, {table: group} for the tables that differ)
_DATABASES: Dict[str, Tuple[str, Dict[str, str]]] = {
    "arroyo.db": (ACCOUNT, {"update_conversation_message": APP}),
    "main.db": (ACCOUNT, {
        "BillboardStrings": CATALOGUE, "MusicRecommendationResponse": CATALOGUE, "PublicUserStory": CATALOGUE,
        "SmartLensCta": APP, "UploadAssetResult": APP, "UploadState": APP, "UploadLocation": APP, "LensPersistentStorage": APP,
        "FriendsNowPlayingCache": APP, "FeatureBadge": APP, "SnapToken": APP, "FriendSyncState": APP, "IncomingFriendSyncToken": APP,
        "FriendsFeedSharedSignals": APP}),
    "memories.db": (ACCOUNT, {"operations": APP, "snap_feed_item_ranking": APP, "memories_upload_sessions": APP,
                              "memories_snap_upload_status": APP, "save_operations": APP}),
    "memories": (APP, {}),                                   # the Memories job queue (Operation, Dependency)
    "client_notifications.db": (ACCOUNT, {}),
    "CallLog.db": (ACCOUNT, {"CallLogSyncToken": APP}),
    "turn_db": (ACCOUNT, {}),
    "sharable_attachments": (ACCOUNT, {}),
    "genai.aisnaps.db": (ACCOUNT, {}),
    "contactscache.identity.db": (ACCOUNT, {}),
    "send_to_suggestions.db": (APP, {}),
    "simple_db_helper.db": (CATALOGUE, {"PlaybackSnapView": ACCOUNT, "StoryInteractionSignals": ACCOUNT, "StoryPreference": ACCOUNT,
                                        "SimpleKeyValue": APP, "LastFullSync": APP}),
    "feature": (APP, {
        "SendToConversationTimestamps": ACCOUNT, "Charms": ACCOUNT, "CharmsOwnerMetadata": ACCOUNT, "AuraData": ACCOUNT,
        "MapBestFriend": ACCOUNT, "ShareLocationPreferences": ACCOUNT, "FriendBloopsDataStorage": ACCOUNT,
        "ViewedPublicProfiles": ACCOUNT, "SeenBusinessProfiles": ACCOUNT, "InProgressGamesSiphonStorage": ACCOUNT,
        "LensInteractionEventStorage": ACCOUNT, "LastSeenLensesStorage": ACCOUNT, "UnlocksStorage": ACCOUNT,
        "BusinessProfiles": CATALOGUE, "SmartCtaContent": CATALOGUE, "SmartCtaEvent": CATALOGUE, "CTAResponse": CATALOGUE,
        "ContextCardsResponse": CATALOGUE, "AdInventoryMetadata": CATALOGUE, "AdServeItemMetadata": CATALOGUE}),
    "creativetools.platform.db": (CATALOGUE, {}),
    "mbgl-offline.db": (ACCOUNT, {}),                        # map tiles are downloaded, and are fetched for the areas someone looked at
    "stickers.core.db": (CATALOGUE, {}),
    "app.db": (CATALOGUE, {}),
    "core.db": (APP, {}),
    "cache_controller.db": (APP, {}),
    "media_packages": (APP, {}),
    "journal.db": (APP, {}),
    "durable_job": (APP, {}),
    "androidx.work.workdb": (APP, {}),
    "rtus.db": (APP, {}),
    "upload": (APP, {}),
    "clientsearch.db": (APP, {}),
    "fidelius_database.db": (APP, {}),
}
# table names that mean the same in any database
_TABLE_PREFIXES: Sequence[Tuple[str, str]] = (("LensExplorer", CATALOGUE), ("fidelius_", APP), ("arroyo_message_encryption_key", APP))
_TABLES: Dict[str, str] = {"android_metadata": APP, "sqlite_sequence": APP, "DeltaForceSync": APP}


def group_of(db: str, table: str) -> str:
    """The group of ``table`` in the database at evidence path ``db``."""
    if table in _TABLES:
        return _TABLES[table]
    for prefix, group in _TABLE_PREFIXES:
        if table.startswith(prefix):
            return group
    rule = _DATABASES.get((db or "").replace("\\", "/").rsplit("/", 1)[-1])
    if rule is None:
        return OTHER
    return rule[1].get(table, rule[0])


def content_store(db: str) -> bool:
    """Whether the database is a store of downloaded content (its tables are content unless a rule says otherwise)."""
    rule = _DATABASES.get((db or "").replace("\\", "/").rsplit("/", 1)[-1])
    return bool(rule) and rule[0] == CATALOGUE


def catalogue_tables(db: str, tables: Sequence[str]) -> List[str]:
    """The tables of ``db`` that hold downloaded content."""
    return [t for t in tables if group_of(db, t) == CATALOGUE]


def arrange(summary: Sequence[Dict]) -> Tuple[List[Dict], List[Dict]]:
    """``summary`` rows (db, tbl, status, n) with their group, in reading order, and the totals of each group.

    Reading order: account data first; inside a group the table with most rows first.
    """
    per_table: Dict[Tuple[str, str], int] = {}
    for r in summary:
        per_table[(r["db"], r["tbl"])] = per_table.get((r["db"], r["tbl"]), 0) + (r["n"] or 0)
    rows = [dict(r, group=group_of(r["db"], r["tbl"])) for r in summary]
    rows.sort(key=lambda r: (ORDER.index(r["group"]), -per_table[(r["db"], r["tbl"])], r["db"], r["tbl"], r["status"]))
    totals: List[Dict] = []
    for g in ORDER:
        mine = [r for r in rows if r["group"] == g]
        if mine:
            totals.append({"id": g, "title": GROUPS[g]["title"], "note": GROUPS[g]["note"], "rows": sum(r["n"] or 0 for r in mine),
                           "tables": len({(r["db"], r["tbl"]) for r in mine})})
    return rows, totals


def account_rows(summary: Sequence[Dict]) -> Optional[int]:
    """How many recovered rows are account data."""
    return sum((r["n"] or 0) for r in summary if group_of(r["db"], r["tbl"]) == ACCOUNT)
