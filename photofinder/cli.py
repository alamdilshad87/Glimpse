"""photofinder command line: add-drive, index, status, serve, forget-everything."""
from __future__ import annotations

import argparse
import ctypes
import shutil
import signal
import sys
import threading
import time
from pathlib import Path

from . import config, db
from .drives import split_root, volume_info


def _fmt_t(s: float) -> str:
    s = int(s)
    return f"{s // 3600}h{(s % 3600) // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def cmd_add_drive(a) -> int:
    folder = Path(a.folder).resolve()
    if not folder.is_dir():
        print(f"Not a folder: {folder}")
        return 1
    data = config.DATA_DIR.resolve()
    proj = config.ROOT.resolve()
    for x, y in ((data, folder), (folder, data), (proj, folder)):
        try:
            x.relative_to(y)
            print(f"Refusing: {folder} overlaps Glimpse's own folder ({y}). "
                  "Glimpse must never write inside a photo source.")
            return 1
        except ValueError:
            pass
    serial, label = volume_info(folder)
    letter, rel = split_root(folder)
    con = db.connect()
    did = db.upsert_drive(con, serial, label, letter)
    sid = db.add_source(con, did, rel)
    con.commit()
    print(f"Registered source #{sid}: {folder}  (drive '{label}', serial {serial}). Read-only.")
    print("Next:  photofinder index")
    return 0


def cmd_sources(a) -> int:
    con = db.connect()
    from .drives import find_letter
    for s in db.list_sources(con):
        l = find_letter(s["volume_serial"], s["last_letter"])
        state = f"connected as {l}" if l else "NOT CONNECTED"
        print(f"#{s['id']}  [{s['volume_label']} {s['volume_serial']}]  \\{s['root_rel']}   {state}")
    return 0


def cmd_index(a) -> int:
    from .indexer.lock import IndexLock

    steps = [a.only] if a.only else ["faces", "place", "text"]
    config.ensure_dirs()
    lock = IndexLock()
    if not lock.acquire():
        print("Another Glimpse scan is already running (in another window or the search page).")
        return 1
    try:
        return _index(a, steps)
    finally:
        lock.release()


def _index(a, steps) -> int:
    from .indexer.image_steps import models_present, run_image_step

    con = db.connect()
    new_faces = 0

    if "faces" in steps:
        from .indexer.scan import requeue_misskipped, scan_source

        fixed = requeue_misskipped(con)
        if fixed:
            print(f"Re-queued {fixed} phone photos that an earlier version wrongly skipped as 'animated'.")

        srcs = db.list_sources(con)
        if not srcs:
            print("No photo folder registered. Run:  photofinder add-drive E:\\Photos")
            return 1
        for s in srcs:
            print(f"Scanning \\{s['root_rel']} on '{s['volume_label']}' ...", end=" ", flush=True)
            r = scan_source(con, s)
            if r.letter is None:
                print("drive not connected, skipped")
            else:
                print(f"{r.seen} files: {r.new} new, {r.changed} changed, {r.missing} missing")

    if a.low_priority:
        try:  # BELOW_NORMAL_PRIORITY_CLASS
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
        except Exception:
            pass
    # keep Windows awake while indexing (ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
    except Exception:
        pass

    stop = threading.Event()

    def on_sigint(*_):
        if not stop.is_set():
            print("\nStopping... (progress is saved; run the same command again to continue)")
        stop.set()

    signal.signal(signal.SIGINT, on_sigint)

    def make_progress(label):
        last = [0.0]

        def progress(st, el):
            if time.time() - last[0] < 1 and st["processed"] != st["total"]:
                return
            last[0] = time.time()
            rate = st["processed"] / el if el else 0
            left = (st["total"] - st["processed"]) / rate if rate else 0
            extra = f"faces found {st['faces']}  skipped {st['skipped']}  " if "faces" in st else ""
            sys.stdout.write(
                f"\r  {label}: {st['processed']}/{st['total']}  {rate:.2f} photos/s  "
                f"{extra}errors {st['errors']}  left ~{_fmt_t(left)}   "
            )
            sys.stdout.flush()
        return progress

    try:
        for step in steps:
            if stop.is_set():
                break
            if step == "faces":
                from .indexer.pipeline import run_faces
                from .models.faces import get_model

                print(f"Step faces  (engine: {get_model().runner.name})")
                st = run_faces(con, limit=a.limit, progress=make_progress("faces"), stop=stop)
                print()
                if st.get("note"):
                    print("  " + st["note"])
                elif st["total"] == 0:
                    print("  nothing new")
                else:
                    per = st["seconds"] / max(1, st["processed"])
                    print(f"  done {st['processed']} photos in {_fmt_t(st['seconds'])} ({per:.2f} s/photo), "
                          f"faces {st['faces']}, errors {st['errors']}, skipped {st['skipped']}")
                    new_faces += st.get("done", 0)
                continue
            if not models_present(step):
                print(f"Step {step}: model not downloaded, skipped "
                      f"(run: .venv\\Scripts\\python scripts\\download_models.py {step})")
                continue
            print(f"Step {step}  (reads saved thumbnails only, photo drive not needed)")
            st = run_image_step(con, step, limit=a.limit, progress=make_progress(step), stop=stop)
            print()
            if st["total"] == 0:
                print("  nothing new")
            else:
                print(f"  done {st['done']} photos in {_fmt_t(st['seconds'])} "
                      f"({st['seconds'] / max(1, st['processed']):.3f} s/photo, engine {st['engine']}), "
                      f"errors {st['errors']}")
        if new_faces and not stop.is_set():
            from .people import group_faces

            print("Grouping faces into people ...", end=" ", flush=True)
            g = group_faces(con)
            print(f"{g['people']} people from {g['grouped_faces']} faces ({g['seconds']} s)")
    finally:
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        except Exception:
            pass
    return 0


