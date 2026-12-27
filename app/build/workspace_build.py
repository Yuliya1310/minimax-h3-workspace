"""Refresh the workspace in place, or package a workspace build after testing."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile


BUILD = Path(__file__).resolve().parent
REPO = BUILD.parents[1]
WORK = BUILD / "work"
EXE = "MinimaxH3Workspace.exe"
LIVE = BUILD / "dist" / Path(EXE).stem
INSTALLER = "Minimax.H3.Workspace-Setup.exe"
MANIFEST = WORK / "local-workspace.json"
REQUIRED = {EXE, "_internal/ui/index.html", "_internal/bin/ffmpeg.exe", "_internal/graphsltx/first_last.json", "_internal/graphsltx/ingredients.json"}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def runtime_path(root, name):
    relative = Path(name)
    target = root / relative
    if (relative.anchor or ".." in relative.parts or not relative.parts
            or (name != EXE and relative.parts[0] != "_internal")
            or target.resolve() != target):
        raise ValueError(f"Invalid application path: {name}")
    return target


def local():
    with tempfile.TemporaryDirectory(prefix="workspace-local-", dir=WORK) as temp:
        stage = Path(temp)
        env = {**os.environ, "H3STUDIO_EXE_ONLY": "0"}
        subprocess.run([sys.executable, "-m", "PyInstaller", str(BUILD / "h3studio.spec"),
                        "--noconfirm", "--distpath", str(stage / "dist"), "--workpath", str(stage / "work")],
                       env=env, cwd=REPO, check=True)
        payload = stage / "dist" / LIVE.name
        files = {
            path.relative_to(payload).as_posix(): sha256(path)
            for path in [payload / EXE, *sorted((payload / "_internal").rglob("*"))]
            if path.is_file()
        }
        if not REQUIRED <= files.keys():
            raise RuntimeError("Не хватает файлов приложения, интерфейса или FFmpeg.")
        changed = []
        try:
            for name, digest in files.items():
                source = runtime_path(payload, name)
                target = runtime_path(LIVE, name)
                backup = None
                if target.is_file():
                    if sha256(target) == digest:
                        continue
                    backup = stage / "previous" / name
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, backup)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, target)
                changed.append((target, backup))
                if os.name == "nt":
                    # Replacement files otherwise retain the temporary build folder's ACL,
                    # which can block the next update even when Workspace is closed.
                    subprocess.run(["icacls.exe", str(target), "/inheritance:e", "/Q"],
                                   check=True, capture_output=True)
            version = runpy.run_path(str(BUILD.parent / "version.py"))["APP_VERSION"]
            manifest = stage / MANIFEST.name
            manifest.write_text(json.dumps({"version": version, "files": files}, indent=2), encoding="utf-8")
            os.replace(manifest, MANIFEST)
        except BaseException:
            for target, backup in reversed(changed):
                if backup is None:
                    target.unlink()
                else:
                    os.replace(backup, target)
            raise
    print(f"Рабочая сборка {version} обновлена: {LIVE / EXE}")


def iscc_path():
    candidates = [
        shutil.which("ISCC.exe"),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6/ISCC.exe",
        REPO / "_test/tools/InnoSetup/ISCC.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    raise FileNotFoundError("Не найден ISCC.exe (Inno Setup 6).")


def installer(check_only):
    if not MANIFEST.is_file():
        raise RuntimeError("Сначала соберите рабочую версию командой local и проверьте её.")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    files = manifest["files"]
    if not REQUIRED <= files.keys():
        raise RuntimeError("В списке файлов рабочей сборки не хватает обязательных компонентов.")
    with tempfile.TemporaryDirectory(prefix="workspace-installer-", dir=WORK) as temp:
        stage = Path(temp)
        payload = stage / "payload"
        for name, digest in files.items():
            source = runtime_path(LIVE, name)
            verified = source
            if not check_only:
                verified = runtime_path(payload, name)
                verified.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, verified)
            if sha256(verified) != digest:
                raise RuntimeError(f"Рабочий файл изменился после сборки: {name}. Соберите и проверьте приложение снова.")
        version = manifest["version"]
        if check_only:
            print(f"Проверены файлы рабочей сборки {version}: {len(files)}.")
            return
        subprocess.run([str(iscc_path()), f"/dAppVersion={version}", f"/dAppDist={payload}",
                        f"/O{stage}", str(BUILD / "h3studio.iss")], cwd=REPO, check=True)
        output = BUILD / "output" / INSTALLER
        output.parent.mkdir(parents=True, exist_ok=True)
        os.replace(stage / INSTALLER, output)
    print(f"Установщик {version}: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("local", help="обновить рабочую сборку в app/build/dist")
    release = commands.add_parser("installer", help="собрать установщик из проверенной рабочей версии")
    release.add_argument("--check", action="store_true", help="только проверить файлы рабочей сборки")
    args = parser.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    try:
        if args.command == "local":
            local()
        else:
            installer(args.check)
    except PermissionError as exc:
        sys.exit(f"Нет доступа к файлу: {exc.filename}. Закройте Workspace, если он открыт, и повторите сборку.")
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
