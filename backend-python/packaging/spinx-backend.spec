# PyInstaller spec for the Python sidecar, built as ONE FOLDER:
#   dist/spinx-backend/spinx-backend.exe + dist/spinx-backend/_internal/...
#
#   uv run --group package pyinstaller packaging/spinx-backend.spec --noconfirm \
#       --distpath dist --workpath build/pyinstaller
#
# One folder rather than one file: a one-file exe unpacks ~300 MB to %TEMP% at every start and
# leaves the copy behind when the process is killed (the app kills the sidecar's job object on
# a crash). The Tauri bundle ships this folder as resources under `sidecar/`.
# ruff: noqa
from pathlib import Path

import rapidocr
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

SPEC_DIR = Path(SPECPATH)  # noqa: F821 - defined by PyInstaller
BACKEND = SPEC_DIR.parent
ICON = BACKEND.parent / "frontend-rust" / "src-tauri" / "icons" / "icon.ico"

# Only the OCR models the app uses (PP-OCRv5 mobile detector + Latin recognizer; the angle
# classifier is initialised by RapidOCR even when unused). Other models would add ~30 MB.
OCR_DIR = Path(rapidocr.__file__).parent
OCR_MODELS = [
    "ch_PP-OCRv5_det_mobile.onnx",
    "latin_PP-OCRv5_rec_mobile.onnx",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
]
missing = [m for m in OCR_MODELS if not (OCR_DIR / "models" / m).is_file()]
if missing:
    raise SystemExit(
        f"Thiếu model OCR {missing} trong {OCR_DIR / 'models'}: chạy một lần OCR ở chế độ dev "
        "(uv run python -m spinx_backend.tools.ocr_samples) để RapidOCR tải về."
    )

datas = collect_data_files("rapidocr", includes=["*.yaml"])
datas += [(str(OCR_DIR / "models" / m), "rapidocr/models") for m in OCR_MODELS]
datas += copy_metadata("spinx-backend")  # spinx_backend.__version__ reads it

hiddenimports = collect_submodules("uvicorn")  # loops/protocols are imported by name

excludes = [
    # RapidOCR's other inference engines (not installed; never imported with onnxruntime)
    "torch", "paddle", "openvino", "tensorrt", "MNN",
    # development tools and GUI toolkits pulled in by optional imports
    "tkinter", "matplotlib", "IPython", "pytest", "mypy", "ruff", "PyInstaller",
]

a = Analysis(  # noqa: F821
    [str(SPEC_DIR / "sidecar_entry.py")],
    pathex=[str(BACKEND / "src"), str(BACKEND.parent / "packages" / "spinx-contracts" / "src")],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excludes,
    noarchive=False,
    optimize=0,  # keep asserts: same behaviour as the tested `python -m spinx_backend`
)


def _keep(entry):
    """Drop large files the app never loads."""
    dest = entry[0].replace("\\", "/")
    if dest.startswith("cv2/opencv_videoio_ffmpeg"):  # video I/O; OCR only reads images
        return False
    if dest.startswith("pymupdf/layout/") and dest.endswith(".onnx"):  # pymupdf4llm layout AI
        return False
    return not dest.startswith("pymupdf/mupdf-devel/")  # C headers/libs for building


a.binaries = [b for b in a.binaries if _keep(b)]
a.datas = [d for d in a.datas if _keep(d)]

pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="spinx-backend",
    console=True,  # stdin/stdout are the bootstrap/handshake pipes; Rust hides the window
    icon=str(ICON) if ICON.is_file() else None,
    upx=False,
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    name="spinx-backend",
    upx=False,
)
