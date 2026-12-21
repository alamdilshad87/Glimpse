"""Photo scanning for the installed app: a separate worker process watched by the page.

Why a separate process: a rare photo (or graphics driver hiccup) can crash the whole
program at the native level, which no Python error handling can catch. The worker
does the scanning; if it dies, the supervisor in the page:

  1. reads the crash journal to see which photos were mid-way,
  2. re-runs just those photos one at a time ("careful" mode),
  3. if one crashes again, marks that single photo as skipped,
  4. and carries on with the rest. Nothing already saved is lost.

Pause = the page creates a 'scan.stop' file; the worker sees it, saves and exits.
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config, db

# distinct from Python errors (1), abort() (3) and Windows crash codes (0xC...)
EXIT_DONE, EXIT_PAUSED, EXIT_BUSY, EXIT_NOTHING = 0, 40, 41, 42
MAX_CRASHES = 12
CRASH_REASON = "crashed the scanner (skipped so the scan could go on)"


def _paths():
    d = config.DATA_DIR
    return {"stop": d / "scan.stop", "progress": d / "scan_progress.json",
            "journal": d / "scan.journal", "careful": d / "scan_careful.json",
            "log": config.LOGS_DIR / "scan.log"}


def _write_json(p: Path, obj) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    os.replace(tmp, p)


def _parent_alive(pid: int) -> bool:
    if not pid:
        return True
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not h:
        return False
    try:
        return k.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT = still running
    finally:
        k.CloseHandle(h)


# =============================================================== worker process

def worker_main(argv: list[str]) -> int:
    careful = "--careful" in argv
    parent = 0
    if "--parent" in argv:
        parent = int(argv[argv.index("--parent") + 1])
    from .indexer.lock import IndexLock

    config.ensure_dirs()
    P = _paths()
    lock = IndexLock()
    if not lock.acquire():
        return EXIT_BUSY
    try:
        k = ctypes.windll.kernel32
        k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)          # below normal: laptop stays usable
        k.SetThreadExecutionState(0x80000000 | 0x00000001)          # don't sleep while scanning
    except Exception:
        pass
    halt = threading.Event()      # the user paused / the app closed
    step_events: list[threading.Event] = []

    def step_stop() -> threading.Event:
        """A fresh stop signal per step (each step sets its own when it finishes)."""
        e = threading.Event()
        step_events.append(e)
        if halt.is_set():
            e.set()
        return e

    def watch():
        while not halt.is_set():
            if P["stop"].exists() or not _parent_alive(parent):
                halt.set()
                for e in step_events:
                    e.set()
            time.sleep(0.5)

    threading.Thread(target=watch, daemon=True).start()
    state = {"step": "starting", "processed": 0, "total": 0, "faces": 0, "errors": 0, "rate": 0, "eta_s": None}
    last = [0.0]

    def report(force=False, **kw):
        state.update(kw)
        if force or time.time() - last[0] >= 1:
            last[0] = time.time()
            try:
                _write_json(P["progress"], state)
            except OSError:
                pass

    def prog(step):
        def f(st, el):
            rate = st["processed"] / el if el else 0
            eta = (st["total"] - st["processed"]) / rate if rate else None
            report(step=step, processed=st["processed"], total=st["total"], faces=st.get("faces", 0),
                   errors=st.get("errors", 0), rate=round(rate, 2), eta_s=eta)
        return f

    try:
        con = db.connect()
        P["journal"].unlink(missing_ok=True)
        from .indexer.pipeline import run_faces

        if careful:
            ids = json.loads(P["careful"].read_text(encoding="utf-8"))
            report(True, step="checking", total=len(ids))
            run_faces(con, progress=prog("checking"), stop=step_stop(), only_ids=ids, careful=True,
                      journal_path=P["journal"])
            return EXIT_PAUSED if halt.is_set() else EXIT_DONE

        from .indexer.image_steps import models_present, run_image_step
        from .indexer.scan import requeue_misskipped, scan_source

        srcs = db.list_sources(con)
        if not srcs:
            return EXIT_NOTHING
        requeue_misskipped(con)
        for i, s in enumerate(srcs):
            report(True, step="looking", processed=i, total=len(srcs))
            scan_source(con, s)
            if halt.is_set():
                return EXIT_PAUSED
        report(True, step="loading", processed=0, total=0)
        st = run_faces(con, progress=prog("faces"), stop=step_stop(), journal_path=P["journal"])
        if st.get("done"):
            db.set_setting(con, "needs_grouping", 1)
            con.commit()
        if halt.is_set():
            return EXIT_PAUSED
        for step in ("place", "text"):
            if models_present(step) and not halt.is_set():
                report(True, step=step, processed=0, total=0)
                run_image_step(con, step, progress=prog(step), stop=step_stop())
        if halt.is_set():
            return EXIT_PAUSED
        if db.get_setting(con, "needs_grouping") == "1":
            report(True, step="grouping", processed=0, total=0)
            from .people import group_faces
            group_faces(con)
            db.set_setting(con, "needs_grouping", 0)
            con.commit()
        report(True, step="finished")
        return EXIT_DONE
    finally:
        halt.set()
        lock.release()
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        except Exception:
            pass


# =============================================================== supervisor (in the page)

class ScanSupervisor:
    def __init__(self):
        self.state = {"running": False, "step": None, "processed": 0, "total": 0, "faces": 0,
                      "rate": 0, "eta_s": None, "last_result": None, "last_run_at": None,
                      "pausing": False, "crashes": 0, "skipped_crashers": 0}
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    # -------- public
    def start(self, reason: str = "you asked") -> bool:
        with self._lock:
            if self.state["running"]:
                return False
            self.state.update(running=True, step="starting", processed=0, total=0, faces=0,
                              rate=0, eta_s=None, pausing=False, crashes=0, skipped_crashers=0)
        config.ensure_dirs()
        _paths()["stop"].unlink(missing_ok=True)
        threading.Thread(target=self._loop, args=(reason,), daemon=True, name="scan-supervisor").start()
        return True

    def pause(self) -> bool:
        if not self.state["running"]:
            return False
        self.state["pausing"] = True
        config.ensure_dirs()
        _paths()["stop"].write_text("stop", encoding="ascii")

        def force_after(proc, seconds=10):
            # the worker can't react while the AI model is still loading; saved work is
            # committed in batches, so stopping it hard loses at most one unsaved batch
            try:
                proc.wait(seconds)
            except subprocess.TimeoutExpired:
                proc.kill()
            except Exception:
                pass

        if self._proc and self._proc.poll() is None:
            threading.Thread(target=force_after, args=(self._proc,), daemon=True).start()
        return True

    def shutdown(self, wait: float = 15) -> None:
        """App is quitting: ask the worker to save and stop; force it after `wait` s."""
        if self._proc and self._proc.poll() is None:
            self.pause()
            try:
                self._proc.wait(wait)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    # -------- internals
    def _cmd(self, careful: bool) -> list[str]:
        extra = ["--parent", str(os.getpid())] + (["--careful"] if careful else [])
        if getattr(sys, "frozen", False):
            return [sys.executable, "--worker", *extra]
        return [sys.executable, "-m", "photofinder.scanjob", *extra]

    def _run_worker(self, careful: bool) -> int:
        P = _paths()
        P["progress"].unlink(missing_ok=True)
        env = dict(os.environ, PYTHON_COLORS="0", NO_COLOR="1")
        if not getattr(sys, "frozen", False):
            root = str(Path(__file__).resolve().parent.parent)
            env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
        with open(P["log"], "a", encoding="utf-8", errors="replace") as log:
            log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} scan {'(careful)' if careful else ''}\n")
            log.flush()
            self._proc = subprocess.Popen(self._cmd(careful), stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                          env=env, creationflags=0x08000000)  # CREATE_NO_WINDOW
            while self._proc.poll() is None:
                self._read_progress()
                time.sleep(1)
            self._read_progress()
            rc = self._proc.returncode
            log.write(f"--- exit code {rc}\n")
        return rc

    def _read_progress(self) -> None:
        try:
            p = json.loads(_paths()["progress"].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.state.update({k: p.get(k) for k in ("step", "processed", "total", "faces", "rate", "eta_s")})

    def _mark_crashers(self, ids: list[int]) -> None:
        con = db.connect()
        with con:
            con.executemany("UPDATE photos SET status='error', skip_reason=? WHERE id=? AND status='pending'",
                            [(CRASH_REASON, i) for i in ids])
        con.close()
        self.state["skipped_crashers"] += len(ids)

    def _loop(self, reason: str) -> None:
        P = _paths()
        msg = None
        try:
            from .indexer.pipeline import unfinished

            while True:
                rc = self._run_worker(careful=False)
                if rc == EXIT_DONE:
                    msg = "All photos are scanned."
                    break
                if rc == EXIT_PAUSED or (self.state["pausing"] and rc != EXIT_DONE):
                    msg = "Paused. Press Resume to carry on where it stopped."
                    break
                if rc == EXIT_BUSY:
                    msg = "Another Glimpse scan is already running."
                    break
                if rc == EXIT_NOTHING:
                    msg = "Add a photo folder first."
                    break
                # ---- the worker crashed
                self.state["crashes"] += 1
                if self.state["crashes"] > MAX_CRASHES:
                    msg = "The scan kept stopping unexpectedly. Restart your PC and press Resume."
                    break
                suspects = unfinished(P["journal"])
                if suspects:
                    _write_json(P["careful"], suspects)
                    rc2 = self._run_worker(careful=True)
                    if rc2 == EXIT_PAUSED or self.state["pausing"]:
                        msg = "Paused. Press Resume to carry on where it stopped."
                        break
                    if rc2 not in (EXIT_DONE, EXIT_BUSY):
                        bad = unfinished(P["journal"])
                        if bad:
                            self._mark_crashers(bad[:1])
                else:
                    time.sleep(3)
        except Exception as e:
            msg = f"Scan stopped: {e}"
        finally:
            P["stop"].unlink(missing_ok=True)
            n = self.state["skipped_crashers"]
            if n and msg and msg.startswith("All"):
                msg += f" {n} photo{'s' if n > 1 else ''} that crashed the scanner {'were' if n > 1 else 'was'} skipped."
            self.state.update(running=False, pausing=False, step=None, last_result=msg, last_run_at=time.time())


supervisor = ScanSupervisor()


if __name__ == "__main__":
    raise SystemExit(worker_main(sys.argv[1:]))
