"""Checks the decoding against Snapchat itself, on the evidence of the case.

Snapchat keeps each message as one encoded block and, beside it, columns that its own code filled from that block; what
most of them mean stands in comments in the table's definition, which is part of every copy of the database.  So every
live message carries Snapchat's own answer to questions SnapInsight answers by decoding the block: who sent it, what
kind it is, whether it is saved, who has seen it.  The same holds for calls, and for cached files, whose content shows
whether a photo or a video was sent.

The parsers hand every record to these comparisons.  The case keeps, for each question, how many records were compared,
how many agree, and which ones do not.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, NamedTuple, Optional

NAMED = 50                      # differing records listed per check


class Check(NamedTuple):
    id: str
    what: str                   # the question, as an examiner would put it
    column: str                 # where Snapchat's answer is
    field: str                  # where SnapInsight reads its own
    ours: Callable              # (decoded, owner) -> value
    theirs: Callable = lambda v: v
    shown_from_column: bool = False     # the block may lack the value; the tool then shows the column's


def column_notes(con, table: str) -> Dict[str, str]:
    """What the app's developers wrote beside each column in the definition of the table."""
    got = con.execute("select sql from sqlite_master where type='table' and name=?", (table,)).fetchone()
    notes: Dict[str, str] = {}
    for line in str(got[0] if got else "").splitlines():
        m = re.match(r"\s*([A-Za-z_]\w*)\s.*?--\s*(\S.*)$", line)
        if m:
            notes.setdefault(m[1], m[2].strip()[:240])
    return notes


class Comparison:
    id = title = table = ""
    CHECKS: tuple = ()
    NOTES: Dict[str, str] = {}

    def __init__(self, con=None):
        self.notes = column_notes(con, self.table) if con is not None else self.NOTES
        self.records = 0
        self.seen: Dict[str, Dict[str, Any]] = {}

    def add(self, row: Dict, decoded: Dict, owner: Optional[str], source: str):
        self.records += 1
        for c in self.CHECKS:
            if c.column in row:
                ours = c.ours(decoded, owner)
                if ours is not Ellipsis:                     # Ellipsis: the question does not apply to this record
                    self.count(c, ours, c.theirs(row[c.column]), source)

    def count(self, c: Check, ours, theirs, source: str):
        if ours is None and theirs is None:
            return                                           # nothing to compare; not an agreement
        s = self.seen.setdefault(c.id, {"agree": 0, "differ": 0, "only_column": 0, "rows": []})
        if ours is None and c.shown_from_column:
            s["only_column"] += 1
        elif ours == theirs:
            s["agree"] += 1
        else:
            s["differ"] += 1
            if len(s["rows"]) < NAMED:
                s["rows"].append(source)

    def sentence(self) -> str:
        """For the parser log."""
        n, d = (sum(s[k] for s in self.seen.values()) for k in ("agree", "differ"))
        return (f"{self.id}: decoding checked against Snapchat's own records: {n + d:,} comparisons, "
                + ("all agree" if not d else f"{d:,} differ (Evidence & integrity lists them)"))

    def result(self) -> Dict:
        return {"id": self.id, "title": self.title, "table": self.table, "records": self.records,
                "checks": [{"id": c.id, "what": c.what, "column": c.column, "field": c.field, "meaning": self.notes.get(c.column, ""),
                            **self.seen[c.id]} for c in self.CHECKS if c.id in self.seen]}


def _in(name: str) -> Callable:
    return lambda d, owner: owner in d["lists"].get(name, [])


class Messages(Comparison):
    id, title, table = "messages", "Messages", "conversation_message"
    CHECKS = (
        Check("sender", "Who sent it", "sender_id", "2.1", lambda d, o: d["sender_pb"]),
        Check("type", "What kind of message it is", "content_type", "4.2", lambda d, o: d["ct_proto"]),
        Check("created", "When it was sent", "creation_timestamp", "6.1", lambda d, o: d["created_pb"]),
        Check("read", "When it was first read", "read_timestamp", "6.2", lambda d, o: d["read_pb"] or None, lambda v: v or None, True),
        Check("opened", "Whether a snap was opened by anyone", "read_timestamp", "6.4",
              lambda d, o: bool(d["lists"].get("seen_by")) if d["ct_proto"] == 0 else ..., bool),
        Check("seen", "Whether the owner has seen it", "is_viewed_by_user", "6.4", _in("seen_by"), bool),
        Check("saved", "Whether it is saved in the chat", "is_saved", "6.6", lambda d, o: bool(d["lists"].get("saved_by")), bool),
        Check("released", "How many people it was released by", "released_by_count", "6.5", lambda d, o: len(d["lists"].get("released_by", []))),
        Check("released_own", "Whether the owner released it", "is_released_by_user", "6.5", _in("released_by"), bool),
        Check("media", "How many media lists it carries", "remote_media_count", "4.5", lambda d, o: d["media_lists"]),
        Check("reply", "Which message it replies to", "quoted_server_message_id", "6.12.1", lambda d, o: d["quoted_pb"] or None, lambda v: v or None),
        Check("bundle", "Which recording it is a part of", "bundle_id", "6.19.1", lambda d, o: d["bundle_pb"], lambda v: v or None),
    )


class Calls(Comparison):
    id, title, table = "calls", "Calls", "CallLog"
    CHECKS = (
        Check("start", "When the call began", "startTime", "1", lambda d, o: d["start_ts"]),
        Check("call", "Which call it is", "callId", "3.1", lambda d, o: d["call_id"]),
        Check("conversation", "In which conversation", "conversationId", "7.1", lambda d, o: d["conv_id"]),
    )


KIND_OF_FILE = {"jpeg": "photo", "png": "photo", "webp": "photo", "heic": "photo", "mp4": "video", "webm": "video"}


class Files(Comparison):
    """A message says what its media is; the cached file, linked through Snapchat's own cache index, shows it."""
    id, title, table = "files", "Cached media files", ""
    NOTES = {"file_type": "what the cached file holds"}
    CHECKS = (Check("kind", "Whether it is a photo or a video", "file_type", "4.5[].8",
                    lambda d, o: {"photo": "photo", "video": "video", "video_no_sound": "video"}.get(d["media_type"], ...),
                    lambda v: KIND_OF_FILE.get(v)),)


def results_of(get_meta: Callable[[str], Any]) -> List[Dict]:
    """The comparisons a case holds, messages first.  Empty for a case processed before they were made."""
    return [r for r in (get_meta(KEY + c.id) for c in (Messages, Calls, Files)) if r and r.get("checks")]


KEY = "decoding_check:"
