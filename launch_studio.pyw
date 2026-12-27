"""AI-Character-Studio.exe v3.0.3 — 도킹형 전문 제작툴 진입점 (메뉴 바 · 워크스페이스 · 도크 · 상태바 + 별도 그리기 워크벤치 창).

- Studio 서버(기존 v2.4.0 파이프라인 + Studio v3 라우터)를 로컬 포트(기본 8765)에 띄우고
  `?view=studio` 대신 `studio.html` 도킹 셸을 최상위로 연다.
- `🎨 그리기 창 열기` 는 pywebview 별도 최상위 창(또는 브라우저 팝업)으로 `/paint?preset=<id>&slot=<slot>` 을 연다.
- 무콘솔(`console=False`) 회귀 방지: main() 첫 문장에서 `_ensure_std_streams()`, uvicorn 은 `log_config=None, access_log=False`.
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

os.environ.setdefault("AI_VTUBER_PRODUCT", "studio")
os.environ.setdefault("VTUBER_UI", "studio")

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
from shared import preset_store  # noqa: E402


def parse_launch_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"AI-Character-Studio v{APP_VERSION} 제작툴")
    parser.add_argument("--preset", default="", help="시작 시 열 프리셋 ID")
    parser.add_argument("--port", type=int, default=0, help="Studio 로컬 서버 포트(기본 8765)")
    parser.add_argument("--no-browser", action="store_true", help="창/브라우저를 열지 않음")
    parser.add_argument("--minimized", action="store_true", help="최소화 상태로 시작")
    parser.add_argument("--paint-slot", default="", help="(선택) 시작과 함께 열 그리기 슬롯")
    args, _unknown = parser.parse_known_args(argv)
    if args.preset:
        try:
            args.preset = preset_store.validate_preset_id(args.preset)
        except preset_store.PresetError:
            args.preset = ""
    return args


def _find_free_port(preferred: int, span: int = 20) -> int:
    for p in range(preferred, preferred + span):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return preferred


def _wait_ready(url: str, timeout_sec: float = 20.0) -> bool:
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
    """무콘솔(`console=False`) exe에서 None이 되는 stdout/stderr를 안전한 devnull 스트림으로 보정한다."""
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


class _StudioWindowBridge:
    """Studio 셸 JS 브리지: 별도 최상위 '그리기 워크벤치' 창을 pywebview 멀티 윈도우로 연다."""

    def __init__(self, base_url: str, window_holder: list[object], logger: logging.Logger) -> None:
        self._base_url = base_url
        self._window_holder = window_holder
        self._logger = logger
        self._paint_windows: dict[str, object] = {}

    def open_paint_window(self, preset: str = "aki", slot: str = "head_base") -> dict:
        safe_preset = urllib.parse.quote(str(preset or "aki").strip() or "aki")
        safe_slot = urllib.parse.quote(str(slot or "head_base").strip() or "head_base")
        url = f"{self._base_url}/paint?preset={safe_preset}&slot={safe_slot}"
        key = f"{safe_preset}:{safe_slot}"
        try:
            import webview  # type: ignore

            existing = self._paint_windows.get(safe_preset)
            if existing is not None:
                try:
                    existing.load_url(url)
                    try:
                        existing.restore()
                    except Exception:
                        pass
                    return {"ok": True, "mode": "pywebview_window", "url": url, "reused": True}
                except Exception:
                    pass
            win = webview.create_window(
                f"그리기 워크벤치 — {preset} · {slot}",
                url,
                width=1460,
                height=920,
                min_size=(1080, 700),
            )
            self._paint_windows[safe_preset] = win
            self._window_holder.append(win)
            return {"ok": True, "mode": "pywebview_window", "url": url, "reused": False}
        except Exception as exc:
            self._logger.warning("그리기 워크벤치 별도 창 열기 실패: %s", exc)
            return {"ok": False, "error": str(exc), "url": url}

    def open_external_url(self, url: str) -> dict:
        safe = str(url or "").strip()
        if not (safe.startswith("http://127.0.0.1:") or safe.startswith("http://localhost:") or safe.startswith("https://")):
            return {"ok": False, "error": "허용되지 않은 주소입니다."}
        try:
            webbrowser.open(safe)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_std_streams()
    log_path = setup_file_logging("studio", base_dir=APP_DIR)
    logger = logging.getLogger("vtuber.studio")
    try:
        args = parse_launch_args(argv)
        logger.info("AI-Character-Studio v%s 시작 (APP_DIR=%s, preset=%s)", APP_VERSION, APP_DIR, args.preset or "-")

        # 1) 첫 실행 시 내장 aki(41장 파츠) 기본 프리셋 안전 시드 + Studio 작업 사본 환경 준비
        try:
            root = preset_store.resolve_presets_dir()
            if not (root / preset_store.DEFAULT_PRESET_ID / "preset.json").is_file() and not any(root.glob("*/preset.json")):
                logger.info("기본 프리셋 시드: %s", preset_store.seed_default_preset())
        except Exception as exc:
            logger.warning("기본 프리셋 시드 실패: %s", exc)

        from studio.studio_api import ensure_studio_env

        ensure_studio_env()

        # 2) 시작 프리셋 결정: 인자 > 마지막 활성 > 첫 카드 > aki
        start_preset = args.preset
        if not start_preset:
            try:
                cards = [c for c in preset_store.scan_presets(include_corrupt=False)]
                start_preset = cards[0]["id"] if cards else ""
            except Exception:
                start_preset = ""
        if start_preset:
            try:
                preset_store.open_work_copy(start_preset)
                os.environ["VTUBER_STARTUP_PRESET"] = start_preset
            except Exception as exc:
                logger.warning("시작 프리셋(%s) 열기 실패: %s", start_preset, exc)

        app_cfg = load_app_config(APP_DIR)
        port = int(args.port) if args.port else _find_free_port(int(app_cfg.get("port") or 8765))
        os.environ["VTUBER_PORT"] = str(port)
        os.environ["PYTHONIOENCODING"] = "utf-8"
        os.environ["PYTHONUTF8"] = "1"
        os.environ["VTUBER_LOG_FILE"] = str(log_path)
        os.environ["VTUBER_UI"] = "studio"

        import uvicorn
        from runtime.server import app, set_shutdown_callback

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
        if not _wait_ready(f"{base_url}/api/health", timeout_sec=20.0):
            raise RuntimeError(f"Studio 로컬 서버({base_url})가 20초 안에 준비되지 않았습니다.")

        query = {}
        if start_preset:
            query["preset"] = start_preset
        if args.paint_slot:
            query["paint"] = args.paint_slot
        start_url = f"{base_url}/" + (f"?{urllib.parse.urlencode(query)}" if query else "")

        window_holder: list[object] = []

        def _graceful_shutdown() -> None:
            logger.info("업데이트 또는 종료 요청으로 Studio 창과 서버를 종료합니다.")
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
            if args.no_browser:
                while srv_thread.is_alive() and not server.should_exit:
                    time.sleep(0.5)
            else:
                try:
                    import webview  # type: ignore

                    bridge = _StudioWindowBridge(base_url, window_holder, logger)
                    win_kwargs = {
                        "width": 1460,
                        "height": 920,
                        "min_size": (1080, 700),
                        "js_api": bridge,
                    }
                    if args.minimized:
                        win_kwargs["minimized"] = True
                    try:
                        win = webview.create_window(f"AI-Character-Studio v{APP_VERSION}", start_url, **win_kwargs)
                    except TypeError:
                        win_kwargs.pop("minimized", None)
                        win = webview.create_window(f"AI-Character-Studio v{APP_VERSION}", start_url, **win_kwargs)
                    window_holder.append(win)
                    webview.start()
                except ImportError:
                    logger.info("pywebview 미설치 — 기본 웹 브라우저 폴백으로 Studio 를 엽니다.")
                    if bool(app_cfg.get("open_browser", True)) and not args.minimized:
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
        detail = f"AI-Character-Studio 실행 중 오류가 발생했습니다({exc.__class__.__name__}: {exc}).\n로그 파일: {log_path}"
        logger.error("%s\n%s", detail, traceback.format_exc())
        _show_fatal_error_korean(f"AI-Character-Studio v{APP_VERSION} 오류", detail)
        return 1


if __name__ == "__main__":
    sys.exit(main())
