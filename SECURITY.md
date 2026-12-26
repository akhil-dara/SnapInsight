# Security

SnapInsight is used on evidence that may have been prepared by the person under investigation. It treats
every byte of that evidence as untrusted input, and it is built so that nothing in the evidence can change the
evidence, reach the network, or run code on the examiner's computer.

## Reporting a vulnerability

Please report it privately through GitHub: **Security › Report a vulnerability** on
[akhil-dara/SnapInsight](https://github.com/akhil-dara/SnapInsight/security). Include the version
(`snapinsight-cli --version`), what you ran, and if you can a small crafted file that shows the problem.
Please do not attach real evidence or anyone's personal data.

| Version | Supported |
|---|---|
| 1.3.x | yes |

## What the design protects

| Boundary | Threat | Control |
|---|---|---|
| **Evidence → tool** | Crafted databases, protobuf, archives or caches meant to hang the import, fill memory or the disk, or mislabel records | Every decoder has length and work limits (protobuf varints, nested messages, WAL headers, overflow chains, free-space scans, zlib output, journal counts, archive expansion and free space, download and bundle sizes). One malformed row or source is skipped and logged; it never discards the rest of a stage. A record whose live table cannot be read is marked *unknown*, never *deleted*. Thumbnails decode only JPEG, PNG, WebP and GIF (the formats Snapchat stores) below a pixel limit, so no other image decoder ever sees evidence |
| **Evidence → evidence** | Changing the exhibit while it is examined | The evidence is only read. Databases are queried from private temporary copies, which are removed even when setup fails. Symbolic links and junctions inside an evidence folder are not followed; links inside an archive are not extracted, and no member may leave the extraction folder |
| **Evidence → examiner's screen** | Script or HTML hidden in message text, file names or file contents | All views build text nodes, never HTML from evidence. The desktop view and the optional web server send a strict Content-Security-Policy; the desktop view refuses `data:` navigation. Evidence files are served with the type sniffed from their bytes, never as HTML or SVG |
| **Case → report recipients** | An exported package that runs code, or leaks the examiner's paths | Exported media is named by SHA-256 with an extension taken only from its sniffed type (anything else is `.bin`). The package records only folder *names*, never local paths. CSV cells cannot start a spreadsheet formula. KML descriptions are escaped |
| **Secrets in the evidence** | The vault's passcode hash and master key, media keys, session tokens and end-to-end keys spreading through a case file, a report or a screenshot | One rule (`snapinsight/sensitive.py`) decides what is a credential, for every stage and view. Such values are recorded with their size and not copied into recovered-row lists; they are masked in every table, record and report; the raw-bytes view is withheld for a page where one lies; a search cannot be used to test for a value. The My Eyes Only page keeps the vault record for its own work, shows it masked, gives out one value at a time to a request that carries the session secret, and writes every reveal, passcode search, check and hash export to the custody log, without the value. A recovered passcode never appears in a report or an export, and neither does the place among the candidates or the time at which it was found: the order of candidates is public, so either would give it away. |
| **Integrity of the case** | Rewriting the intake manifest or the custody log afterwards | The custody log is hash-chained and mirrored, entry by entry, to `custody-anchor.log` beside the case. `verify` re-hashes the evidence, re-derives the intake seal from the manifest and compares it with the seal the custody log recorded, and checks the chain against its anchor. Export packages and `verify` print the log's entry count and last hash so they can be noted outside the case |
| **Other local users and processes** | Reading the case through the optional local web server | The desktop app opens no port. `serve` binds to 127.0.0.1, answers only requests addressed to itself (no DNS rebinding), and requires a secret from its launch link on every request (an HttpOnly, SameSite=Strict cookie, or a header). Pages cannot be framed |
| **Network** | Accidental contact with Snapchat or anyone else | Nothing is sent unless the examiner starts *Download from Snapchat's servers*. That feature sends plain HTTPS GETs to `*.sc-cdn.net` only, with no account, cookie or token and no redirects, and writes every download to the custody log |
| **Build and release** | A substituted dependency or action stealing the release token | CI and releases install only exact, hash-checked versions (`requirements-lock.txt`, `pip --require-hashes`), every action is pinned to a commit, the default token is read-only, and only a separate publish job, which runs nothing from the repository, may write the release. The locked versions are checked against the OSV advisory database at each release; at 1.3.1 one is open, CVE-2026-137940 in Pillow's ImageMath, which has no fixed version yet and which SnapInsight does not use |

## Security review

Before 1.3.0 the whole code base went through a review by the project itself, not by an outside auditor. It found
42 issues: none critical or high, 6 medium (denial of service by crafted evidence, or the release pipeline) and
36 low. All are fixed, each with a regression test in `tests/test_hardening_*.py`. Outside reviews are welcome.

## Limits

* Someone who can write to the case folder can rewrite both the case database and its anchor file. To pin the
  custody log, note the entry count and last hash that `verify` prints (also in every export's
  `manifest.json`) in a record kept elsewhere.
* Server media recovery reveals the examiner's IP address to Snapchat's content servers. Use it only where you
  are authorised to.
* SnapInsight shows what the phone stored. It cannot tell who deleted a record or why.
* A case file holds the vault record (so that the passcode can be searched for and items decrypted) and, once
  found, the passcode. Treat a case like the evidence it was made from.