def cmd_group_faces(a) -> int:
    from .people import group_faces

    con = db.connect()
    print("Grouping faces into people ...", flush=True)
    g = group_faces(con, progress=lambda s: print("  " + s, flush=True))
    print(f"Done: {g['people']} people from {g.get('grouped_faces', 0)} of {g['faces']} faces ({g['seconds']} s). "
          "Names you gave before are kept.")
    return 0


def cmd_status(a) -> int:
    con = db.connect()
    cmd_sources(a)
    rows = con.execute("SELECT status, COUNT(*) n FROM photos GROUP BY status").fetchall()
    print("Photos:", ", ".join(f"{r['status']} {r['n']}" for r in rows) or "none yet")
    nf = con.execute("SELECT COUNT(*) FROM faces").fetchone()[0]
    print(f"Faces stored: {nf}")
    for k in ("place", "text"):
        n = con.execute(f"SELECT COUNT(*) FROM photos WHERE status='done' AND {k}_done=1").fetchone()[0]
        print(f"{k.capitalize()} fingerprints: {n}")
    sk = con.execute(
        "SELECT skip_reason, COUNT(*) n FROM photos WHERE status IN ('skipped','error')"
        " GROUP BY skip_reason ORDER BY n DESC LIMIT 10").fetchall()
    for r in sk:
        print(f"   {r['n']:6d}  {r['skip_reason']}")
    size = sum(f.stat().st_size for f in config.DATA_DIR.rglob("*") if f.is_file()) if config.DATA_DIR.exists() else 0
    print(f"Data folder: {config.DATA_DIR}  ({size / 1e6:.1f} MB)")
    return 0


def cmd_serve(a) -> int:
    import uvicorn
    import webbrowser

    url = f"http://{config.HOST}:{a.port}"
    print(f"Glimpse search page: {url}   (only reachable from this PC; Ctrl+C to stop)")
    if not a.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("photofinder.web.app:app", host=config.HOST, port=a.port, log_level="warning")
    return 0


def cmd_forget(a) -> int:
    d = config.DATA_DIR
    if not d.exists():
        print("Nothing to delete.")
        return 0
    print(f"This deletes ALL Glimpse data in {d}: faces, fingerprints, thumbnails, saved people.")
    print("Your photos are NOT touched.")
    if not a.yes and input("Type DELETE to confirm: ").strip() != "DELETE":
        print("Cancelled.")
        return 1
    shutil.rmtree(d)
    print("Done. Everything Glimpse knew is gone.")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="photofinder", description="Find photos of people on your own PC, offline.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add-drive", help="register a photo folder (read-only)")
    s.add_argument("folder")
    s.set_defaults(fn=cmd_add_drive)
    sub.add_parser("sources", help="list registered photo folders").set_defaults(fn=cmd_sources)
    s = sub.add_parser("index", help="scan photos (resumable, Ctrl+C to pause)")
    s.add_argument("--only", choices=["faces", "place", "text"])
    s.add_argument("--limit", type=int, help="process at most N photos this run")
    s.add_argument("--low-priority", action="store_true", help="keep the laptop responsive")
    s.set_defaults(fn=cmd_index)
    sub.add_parser("status", help="how much is done").set_defaults(fn=cmd_status)
    sub.add_parser("group-faces", help="group all faces into people (People page)").set_defaults(fn=cmd_group_faces)
    s = sub.add_parser("serve", help="open the search page")
    s.add_argument("--port", type=int, default=config.PORT)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("forget-everything", help="delete all Glimpse data (asks first)")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_forget)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
