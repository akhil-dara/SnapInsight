"""Streak history of a chat, and restores the evidence proves.

The chat holds two kinds of streak status line (arroyo message payload 4.4.8.21, field 1):
1 = the streak started, 2 = the streak ended (field 2 = its length in days). The app's own texts are
"YOU AND $0 STARTED A STREAK" and "YOUR $0-DAY STREAK ENDED" (strings.xml chat_status_streak_*);
only the second carries a number, as only event 2 does. No status line is written when a streak is
restored, so a restore is never stored as such. It shows in the numbers: a streak that ended at N
days and later ends again, or still runs, at a length a new streak could not have reached in the
time since, was restored. The app allows a restore only within 48 hours of the end
(strings.xml plus_streak_restore_page_empty_section_subtitle), which bounds when it happened.
"""
from typing import Dict, List, Optional, Sequence, Tuple

EVENT = {1: "Streak started", 2: "Streak ended"}
DAY_MS = 86_400_000
RESTORE_WINDOW_MS = 48 * 3_600_000
MARGIN_DAYS = 1.0          # day boundaries and the time a status line is posted blur the count by up to a day


def _longest_new(since_ms: int, until_ms: int) -> float:
    """The longest streak that could have started after since_ms and still be counted at until_ms."""
    return (until_ms - since_ms) / DAY_MS + 1


def restores(ended: Sequence[Tuple[int, int, object]], current: Optional[Tuple[int, int]]) -> List[Dict]:
    """ended: (time ms, length in days, message id) of each 'streak ended' line, oldest first.
    current: (length, as of ms) of the streak the chat list shows now, or None.
    Returns one record per restore the numbers prove."""
    out = []
    ended = [e for e in ended if e[1]]
    for i, (t, n, mid) in enumerate(ended):
        if i + 1 < len(ended):
            t2, n2, mid2 = ended[i + 1]
            later = (n2, t2, "ended again", [mid, mid2])
        elif current and current[0]:
            later = (current[0], current[1], "current streak", [mid])
        else:
            continue
        count, at, kind, ids = later
        reach = _longest_new(t, at)
        if count > reach + MARGIN_DAYS:
            out.append({"lost_count": n, "lost_at": t, "later_count": count, "later_at": at, "later_kind": kind,
                        "longest_new_streak": round(reach, 1), "restored_from": t, "restored_by": t + RESTORE_WINDOW_MS,
                        "message_ids": ids, "basis": "INFER",
                        "why": (f"The {n}-day streak ended, yet {'it ended again at' if kind == 'ended again' else 'the chat list now shows'} "
                                f"{count} days, while a new streak could have reached at most {int(reach)} days in that time. "
                                "Snapchat allows a restore only within 48 hours of the end, so it was restored in that window. "
                                "Who restored it is not stored.")})
    return out
