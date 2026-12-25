# Changelog

## 1.3.1

**Accuracy**
- Every import now compares its decoding with the columns Snapchat's own code filled, message by message. The counts and any difference are in *Evidence & integrity* and in the report.
- New: `tools/verify_decoding.py` checks a case with SQLite and Google's protobuf library, without any SnapInsight code.
- Fixed: a few snap captions were missing, such as "hi" or text with joined emoji. `refresh <case>` adds them to existing cases.
- Fixed: in zones with daylight saving, exports, the calendar and date filters used one offset for the whole year.
- Fixed: date filters in Memories and Stories, sorting in People, and rare gaps in the Timeline.
- Records and *Trace* show the stored number behind every time.

**Media download**
- Bulk downloads no longer go silent. They wait out a lost connection, retry, and always show progress and how they ended.

**Speed**
- Pages, long chats, search and scrolling no longer freeze the window. Back returns to the place you left.
- PDFs hold the whole page, laid out for A4. Layout fixes on Links and the calendar.

## 1.3.0

First public release.

- Desktop application and command line for Snapchat data acquired from Android phones, as a folder or a zip / tar archive.
- Chats with who opened, saved and replayed each snap and when; replies, reactions, shared items and links.
- Deleted messages and records rebuilt from free space, journals and write-ahead logs, with page and byte offset.
- People, groups, calls, Memories, stories, media, Bitmoji and My AI, streaks, places with offline names, and a timeline.
- Every value traced to its file, table, row or byte offset; hashes, a custody log and `verify`.
- HTML report and export package. Optional, logged media download from Snapchat's servers.
- Installer and portable zip for Windows.
