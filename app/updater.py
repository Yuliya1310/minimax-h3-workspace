"""Updates from GitHub Releases: look for a newer release, download its installer, check it, run it.

The release must carry one file named Minimax.H3.Workspace-Setup.exe (GitHub shows its sha256 next to it).
"""

import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import aiohttp

from version import APP_VERSION

REPO = "Yuliya1310/minimax-h3-workspace"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
ASSET = "Minimax.H3.Workspace-Setup.exe"
HEADERS = {"User-Agent": "Minimax-H3-Workspace", "Accept": "application/vnd.github+json"}


def parse(v):
    """'v1.2.3' -> (1, 2, 3); anything unreadable -> None."""
    m = re.match(r"^v?(\d+)\.(\d+)(?:\.(\d+))?", str(v or "").strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


async def check(session):
    """{"available": bool, "current", "version", "url", "asset", "size", "sha256"}; never raises (no internet is normal)."""
    out = {"available": False, "current": APP_VERSION}
    if is_workspace_build():
        return {**out, "workspace_build": True}
    rel = None
    try:
        async with session.get(API, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status == 200:
                rel = await r.json()
            elif r.status in (403, 429):
                # GitHub API rate limit: fall back to /releases/latest redirect (no API quota used)
                async with session.get(f"https://github.com/{REPO}/releases/latest", headers={"User-Agent": "Minimax-H3-Workspace"},
                                       allow_redirects=False, timeout=aiohttp.ClientTimeout(total=15)) as r2:
                    loc = r2.headers.get("Location", "")
                    m = re.search(r"/releases/tag/(v?[\d.]+)$", loc)
                    if m:
                        tag = m.group(1)
                        new, cur = parse(tag), parse(APP_VERSION)
                        if new and cur and new > cur:
                            out.update(available=True, version=".".join(map(str, new)),
                                       url=f"https://github.com/{REPO}/releases/tag/{tag}",
                                       asset=f"{DOWNLOAD_PREFIX}{tag}/{ASSET}", size=0, sha256="")
                        return out
                out["failed"] = f"GitHub ответил {r.status}"
                return out
            else:
                out["failed"] = f"GitHub ответил {r.status}"
                return out
    except Exception:
        out["failed"] = "GitHub не отвечает"
        return out
    new, cur = parse(rel.get("tag_name")), parse(APP_VERSION)
    asset = next((a for a in rel.get("assets", []) if a.get("name") == ASSET), None)
    if not new or not cur or not asset or rel.get("draft") or rel.get("prerelease"):
        return out
    url = asset.get("browser_download_url", "")
    if new > cur and url.startswith(DOWNLOAD_PREFIX):
        digest = str(asset.get("digest") or "")
        out.update(available=True, version=".".join(map(str, new)), url=rel.get("html_url", ""), asset=url,
                   size=int(asset.get("size") or 0), sha256=digest.split(":", 1)[1] if digest.startswith("sha256:") else "")
    return out


async def download(session, info, prog=None):
    """Save the installer to a temp folder and check it against the size and sha256 GitHub published. Returns its path.
    `prog`: a dict that gets {"done", "total"} bytes while the file comes (the page shows a bar from it)."""
    if not info.get("asset", "").startswith(DOWNLOAD_PREFIX):
        raise ValueError("Адрес обновления не с GitHub")
    folder = Path(tempfile.gettempdir()) / "h3studio_update"
    folder.mkdir(exist_ok=True)
    dest = folder / ASSET
    sha = hashlib.sha256()
    size = 0
    async with session.get(info["asset"], headers=HEADERS, timeout=aiohttp.ClientTimeout(total=900)) as r:
        if r.status != 200:
            raise ValueError(f"GitHub ответил {r.status}")
        with open(dest, "wb") as f:
            async for chunk in r.content.iter_chunked(1 << 20):
                f.write(chunk)
                sha.update(chunk)
                size += len(chunk)
                if prog is not None:
                    prog.update(done=size, total=int(info.get("size") or r.content_length or 0))
    if (info.get("size") and size != info["size"]) or (info.get("sha256") and sha.hexdigest() != info["sha256"]):
        dest.unlink(missing_ok=True)
        raise ValueError("Файл обновления скачался с ошибкой, попробуйте ещё раз")
    return dest


def run(installer):
    """Start the installer detached and quietly, but only after this app has exited (otherwise the running exe is locked
    and stays old while the other files are replaced). It replaces the files and opens the app again."""
    flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP (DETACHED_PROCESS would stop PowerShell from starting)
    inst = str(installer).replace("'", "''")
    ps = (f"Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2; "
          f"& '{inst}' /SILENT /SUPPRESSMSGBOXES /CLOSEAPPLICATIONS /NORESTART")
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                     creationflags=flags, close_fds=True)


def is_workspace_build():
    if not getattr(sys, "frozen", False):
        return False
    app_dir = Path(sys.executable).resolve().parent
    build_dir = app_dir.parent.parent
    return (app_dir.parent.name.lower() == "dist"
            and (build_dir / "h3studio.spec").is_file()
            and (build_dir.parent / "version.py").is_file())


OWN_BUILD = True   # the modified build (Ruf790): the author's installer would replace it and remove the own features


def can_update():
    return bool(getattr(sys, "frozen", False)) and not is_workspace_build() and not OWN_BUILD
