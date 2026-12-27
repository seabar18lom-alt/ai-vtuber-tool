# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec — AI-Character-Studio.exe (v3.0.2, 콘솔 없는 도킹형 전문 제작툴 번들).

포함: launch_studio.pyw, runtime/server.py(v2.4.0 파이프라인 API + Studio v3 라우터 포함),
      pipeline/{auto_parts,psd_prep,live2d_bridge}, studio/{studio_api,psd_watch},
      runtime/frontend 전체(studio.html·studio.js·studio.css·paint.html·paint.js·paint.css·
      index.html·app.js·avatar.js·studio_editor.js·setup_wizard.js·styles.css·obs.html),
      aki 내장 파츠 41장(시드 원본), config, check_env.
런타임 렌더러(Live2D Cubism Core)는 번들하지 않는다(THIRD_PARTY_NOTICES 참고).

Build on Windows 11 (Python 3.11):
  .venv\\Scripts\\python.exe -m pip install -r requirements.txt -r requirements-gui.txt
  .venv\\Scripts\\pyinstaller.exe --clean build_studio.spec
"""

block_cipher = None

a = Analysis(
    ["launch_studio.pyw"],
    pathex=["."],
    binaries=[],
    datas=[
        ("runtime/frontend", "runtime/frontend"),
        ("config", "config"),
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
        "check_env",
        "shared.preset_store",
        "shared.safety",
        "runtime.paths",
        "runtime.server",
        "runtime.pack_loader",
        "runtime.brain_router",
        "runtime.tts_engine",
        "runtime.lipsync",
        "runtime.presets",
        "runtime.autostart",
        "runtime.hardware",
        "runtime.installer",
        "runtime.updater",
        "runtime.auto_update",
        "studio.studio_api",
        "studio.psd_watch",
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
    name="AI-Character-Studio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # --noconsole: 검은 CMD 창 없음
    disable_windowed_traceback=False,
    target_arch=None,
)
