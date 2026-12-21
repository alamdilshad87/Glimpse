# PhotoFinder — Architecture Plan

Status: **PLAN ONLY. No code is written yet.** Please read, answer the open
questions in section 12, and confirm before we start building.

---

## 1. What PhotoFinder does

PhotoFinder is a small program that runs **only on your laptop**. It looks at
all the photos on your photo hard drive one time ("indexing"), remembers what
it saw, and then lets you search your photos in a web page that opens in your
own browser (it is not a website on the internet).

It works like the "People" feature on a phone, but on your own PC, offline.

### The 4 search modes

| Mode | You give it | You get back |
|---|---|---|
| **A. Person** | One photo of a person (you, a friend, a family member) | All photos where that person appears |
| **B. Group** | One photo with 2–3 (or more) people | PhotoFinder shows each face it found, with a checkbox. You tick the people you want, then choose **ALL** (photos with every ticked person together) or **ANY** (photos with at least one of them) |
| **C. Place** | A photo of a building or place | Photos of the same building or place. If photos have GPS location in them, nearby photos get a bonus |
| **D. Text** (bonus) | Words like "beach sunset", "birthday cake", "snow" | Photos that match the words |

After any search you can: look at the results as thumbnails, move a
**"how strict" slider** to see more or fewer results, select photos, and press
**"Copy to folder"**. Copying never changes or removes the original photos.

### The 3 promises

1. **Nothing is deleted, moved or renamed.** The photo drive is only *read*.
2. **Nothing leaves your PC.** After the one-time model download, the program
   works with no internet at all. No accounts, no cloud, no tracking.
3. **Easy to forget everything.** All the data PhotoFinder creates lives in one
   folder. Delete that folder and every face record is gone.

---

## 2. The two parts of the program

```
   PHOTO DRIVE (read-only)                    LAPTOP
  ┌─────────────────────┐        ┌──────────────────────────────────────┐
  │ E:\Photos\...        │ read   │  1. INDEXER (runs once, then updates) │
  │  51,438 files        │──────▶ │     - finds photos                   │
  │  168 folders         │        │     - finds faces, makes "fingerprints"│
  └─────────────────────┘        │     - makes small thumbnails          │
            ▲                     │     - saves everything to data\       │
            │ read (copy only)    │                                      │
            │                     │  data\  (database + thumbnails)       │
            │                     │                                      │
            │                     │  2. SEARCH APP (web page on           │
            └─────────────────────│     http://127.0.0.1:8000)            │
                                  │     - you drop a photo                │
                                  │     - it compares fingerprints        │
                                  │     - shows results, copies selected  │
                                  └──────────────────────────────────────┘
```

### 2.1 Indexer (command-line tool)

- You run it once for the first big scan. It can take many hours (see
  section 9), so:
  - **Resumable:** you can stop it (Ctrl+C, close the laptop, unplug the
    drive) and later it continues where it stopped. Nothing is done twice.
  - **Incremental:** next time, it only looks at photos that are new or
    changed, and notes photos that were removed. This is fast (minutes).
- It shows progress: files done / total, speed, time left.
- It can be told which parts to run: `faces` only first (fastest, most
  useful), then `places` and `text` later.

Planned commands (names may change slightly):

```
photofinder add-drive E:\Photos      # register a photo folder (read-only)
photofinder index                    # scan everything (resumable)
photofinder index --only faces       # only the face part
photofinder status                   # how much is done
photofinder serve                    # start the search web page
photofinder forget-everything        # delete all PhotoFinder data (asks first)
```

### 2.2 Search app (local web page)

- A small Python web server (FastAPI) that listens **only on 127.0.0.1**
  (your own computer). Other computers on your Wi-Fi cannot open it.
- One simple HTML page, no outside internet files (no CDN fonts or scripts):
  - Drag-and-drop box for the query photo, or a text box for text search.
  - For group photos: the found faces are shown as small round pictures with
    checkboxes, plus an **ALL / ANY** switch.
  - Result grid of thumbnails, sorted best match first.
  - "Sure" results and "Maybe" results shown in two sections.
  - Strictness slider (changes results instantly, no new scan).
  - Click a thumbnail → bigger view + file path + date + "open folder".
  - Select all / select some → **Copy to folder** (you choose the folder).
