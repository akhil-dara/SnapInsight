"""Write THIRD-PARTY-LICENSES.txt for a packaged build: the licence of every component the build ships.

    python tools/third_party_licenses.py <output-file>

Texts are read from the installed packages themselves (their dist-info licence files), from this Python, and from
the data notes in the repository, so the file always matches what was actually bundled.
"""
import importlib.metadata as md
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# what the Windows build bundles (see snapinsight.spec); optional ones are skipped when not installed
DISTRIBUTIONS = ["PySide6_Essentials", "PySide6_Addons", "PySide6", "shiboken6", "pillow", "cryptography", "cffi",
                 "pycparser", "bcrypt", "pyinstaller"]
NAMES = re.compile(r"(licen[cs]e|copying|notice|authors)[^/]*$", re.I)


def section(title, body):
    return f"{'=' * 78}\n{title}\n{'=' * 78}\n\n{body.strip()}\n\n"


def dist_text(name):
    try:
        d = md.distribution(name)
    except md.PackageNotFoundError:
        return None
    meta = d.metadata
    head = [f"{meta['Name']} {d.version}"]
    lic = meta.get("License-Expression") or (meta.get("License") or "").strip().splitlines()[0:1]
    if lic:
        head.append("Licence: " + (lic if isinstance(lic, str) else lic[0]))
    if meta.get("Home-page"):
        head.append("Home: " + meta["Home-page"])
    texts = []
    for f in d.files or []:
        if NAMES.search(str(f).replace("\\", "/")) and ".dist-info" in str(f):
            try:
                with open(f.locate(), encoding="utf-8", errors="replace") as fh:
                    texts.append(f"--- {f.name} ---\n" + fh.read())
            except (OSError, UnicodeDecodeError):
                pass
    if name == "pyinstaller":
        head.append("Only the PyInstaller bootloader is part of the build; its licence permits that (see the exception below).")
    return section(" · ".join(head[:1]), "\n".join(head[1:]) + "\n\n" + ("\n\n".join(texts) or "(no licence file shipped in the package)"))


def main(out):
    parts = ["SnapInsight bundles the components below. Each keeps its own licence.\n"
             "SnapInsight itself is licensed under the GNU Affero General Public License v3.0 (LICENSE.txt).\n"
             "Qt and PySide6 are used under the GNU Lesser General Public License v3; they are separate files in this\n"
             "folder (_internal), so they can be replaced with other compatible builds.\n\n"]
    py_lic = os.path.join(sys.base_prefix, "LICENSE.txt")
    if os.path.isfile(py_lic):
        with open(py_lic, encoding="utf-8", errors="replace") as fh:
            parts.append(section(f"Python {sys.version.split()[0]}", fh.read()))
    for name in DISTRIBUTIONS:
        t = dist_text(name)
        if t:
            parts.append(t)
    lgpl = os.path.join(ROOT, "licenses", "LGPL-3.0-only.txt")      # PySide6 wheels ship only the commercial notice
    with open(lgpl, encoding="utf-8") as fh:
        parts.append(section("Qt 6 and PySide6: GNU Lesser General Public License v3 (with the GNU GPL v3 it builds on)",
                             "Qt WebEngine also contains Chromium; its component licences are listed at\n"
                             "https://doc.qt.io/qt-6/qtwebengine-licensing.html\n\n" + fh.read()))
    geo = os.path.join(ROOT, "snapinsight", "data", "GEONAMES.md")
    if os.path.isfile(geo):
        with open(geo, encoding="utf-8") as fh:
            parts.append(section("GeoNames place names (snapinsight/data/places_geonames.tsv.gz)", fh.read()))
    with open(out, "w", encoding="utf-8", newline="\r\n") as fh:
        fh.write("".join(parts))
    print(f"wrote {out} ({os.path.getsize(out):,} bytes, {len(parts) - 1} components)")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "build", "THIRD-PARTY-LICENSES.txt"))
