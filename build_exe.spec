# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for console-free Windows single-file exe (AI-VTuber-Tool.exe).

Build on Windows 11 (Python 3.11):
  .venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-gui.txt
  .venv\Scripts\pyinstaller.exe --clean build_exe.spec

Note: Heavy Ollama / TTS models and character-pack/ remain OUTSIDE the .exe
      so character packs stay hot-swappable and the .exe stays lightweight (~35MB).
"""

block_cipher = None

a = Analysis(
    ["launch_gui.pyw"],
    pathex=["."],
    binaries=[],
    datas=[
        ("runtime/frontend", "runtime/frontend"),
        ("config", "config"),
    ],
    hiddenimports=[
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "edge_tts",
        "webview",
        "check_env",
        "runtime.paths",
        "runtime.updater",
        "runtime.server",
        "runtime.pack_loader",
        "runtime.brain_router",
        "runtime.tts_engine",
        "runtime.lipsync",
        "runtime.presets",
        "runtime.autostart",
        "runtime.hardware",
        "runtime.installer",
        "pipeline.live2d_bridge",
        "pipeline.psd_prep",
        "pipeline.auto_parts",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["torch", "tensorflow", "matplotlib", "scipy", "cv2"],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AI-VTuber-Tool",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # --noconsole: no black CMD window
    disable_windowed_traceback=False,
    target_arch=None,
)