- Search works **even when the photo drive is unplugged**, because the
  thumbnails are stored on the laptop. Only "Copy" and "open full size" need
  the drive plugged in.

---

## 3. The AI models (all run on the CPU, offline)

| Job | Model | What it produces | Size on disk |
|---|---|---|---|
| Find faces | InsightFace **buffalo_l** detector (SCRFD, RetinaFace family) | Box + 5 points (eyes, nose, mouth) for each face | ~17 MB |
| Face "fingerprint" | InsightFace **ArcFace** (w600k_r50) | 512 numbers per face | ~170 MB |
| Same building / place | **DINOv2** ViT-S/14 (small) — option: ViT-B/14 (base, better, slower) | 384 (S) or 768 (B) numbers per photo | ~90 MB / ~350 MB |
| Text search | **CLIP** ViT-B/32 or **SigLIP** base, **English only** (confirmed) | 512–768 numbers per photo | ~350–600 MB |

A "fingerprint" (also called an *embedding*) is a list of numbers. Two photos
of the same face (or the same building) give fingerprints that are close to
each other. Searching = finding the closest fingerprints.

How they run:

- All models run with **ONNX Runtime on the CPU**. This is fast on Intel CPUs
  and does not need an NVIDIA card.
- **Optional speed-up:** **OpenVINO** (Intel's own engine) can use the Intel
  UHD graphics inside your i7-10510U, or just run faster on the CPU. Expected
  1.5–2× faster. We add it as a switch later; the program works without it.
- Models are downloaded **one time** by a setup script into
  `D:\Projects\Glimpse\models\`. After that the program sets "offline mode" and
  never tries to connect to the internet.
- Note: the InsightFace pre-trained models are licensed for **non-commercial
  use**. Personal use at home is fine.

Note on installation: the `insightface` Python package sometimes needs
Microsoft C++ Build Tools to install on Windows. To avoid that problem, plan
is to use the InsightFace **model files** directly with ONNX Runtime and a
small amount of our own code (face alignment is ~30 lines with OpenCV). If the
package installs easily, we may use it instead.

---

## 4. Where data is stored, and what it looks like

### 4.1 Location

Everything PhotoFinder creates goes in **one folder on the laptop**, by
default:

```
D:\Projects\Glimpse\data\
```

> **Confirmed:** `D:` is the laptop's internal SSD. The database, fingerprints
> and thumbnails live in `D:\Projects\Glimpse\data` (fast SSD = fast search).
> Photos come from **any other source** (the HDD, a USB drive, another folder).
> PhotoFinder must **never** write to a photo source. The program checks this
> itself and refuses to write its data to a registered photo source.

### 4.2 Database (SQLite — one file, `data\photofinder.db`)

SQLite is a simple database stored as a single file. No server needed.

**drives** — each photo drive/folder you register
| column | meaning |
|---|---|
| id | number |
| volume_serial | the drive's hardware ID (does not change when the letter changes) |
| volume_label | drive name, e.g. "MyPassport" |
| root_rel | the photo folder inside the drive, e.g. `Photos\` |
| last_letter | last seen letter, e.g. `E:` (only a hint) |
| added_at, last_seen_at | dates |

**photos** — one row per image file
| column | meaning |
|---|---|
| id | number |
| drive_id | which drive |
| rel_path | path **relative to the drive root**, e.g. `Photos\2019\Trip\IMG_0012.jpg` |
| size_bytes, mtime | to notice changes |
| quick_hash | hash of file size + first & last 64 KB (fast "same file?" check) |
| full_hash | optional full SHA-1, for duplicate finder (later) |
| width, height | real size after rotation |
| taken_at | date from EXIF, else file date |
| gps_lat, gps_lon | from EXIF, if present |
| camera | from EXIF, if present |
| status | `pending` / `done` / `skipped` / `error` / `missing` |
| skip_reason | e.g. "too small", "not an image", "can't decode" |
| faces_done, place_done, text_done | which steps finished (so steps can run separately) |
| thumb_path | path of thumbnail in `data\thumbs\` |

**faces** — one row per face found
| column | meaning |
|---|---|
| id | number |
| photo_id | which photo |
| box (x1, y1, x2, y2) | where the face is in the photo |
| landmarks | 5 points |
| det_score | how sure the detector is it is a face |
| face_size | face width in pixels (small faces are less reliable) |
| emb_row | row number in the face fingerprint file |
| person_id | (later, v5) which "person group" it belongs to |

**image_embeddings** — fingerprints of the whole photo
| column | meaning |
|---|---|
| photo_id | which photo |
| kind | `dinov2` or `clip` |
| model_version | to rebuild if we change model |
| emb_row | row number in the matching fingerprint file |

**index_runs** — history of each scan
| column | meaning |
|---|---|
| id, started_at, finished_at | when |
| drive_id | which drive |
| files_seen / new / changed / missing / errors | counts |
| settings | which steps, which models |

**people** (later, v5) — optional names you give to face groups.

**settings** — key/value table for thresholds and options.

### 4.3 Fingerprint files

The fingerprints themselves are stored as plain number arrays (NumPy `.npy`
files, float32, normalised), because this is much faster to search than rows
in a database:

```
data\vectors\faces_arcface.npy        ~100,000 faces × 512  ≈ 200 MB
data\vectors\place_dinov2_s.npy        51,438 photos × 384  ≈  80 MB
data\vectors\text_clip.npy             51,438 photos × 512  ≈ 105 MB
```

When searching, these are loaded into memory and compared using a single
matrix multiplication. For ~100,000 faces this takes **a few milliseconds**.
**FAISS is not needed at this size**; we keep it as an option if the
collection grows past ~1 million faces.

(During indexing, new fingerprints are appended in small "chunk" files, and
merged into the big file at the end. This keeps resume safe.)

### 4.4 Thumbnails

- `data\thumbs\ab\cd\<photo_id>.webp` — 320 px long side, WebP, ~15–25 KB each.
- `data\facethumbs\<face_id>.webp` — small 112 px face crops, for the group
  picker and the "People" view later.
- Total for 51k photos: about **0.8–1.3 GB**.

---

## 5. Handling the photo drive

- **Drive identity:** each drive is remembered by its **volume serial number**
  (a hardware/format ID), not by its letter. If Windows gives it `E:` today and
  `F:` tomorrow, PhotoFinder still knows it is the same drive.
- **Paths are stored relative** to the drive root, so letter changes do not
  matter.
- **Drive unplugged:** search still works (thumbnails + fingerprints are on
  the laptop). Results show a small "drive not connected" note, and the Copy
  button asks you to plug in the drive.
- **Drive plugged back in:** the search app notices (checks every ~30 seconds)
  and runs a **quick rescan** in the background: it lists the folders, compares
  file size + date with the database, and only processes new or changed files.
  Files that are gone are marked `missing` (not deleted from the database
  straight away, in case it was a mistake; they are hidden from results).
- **Nested folders:** all sub-folders are scanned (168 folders is no problem).
  Hidden/system folders (`$RECYCLE.BIN`, `System Volume Information`) are
  skipped.
- **HDD friendly:** a hard disk is slow when it jumps around. The indexer reads
  files **in folder order, one at a time, by one reader thread**, so the disk
  head moves smoothly.
- **Several drives:** supported from the start (each has its own row in
  `drives`).

---

## 6. Indexing pipeline (step by step)

### 6.1 Find files

1. Walk all folders under the registered photo folder.
2. Keep only real photo types (**confirmed with you**):
   - normal: `.jpg .jpeg .png .webp`
   - iPhone: `.heic .heif` (through the `pillow-heif` plugin)
   - camera RAW: `.cr2 .cr3 .nef .arw .dng .orf .rw2 .raf` (through `rawpy`).
     For speed, PhotoFinder reads the full-size JPEG preview that the camera
     stores inside each RAW file, instead of developing the whole RAW. If the
     same photo exists as both RAW and JPEG (same name, same folder), it is
     indexed once and both files are linked.
   - **Skipped:** videos, GIFs, stickers, icons, screenshots-sized tiny
     images, `.bmp/.tif` and anything that is not a photo.
3. Skip very small files/images: less than ~20 KB **or** shorter side less
   than ~200 px (stickers, icons, WhatsApp emoji images). Also skip animated
   images (animated WebP/PNG stickers). Recorded as `skipped` with a reason,
   so you can see them in `status`.
4. Compare with database: unchanged files are skipped; new/changed files are
   queued.
5. Optional: files with the same `quick_hash` (exact duplicates) are processed
   only once and linked.

### 6.2 Process each photo (read the file **once**, do everything)

```
[Reader thread]  →  queue  →  [Decode workers ×3]  →  queue  →  [AI worker]  →  [DB writer]
 reads bytes          (bounded)  open image, fix         (bounded)  faces, DINOv2,    saves in
 from the HDD                    rotation, resize                    CLIP             batches
```

- **Producer/consumer:** while the AI is busy with photo N, the disk is
  already reading photo N+1, N+2… The queues have a size limit (e.g. 16) so
  memory stays low.
- **Decode:** Pillow opens the file. For big JPEGs we use Pillow's "draft"
  mode which decodes directly at a smaller size — much faster.
- **Rotation fix:** EXIF orientation is applied (otherwise sideways faces are
  missed).
- **Resize:** a working copy of max ~1600 px long side is made.
  - Face **detection** runs on a 640 px version (fast).
  - Face **alignment/fingerprint** uses the crop from the 1600 px version, so
    small faces in group photos still get a good fingerprint.
  - DINOv2 and CLIP use a 224 px version.
  - The thumbnail is made from the same image.
- **Face filtering:** faces with detector score below ~0.6 or smaller than
  ~40 px are not stored (too unreliable). This number is a setting.
- **EXIF:** date taken, GPS and camera model are read and stored.
- **Errors:** a broken file is logged as `error` with the reason, and the scan
  continues.

### 6.3 Checkpoints (resume)

- Results are written to the database in **batches of ~200 photos** inside a
  transaction. A photo is marked `done` only after its data is saved.
- If the program is stopped, at most the last unfinished batch is redone.
- SQLite runs in WAL mode so the search app can read while the indexer writes.
- Option: "low priority" mode so the laptop stays usable during indexing, and
  a "keep awake" option so Windows does not sleep in the middle.

---

## 7. How searching works

### 7.1 Person search (mode A)

1. Detect faces in your uploaded photo. If there is more than one face, you
   pick the face you mean (or it picks the biggest).
2. Make its 512-number fingerprint.
3. Compare with every stored face (cosine similarity, 1.0 = identical).
4. A photo's score = the best score of any face in it.
5. Bands (starting values, adjustable with the slider):
   - **Sure:** similarity ≥ 0.50
   - **Maybe:** 0.38 – 0.50
   - below 0.38: hidden
6. **Better results with more reference photos:** you can add 2–5 photos of
   the same person (different ages, glasses, angles). Each photo is compared
   to all references and gets the **highest** score. You can also click
   "Yes, this is them" on results to add them as references — results get
   better each time. (Saved as a named "person" if you want.)

### 7.2 Group search (mode B)

1. Detect all faces in the group photo; show them with checkboxes.
2. For each ticked person, find the set of photos that contain them (same as
   7.1, at the slider's strictness).
3. **ALL:** keep photos that are in *every* set (photos of them together).
   **ANY:** keep photos that are in *at least one* set.
4. A face in a photo can only count as one person (so two ticked people are
   not both matched to the same single face).
5. Ranking: for ALL, the photo score = the *lowest* of the people's scores
   (the weakest match decides). For ANY, the highest.

### 7.3 Place search (mode C)

1. Make the DINOv2 fingerprint of the uploaded photo.
2. Compare with every photo's DINOv2 fingerprint (cosine similarity).
3. **GPS boost:** if the uploaded photo *and* a stored photo both have GPS,
   - within ~200 m → score bonus (e.g. +0.10),
   - more than ~50 km away → small penalty.
   Photos without GPS are compared on looks only.
4. Option: draw a box on the uploaded photo to tell it "only this part matters"
   (useful when people stand in front of the building).
5. Show top results; the slider sets how many / how strict.

DINOv2 is used here (not CLIP) because it is better at "same exact object or
place", while CLIP is better at "same kind of thing".

### 7.4 Text search (mode D)

1. The CLIP text part turns your words into a fingerprint.
2. Compare with every photo's CLIP fingerprint.
3. Show the top 200, best first. Can be combined with filters (date range,
   folder, "has person X").

### 7.5 Filters for all modes (small extra)

Date range, folder, drive, "only photos with GPS".

### 7.6 Copy to folder

- You choose a destination folder (on the laptop, or another drive).
- Files are copied with `shutil.copy2` (keeps the original date).
- If a file with the same name already exists, a number is added
  (`IMG_0012 (2).jpg`) — **nothing is ever overwritten**.
- Option: keep the original sub-folder structure.
- The copy is checked (size compare) and a small report is shown.
- Copying **into** the photo drive is blocked by default (safety).

---

## 8. Safety and privacy rules (these are built into the code)

1. **Read-only photo drive.**
   - All access to photo files goes through one small module (`safe_fs.py`)
     that only has *read* functions (list folders, open file for reading,
     copy *from*). There is no delete/move/rename/write function in the
     program for the photo drive.
   - Files are opened in read-binary mode only. No EXIF is written, no
     thumbnails or `.db` files are placed next to the photos.
   - The program refuses to put its `data\` folder on a registered photo
     drive.
2. **Copy-only export,** never overwrite (section 7.6).
3. **No network after setup.**
   - Model download happens only in a separate setup script that you run
     once.
   - The main program sets offline mode for all libraries and does not import
     any upload/telemetry code.
   - The web server only listens on `127.0.0.1`.
   - The web page loads no files from the internet.
   - You can test this: run it with Wi-Fi off, it works the same.
4. **No telemetry, no accounts, no logs sent anywhere.**
5. **Face data is sensitive (biometric) data.**
   - It stays in `data\` on your laptop only.
   - `photofinder forget-everything` (or just deleting the `data\` folder)
     removes all faces, fingerprints and thumbnails. Your photos are not
     touched.
   - Option: delete only one person's references.
   - Tip: if the laptop is shared, keep the project folder inside your user
     account or on a BitLocker-encrypted drive.

---

## 9. Speed and storage estimates (your laptop)

Hardware: Intel i7-10510U (4 cores / 8 threads, laptop CPU, may slow down when
hot), Intel UHD graphics, no NVIDIA GPU. Photos on an HDD.

These are **estimates**; we will measure real speed on 200 photos first and
update them.

| Work | Time per photo | 51,438 photos |
|---|---|---|
| Read file from HDD + decode + thumbnail | ~0.1–0.2 s (overlaps with AI work) | — |
| **Faces only** (detect + fingerprint) | ~0.5–0.7 s | **~7–10 hours** |
| + DINOv2 small (place) | +~0.2–0.3 s | |
| + CLIP (text) | +~0.2–0.3 s | |
| **All modes together** | ~0.9–1.3 s | **~13–19 hours** |
| With OpenVINO | 1.5–2× faster | ~7–12 hours for all |

- Photos with many faces take longer (each face gets its own fingerprint).
- Plan: run faces first (overnight), use the app, then run place + text on
  another night. Each step can run on its own.
- Re-scans after the first time: only new photos, usually minutes.
- **Search speed after indexing:** about **1–2 seconds** (mostly the time to
  find the face in *your uploaded* photo). Comparing against all stored
  fingerprints is almost instant.
- **Laptop storage:** about **1–1.5 GB** in total (thumbnails ~1 GB,
  fingerprints ~0.4 GB, database ~50 MB) plus ~1 GB for the model files.
- **Memory (RAM):** about 2–3 GB while indexing, ~1 GB while searching.

---

## 10. Project folder layout

```
D:\Projects\Glimpse\                     (internal SSD — confirmed)
│  ARCHITECTURE.md                   this plan
│  README.md                         how to install & use (simple steps)
│  pyproject.toml / requirements.txt
│  start_photofinder.bat             double-click to open the search page
│
├─ photofinder\                      the program
│  ├─ config.py                      paths, thresholds, settings
│  ├─ safe_fs.py                     the ONLY code that touches the photo drive (read-only)
│  ├─ drives.py                      volume serial, letter lookup, plug/unplug check
│  ├─ db.py                          SQLite schema + queries
│  ├─ imaging.py                     open image, HEIC, EXIF, rotation, resize, thumbnails
│  ├─ models\
│  │  ├─ faces.py                    detector + alignment + ArcFace
│  │  ├─ place.py                    DINOv2
│  │  └─ text.py                     CLIP / SigLIP
│  ├─ indexer\
│  │  ├─ scan.py                     find new / changed / missing files
│  │  └─ pipeline.py                 reader → decoders → AI → writer
│  ├─ search\
│  │  ├─ vectors.py                  load .npy files, cosine search
│  │  ├─ person.py                   modes A and B
│  │  ├─ place.py                    mode C (+ GPS)
│  │  └─ text.py                     mode D
│  ├─ export.py                      safe copy to folder
│  ├─ web\
│  │  ├─ app.py                      FastAPI routes
│  │  └─ static\ index.html, app.js, style.css
│  └─ cli.py                         the `photofinder` commands
│
├─ scripts\
│  └─ download_models.py             the ONLY part that uses the internet (run once)
├─ models\                           downloaded model files (~1 GB)
├─ data\                             all created data — delete to forget everything
│  ├─ photofinder.db
│  ├─ vectors\
│  ├─ thumbs\
│  ├─ facethumbs\
│  └─ logs\
└─ tests\                            tests, including "photo drive is never written to"
```

### Tech stack

| Part | Choice |
|---|---|
| Language | **Python 3.14** (64-bit, already installed). First build step checks that every package installs on 3.14. If one does not (most likely `rawpy`, `onnxruntime` or `openvino`), we install Python 3.13 next to it only for this project's `venv` — your 3.14 stays as it is |
| Environment | a `venv` inside the project folder |
| Images | `Pillow`, `pillow-heif` (HEIC), `rawpy` (RAW), `opencv-python-headless` (face alignment), `numpy` |
| AI engine | `onnxruntime` (CPU); optional `openvino` |
| Face models | InsightFace buffalo_l ONNX files |
| Place / text models | DINOv2 and CLIP exported to ONNX once in the setup script (setup may use `torch` CPU + `transformers` / `open_clip` only for export; the main program does not need torch) |
| Database | `sqlite3` (built into Python) |
| Web | `fastapi`, `uvicorn`, `python-multipart`; plain HTML/CSS/JS page (no framework, no CDN) |
| CLI / progress | `typer` (or `argparse`), `tqdm` |
| Tests | `pytest` |

---

## 11. Build order (phases)

Each phase ends with something you can use and test.

**v1 — Indexer + person search + copy** (the most important part)
- Setup script, model download, drive registration by serial number.
- Resumable, incremental indexer: faces + thumbnails + EXIF.
- Test run on one small folder (~200 photos) first → measure real speed,
  check results with you, tune the thresholds.
- Then full run on all 51k photos.
- Search page: upload photo → sure/maybe results, slider, select, Copy.
- Multiple reference photos per person.

**v2 — Group search**
- Show all faces of the uploaded photo with checkboxes; ALL / ANY.

**v3 — Place search**
- DINOv2 step in the indexer (can run on its own over already-scanned photos).
- Place search with GPS boost; optional "select area" box.

**v4 — Text search**
- CLIP / SigLIP step; text box on the page (English).

**v5 — Extras**
- **"Group everyone"**: automatically group all faces into people (clustering),
  show a "People" page like a phone, let you name them.
- **Duplicate finder**: exact duplicates (same hash) and near-duplicates
  (very close DINOv2 fingerprints) — shown as a list only; you decide; the
  program still never deletes.
- OpenVINO speed-up switch.
- Filters (date, folder, GPS), map view of GPS photos, video support.
- Add your other photo drives (the design already supports many sources).

---

## 12. Decisions (all questions answered)

1. **Drives:** `D:` = laptop's internal SSD. Project and all data live in
   `D:\Projects\Glimpse\` (data in `D:\Projects\Glimpse\data`, needs ~2.5 GB free).
2. **Photo sources:** any other drive or folder (HDD, USB, …). PhotoFinder
   only reads them. You choose the folder with `add-drive`.
3. **File types:** JPG/PNG/WebP, **HEIC** and **RAW camera files** are
   indexed. **Videos are skipped** for now.
4. **More drives:** yes, there are others. We start with one drive and add the
   others later.
5. **Text search:** English only.
6. **Indexing time:** OK to run the laptop for long scans (overnight).
7. **Python:** 3.14 is installed and will be used (fallback 3.13 in the
   project `venv` only if a package does not support 3.14 yet).
8. **What counts as a photo:** only real photos. Stickers, GIFs, icons, tiny
   images and animated images are skipped.

---

*Next step: start v1 with a test on a small folder of ~200 photos — not the
whole drive.*
