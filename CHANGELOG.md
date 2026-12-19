# Changelog

Each release's notes are its section below, word for word.

## 1.3.0

First public release.

- Desktop application for Snapchat data acquired from Android phones: a folder, or a zip / tar archive of the phone.
- Chats as the phone stored them, with who opened, saved and replayed each snap and when; replies, reactions, story
  replies, shared items and links.
- Deleted messages and records rebuilt from free space, journals and write-ahead logs, each with its page and byte
  offset; recovered messages verified byte for byte.
- People, groups, calls, Memories, stories, media (with who each item was shared with), Bitmoji and My AI, streaks
  including restores, places with offline place names and KML / GeoJSON / CSV export, Snap Map sharing settings,
  and a full timeline.
- Every value traces to its file, table, row or byte offset. The evidence is only read; it is hashed at intake and
  can be verified at any time. Hashing a whole archive as well is the examiner's choice; it then runs once per case,
  alongside the analysis.
- What each media item is (photo, video, video without sound, voice note), from the app's own media-type list;
  voice notes as their own message type; a snap linked to the Memory it was also saved as, by identical capture time.
- Pinned, cleared, muted and locked chats, including earlier settings kept in older copies of a chat's record.
- Memories with local time, place names and the chats each was sent to; time away from home; the phone model,
  Android and Snapchat versions recorded with each Memory.
- "No open recorded" instead of "not opened" for snaps the owner sent: the phone cannot prove the recipient never
  opened them.
- HTML report and export package with hashes, a time-zone statement and the custody log.
- Optional media download from Snapchat's servers: plain requests only, nothing about the account is sent, and
  every download is logged.
- Portable zip (keeps its settings in its own folder) and installer for Windows; a command line
  (snapinsight-cli) for imports, verification and reports.
- Built to be safe on evidence that someone may have prepared: every decoder has size and work limits, one bad
  record is skipped instead of stopping an import, archive extraction stops before the disk fills, and nothing
  in the evidence can run as a page or change a query. A full security review found 42 issues, none critical
  or high; all are fixed and covered by tests (see SECURITY.md).
- Verify also rebuilds the intake seal and checks the custody log, which is mirrored to an anchor file beside
  the case; export packages record the log's state and name folders, never local paths.
- The optional local web server needs the secret from its own launch link on every request.
- Releases are built only from exact, hash-checked dependency versions, with pinned build actions. Pillow 13.0 and
  cryptography 51.0, with no open advisories; thumbnails decode only the image formats Snapchat stores.
