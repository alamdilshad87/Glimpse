"""While the app runs: when a photo drive is plugged back in, scan its new photos in
the background (via the crash-safe worker in scanjob.py).

Only reacts to a drive being *re-connected* while the page is running, never at
start-up, and never while another scan holds the lock.
"""
from __future__ import annotations

import threading
import time

from .. import db

CHECK_EVERY = 30


class AutoUpdater:
    def __init__(self):
        self.state = {"running": False, "step": None, "processed": 0, "total": 0,
                      "last_result": None, "last_run_at": None}
        self._seen: dict[int, bool] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="autoupdate")
            self._thread.start()

    def stop(self):
        self._stop.set()

    def _connected(self, con) -> dict[int, bool]:
        from ..drives import find_letter
        return {r["id"]: find_letter(r["volume_serial"], r["last_letter"], max_age=0) is not None
                for r in con.execute("SELECT id, volume_serial, last_letter FROM drives")}

    def _loop(self):
        con = db.connect()
        self._seen = self._connected(con)
        while not self._stop.wait(CHECK_EVERY):
            try:
                now = self._connected(con)
                plugged = [d for d, ok in now.items() if ok and not self._seen.get(d, False)]
                self._seen = now
                if plugged:
                    self.run_now(reason="drive plugged in")
            except Exception as e:  # never let the page die because of this
                self.state["last_result"] = f"auto-update error: {e}"

    @property
    def state(self):
        from ..scanjob import supervisor
        return supervisor.state

    @state.setter
    def state(self, v):  # set once in __init__; the supervisor owns the live state
        pass

    def run_now(self, reason: str = "manual") -> bool:
        """Start a background scan (in a separate, crash-safe worker process)."""
        from ..scanjob import supervisor
        return supervisor.start(reason)


updater = AutoUpdater()
