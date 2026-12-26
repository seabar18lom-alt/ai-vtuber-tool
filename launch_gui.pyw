"""콘솔 창 없는 Windows 네이티브 데스크톱 앱 진입점 (pywebview + 백그라운드 uvicorn).

- 검은 CMD 창 없이 바로 데스크톱 창으로 열립니다.
- 창을 닫거나 자동 업데이트가 종료를 요청하면 백그라운드 AI 런타임 서버도 자동 종료됩니다.
- 무거운 Ollama 및 음성 모델과 character-pack/은 .exe 밖에서 관리합니다.
- 실행 중 예기치 않은 오류가 나면 logs/gui_*.log에 기록하고 한국어 원인 안내를 띄웁니다.
"""
from __future__ import annotations

import logging
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

if getattr(sys, "frozen", False):
    _exe_dir = Path(sys.executable).resolve().parent
    if _exe_dir.name.lower() == "dist" and (
        (_exe_dir.parent / "character-pack").exists() or (_exe_dir.parent / "config").exists()
    ):
        APP_DIR = _exe_dir.parent
    else:
        APP_DIR = _exe_dir
else:
    APP_DIR = Path(__file__).resolve().parent

os.chdir(str(APP_DIR))
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from runtime.paths import APP_VERSION, load_app_config, setup_file_logging  # noqa: E402


def _find_free_port(preferred: int = 8765) -> int:
    for p in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return preferred


def _wait_ready(url: str, timeout_sec: float = 15.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


def _show_fatal_error_korean(title: str, message: str) -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
            return
        except Exception:
            pass
    try:
        sys.stderr.write(f"[{title}] {message}\n")
    except Exception:
        pass


def main() -> int:
    log_path = setup_file_logging("gui", base_dir=APP_DIR)
    logger = logging.getLogger("vtuber.gui")
    logger.info("AI 버튜버 제작 툴 v%s GUI 시작 (APP_DIR=%s)", APP_VERSION, APP_DIR)

    try:
        app_cfg = load_app_config(APP_DIR)
        preferred_port = int(app_cfg.get("port") or 8765)
        default_pack = str(app_cfg.get("default_pack") or "aki")
        port = _find_free_port(preferred_port)
        os.environ["VTUBER_PORT"] = str(port)
        os.environ["VTUBER_DEFAULT_PACK"] = default_pack
        os.environ["PYTHONIOENCODING"] = "utf-8"
        os.environ["PYTHONUTF8"] = "1"
        os.environ["VTUBER_LOG_FILE"] = str(log_path)

        import uvicorn
        from runtime.server import app, set_shutdown_callback

        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        srv_thread = threading.Thread(target=server.run, daemon=True)
        srv_thread.start()

        base_url = f"http://127.0.0.1:{port}"
        if not _wait_ready(f"{base_url}/api/health", timeout_sec=15.0):
            raise RuntimeError(f"로컬 런타임 서버({base_url})가 15초 안에 준비되지 않았습니다.")

        window_holder: list[object] = []

        def _graceful_shutdown() -> None:
            logger.info("업데이트 또는 종료 요청으로 GUI 및 서버를 안전하게 종료합니다.")
            server.should_exit = True
            for win in list(window_holder):
                destroy_fn = getattr(win, "destroy", None)
                if callable(destroy_fn):
                    try:
                        destroy_fn()
                    except Exception:
                        pass

        set_shutdown_callback(_graceful_shutdown)

        try:
            import webview  # type: ignore

            win = webview.create_window(
                f"AI 버튜버 제작 툴 v{APP_VERSION}",
                f"{base_url}/?pack={default_pack}",
                width=1280,
                height=860,
                min_size=(960, 680),
            )
            window_holder.append(win)
            webview.start()
        except ImportError:
            logger.info("pywebview 미설치 — 기본 웹 브라우저로 엽니다.")
            if bool(app_cfg.get("open_browser", True)):
                webbrowser.open(f"{base_url}/?pack={default_pack}")
            try:
                while srv_thread.is_alive() and not server.should_exit:
                    time.sleep(0.5)
            except KeyboardInterrupt:
                pass
        finally:
            set_shutdown_callback(None)
            server.should_exit = True
            srv_thread.join(timeout=3.0)
        return 0
    except Exception as exc:
        detail = f"실행 중 오류가 발생했습니다({exc.__class__.__name__}: {exc}).\n로그 파일: {log_path}"
        logger.error("%s\n%s", detail, traceback.format_exc())
        _show_fatal_error_korean(f"AI 버튜버 제작 툴 v{APP_VERSION} 오류", detail)
        return 1


if __name__ == "__main__":
    sys.exit(main())
