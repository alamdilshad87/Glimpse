# Glimpse installer (Windows app)

This folder turns Glimpse into a normal Windows app that friends can install
with a **Glimpse-Setup.exe**. No Python, no PowerShell.

It is a separate copy of the program (`app\photofinder`). The main project in
`D:\Projects\Glimpse` is not touched by anything here.

## What your friend gets

1. Run `Glimpse-Setup-1.0.0.exe`, then click Next → Install → Finish. No admin rights are
   needed. It installs into `%LOCALAPPDATA%\Programs\Glimpse`, with a Start-menu entry and
   an optional desktop icon.
2. Glimpse opens in its own window and shows a welcome screen in three steps:
   1. **Download AI.** About 980 MB, once only. Every file is checked against a fixed checksum.
   2. **Choose folders.** Use *Add folder…* or paste a path. Whole drives work too.
   3. **Start scanning.** The scan runs in the background at low priority, and they can search
      while it runs.
3. The **Folders** tab is where they add and remove folders, pause and resume the scan, and
   download any missing models.
4. Closing the window while a scan runs keeps it scanning, with a tray icon next to the clock.
   The tray menu offers Open, Pause/Scan and Quit. With no scan running, closing the window
   quits the app.

The app's own data (AI models and search index) lives in `%LOCALAPPDATA%\Glimpse` (or in `%LOCALAPPDATA%\PhotoFinder`, if a build from before the rename already created that folder).
Uninstalling asks whether to delete it. Photos are never touched.

### Crash-safe scanning

The scan runs in a separate worker process (`Glimpse.exe --worker`). If a photo or a
graphics-driver hiccup crashes it, the app takes these steps:

1. It reads the crash journal to see which photos were mid-way.
2. It re-checks just those photos one at a time.
3. It skips the one photo that crashes again, marking it "crashed the scanner".
4. It carries on with the rest automatically.

## How to build

```
build.bat
```

The script does three things:

1. On first run, it creates `.buildenv` (Python 3.14) and installs `requirements-build.txt`.
2. It runs PyInstaller with `Glimpse.spec`, which produces the app folder `dist\Glimpse\`.
3. It runs Inno Setup with `Glimpse.iss`, which produces `output\Glimpse-Setup-1.0.0.exe`.

Inno Setup 6 must be installed (`winget install JRSoftware.InnoSetup`).

To try the app without installing, run `dist\Glimpse\Glimpse.exe`.

## Files

| File | What it is |
|---|---|
| `app\photofinder\` | Copy of the program, plus the installed-app parts below |
| `app\photofinder\desktop.py` | App entry: server, app window (Edge app mode), tray, single instance |
| `app\photofinder\scanjob.py` | Crash-safe scan worker and its supervisor |
| `app\photofinder\setup_models.py` | First-run model download with progress and checksums |
| `app\photofinder\web\static\setup.js` | Welcome screen and Folders page |
| `Glimpse.spec` | PyInstaller recipe |
| `Glimpse.iss` | Inno Setup recipe (per-user install, uninstall asks about data) |
| `LICENSE.txt` | Shown during install: privacy, non-commercial use, third-party licences |
| `_test\` | Fake test photos and a test data folder (safe to delete) |

## Good to know

- **"Windows protected your PC."** The installer isn't code-signed, so Windows SmartScreen
  shows this the first time. Click **More info**, then **Run anyway**. Removing the warning
  needs a paid code-signing certificate.
- **Size.** The installer is about 90 MB, and the installed app about 375 MB. The AI models (about 985 MB) are downloaded on first start,
  not bundled.
- **Licence.** The face model (InsightFace buffalo_l) is for non-commercial use only. Share
  Glimpse for free; don't sell it.
- **Security.** The server listens on 127.0.0.1 only. It refuses requests from other
  websites (Origin check) and other host names (DNS-rebinding check).
