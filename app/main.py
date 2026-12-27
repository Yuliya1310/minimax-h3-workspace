"""Minimax H3 Workspace desktop entry point: runs the local server and shows it in its own window.

Falls back to the default browser if the WebView2 window cannot be created.
"""

import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

if getattr(sys, "frozen", False):
    # installed app: settings live in the install folder the user chose (see datadir.py), never in the Windows profile
    import datadir
    os.environ.setdefault("H3STUDIO_DATA", str(datadir.locate(Path(sys.executable).parent, os.environ.get("LOCALAPPDATA", "."))))

from aiohttp import web  # noqa: E402

import server  # noqa: E402


def window_placement(saved, screens):
    """Choose a monitor and fit the normal window bounds inside its usable desktop."""
    monitor = next((screen for screen in screens if screen["name"] == saved["monitor"]), None)
    if monitor is None:
        monitor = next((screen for screen in screens if screen["primary"]), screens[0])
    left, top, max_width, max_height = monitor["area"]
    dx, dy, width, height = saved["bounds"]
    width = min(max_width, max(1, width))
    height = min(max_height, max(1, height))
    if monitor["name"] != saved["monitor"]:
        dx, dy = (max_width - width) // 2, (max_height - height) // 2
    dx = max(0, min(dx, max_width - width))
    dy = max(0, min(dy, max_height - height))
    return (left + dx, top + dy, width, height), monitor["area"]


def remember_window(window, path):
    """Install on the WinForms thread before the first show, and save synchronously on close."""
    last_visible = None

    def restore():
        from System.Drawing import Rectangle, Size
        from System.Windows.Forms import FormStartPosition, FormWindowState, Screen

        nonlocal last_visible
        form = window.native
        screens = [
            {"name": str(s.DeviceName), "primary": bool(s.Primary),
             "area": (s.WorkingArea.X, s.WorkingArea.Y, s.WorkingArea.Width, s.WorkingArea.Height)}
            for s in Screen.AllScreens
        ]
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(saved["monitor"], str) or len(saved["bounds"]) != 4 or any(
                type(value) is not int for value in saved["bounds"]
            ):
                raise ValueError("Invalid window bounds")
            bounds, area = window_placement(saved, screens)
            form.StartPosition = FormStartPosition.Manual
            minimum = form.MinimumSize
            min_width = min(minimum.Width, area[2])
            min_height = min(minimum.Height, area[3])
            form.MinimumSize = Size(min_width, min_height)
            x, y, width, height = bounds
            left, top, max_width, max_height = area
            width, height = max(min_width, width), max(min_height, height)
            form.Bounds = Rectangle(min(x, left + max_width - width), min(y, top + max_height - height), width, height)
            if saved.get("maximized") is True:
                form.WindowState = FormWindowState.Maximized
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            pass

        def capture(*_):
            nonlocal last_visible
            if form.WindowState == FormWindowState.Minimized:
                return
            maximized = form.WindowState == FormWindowState.Maximized
            bounds = form.RestoreBounds if maximized else form.Bounds
            if bounds.Width < 1 or bounds.Height < 1:
                return
            monitor = Screen.FromControl(form)
            work = Screen.FromRectangle(bounds).WorkingArea
            last_visible = {
                "monitor": str(monitor.DeviceName),
                "bounds": [bounds.X - work.X, bounds.Y - work.Y, bounds.Width, bounds.Height],
                "maximized": maximized,
            }

        form.Move += capture
        form.Resize += capture
        capture()

        def save():
            capture()
            if last_visible is None:
                return
            temp = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
                    temp = Path(out.name)
                    json.dump(last_visible, out)
                temp.replace(path)
            except OSError:
                if temp is not None:
                    try:
                        temp.unlink(missing_ok=True)
                    except OSError:
                        pass

        window.events.closing += save

    window.events.before_show += restore


