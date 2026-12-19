"""Enumerations with provenance.

Every label carries *how we know it*, because Snapchat ships no schema and the
public tools disagree.  Basis codes used throughout the tool and its reports:

  APK   - read from the decompiled app (djinni-generated, unobfuscated class)
  DATA  - proven by correlation over the evidence (e.g. 8,265/8,265 rows agree
          with a column the schema documents), or unambiguous payload content
  PRIOR - published by earlier research/tools, not independently proven here
  INFER - our best interpretation; shown to the analyst as such
"""

APK_MSG = "com/snapchat/client/messaging"

# --- arroyo.db conversation_message.content_type --------------------------
# The stored integer is the *protobuf* ContentType (also at message_content
# field 4.2), NOT the ordinal of ContentType.java (which starts with UNKNOWN
# and stops at 31, while the data contains 35).  Each type writes a distinct
# payload slot inside field 4.4, which is what we use to prove the label.
CONTENT_TYPES = {
    0: ("SNAP", "Snap", "DATA", "payload 4.4.11 (snap) on 7,360/7,361 rows; media keys + CDN media id"),
    1: ("CHAT", "Chat", "DATA", "payload 4.4.2.1 = UTF-8 text on 700/700 rows"),
    2: ("EXTERNAL_MEDIA", "Media", "DATA", "payload 4.4.3 (camera-roll/external media list) or 4.4.7"),
    3: ("SHARE", "Share", "DATA", "payload 4.4.5 (shared story / profile / link)"),
    4: ("NOTE", "Voice note", "PRIOR", "payload 4.4.6; label from published research + enum order; not present in this evidence"),
    5: ("STICKER", "Sticker", "DATA", "payload 4.4.4 (sticker) or 4.4.14 (creative-tool item)"),
    6: ("STATUS", "Status event", "DATA", "payload 4.4.8 (status message: streak, retention change, ...)"),
    7: ("UNASSIGNED_7", "Unknown type 7", "INFER", "not present in this evidence; the numbering below leaves 7 unused"),
    8: ("LOCATION", "Location", "PRIOR", "published research; absent in this evidence"),
    9: ("STATUS_SAVE_TO_CAMERA_ROLL", "Saved-to-camera-roll notice", "DATA",
        "payload 4.4.8.7. The app's native library defines its status types in an order whose 8th entry is the retention "
        "change (slot 8, proven) and whose 7th is SaveToCameraRollStatusMessage; the payload names a user and typed item "
        "counts. Agrees with published research. One example in this evidence."),
    10: ("STATUS_CONVERSATION_CAPTURE_SCREENSHOT", "Screenshot notice", "DATA",
         "payload 4.4.8.1 = ScreenCaptureStatusMessage (first status type the native library defines) with type field 0, "
         "and the app's ScreenCaptureMessageType is Screenshot=0 / ScreenRecord=1. Agrees with published research. "
         "The notice covers screenshots of a chat, a call, a friendship profile, a group profile or a snap; which of "
         "these it was is not decoded."),
    11: ("STATUS_CONVERSATION_CAPTURE_RECORD", "Screen-recording notice", "PRIOR", "published research; follows from 10; absent in this evidence"),
    12: ("STATUS_CALL_MISSED_VIDEO?", "Missed video call (unverified)", "PRIOR", "published research"),
    13: ("STATUS_CALL_MISSED_AUDIO?", "Missed audio call (unverified)", "PRIOR", "published research"),
    16: ("LIVE_LOCATION_SHARE?", "Live location (unverified)", "PRIOR", "published research"),
    35: ("NOTIFICATION_CENTER_ITEM", "Team Snapchat notification", "DATA",
         "payload 4.4.25: category (e.g. MAPS_FRIEND_IN_TOWN), title, body, CTA deeplink"),
}

# Payload slot inside message_content field 4.4 -> kind.  Used as the primary
# classifier (robust across app versions) – content_type is shown alongside.
# Field 8 of a media reference (message_content 4.5[].1.8): numbered like the app's own enum
# com/snapchat/client/messaging/MediaReferenceType (APK); 9 is not in that enum and is proven on data:
# every cached video carrying 9 has no sound track.  name -> (label, basis)
MEDIA_REF_TYPE = {
    0: ("unassigned", "Media", "APK"), 1: ("overlay", "Overlay", "APK"), 2: ("image", "Photo", "APK"),
    3: ("video", "Video", "APK"), 4: ("asset_bundle", "Asset bundle", "APK"), 5: ("audio", "Audio", "APK"),
    6: ("animated_image", "GIF", "APK"), 7: ("font", "Font", "APK"), 8: ("web_view_content", "Web content", "APK"),
    9: ("video_no_sound", "Video, no sound", "DATA"),
}

