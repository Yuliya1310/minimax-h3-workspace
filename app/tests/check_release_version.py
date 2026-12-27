"""Offline checks for the two-component release version and EXE version resource."""
import asyncio
import re
import sys
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).parents[1]
sys.path.insert(0, str(APP))
import updater
from version import APP_VERSION


class Response:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def json(self):
        return {"tag_name": "v3.0", "html_url": "https://github.com/Yuliya1310/minimax-h3-workspace/releases/tag/v3.0",
                "assets": [{"name": updater.ASSET, "browser_download_url": updater.DOWNLOAD_PREFIX + "v3.0/" + updater.ASSET}]}


class Session:
    def get(self, *args, **kwargs):
        return Response()


assert APP_VERSION == "3.0"
assert updater.parse("v3.0") > updater.parse("2.9")
assert updater.parse("3.0") == updater.parse("3.0.0")
with patch.object(updater, "APP_VERSION", "2.9"), patch.object(updater, "is_workspace_build", return_value=False):
    info = asyncio.run(updater.check(Session()))
    assert info["available"] and info["version"] == "3.0", info
spec = (APP / "build/h3studio.spec").read_text(encoding="utf-8")
source = spec[spec.index("_ver ="):spec.index("a = Analysis(")]
namespace = {"APP": APP, "re": re}
# Inspect resource construction without writing the generated file or building the app.
source = source[:source.index("VI.write_text(")]
exec(source, namespace)
assert namespace["_v"] == (3, 0, 0, 0)
assert namespace["_display_version"] == "3.0"
assert '#define AppVersion "3.0"' in (APP / "build/h3studio.iss").read_text(encoding="utf-8")
print("PASS: app/installer version 3.0; EXE display version 3.0; Windows numeric resource 3.0.0.0; updater recognizes v3.0 and displays 3.0.")