def free_port(start=8765):
    for port in range(start, start + 50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("no free port")


# Colours are supplied by the current web theme (not Windows system colours).
DEFAULT_DIALOG_PALETTE = {
    "surface": "#221016", "surface2": "#2c141c", "line": "#55283a",
    "text": "#f6e9ec", "muted": "#b48d97", "accent": "#e8264f",
    "accent2": "#ff7a45", "warn": "#ffb547",
}


def dialog_palette(values=None):
    """Only accept literal CSS hex colours from the application."""
    import re
    values = values if isinstance(values, dict) else {}
    return {key: value.lower() if isinstance(value := values.get(key), str)
            and re.fullmatch(r"#[0-9a-fA-F]{6}", value) else fallback
            for key, fallback in DEFAULT_DIALOG_PALETTE.items()}


def create_close_dialog(owner, queue_active, palette=None, zoom=1.0):
    """Workspace card in the native UI thread; works even if WebView2 is hung."""
    from System.Drawing import Color, Font, FontStyle, Point, Rectangle, Size, SizeF, SolidBrush, Pen, Region
    from System.Drawing.Drawing2D import GraphicsPath, SmoothingMode
    from System.Windows.Forms import (AutoScaleMode, Button, DialogResult, FlatStyle, Form,
                                      FormBorderStyle, FormStartPosition, Label, Screen)

    colors = dialog_palette(palette)
    from System.Drawing import ColorTranslator
    c = lambda k: ColorTranslator.FromHtml(colors[k])
    # Match the application's zoom; Windows handles independent monitor DPI scaling.
    scale = max(.85, min(1.25, float(zoom or 1)))
    work = Screen.FromControl(owner).WorkingArea if owner is not None else Screen.PrimaryScreen.WorkingArea
    scale = min(scale, max(.65, (work.Width - 36) / 466), max(.65, (work.Height - 36) / 214))
    n = lambda v: max(1, round(v * scale))
    dialog = Form()
    dialog.Text = "Minimax H3 Workspace"
    dialog.AutoScaleMode = AutoScaleMode.Dpi
    dialog.AutoScaleDimensions = SizeF(96, 96)
    dialog.FormBorderStyle = getattr(FormBorderStyle, "None")
    dialog.StartPosition = FormStartPosition.CenterParent if owner is not None else FormStartPosition.CenterScreen
    dialog.MinimizeBox = dialog.MaximizeBox = dialog.ShowInTaskbar = False
    dialog.BackColor = c("surface")
    dialog.ForeColor = c("text")
    dialog.ClientSize = Size(n(466), n(214))
    dialog.Font = Font("Segoe UI", 11 * scale, FontStyle.Regular)

    def rounded(w, h, radius, inset=0):
        path = GraphicsPath()
        x, y = inset, inset
        w, h = max(2, w - 2 * inset), max(2, h - 2 * inset)
        d = max(2, min(radius * 2, w, h))
        path.AddArc(x, y, d, d, 180, 90)
        path.AddArc(x + w - d, y, d, d, 270, 90)
        path.AddArc(x + w - d, y + h - d, d, d, 0, 90)
        path.AddArc(x, y + h - d, d, d, 90, 90)
        path.CloseFigure()
        return path

    def shape(control, radius):
        def resize(*_):
            p = rounded(control.ClientSize.Width, control.ClientSize.Height, n(radius))
            previous = control.Region
            control.Region = Region(p)
            p.Dispose()
            if previous is not None:
                previous.Dispose()
        control.SizeChanged += resize
        resize()

    def set_bounds(control, x, y, width, height):
        control.Location = Point(n(x), n(y))
        control.Size = Size(n(width), n(height))

    def label(text, x, y, width, height, size, color, bold=False):
        control = Label()
        control.Text = text
        control.ForeColor = c(color)
        control.BackColor = c("surface")
        control.Font = Font("Segoe UI", size * scale, FontStyle.Bold if bold else FontStyle.Regular)
        set_bounds(control, x, y, width, height)
        dialog.Controls.Add(control)
        return control

    def button(text, x, y, width, height, primary, result):
        control = Button()
        control.Text = text
        control.DialogResult = result
        control.FlatStyle = FlatStyle.Flat
        control.FlatAppearance.BorderSize = 1
        control.FlatAppearance.BorderColor = c("accent" if primary else "line")
        control.BackColor = c("accent" if primary else "surface2")
        control.ForeColor = Color.White if primary else c("text")
        control.FlatAppearance.MouseOverBackColor = c("accent2" if primary else "line")
        control.FlatAppearance.MouseDownBackColor = c("accent" if primary else "surface")
        control.UseVisualStyleBackColor = False
        control.Font = Font("Segoe UI", 10 * scale, FontStyle.Bold)
        set_bounds(control, x, y, width, height)
        shape(control, 10)
        dialog.Controls.Add(control)
        return control

    shape(dialog, 18)

    def paint(_sender, event):
        event.Graphics.SmoothingMode = SmoothingMode.AntiAlias
        border = rounded(dialog.ClientSize.Width, dialog.ClientSize.Height, n(18), 1)
        pen = Pen(c("line"), 1)
        try:
            event.Graphics.DrawPath(pen, border)
            brush = SolidBrush(c("warn" if queue_active else "accent"))
            event.Graphics.FillRectangle(brush, Rectangle(n(20), n(21), n(4), n(38)))
            brush.Dispose()
        finally:
            pen.Dispose()
            border.Dispose()

    dialog.Paint += paint
    label("Minimax H3 Workspace", 34, 20, 345, 22, 10, "muted")
    label("Закрыть программу?", 34, 45, 390, 33, 17, "text", True)
    label("В очереди ещё есть задачи. При выходе они могут быть остановлены."
          if queue_active else "Вы действительно хотите выйти из Workspace?",
          34, 91, 398, 52, 11, "warn" if queue_active else "muted")
    stay = button("Остаться", 173, 157, 105, 38, False, DialogResult.Cancel)
    close = button("Закрыть программу", 288, 157, 158, 38, True, DialogResult.OK)
    cross = button("×", 411, 14, 35, 30, False, DialogResult.Cancel)
    cross.AccessibleName = "Отмена"
    dialog.AcceptButton = dialog.CancelButton = stay
    dialog.ActiveControl = stay
    return dialog


def confirm_queue_close(owner, text="В очереди ещё есть задачи.\nЗакрыть программу?", palette=None, zoom=1):
    """Safe default is Stay; only explicit Exit authorizes closing."""
    from System.Windows.Forms import DialogResult
    dialog = None
    try:
        dialog = create_close_dialog(owner, "очереди" in text, palette, zoom)
        result = dialog.ShowDialog(owner) if owner is not None else dialog.ShowDialog()
        return result == DialogResult.OK
    except Exception:
        return _legacy_confirm_queue_close(owner, text)
    finally:
        if dialog is not None:
            dialog.Dispose()


def _legacy_confirm_queue_close(owner, text="В очереди ещё есть задачи.\nЗакрыть программу?"):
    """Ask in the native window, including when its web page has stopped responding."""
    from System.Drawing import Point, Size
    from System.Windows.Forms import Button, DialogResult, Form, FormBorderStyle, FormStartPosition, Label

    dialog = Form()
    try:
        dialog.Text = "Minimax H3 Workspace"
        dialog.ClientSize = Size(400, 122)
        dialog.FormBorderStyle = FormBorderStyle.FixedDialog
        dialog.StartPosition = FormStartPosition.CenterParent if owner is not None else FormStartPosition.CenterScreen
        dialog.MinimizeBox = dialog.MaximizeBox = dialog.ShowInTaskbar = False
        message = Label()
        message.Text = text
        message.Location = Point(16, 16)
        message.Size = Size(368, 44)
        stay = Button()
        stay.Text = "Остаться"
        stay.Location = Point(126, 76)
        stay.Size = Size(108, 30)
        stay.DialogResult = DialogResult.Cancel
        close = Button()
        close.Text = "Закрыть программу"
        close.Location = Point(242, 76)
        close.Size = Size(142, 30)
        close.DialogResult = DialogResult.OK
        for control in (message, stay, close):
            dialog.Controls.Add(control)
        dialog.AcceptButton = dialog.CancelButton = stay
        dialog.ActiveControl = stay
        result = dialog.ShowDialog(owner) if owner is not None else dialog.ShowDialog()
        return result == DialogResult.OK
    finally:
        dialog.Dispose()


class ServerThread(threading.Thread):
    def __init__(self, port):
        super().__init__(daemon=True)
        self.port = port
        self.ready = threading.Event()
        self.loop = None
        self.runner = None
        # Current theme only; no setting or user data is written.
        self.dialog_theme = None

    async def receive_dialog_theme(self, req):
        """The local UI also reports theme through HTTP if WebView's JS bridge is unavailable."""
        body = await req.json()
        if not isinstance(body, dict) or not isinstance(body.get("palette"), dict):
            raise web.HTTPBadRequest(text="Invalid palette")
        palette = dialog_palette(body["palette"])
        try:
            zoom = max(.85, min(1.25, float(body.get("zoom", 1))))
        except (TypeError, ValueError):
            zoom = 1
        self.dialog_theme = (palette, zoom)
        return web.json_response({"ok": True})

    def run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        app = server.build_app()
        app.router.add_post("/api/ui/dialog-theme", self.receive_dialog_theme)
        self.runner = web.AppRunner(app)
        self.loop.run_until_complete(self.runner.setup())
        self.loop.run_until_complete(web.TCPSite(self.runner, "127.0.0.1", self.port).start())
        self.ready.set()
        self.loop.run_forever()

    def shutdown(self):
        # cleanup also stops the managed ComfyUI process
        fut = asyncio.run_coroutine_threadsafe(self.runner.cleanup(), self.loop)
        try:
            fut.result(timeout=30)
        except Exception:
            pass   # e.g. ComfyUI is slow to stop: the process is ending anyway, no error dialog at exit
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)

    def queue_active(self):
        state = self.runner.app[server.APP_STATE]

        async def check():
            return bool(state.jobs) or await state.comfy_busy() or bool(state.jobs)

        pending = asyncio.run_coroutine_threadsafe(check(), self.loop)
        try:
            return pending.result(timeout=1.5)
        except Exception:
            pending.cancel()
            return bool(state.jobs)


