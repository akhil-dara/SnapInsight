# snapinsight.spec - Windows build of SnapInsight (PyInstaller 6, one folder).
# Build with:  python tools/build_windows.py
# (it renders the icon, writes the version and licence files, runs this spec, then makes the zip and the installer)
#
# One analysis, two programs sharing one _internal folder:
#   SnapInsight.exe      the desktop application (no console window)
#   snapinsight-cli.exe  the command line: ingest, verify, report, export ... (the app runs it for imports and Verify)
import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(SPECPATH)  # noqa: F821 (defined by PyInstaller)
ICON = os.path.join(ROOT, "assets", "snapinsight.ico")
VERSION_FILE = os.environ.get("SNAPINSIGHT_VERSION_FILE") or os.path.join(ROOT, "build", "version_info.txt")

# the page (HTML, CSS, JS, icon) and the offline place list travel inside the package folder
datas = collect_data_files("snapinsight", excludes=["**/__pycache__/**"])

hidden = collect_submodules("snapinsight") + [
    "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineCore", "PySide6.QtWebChannel", "PySide6.QtNetwork",
    "PySide6.QtPrintSupport", "PySide6.QtSvg", "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
    "bcrypt",       # the fast engine of the My Eyes Only passcode search (imported only when a search runs)
]

# Python bindings the application never imports (Qt's own DLLs that WebEngine needs are still collected)
excludes = [
    "tkinter", "PyQt5", "PyQt6", "PySide2",
    "PySide6.Qt3DAnimation", "PySide6.Qt3DCore", "PySide6.Qt3DExtras", "PySide6.Qt3DInput", "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender", "PySide6.QtBluetooth", "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtGraphs",
    "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtNfc", "PySide6.QtRemoteObjects", "PySide6.QtScxml",
    "PySide6.QtSensors", "PySide6.QtSerialBus", "PySide6.QtSerialPort", "PySide6.QtSpatialAudio", "PySide6.QtSql",
    "PySide6.QtStateMachine", "PySide6.QtTextToSpeech", "PySide6.QtWebSockets", "PySide6.QtTest", "PySide6.QtUiTools",
    "PySide6.QtHttpServer", "PySide6.QtLocation",
]

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "snapinsight.py")],
    pathex=[ROOT],
    datas=datas,
    hiddenimports=hidden,
    excludes=excludes,
    noarchive=False,
)
# Leave out what a widget window never loads: QML modules (Qt Quick), Chromium's developer tools, the resource
# files of debug builds, and the
# translations of Qt and Chromium (the app is in English; Chromium falls back to its en-US pack, which stays).
def _keep(entry):
    dest = entry[0].replace("\\", "/")
    if dest.startswith("PySide6/qml/") or "devtools_resources" in dest or (dest.startswith("PySide6/resources/") and ".debug." in dest):
        return False
    if dest.startswith("PySide6/translations/"):
        return dest == "PySide6/translations/qtwebengine_locales/en-US.pak"
    return True


a.datas = [x for x in a.datas if _keep(x)]
a.binaries = [x for x in a.binaries if _keep(x)]

pyz = PYZ(a.pure)  # noqa: F821

common = dict(debug=False, bootloader_ignore_signals=False, strip=False, upx=False, icon=ICON,
              version=VERSION_FILE if os.path.isfile(VERSION_FILE) else None, exclude_binaries=True)
gui = EXE(pyz, a.scripts, [], name="SnapInsight", console=False, **common)  # noqa: F821
cli = EXE(pyz, a.scripts, [], name="snapinsight-cli", console=True, **common)  # noqa: F821
coll = COLLECT(gui, cli, a.binaries, a.datas, strip=False, upx=False, name="SnapInsight")  # noqa: F821
