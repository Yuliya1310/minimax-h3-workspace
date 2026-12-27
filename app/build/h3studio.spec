# Update the in-place workspace with: python app/build/workspace_build.py local
from pathlib import Path
import os
import re
from PyInstaller.config import CONF

APP = Path(SPECPATH).parent
workspace = APP / "build" / "dist" / "MinimaxH3Workspace"
destination = Path(CONF["distpath"]) / workspace.name
if destination.resolve() == workspace.resolve() and workspace.exists():
    raise SystemExit("Refusing to let PyInstaller replace the existing Workspace. Run app/build/workspace_build.py local.")

# version metadata inside the exe: unsigned builds with no resource at all get flagged by AVs far more often
_ver = re.search(r'APP_VERSION\s*=\s*"(\d+\.\d+(?:\.\d+){0,2})"', (APP / "version.py").read_text(encoding="utf-8"))
if not _ver:
    raise ValueError("APP_VERSION must have two to four numeric components")
_display_version = _ver.group(1)
_parts = tuple(int(x) for x in _display_version.split('.'))
_v = _parts + (0,) * (4 - len(_parts))
VI = APP / "build" / "file_version_info.txt"
VI.write_text(f'''# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(filevers={_v}, prodvers={_v}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', 'Minimax H3 Workspace'),
        StringStruct('FileDescription', 'Minimax H3 Workspace - video generation workspace'),
        StringStruct('FileVersion', '{_display_version}'),
        StringStruct('InternalName', 'MinimaxH3Workspace'),
        StringStruct('OriginalFilename', 'MinimaxH3Workspace.exe'),
        StringStruct('ProductName', 'Minimax H3 Workspace'),
        StringStruct('ProductVersion', '{_display_version}'),
        StringStruct('LegalCopyright', '© 2026 Yuliya Padina'),
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
''', encoding="utf-8")

a = Analysis(
    [str(APP / "main.py")],
    pathex=[str(APP)],
    datas=[(str(APP / "ui" / "index.html"), "ui"), (str(APP / "ui" / "previews"), "ui/previews"), (str(APP / "ui" / "vendor"), "ui/vendor"), (str(APP / "skills"), "skills"), (str(APP / "rh_workflows"), "rh_workflows"), (str(APP / "bin"), "bin"), (str(APP / "icon_nodes"), "icon_nodes"), (str(APP / "graphs3d"), "graphs3d"),
           (str(APP.parent / "Workflow" / "Fish-Audio-Drama-3" / "Fish Audio_drama3.json"),
            "Workflow/Fish-Audio-Drama-3"),
           (str(APP.parent / "Workflow" / "Fish-Audio-Drama-3" / "ГЕНЕРАЛЬНЫЙ_ПРОМПТ.md"),
            "Workflow/Fish-Audio-Drama-3")],
    hiddenimports=["webview.platforms.edgechromium", "webview.platforms.winforms", "clr", "certifi"],
    excludes=["tkinter", "matplotlib", "PIL", "pandas", "scipy", "IPython"],
)
a.datas += [("ui/accelerated.js", str(APP / "ui" / "accelerated.js"), "DATA"), ("ui/ltx.js", str(APP / "ui" / "ltx.js"), "DATA"), ("graphsltx/distilled.json", str(APP / "graphsltx" / "distilled.json"), "DATA"), ("graphsltx/first_last.json", str(APP / "graphsltx" / "first_last.json"), "DATA"), ("graphsltx/ingredients.json", str(APP / "graphsltx" / "ingredients.json"), "DATA")]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="MinimaxH3Workspace",
    icon=str(APP / "build" / "icon.ico"),
    version=str(VI),
    console=False,
)
if os.environ.get("H3STUDIO_EXE_ONLY") != "1":
    coll = COLLECT(exe, a.binaries, a.datas, name="MinimaxH3Workspace")