class JsApi:
    # pywebview exposes every public attribute to JS and walks it recursively,
    # so everything except the methods JS may call stays private (underscore)
    def __init__(self, port):
        self._window = None
        self._port = port
        self._confirmed_restart = False
        self._dialog_palette = dialog_palette()
        self._dialog_zoom = 1

    def set_dialog_theme(self, palette, zoom=1):
        """Keep the native confirmation in step with the currently applied web theme."""
        self._dialog_palette = dialog_palette(palette)
        try:
            self._dialog_zoom = max(.85, min(1.25, float(zoom)))
        except (TypeError, ValueError):
            self._dialog_zoom = 1
        return {"ok": True}

    def restart_app(self):
        """Close the program and open it again (as if the user left and came back): a hidden helper waits until this
        process has fully exited (the managed ComfyUI is stopped on the way) and then starts the program anew."""
        import subprocess
        try:
            cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(sys.argv[0])]
            quote = lambda s: "'" + s.replace("'", "''") + "'"
            ps = (f"Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2; "
                  f"Start-Process -FilePath {quote(cmd[0])}" + (f" -ArgumentList {quote(cmd[1])}" if len(cmd) > 1 else "") +
                  f" -WorkingDirectory {quote(os.path.dirname(cmd[0]) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(sys.argv[0])))}")
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                             creationflags=0x08000000 | 0x00000200, close_fds=True)   # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP (DETACHED_PROCESS leaves PowerShell without a console and it dies)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        self._confirmed_restart = True
        threading.Timer(0.5, lambda: self._window.destroy()).start()   # lets this call answer first; webview.start() then returns
        return {"ok": True}

    def pick_model_file(self):
        import webview
        files = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                                                file_types=("Safetensors (*.safetensors)",))
        return files[0] if files else None

    def pick_gguf_file(self):
        import webview
        files = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                                                file_types=("GGUF (*.gguf)",))
        return files[0] if files else None

    def pick_folder(self, start=""):
        import webview
        res = self._window.create_file_dialog(webview.FOLDER_DIALOG, directory=start if os.path.isdir(start) else "")
        return res[0] if res else None

    def clipboard_image(self):
        """Read a pasted bitmap through Windows when WebView cannot read image clipboard items."""
        from System import Convert
        from System.Drawing.Imaging import ImageFormat
        from System.IO import MemoryStream
        from System.Threading import ApartmentState, Thread, ThreadStart
        from System.Windows.Forms import Clipboard

        result = {}

        def read():
            try:
                image = Clipboard.GetImage()
                if image is None:
                    return
                stream = MemoryStream()
                try:
                    image.Save(stream, ImageFormat.Png)
                    result["png"] = Convert.ToBase64String(stream.ToArray())
                finally:
                    stream.Dispose()
                    image.Dispose()
            except Exception:
                result["error"] = "Не удалось прочитать изображение из буфера обмена"

        thread = Thread(ThreadStart(read))
        thread.SetApartmentState(ApartmentState.STA)
        thread.Start()
        thread.Join()
        return result

    @staticmethod
    def _last_dir():
        """The folder the user saved into last time (Windows "Save as" starts there next time)."""
        try:
            d = (server.DATA_DIR / "last_save_dir.txt").read_text(encoding="utf-8").strip()
            return d if os.path.isdir(d) else ""
        except OSError:
            return ""

    @staticmethod
    def _remember_dir(folder):
        try:
            if folder and os.path.isdir(folder):
                (server.DATA_DIR / "last_save_dir.txt").write_text(folder, encoding="utf-8")
        except OSError:
            pass

    def _copy(self, item_id, dest):
        """Stream a library video from the local server into the file the user chose."""
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{self._port}/api/file/{item_id}", timeout=60) as r, \
                open(dest, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)

    @staticmethod
    def _free_name(folder, name):
        stem, ext = os.path.splitext(name)
        path, n = os.path.join(folder, name), 1
        while os.path.exists(path):  # never overwrite files the user already has
            path, n = os.path.join(folder, f"{stem} ({n}){ext}"), n + 1
        return path

    def save_video(self, item_id, filename):
        """The usual Windows "Save as" window, then the video is copied there."""
        import webview
        ext = os.path.splitext(filename)[1].lower() or ".mp4"
        kinds = (f"Картинка {ext[1:].upper()} (*{ext})",) if ext != ".mp4" else ("Видео MP4 (*.mp4)",)
        res = self._window.create_file_dialog(webview.SAVE_DIALOG, directory=self._last_dir(), save_filename=filename, file_types=kinds)
        if not res:
            return {"ok": False, "cancelled": True}
        dest = res if isinstance(res, str) else res[0]
        if not dest.lower().endswith(ext):
            dest += ext
        try:
            self._copy(item_id, dest)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        self._remember_dir(os.path.dirname(dest))
        return {"ok": True, "path": dest}

    def save_videos(self, items):
        """Several videos: one folder is chosen, every video is saved into it."""
        import webview
        res = self._window.create_file_dialog(webview.FOLDER_DIALOG, directory=self._last_dir())
        if not res:
            return {"ok": False, "cancelled": True}
        folder = res if isinstance(res, str) else res[0]
        self._remember_dir(folder)
        saved, failed = [], 0
        for it in items:
            try:
                path = self._free_name(folder, it["filename"])
                self._copy(it["id"], path)
                saved.append(path)
            except Exception:
                failed += 1
        return {"ok": bool(saved), "folder": folder, "count": len(saved), "failed": failed}