PAYLOAD_SLOTS = {
    2: "text", 3: "media", 4: "sticker", 5: "share", 6: "voice_note", 7: "story_reply",
    8: "status", 11: "snap", 14: "creative_tool_item", 20: "map_reaction", 22: "ad",
    25: "notification_item",
}

# Status message slot inside 4.4.8 (StatusMessage oneof).  Type names exist in
# libclient.so (e.g. snapchat.messaging.StreakStatusMessage) but not their
# field numbers, so each mapping here is proven from content.
STATUS_SLOTS = {
    21: ("STREAK", "DATA", "21.1=2 + 21.2=count matches feed_entry.latest_expired_streak_count"),
    8: ("RETENTION_POLICY_CHANGE", "DATA", "carries ConversationRetentionPolicy durations (e.g. 86400s / 2678400s)"),
    1: ("SCREEN_CAPTURE", "DATA", "first status type in the native library (ScreenCaptureStatusMessage); stored with content "
                                  "type 10; three small integers, the first 0 = Screenshot in the app's ScreenCaptureMessageType"),
    5: ("MESSAGE_ERASE", "DATA", "fifth status type in the native library (MessageEraseStatusMessage; the app shows it as "
                                 "'<name> DELETED A CHAT'); names one user; occurs in one-to-one chats, where a participant "
                                 "change cannot happen"),
    6: ("GROUP_CHAT_CREATED", "DATA", "sixth status type in the native library (GroupChatCreatedStatusMessage); names one user "
                                      "followed by a list of users, and is message number 1 of its conversation"),
    7: ("SAVE_TO_CAMERA_ROLL", "DATA", "seventh status type in the native library (SaveToCameraRollStatusMessage); stored with "
                                       "content type 9; names a user and typed item counts"),
    14: ("CONVERSATION_START_NOTICE?", "INFER", "empty payload, always message number 1 of a one-to-one chat and sent by the "
                                                "other person; by the native order this is LiveLocationShareTerminated or "
                                                "InMyContacts, and only the second fits a first message"),
    24: ("STATUS_24?", "INFER", "one user and two small integers; by the native order LiveLocationGroupShare or Countdown"),
}
# Order in which libclient.so defines the status message types (their names are in the binary; their field
# numbers are not).  Positions 1 and 5-8 agree with the payload slot numbers seen in the evidence and slot 8
# is proven independently, but STREAK is 22nd here and slot 21 in the data, so the two are not identical
# beyond position 8: use this list as a candidate set, never as a lookup table.
NATIVE_STATUS_ORDER = [
    "ScreenCapture", "ParticipantChange", "Calling", "NameChange", "MessageErase", "GroupChatCreated", "SaveToCameraRoll",
    "ChangeConversationRetentionPolicy", "SnapPostOpenViewingPolicy", "GameClosed", "InviteLink",
    "GroupInviteStickerJoinTextPrompt", "CanvasCustomUpdate", "LiveLocationShareTerminated", "InMyContacts",
    "AcceptFamilyCenterInvite", "LeaveFamilyCenter", "DWebUpsell", "QuoteReplyShare", "UpdateChatWallpaper", "PlusGift",
    "Streak", "MerlinWelcome", "LiveLocationGroupShare", "Countdown", "RemixCapture", "StickerCutout", "FriendPlaceAlert",
    "BrandCollabIntro", "DelphiWelcome", "SponsoredWelcome", "Location", "KronosEvent", "Poll", "MusicLibrarySave",
]
# The app's own wording for capture notices (res/values/strings.xml): chat, call, friendship profile, group profile, snap.
CAPTURE_TARGETS = ["chat", "call", "friendship profile", "group profile", "snap"]
SCREEN_CAPTURE_TYPE = {0: "Screenshot", 1: "Screen recording"}     # com.snap.chat_status.ScreenCaptureMessageType

# Inside a snap payload (message_content 4.4.11).  Each path was established on this evidence:
SNAP_CAPTION_PATHS = [(5, 1, 2, 1), (5, 1, 4, 3, 2, 1), (13, 4, 1, 2, 12, 32, 3, 2, 1), (13, 4, 1, 3, 32, 3, 2, 1)]
SNAP_CAPTION_BASIS = ("DATA", "free text typed on the snap; where two of the paths are present they hold the same text "
                              "(463 of 466 snaps), and a sibling field names the caption font (Classic, Elegant, ...)")
SNAP_PLACE_PATHS = [(5, 1, 4, 3, 3, 1), (13, 4, 1, 2, 12, 32, 3, 3, 1), (13, 4, 1, 3, 32, 3, 3, 1)]
SNAP_PLACE_BASIS = ("DATA", "place sticker: an 18-byte place reference, an integer and the venue name as shown on the snap")
SNAP_LENS_PATHS = [(11, 1), (9, 1, 3, 1)]
SNAP_LENS_BASIS = ("DATA", "integer that is a lens ID in the device's own lens tables for about 70% of snaps that carry it "
                           "(the tables hold only lenses this device has seen); the name comes from those tables")
