; Installer for SnapInsight (Inno Setup 6).
; Built by tools/build_windows.py, which passes the version and the folder PyInstaller produced:
;   iscc /DAppVersion=1.3.1 /DSourceDir=..\build\pyi-dist\SnapInsight installer\snapinsight.iss

#ifndef AppVersion
  #define AppVersion "1.3.1"
#endif
#ifndef SourceDir
  #define SourceDir "..\build\pyi-dist\SnapInsight"
#endif

[Setup]
AppId={{8C1D4E2A-6F3B-4A57-9D1E-2B7C5F0A9E64}
AppName=SnapInsight
AppVersion={#AppVersion}
AppVerName=SnapInsight {#AppVersion}
AppPublisher=SnapInsight
AppPublisherURL=https://github.com/akhil-dara/SnapInsight
AppSupportURL=https://github.com/akhil-dara/SnapInsight/issues
DefaultDirName={autopf}\SnapInsight
DefaultGroupName=SnapInsight
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
SetupIconFile=..\assets\snapinsight.ico
UninstallDisplayIcon={app}\SnapInsight.exe
UninstallDisplayName=SnapInsight {#AppVersion}
OutputDir=..\dist
OutputBaseFilename=SnapInsight-{#AppVersion}-setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Installs for the current user without administrator rights by default,
; and offers "all users" on the first page for whoever wants that.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Put a shortcut on the desktop"; Flags: unchecked

[InstallDelete]
; an upgrade replaces the bundled libraries rather than mixing two versions
Type: filesandordirs; Name: "{app}\_internal"

[Files]
; portable.ini is only for the zip: the installed copy keeps its settings in the usual places
Source: "{#SourceDir}\*"; DestDir: "{app}"; Excludes: "portable.ini"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\SnapInsight"; Filename: "{app}\SnapInsight.exe"
Name: "{autodesktop}\SnapInsight"; Filename: "{app}\SnapInsight.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\SnapInsight.exe"; Description: "Start SnapInsight"; Flags: nowait postinstall skipifsilent

; Cases live wherever the examiner created them, and settings under the user's own profile; both are
; left in place on uninstall: they belong to the examiner's work, not to the program.
