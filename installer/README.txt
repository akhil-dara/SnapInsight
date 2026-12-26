SnapInsight
===========

Forensic analysis of Snapchat data acquired from Android phones. Point it at the
extraction (the com.snapchat.android folder, a folder that contains it, or a
zip / tar archive of the phone) and it builds a case you can browse: chats with
who opened, saved and replayed each snap, deleted messages rebuilt from the
databases, media, people, calls, Memories, the My Eyes Only vault, places,
stories and a full timeline. Every item shows where on the phone it came
from. The evidence is only ever read, and the program never uses the network
unless you start an optional download from Snapchat's servers yourself.

First five minutes
------------------

1. Start SnapInsight and choose "New case" (Ctrl+N).
2. Pick the evidence folder or archive, and an empty folder for the case.
   Click "Create case". The Snapchat files are hashed before anything is
   read; hashing a whole archive as well is your choice (a checkbox).
3. Browse with the sections on the left (Ctrl+B folds them). Press Ctrl+K to
   jump to a person, chat or table, and F1 for the list of keys.
4. Select any message or row and open its record to see the exact file, table,
   row or byte offset it came from.
5. Evidence and integrity (Ctrl+0) shows the hashes; Verify (Ctrl+Shift+V)
   re-hashes the evidence, compares it with intake and checks the custody
   log.

Command line
------------

snapinsight-cli.exe sits beside SnapInsight.exe:

  snapinsight-cli ingest <evidence> --case <case-folder>
  snapinsight-cli verify <case-folder>
  snapinsight-cli report <case-folder>
  snapinsight-cli vault <case-folder> --search
  snapinsight-cli --help

Where things are kept
---------------------

Each case is a folder you choose; it holds everything SnapInsight derives.
The portable copy (the zip) keeps its own settings in portable.ini beside
SnapInsight.exe and writes nothing to the registry or AppData. The installed
copy keeps its settings under your user profile. Uninstalling removes the
program only; your cases stay where you put them.

Documentation, source and new versions
--------------------------------------

https://github.com/akhil-dara/SnapInsight

Licence
-------

SnapInsight is free software under the GNU Affero General Public License,
version 3. It comes without any warranty. The full text is in LICENSE.txt.
The components it is built on, and their licences, are in
THIRD-PARTY-LICENSES.txt. SnapInsight is an independent tool and is not
affiliated with Snap Inc.
