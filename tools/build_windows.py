"""Build the Windows release files, the same way locally and on GitHub Actions.

    python tools/build_windows.py                 portable zip, installer and SHA256SUMS.txt in dist/
    python tools/build_windows.py --no-installer  only the portable zip (Inno Setup not needed)

Needs PyInstaller (pip install pyinstaller); the installer needs Inno Setup 6 (iscc).
Output, for version X from snapinsight/__init__.py:
    dist/SnapInsight-X-windows-x64.zip   unzip anywhere and run SnapInsight.exe; it keeps its settings in its own
                                         folder (portable.ini) and leaves nothing in the registry or AppData
    dist/SnapInsight-X-setup.exe         installs for the current user, no administrator rights needed
    dist/SHA256SUMS.txt
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# SNAPINSIGHT_BUILD_DIR moves both folders elsewhere (for example out of a synced Documents folder)
_OUT = os.environ.get("SNAPINSIGHT_BUILD_DIR")
BUILD = os.path.join(_OUT, "build") if _OUT else os.path.join(ROOT, "build")
DIST = os.path.join(_OUT, "dist") if _OUT else os.path.join(ROOT, "dist")
APP_DIR = os.path.join(BUILD, "pyi-dist", "SnapInsight")


def version() -> str:
    with open(os.path.join(ROOT, "snapinsight", "__init__.py"), encoding="utf-8") as fh:
        return re.search(r'__version__ = "([^"]+)"', fh.read()).group(1)


def version_file(ver: str, path: str):
    nums = [int(x) for x in re.findall(r"\d+", ver)[:3]] + [0, 0, 0]
    t = tuple(nums[:3] + [0])
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'SnapInsight'),
      StringStruct('FileDescription', 'SnapInsight - Snapchat for Android forensic analysis'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', 'SnapInsight'),
      StringStruct('LegalCopyright', 'GNU AGPL v3.0'),
      StringStruct('OriginalFilename', 'SnapInsight.exe'),
      StringStruct('ProductName', 'SnapInsight'),
      StringStruct('ProductVersion', '{ver}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def run(cmd, **kw):
    print("> " + " ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT, **kw)


def find_iscc():
    found = shutil.which("iscc")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        p = os.path.join(base or "", "Inno Setup 6", "ISCC.exe")
        if os.path.isfile(p):
            return p
    return None


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for ch in iter(lambda: fh.read(8 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-installer", action="store_true", help="skip the Inno Setup installer")
    args = ap.parse_args()
    ver = version()
    os.makedirs(BUILD, exist_ok=True)
    os.makedirs(DIST, exist_ok=True)
    if not os.path.isfile(os.path.join(ROOT, "assets", "snapinsight.ico")):
        run([sys.executable, os.path.join("tools", "make_icon.py")])
    version_file(ver, os.path.join(BUILD, "version_info.txt"))
    lic = os.path.join(BUILD, "THIRD-PARTY-LICENSES.txt")
    run([sys.executable, os.path.join("tools", "third_party_licenses.py"), lic])

    os.environ["SNAPINSIGHT_VERSION_FILE"] = os.path.join(BUILD, "version_info.txt")
    run([sys.executable, "-m", "PyInstaller", "snapinsight.spec", "--noconfirm", "--clean",
         "--distpath", os.path.join(BUILD, "pyi-dist"), "--workpath", os.path.join(BUILD, "pyi-work")])
    shutil.copyfile(os.path.join(ROOT, "LICENSE"), os.path.join(APP_DIR, "LICENSE.txt"))
    shutil.copyfile(lic, os.path.join(APP_DIR, "THIRD-PARTY-LICENSES.txt"))
    shutil.copyfile(os.path.join(ROOT, "installer", "README.txt"), os.path.join(APP_DIR, "README.txt"))

    # smoke test: the command-line program starts and knows its version
    out = subprocess.run([os.path.join(APP_DIR, "snapinsight-cli.exe"), "--version"], capture_output=True, text=True, timeout=120)
    if out.returncode != 0 or ver not in out.stdout:
        raise SystemExit(f"snapinsight-cli.exe --version failed: {out.returncode} {out.stdout!r} {out.stderr!r}")
    print("smoke test: " + out.stdout.strip())

    name = f"SnapInsight-{ver}-windows-x64"
    zpath = os.path.join(DIST, name + ".zip")
    if os.path.exists(zpath):
        os.remove(zpath)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dp, dn, fn in os.walk(APP_DIR):
            dn.sort()
            for f in sorted(fn):
                full = os.path.join(dp, f)
                z.write(full, os.path.join(name, os.path.relpath(full, APP_DIR)))
        z.writestr(os.path.join(name, "portable.ini"),
                   "; SnapInsight keeps its settings here while this file exists (portable copy).\r\n")
    print(f"wrote {zpath} ({os.path.getsize(zpath) / 1e6:,.0f} MB)")

    outputs = [zpath]
    if not args.no_installer:
        iscc = find_iscc()
        if not iscc:
            raise SystemExit("Inno Setup 6 (iscc) was not found; install it or pass --no-installer")
        run([iscc, f"/DAppVersion={ver}", f"/DSourceDir={APP_DIR}", f"/O{DIST}", os.path.join("installer", "snapinsight.iss")])
        outputs.append(os.path.join(DIST, f"SnapInsight-{ver}-setup.exe"))

    with open(os.path.join(DIST, "SHA256SUMS.txt"), "w", encoding="utf-8", newline="\n") as fh:
        for p in outputs:
            fh.write(f"{sha256(p)}  {os.path.basename(p)}\n")
    for p in outputs + [os.path.join(DIST, "SHA256SUMS.txt")]:
        print(f"  {os.path.basename(p)}  {os.path.getsize(p) / 1e6:,.1f} MB")


if __name__ == "__main__":
    main()
