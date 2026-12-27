# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec — AI-Agent-Runtime.exe (v3.1.0, 콘솔 없는 초경량 실행기 전용 번들).

포함: launch_runtime.pyw, runtime/* 중 실행기 모듈(preset_loader·worker_manager·runtime_server·
      brain_router·tts_engine·lipsync·autostart·updater·hardware), shared/{preset_store,safety},
      runtime/frontend 중 실행기 UI 5개 파일(runtime.html·runtime.js·runtime.css·obs.html·avatar.js), aki 시드.
제외(코드 수준 0% 계약): pipeline/(자동 파츠·PSD·리깅 브리지), studio/(제작툴 셸·PSD 감시·그리기 API),
      runtime/server.py·presets.py·pack_loader.py·installer.py·check_env.py,
      runtime/frontend 중 studio.html·studio.js·studio.css·paint.html·paint.js·paint.css·index.html·app.js·studio_editor.js 등 제작툴 자산.

Build on Windows 11 (Python 3.11):
  .venv\\Scripts\\python.exe -m pip install -r requirements.txt -r requirements-gui.txt
  .venv\\Scripts\\pyinstaller.exe --clean build_runtime.spec
"""

block_cipher = None

a = Analysis(
    ["launch_runtime.pyw"],
    pathex=["."],
    binaries=[],
    datas=[
        ("runtime/frontend/runtime.html", "runtime/frontend"),
        ("runtime/frontend/runtime.js", "runtime/frontend"),
        ("runtime/frontend/runtime.css", "runtime/frontend"),
        ("runtime/frontend/obs.html", "runtime/frontend"),
        ("runtime/frontend/avatar.js", "runtime/frontend"),
        ("config/default_config.json", "config"),
        ("character-pack/aki", "seed/aki"),
    ],
    hiddenimports=[
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "edge_tts",
        "webview",
        "shared.preset_store",
        "shared.safety",
        "runtime.paths",
        "runtime.preset_loader",
        "runtime.worker_manager",
        "runtime.runtime_server",
        "runtime.brain_router",
        "runtime.tts_engine",
        "runtime.lipsync",
        "runtime.autostart",
        "runtime.updater",
        "runtime.auto_update",
        "runtime.hardware",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pipeline",
        "studio",
        "runtime.server",
        "runtime.presets",
        "runtime.pack_loader",
        "runtime.installer",
        "runtime.setup_helper",
        "runtime.run_helper",
        "check_env",
        "torch", "tensorflow", "matplotlib", "scipy", "cv2", "numpy", "pandas",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AI-Agent-Runtime",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # --noconsole: 검은 CMD 창 없음
    disable_windowed_traceback=False,
    target_arch=None,
)
