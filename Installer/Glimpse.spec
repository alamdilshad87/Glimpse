# PyInstaller recipe for Glimpse.exe  ->  dist\Glimpse\ (one folder, fast start)
# Build with:  build.bat   (or: .buildenv\Scripts\pyinstaller Glimpse.spec --noconfirm)
from PyInstaller.utils.hooks import collect_all, collect_submodules

HERE = SPECPATH
APP = HERE + "\\app"

datas = [
    (APP + "\\photofinder\\web\\static", "photofinder\\web\\static"),
    (APP + "\\assets\\icon.png", "assets"),
]
binaries = []
hidden = collect_submodules("uvicorn") + ["pystray._win32", "multipart", "python_multipart"]

for pkg in ("openvino", "onnxruntime", "tokenizers", "pillow_heif", "rawpy"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hidden += h

# never ship the model converter or its telemetry; the app only runs models
excludes = ["openvino.tools", "openvino_telemetry", "pytest", "httpx", "matplotlib",
            "IPython", "jupyter", "notebook", "pandas", "scipy", "torch", "tensorflow"]
hidden = [h for h in hidden if not any(h == e or h.startswith(e + ".") for e in excludes)]

a = Analysis(
    [APP + "\\run_photofinder.py"],
    pathex=[APP],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=excludes,
    noarchive=False,
)
# Drop big parts the app never uses (~165 MB): the NPU compiler/plugin, model
# converters for other formats, link libraries and OpenCV's video (ffmpeg) support.
# Glimpse only runs ONNX models on the CPU or Intel GPU.
DROP = ("openvino_intel_npu", "openvino_tensorflow", "openvino_pytorch", "openvino_paddle",
        "openvino_gguf", "openvino_jax", "openvino.lib", "opencv_videoio_ffmpeg",
        "frontend\\tensorflow", "frontend\\pytorch", "frontend\\jax", "frontend\\paddle")


def keep(entry):
    name = entry[0].replace("/", "\\").lower()
    return not any(d.lower() in name for d in DROP)


a.binaries = [b for b in a.binaries if keep(b)]
a.datas = [d for d in a.datas if keep(d)]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Glimpse",
    icon=APP + "\\assets\\icon.ico",
    console=False,
    version=HERE + "\\version_info.txt",
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Glimpse", upx=False)
