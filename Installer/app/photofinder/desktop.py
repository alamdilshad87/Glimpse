"""Glimpse.exe: the installed desktop app.

  * starts the local search server (127.0.0.1 only, never the network),
  * opens it in its own app window (Microsoft Edge in app mode, built into Windows),
  * sits in the tray next to the clock while a scan runs in the background,
  * `Glimpse.exe --worker ...` is the crash-safe scan worker (see scanjob.py).
"""
from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

APP_ID = "Glimpse.Desktop"


def _resource(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / rel


def _redirect_output(log: Path) -> None:
    """A windowed .exe has no console; keep errors in a log file instead."""
    if sys.stdout is None or sys.stderr is None or getattr(sys, "frozen", False):
        log.parent.mkdir(parents=True, exist_ok=True)
        f = open(log, "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = sys.stderr = f
        f.write(f"\n=== Glimpse started {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")


def _free_port(start: int) -> int:
    for p in range(start, start + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("no free port")


def _ping(port: int, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=timeout) as r:
            return b"photofinder" in r.read()
    except Exception:
        return False


def _find_edge() -> str | None:
    cands = []
    for env in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            cands.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    for c in cands:
        if c.is_file():
            return str(c)
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
            v = winreg.QueryValue(k, None)
            if v and Path(v).is_file():
                return v
    except OSError:
        pass
    return None


def _app_windows() -> list[int]:
    """Visible top-level Edge/Chromium windows titled exactly 'Glimpse' (our app window)."""
    user32 = ctypes.windll.user32
    found: list[int] = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n == len("Glimpse"):
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value == "Glimpse":
                    cls = ctypes.create_unicode_buffer(64)
                    user32.GetClassNameW(hwnd, cls, 64)
                    if cls.value.startswith("Chrome_WidgetWin"):
                        found.append(hwnd)
        return True

    user32.EnumWindows(proto(cb), None)
    return found


def _stop_profile_edge(profile: Path) -> None:
    """Edge keeps running in the background after its window closes; stop the copy
    that uses Glimpse's own window profile (never the user's normal Edge)."""
    ps = ("Get-CimInstance Win32_Process -Filter \"name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
          f"'*--user-data-dir={profile}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}")
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=20,
                       creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


class Desktop:
    def __init__(self):
        from . import config

        self.config = config
        self.port = None
        self.url = None
        self.server = None
        self.window: subprocess.Popen | None = None
        self.window_lock = threading.Lock()
        self.tray = None
        self.quitting = threading.Event()
        self.told_background = False

    # ------------------------------------------------------------ server
    def start_server(self) -> None:
        import uvicorn
        from .web.app import app

        @app.post("/api/app/show")
        def _show():
            threading.Thread(target=self.open_window, daemon=True).start()
            return {"ok": True}

        self.port = _free_port(self.config.APP_PORT)
        self.url = f"http://127.0.0.1:{self.port}/"
        cfg = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_config=None,
                             log_level="warning", access_log=False)
        self.server = uvicorn.Server(cfg)
        threading.Thread(target=self.server.run, daemon=True, name="server").start()
        for _ in range(300):
            if _ping(self.port, 0.5):
                break
            time.sleep(0.1)
        (self.config.DATA_DIR / "app.port").write_text(str(self.port), encoding="ascii")

    # ------------------------------------------------------------ window
    def open_window(self) -> None:
        with self.window_lock:
            if self._window_open():
                self._focus_window()
                return
            edge = _find_edge()
            if not edge:
                import webbrowser
                webbrowser.open(self.url)
                return
            profile = self.config.APP_HOME / "window"
            args = [edge, f"--app={self.url}", f"--user-data-dir={profile}", "--no-first-run",
                    "--no-default-browser-check", "--disable-sync", "--window-size=1320,880",
                    "--disable-features=msEdgeSidebarV2,msUndersideButton,EdgeCollections"]
            self.window = subprocess.Popen(args)
            threading.Thread(target=self._watch_window, args=(self.window,), daemon=True).start()

    def _focus_window(self) -> None:
        user32 = ctypes.windll.user32
        for hwnd in _app_windows():  # bring the existing app window to the front
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return

    def _window_open(self) -> bool:
        return bool(_app_windows())

    def _watch_window(self, proc: subprocess.Popen) -> None:
        # Watch the window itself: Edge may restart itself on first run, and keeps
        # running in the background after the window closes, so its process is no guide.
        t0 = time.time()
        while not self._window_open() and time.time() - t0 < 45 and not self.quitting.is_set():
            time.sleep(0.5)
        gone = 0
        while gone < 2 and not self.quitting.is_set():
            gone = 0 if self._window_open() else gone + 1
            time.sleep(1)
        print(f"app window closed after {time.time() - t0:.0f}s", flush=True)
        if self.quitting.is_set():
            return
        from .scanjob import supervisor
        if supervisor.state["running"]:
            if not self.told_background and self.tray:
                self.told_background = True
                try:
                    self.tray.notify("Glimpse keeps scanning in the background. "
                                     "Click the tray icon to open it again.", "Glimpse")
                except Exception:
                    pass
            # finish the scan, then close too (unless the window was opened again)
            while supervisor.state["running"] and not self.quitting.is_set():
                time.sleep(2)
                if self._window_open():
                    return  # a new window has its own watcher
            if self._window_open() or self.quitting.is_set():
                return
        self.quit()

    # ------------------------------------------------------------ tray
    def run_tray(self) -> None:
        import pystray
        from PIL import Image

        from .scanjob import supervisor

        def scan_label(_):
            st = supervisor.state
            if st["running"]:
                return "Pause scan"
            return "Scan for new photos"

        def toggle_scan(icon, item):
            if supervisor.state["running"]:
                supervisor.pause()
            else:
                supervisor.start("tray")

        def status_text(_):
            st = supervisor.state
            if st["running"] and st.get("total"):
                return f"Scanning: {st['processed']:,} of {st['total']:,}"
            return "Scanning…" if st["running"] else "Not scanning"

        img = Image.open(_resource("assets/icon.png"))
        menu = pystray.Menu(
            pystray.MenuItem("Open Glimpse", lambda i, it: self.open_window(), default=True),
            pystray.MenuItem(status_text, None, enabled=False),
            pystray.MenuItem(scan_label, toggle_scan),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Glimpse", lambda i, it: self.quit()),
        )
        self.tray = pystray.Icon("Glimpse", img, "Glimpse", menu)
        self.tray.run()  # blocks until quit()

    def quit(self) -> None:
        if self.quitting.is_set():
            return
        self.quitting.set()
        from .scanjob import supervisor
        try:
            supervisor.shutdown(wait=15)  # saves progress, then the scan resumes next time
        except Exception:
            pass
        _stop_profile_edge(self.config.APP_HOME / "window")
        if self.server:
            self.server.should_exit = True
        try:
            (self.config.DATA_DIR / "app.port").unlink(missing_ok=True)
        except OSError:
            pass
        if self.tray:
            self.tray.stop()


def _already_running(config) -> bool:
    """Single instance: if Glimpse is already open, just show its window."""
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW(None, False, "Local\\GlimpseDesktopApp")
    if kernel32.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
        return False
    try:
        port = int((config.DATA_DIR / "app.port").read_text(encoding="ascii"))
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/app/show", data=b"", method="POST")
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        pass
    return True


def main() -> int:
    argv = sys.argv[1:]
    if "--worker" in argv:
        from .scanjob import worker_main
        return worker_main(argv)

    from . import config

    config.ensure_dirs()
    _redirect_output(config.LOGS_DIR / "app.log")
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass
    if _already_running(config):
        return 0
    d = Desktop()
    d.start_server()
    d.open_window()
    if "--no-tray" in argv:
        while not d.quitting.is_set():
            time.sleep(1)
    else:
        d.run_tray()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
