# PyInstaller spec for the FastAPI backend. Freezes api.py + the file_watcher
# package into a standalone app folder so end users don't need Python
# installed. Run from the repo root:
#   pyinstaller packaging/api.spec --distpath packaging/dist --workpath packaging/build
#
# Deliberately onedir, not onefile: onefile self-extracts its ~200MB payload
# to a temp dir on EVERY launch, which took ~85s before the embedding model
# even started loading (torch + transformers are large). onedir unpacks once
# at build time, so launches only pay the actual model-load cost (~5-10s).
# See packaging/README.md for how this is bundled into the Tauri app as a
# resource (not a sidecar, since it's a folder, not a single binary).
#
# Heavy ML deps (torch, sentence-transformers, transformers, tokenizers) need
# explicit collect_all: PyInstaller's static import analysis misses their
# dynamic/C-extension loading and data files (tokenizer configs, etc).

import os

from PyInstaller.utils.hooks import collect_all

REPO_ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

datas = []
binaries = []
hiddenimports = []

for pkg in [
    "torch",
    "sentence_transformers",
    "transformers",
    "tokenizers",
    "safetensors",
    "huggingface_hub",
    "PIL",
    "pytesseract",
    "fitz",  # PyMuPDF
    "docx",  # python-docx
    "striprtf",
    "charset_normalizer",
    "watchdog",
    "yaml",
    "uvicorn",
    "fastapi",
    "starlette",
]:
    pkg_datas, pkg_binaries, pkg_hiddenimports = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hiddenimports

a = Analysis(
    [os.path.join(REPO_ROOT, "api.py")],
    pathex=[REPO_ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "tkinter"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="api",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="api",
)
