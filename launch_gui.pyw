"""콘솔 창 없는 Windows 네이티브 데스크톱 앱 진입점 (pywebview 멀티 윈도우 + 백그라운드 uvicorn, v2.3.1).

- 검은 CMD 창 없이 바로 데스크톱 홈 런처로 열립니다.
- `생성 공간` 클릭 시 `pywebview` 멀티 윈도우(별도 팝업 창)로 생성 스튜디오를 엽니다.
- CLI 인수 `--preset <id>`, `--minimized`, `--pack <id>`를 지원해 Windows 시작 시 자동 실행과 연동됩니다.
- 무거운 Ollama 및 음성 모델과 character-pack/, agent-presets/는 .exe 밖에서 관리합니다.
- v2.3.1: PyInstaller 무콘솔(`console=False`) exe에서 `sys.stdout`/`sys.stderr`가 `None`이 되어
  uvicorn 기본 로깅 포매터(`isatty()`)가 죽던 오류를 막습니다(`_ensure_std_streams()` + `log_config=None`).
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import List, Optional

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
from runtime.presets import start_preset, validate_preset_id  # noqa: E402


def parse_launch_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"AI 버튜버 제작 툴 v{APP_VERSION} GUI 런처")
    parser.add_argument("--preset", default="", help="시작 시 자동 실행할 에이전트 프리셋 ID")
    parser.add_argument("--minimized", action="store_true", help="최소화/트레이 스타일로 조용히 시작")
    parser.add_argument("--pack", default="", help="기본 캐릭터 팩 ID")
    args, _unknown = parser.parse_known_args(argv)
    if args.preset:
        args.preset = validate_preset_id(args.preset)
    return args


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


def _ensure_std_streams() -> None:
    """무콘솔(`console=False`) exe에서 None이 되는 stdout/stderr를 안전한 devnull 스트림으로 보정한다.

    Windows PyInstaller `--noconsole` 빌드에서는 sys.stdout/sys.stderr가 None이라
    `stream.isatty()`나 `.write()`를 호출하는 서드파티 라이브러리가 죽을 수 있다.
    """
    for name in ("stdout", "stderr"):
        if getattr(sys, name, None) is None:
            try:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            except Exception:
                pass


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


class _DesktopWindowBridge:
    """pywebview 프론트엔드에서 별도 생성 스튜디오 팝업 창을 열기 위한 안전한 JS 브리지."""

    def __init__(self, base_url: str, window_holder: list[object], logger: logging.Logger) -> None:
        self._base_url = base_url
        self._window_holder = window_holder
        self._logger = logger
        self._studio_win: object | None = None

    def open_studio_popup(self, tab: str = "appearance", pack_id: str = "aki") -> dict:
        safe_tab = "intelligence" if str(tab).strip().lower() == "intelligence" else "appearance"
        safe_pack = urllib.parse.quote(str(pack_id or "aki").strip() or "aki")
        url = f"{self._base_url}/?view=studio&tab={safe_tab}&pack={safe_pack}"
        try:
            import webview  # type: ignore

            win = webview.create_window(
                f"생성 스튜디오 — AI 버튜버 제작 툴 v{APP_VERSION}",
                url,
                width=1340,
                height=880,
                min_size=(960, 680),
            )
            self._studio_win = win
            self._window_holder.append(win)
            return {"ok": True, "mode": "pywebview_window", "url": url}
        except Exception as exc:
            self._logger.warning("pywebview 팝업 창 열기 실패: %s", exc)
            return {"ok": False, "error": str(exc), "url": url}


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_std_streams()
    log_path = setup_file_logging("gui", base_dir=APP_DIR)
    logger = logging.getLogger("vtuber.gui")

    try:
        cli_args = parse_launch_args(argv)
        logger.info(
            "AI 버튜버 제작 툴 v%s GUI 시작 (APP_DIR=%s, preset=%s, minimized=%s)",
            APP_VERSION,
            APP_DIR,
            cli_args.preset or "-",
            cli_args.minimized,
        )

        app_cfg = load_app_config(APP_DIR)
        preferred_port = int(app_cfg.get("port") or 8765)
        default_pack = str(cli_args.pack or app_cfg.get("default_pack") or "aki")
        port = _find_free_port(preferred_port)
        os.environ["VTUBER_PORT"] = str(port)
        os.environ["VTUBER_DEFAULT_PACK"] = default_pack
        os.environ["PYTHONIOENCODING"] = "utf-8"
        os.environ["PYTHONUTF8"] = "1"
        os.environ["VTUBER_LOG_FILE"] = str(log_path)
        if cli_args.preset:
            os.environ["VTUBER_STARTUP_PRESET"] = cli_args.preset
        if cli_args.minimized:
            os.environ["VTUBER_START_MINIMIZED"] = "1"

        if cli_args.preset:
            try:
                started = start_preset(cli_args.preset, base_dir=APP_DIR)
                logger.info("시작 프리셋 자동 활성화 완료: %s (mode=%s)", started["preset_id"], started["mode"])
            except Exception as exc:
                logger.warning("시작 프리셋(%s) 자동 활성화 실패: %s", cli_args.preset, exc)

        import uvicorn
        from runtime.server import app, set_shutdown_callback

        # log_config=None: uvicorn 기본 LOGGING_CONFIG(DefaultFormatter → sys.stderr.isatty())를 쓰지 않고
        # setup_file_logging()이 구성한 루트 파일 로거를 그대로 사용한다.
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(config)
        srv_thread = threading.Thread(target=server.run, daemon=True)
        srv_thread.start()

        base_url = f"http://127.0.0.1:{port}"
        if not _wait_ready(f"{base_url}/api/health", timeout_sec=15.0):
            raise RuntimeError(f"로컬 런타임 서버({base_url})가 15초 안에 준비되지 않았습니다.")

        query = {"pack": default_pack}
        if cli_args.preset:
            query["preset"] = cli_args.preset
            query["view"] = "run"
        if cli_args.minimized:
            query["minimized"] = "1"
        start_url = f"{base_url}/?{urllib.parse.urlencode(query)}"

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

            bridge = _DesktopWindowBridge(base_url, window_holder, logger)
            win_kwargs = {
                "width": 1280,
                "height": 860,
                "min_size": (960, 680),
                "js_api": bridge,
            }
            if cli_args.minimized:
                win_kwargs["minimized"] = True
            try:
                win = webview.create_window(f"AI 버튜버 제작 툴 v{APP_VERSION}", start_url, **win_kwargs)
            except TypeError:
                win_kwargs.pop("minimized", None)
                win = webview.create_window(f"AI 버튜버 제작 툴 v{APP_VERSION}", start_url, **win_kwargs)
            window_holder.append(win)
            webview.start()
        except ImportError:
            logger.info("pywebview 미설치 — 기본 웹 브라우저 폴백으로 실행합니다.")
            if bool(app_cfg.get("open_browser", True)) and not cli_args.minimized:
                webbrowser.open(start_url)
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
