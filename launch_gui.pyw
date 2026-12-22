"""콘솔 창 없는 Windows 네이티브 데스크톱 앱 진입점 (pywebview + 백그라운드 uvicorn).

- 검은 CMD 창 없이 바로 데스크톱 창으로 열립니다.
- 창을 닫으면 백그라운드 AI 런타임 서버도 자동 종료됩니다.
- 무거운 Ollama 및 음성 모델은 .exe 밖(외부 Ollama / character-pack/)에서 관리합니다.
"""
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

# PyInstaller frozen exe uses executable's parent for external character-pack/ & logs/
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent

os.chdir(str(APP_DIR))
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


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


def main() -> None:
    port = _find_free_port(8765)
    os.environ["VTUBER_PORT"] = str(port)
    os.environ["PYTHONIOENCODING"] = "utf-8"

    import uvicorn
    from runtime.server import app

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()

    base_url = f"http://127.0.0.1:{port}"
    _wait_ready(f"{base_url}/api/health", timeout_sec=15.0)

    try:
        import webview  # type: ignore

        webview.create_window(
            "AI 버튜버 제작 툴 v1.1",
            f"{base_url}/?pack=aki",
            width=1280,
            height=840,
            min_size=(960, 680),
        )
        webview.start()
    except ImportError:
        # Fallback if pywebview is not installed yet
        webbrowser.open(f"{base_url}/?pack=aki")
        try:
            while srv_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        server.should_exit = True
        srv_thread.join(timeout=3.0)


if __name__ == "__main__":
    main()