def main():
    import ctypes
    if sys.platform == "win32":
        # no Windows error dialogs (e.g. nvidia-smi.exe 0xc0000142 under memory pressure); child processes inherit this
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)  # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX
    port = free_port()
    srv = ServerThread(port)
    srv.start()
    srv.ready.wait(30)
    url = f"http://127.0.0.1:{port}"

    def explain_no_webview():
        try:
            ctypes.windll.user32.MessageBoxW(
                0, "Не найден компонент Windows «Microsoft Edge WebView2», он рисует окно программы.\n\n"
                   "Скачайте и установите «WebView2 Runtime» (бесплатно, с сайта Microsoft: microsoft.com/edge/webview2), "
                   "затем запустите программу снова.\n\nПока программа откроется в обычном браузере.",
                "Minimax H3 Workspace", 0x40)
        except Exception:
            pass

    try:
        import webview
        if sys.platform == "win32":
            try:
                import report
                if report.webview2_version().startswith("не найден"):
                    explain_no_webview()
                    raise RuntimeError("no WebView2")
            except ImportError:
                pass
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True  # a plain <a download> also works as a fallback
        except Exception:
            pass
        try:   # «Окно без видеокарты» (Настройки): for computers where the window takes GBs of video memory
            if json.loads((server.DATA_DIR / "config.json").read_text(encoding="utf-8")).get("software_ui"):
                os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = "--disable-gpu --disable-gpu-compositing"
        except Exception:
            pass
        api = JsApi(port)
        api._window = webview.create_window("Minimax H3 Workspace", url, width=1440, height=920, min_size=(1000, 680),   # opens as a normal window (1.1.11-1.1.13 opened maximized: suspected of using more video memory)
                                           background_color="#12070a", js_api=api,
                                           draggable=True)  # pywebview blocks dragging of every picture by default; the app drags pictures into slots
        if sys.platform == "win32":
            remember_window(api._window, server.DATA_DIR / "window_placement.json")
        # watchdog for a half-broken WebView2 (e.g. Edge removed by hand): the version check above passes,
        # the window opens but stays black and «loaded» never fires. Offer the browser, like the no-WebView2 fallback.
        loaded = threading.Event()
        state = {"browser": False}
        if sys.platform == "win32":
            def guard_close():
                if api._confirmed_restart or state["browser"]:
                    return True
                text = "В очереди ещё есть задачи.\nЗакрыть программу?" if srv.queue_active() else "Вы действительно хотите выйти?"
                palette, zoom = srv.dialog_theme or (api._dialog_palette, api._dialog_zoom)
                return confirm_queue_close(api._window.native, text, palette, zoom)

            api._window.events.closing += guard_close
        try:
            api._window.events.loaded += loaded.set
        except Exception:
            loaded.set()
        if sys.platform == "win32":
            def _watchdog():
                if loaded.wait(60):
                    return
                try:
                    r = ctypes.windll.user32.MessageBoxW(
                        0, "Окно программы не загрузилось за минуту. Скорее всего, на компьютере сломан компонент Windows "
                           "«Microsoft Edge WebView2» — он рисует окно программы.\n\n"
                           "Да — открыть интерфейс в обычном браузере (так можно работать прямо сейчас)\n"
                           "Нет — закрыть программу\n\n"
                           "Чтобы окно работало как положено, установите WebView2 Runtime: microsoft.com/edge/webview2",
                        "Minimax H3 Workspace", 0x40 | 0x4)
                    if r == 6:
                        state["browser"] = True
                        webbrowser.open(url)
                except Exception:
                    pass
                try:
                    api._window.destroy()   # makes webview.start() return below
                except Exception:
                    pass
            threading.Thread(target=_watchdog, daemon=True).start()
        webview.start(gui="edgechromium", private_mode=False,
                      storage_path=str(server.DATA_DIR / "webview"))
        if state["browser"]:
            threading.Event().wait()   # keep the server alive for the browser window
    except Exception:
        # no WebView2: use the browser and keep running until the console/process is closed
        webbrowser.open(url)
        threading.Event().wait()
    finally:
        srv.shutdown()


if __name__ == "__main__":
    main()
