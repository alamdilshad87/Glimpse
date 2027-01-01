# Glimpse

_The app was called PhotoFinder before; the `photofinder.bat` commands keep that name._

Find photos on your photo drive by **person**, **group of people**, **place**, or **words**.
Runs only on this PC, offline. Your photo drives are only ever **read**: nothing is deleted,
moved, renamed or written there.

## Download (Windows 10 or 11, 64-bit)

1. Open the [latest release](https://github.com/alamdilshad87/Glimpse/releases/latest) and download `Glimpse-Setup-1.0.0.exe`.
2. Double-click it. Windows may say "Windows protected your PC" because the file isn't signed:
   click **More info**, then **Run anyway**.
3. Open Glimpse, let it download its AI models (about 1 GB, once only), choose your photo folders and start the scan.

Glimpse is free and not for commercial use. The face models it downloads come from
[InsightFace](https://github.com/deepinsight/insightface), which provides them for non-commercial research purposes only.
Your photos never leave your PC.

The rest of this page is for running Glimpse from its source code.

## First-time setup

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python scripts\download_models.py      # the only step that uses the internet
.venv\Scripts\opt_in_out.exe --opt_out                # turn off OpenVINO telemetry
```

## Use

Run these from `D:\Projects\Glimpse`:

```powershell
.\photofinder.bat add-drive "G:\"             # register a photo folder (read-only), once
.\photofinder.bat index --low-priority        # faces, then place, then text; Ctrl+C to pause, run again to continue
.\photofinder.bat index --only place          # just one step (faces | place | text)
.\photofinder.bat status                      # what's done, what was skipped and why
.\photofinder.bat group-faces                 # regroup faces into people (also runs after index)
.\photofinder.bat serve                       # open the search page (or double-click start_photofinder.bat)
.\photofinder.bat forget-everything           # delete ALL Glimpse data (photos untouched)
```

How the steps work:
- **faces** reads each photo from the drive once (slowest, ~0.5 s/photo) and saves a small thumbnail.
- **place** and **text** read only those saved thumbnails (~0.07 s/photo each), so they are fast
  and work with the photo drive unplugged. They only see photos the faces step has finished.

## The search page

Pick what to search by on the left:
- **Person:** drop (or paste) a photo of someone. If it has several faces, click the one you mean.
  Results come as **Strong matches** and **Possible matches**; the **Strictness** slider shows more or
  fewer. Add more photos of them, or press **Yes, this is them** in the big view, for better results.
  Type a name and **Save** to keep them under **Saved people**.
- **Group:** drop a group photo and tick the people (or click saved people).
  **All together** = photos with everyone; **Any of them** = photos with at least one.
- **Place:** drop a photo of a building or place. Drag a box over the building to ignore people in
  front. If the photo has a GPS location, photos taken within ~200 m rank higher.
- **Words:** type what is in the photo in English, e.g. `beach sunset`, `birthday cake`, `stage lights`.

**Filters** (left panel): date range, folder name, only photos with GPS.

Click a result for the big view (← → to browse). Tick photos (Ctrl/Shift+click for several, Ctrl+A for
all), then **Copy to folder…** in the bar at the bottom. Copying never overwrites and never writes into
a photo drive; afterwards **Open folder** shows the copies. Search works with the photo drive unplugged;
only the full-size view, Show in folder and Copy need it plugged in. Press **?** for all shortcuts.

Top bar:
- **People:** all faces grouped into people automatically. Click a face to see all their photos; type
  a name under it to name that person (it also becomes a saved person). Same name on two groups = same
  person. Groups update after each `index`, or press **Update groups**.
- **Duplicates:** exact copies and near-copies (burst shots, resized copies), with a **How similar**
  slider. Listed only: Glimpse never deletes anything.
- The **photos** chip shows which drives are connected and how much is ready, with **Check for new photos**.
  While the page is open, plugging a photo drive back in also indexes its new photos in the background.
  Only one scan can run at a time.

Light and dark themes follow your Windows setting.

## Data

Everything Glimpse creates is in `D:\Projects\Glimpse\data\` (database, fingerprints, thumbnails).
Deleting that folder forgets everything.

AI engine: Intel GPU via OpenVINO when available, otherwise CPU. To force one, set
`$env:PHOTOFINDER_DEVICE = "cpu"` (or `gpu`) before running.

Models: InsightFace buffalo_l (faces, non-commercial licence), DINOv2-small (place, Apache-2.0),
CLIP ViT-B/32 (text, MIT).

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```
