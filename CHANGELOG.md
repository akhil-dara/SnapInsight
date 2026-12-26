# Changelog

## 1.3.1

**My Eyes Only**
- New page and `vault` command. The vault record is found in its table, in earlier copies and in released space.
- A four-digit passcode is found on your own computer in seconds. A passcode you were given can be checked, a list of candidates tried, and the stored hash saved for password-recovery software.
- Each item's key is unwrapped with the master key and compared with the copy the app kept. Vault items and all Memories can be fetched from the servers and decrypted.
- Keys, tokens and the vault hash are masked everywhere, are no longer copied into recovered-row lists, and never appear as raw bytes.
- The custody log and the report say that a passcode was found, never the passcode, nor where among the candidates or how fast it was found.
- The written report has a Memories and My Eyes Only section.

**Accuracy**
- Snaps show their timer (1 to 10 seconds) or their no-limit mark; videos show their length and whether they repeat. The HTML export says the same.
- The built-in heart reaction is shown as a heart. The account holder's own story posts are listed with their time and views, and are on the timeline.
- Cached Memories files are tied to their records. Memories show favourites, their stored viewing time and their server copies.
- Fixed: stories were not read from Snapchat 13.0 databases.
- Fixed: a deleted message could be listed twice, once for each state of its row. It is one message now, with every copy named.
- Every import now compares its decoding with the columns Snapchat's own code filled, message by message. The counts and any difference are in *Evidence & integrity* and in the report.
- New: `tools/verify_decoding.py` checks a case with SQLite and Google's protobuf library, without any SnapInsight code.
- Fixed: a few snap captions were missing, such as "hi" or text with joined emoji. `refresh <case>` adds them to existing cases.
- Fixed: in zones with daylight saving, exports, the calendar and date filters used one offset for the whole year.
- Fixed: date filters in Memories and Stories, sorting in People, and rare gaps in the Timeline.
- Records and *Trace* show the stored number behind every time.

**Validation**
- Checked against Joshua Hickman's public Android 14 image and its documented record, and on real data with the account's official exports. The results are in the README.

**Media download**
- Bulk downloads no longer go silent. They wait out a lost connection, retry, and always show progress and how they ended.
- Memories and My Eyes Only items are fetched from their own pages and counted there, apart from message media.

**Clarity**
- Recovered rows are grouped by what they hold: account data first, then app state and downloaded content.
- People lists the friends someone added. Snapchat's own two accounts and the accounts it merely suggested have their own tabs.
- The interface check now applies WCAG 2.2 rules for contrast, target size and visible focus.

**Speed**
- Imports are faster where the phone holds a large Discover cache: the public reference image imports in 20 s, down from 56 s. Tables of content the app merely downloaded are searched for deleted rows only with `--deep`.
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
