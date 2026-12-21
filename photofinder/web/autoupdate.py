"""While the search page runs: when a photo drive is plugged back in, index its new
photos in the background (faces -> place -> text -> regroup people).

Only reacts to a drive being *re-connected* while the page is running, never at
start-up, and never while another scan holds the lock.
"""
from __future__ import annotations

import ctypes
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

    def run_now(self, reason: str = "manual") -> bool:
        """Start a background update. Returns False if one is already running."""
        with self._lock:
            if self.state["running"]:
                return False
            self.state.update(running=True, step="starting", processed=0, total=0)
        threading.Thread(target=self._run, args=(reason,), daemon=True, name="autoupdate-run").start()
        return True

    def _run(self, reason: str):
        from ..indexer.image_steps import models_present, run_image_step
        from ..indexer.lock import IndexLock, recent_unfinished_run
        from ..indexer.pipeline import run_faces
        from ..indexer.scan import requeue_misskipped, scan_source

        lock = IndexLock()
        con = db.connect()
        summary = []
        try:
            if recent_unfinished_run(con) or not lock.acquire():
                self.state["last_result"] = "skipped: another scan is running"
                return
            try:  # be gentle with the laptop
                ctypes.windll.kernel32.SetThreadPriority(ctypes.windll.kernel32.GetCurrentThread(), -1)
            except Exception:
                pass
            new = requeue_misskipped(con)
            for s in db.list_sources(con):
                self.state["step"] = "scanning"
                r = scan_source(con, s)
                new += r.new + r.changed

            def prog(step):
                def f(st, el):
                    self.state.update(step=step, processed=st["processed"], total=st["total"])
                return f

            st = run_faces(con, progress=prog("faces"))
            summary.append(f"{st.get('done', 0)} new photos")
            for step in ("place", "text"):
                if models_present(step):
                    run_image_step(con, step, progress=prog(step))
            if st.get("done"):
                self.state.update(step="grouping people", processed=0, total=0)
                from ..people import group_faces
                group_faces(con)
            self.state["last_result"] = f"updated ({reason}): " + ", ".join(summary)
        except Exception as e:
            self.state["last_result"] = f"update failed: {e}"
        finally:
            lock.release()
            self.state.update(running=False, step=None, last_run_at=time.time())


updater = AutoUpdater()