# Chat streak status lines (payload 4.4.8.21 field 1). The app's texts are "YOU AND $0 STARTED A STREAK" and
# "YOUR $0-DAY STREAK ENDED"; only event 2 carries a day count, as only the second text has one.
STREAK_EVENT = {1: "Streak started", 2: "Streak ended"}

# message_content field 6 (MessageMetadata).  Proven by 100% agreement with
# the derived columns documented in arroyo.db's own CREATE TABLE comments.
METADATA_LISTS = {
    4: ("seen_by", "DATA", "8265/8265 rows: owner in list <=> is_viewed_by_user"),
    5: ("released_by", "DATA", "8265/8265 rows: len == released_by_count and owner <=> is_released_by_user"),
    6: ("saved_by", "DATA", "8265/8265 rows: non-empty <=> is_saved"),
    10: ("user_list_6_10", "INFER", "unnamed user list: not proven to be screenshotted_by (or any other named list). It was only ever seen "
                                    "together with a replay record naming the same user(s), never alone, and on only some replayed snaps; "
                                    "the app's own logic treats a screenshot as a different list from a replay"),
}
# MessageMetadata.java (djinni, unobfuscated) names these per-message lists: seenBy, openedBy, savedBy,
# mentionedUserIds, screenShottedBy, screenRecordedBy, reactions, replayedByUsers (ReplayMetadata = user + count).
# Only their names are in the app; the protobuf field numbers are not, so each number is tied to a name by data.
# Field 6.18 is the only repeated {user, integer} pair besides reactions, i.e. the shape of ReplayMetadata, and
# its user always also appears in seen_by (153/153 snaps of the reference dataset).
REPLAY_FIELD = 18
REPLAY_BASIS = ("replayed_by", "INFER", "6.18 = repeated {user, count}: the shape of ReplayMetadata (APK); user is always in seen_by")
APK_METADATA_LISTS = ["seenBy", "openedBy", "savedBy", "mentionedUserIds", "screenShottedBy", "screenRecordedBy",
                      "reactions", "replayedByUsers"]

# APK enums (djinni, unobfuscated) ------------------------------------------
CONVERSATION_TYPE = {0: "One-on-one", 1: "Group"}                       # ConversationType.java (feed_entry.conversation_type)
MESSAGE_RELEASE_POLICY = ["HIGH_WATER_MARK", "PER_MESSAGE", "SNAP", "UNKNOWN",
                          "HIGH_WATER_MARK_REQUESTED_MESSAGE", "INFINITE"]  # MessageReleasePolicy.java
SAVE_POLICY = ["PROHIBITED", "LIFETIME", "VIEW_SESSION", "BUNDLED_VIEW_SESSION"]  # SavePolicy.java
SNAP_DOWNLOAD_STATUS = {0: "Initiated", 1: "Succeeded", 2: "Failed"}       # SnapDownloadStatus.java
RETENTION_MODE = ["Delete immediately after viewing", "Delete 24 hours after viewing", "Keep (infinite)",
                  "7 days", "31 days", "14 days read or unread"]            # ConversationRetentionMode.java
FEED_TYPE = ["Friends", "Community groups", "Public groups", "Notification center", "Creator tips"]  # FeedType.java
SOURCE_PAGE = ["Feed", "Send-to", "Group", "Quick chat", "Maps", "Group invite sticker",
               "Group invite link", "One-on-one", "Context", "Communities", "New chat"]  # SourcePage.java
QUOTED_STATUS = ["Unknown", "Available", "Deleted", "Joined after original", "Unavailable",
                 "Story media deleted by poster", "Hidden"]                # QuotedMessageContentStatus.java
REACTION_INTENTION = {1: "Love / heart (intention 1)", 2: "Custom emoji (intention 2)", 3: "Intention 3"}  # INFER
MEDIA_TYPE = {0: "Unknown", 1: "Image", 2: "Video", 3: "GIF"}             # MediaType.java
FRIEND_LINK_DJINNI = ["UNKNOWN", "MUTUAL_FRIEND", "FOLLOWER", "PENDING", "BLOCKED", "INCOMING", "DELETED"]  # FriendLink.java (djinni order)
MESSAGE_ENCRYPTION = ["NONE", "EEL", "KRAKEN", "FIDELIUS", "CLEARTEXTKEY", "UNEXPECTED"]  # MessageEncryption.java


def content_type_label(ct):
    if ct in CONTENT_TYPES:
        code, label, basis, why = CONTENT_TYPES[ct]
        return code, label, basis, why
    return (f"TYPE_{ct}", f"Type {ct}", "INFER", "not mapped")


def enum_name(table, i, default=None):
    try:
        if isinstance(table, dict):
            return table.get(i, default if default is not None else f"#{i}")
        return table[i]
    except (IndexError, TypeError):
        return default if default is not None else f"#{i}"
