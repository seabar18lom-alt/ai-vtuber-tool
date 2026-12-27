"""AI-Agent-Runtime.exe v3.0.3 — 초경량 실행기 진입점 (매니저 창 + 프리셋별 워커 프로세스).

- 매니저: 프리셋 카드 목록 · 선택 전환 실행 · 다중 동시 실행(자원 검사·확인) · 호출어 1개 정책.
- 워커: `--worker <preset_id> --port <18100~> --worker-dir <Runtime/workers/<id>>` 로 뜨는 독립 프로세스.
- 이 번들에는 `pipeline/`(자동 파츠·PSD·리깅 브리지) · 그리기 에디터 · Studio 프론트엔드가 포함되지 않는다.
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
import urllib.request
import webbrowser
from pathlib import Path
from typing import List, Optional

os.environ.setdefault("AI_VTUBER_PRODUCT", "runtime")
os.environ.setdefault("AI_VTUBER_UI", "runtime")

if getattr(sys, "frozen", False):
    _exe_dir = Path(sys.executable).resolve().parent
    if _exe_dir.name.lower() == "dist" and (
        (_exe_dir.parent / "config").exists() or (_exe_dir.parent / "seed").exists()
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
    parser = argparse.ArgumentParser(description=f"AI-Agent-Runtime v{APP_VERSION} 실행기")
    parser.add_argument("--preset", default="", help="시작 시 자동 실행할 프리셋 ID")
    parser.add_argument("--minimized", action="store_true", help="최소화/트레이 스타일로 조용히 시작")
    parser.add_argument("--no-browser", action="store_true", help="브라우저/창을 자동으로 열지 않음")
    parser.add_argument("--port", type=int, default=0, help="매니저(또는 워커) 포트")
    parser.add_argument("--worker", default="", help="(내부) 워커 프로세스로 실행할 프리셋 ID")
    parser.add_argument("--presets-dir", default="", help="(내부) 프리셋 폴더 경로")
    parser.add_argument("--runtime-dir", default="", help="(내부) Runtime 상태 폴더 경로")
    parser.add_argument("--worker-dir", default="", help="(내부) 워커 전용 폴더 경로")
    parser.add_argument("--wake-active", action="store_true", help="(내부) 호출어 활성 워커")
    parser.add_argument("--no-wake", action="store_true", help="(내부) 호출어 비활성 워커")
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


def _wait_ready(url: str, timeout_sec: float = 15.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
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


def _run_worker(args: argparse.Namespace) -> int:
    """프리셋 1개를 담당하는 독립 워커 프로세스 (UI 창 없음 · 자기 포트의 로컬 API/ /obs 만 제공)."""
    import uvicorn

    from runtime.runtime_server import create_worker_app, worker_logging

    pid = preset_store.validate_preset_id(args.worker)
    worker_dir = Path(args.worker_dir).expanduser().resolve() if args.worker_dir else preset_store.worker_dir(pid)
    worker_dir.mkdir(parents=True, exist_ok=True)
    os.environ["VTUBER_WORKER_PRESET"] = pid
    os.environ["VTUBER_WORKER_PORT"] = str(args.port)
    os.environ["VTUBER_WORKER_DIR"] = str(worker_dir)
    os.environ["AI_VTUBER_PRODUCT"] = "runtime"
    log_path = worker_logging(worker_dir)
    logger = logging.getLogger("vtuber.runtime.worker")
    wake_active = bool(args.wake_active) and not bool(args.no_wake)
    app = create_worker_app(
        pid,
        presets_dir=args.presets_dir or None,
        runtime_dir=args.runtime_dir or None,
        worker_dir=worker_dir,
        wake_active=wake_active,
    )
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=int(args.port),
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    logger.info("워커 시작 preset=%s port=%s wake=%s worker_dir=%s", pid, args.port, wake_active, worker_dir)
    uvicorn.Server(config).run()
    return 0


class _RuntimeWindowBridge:
    """Runtime 매니저 창 JS 브리지(최소 기능)."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url

    def get_base_url(self) -> str:
        return self._base_url

    def open_obs_url(self, url: str) -> dict:
        safe = str(url or "").strip()
        if not (safe.startswith("http://127.0.0.1:") or safe.startswith("http://localhost:")):
            return {"ok": False, "error": "허용되지 않은 주소입니다."}
        try:
            webbrowser.open(safe)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def _run_manager(args: argparse.Namespace) -> int:
    import uvicorn

    from runtime.runtime_server import create_manager_app, set_shutdown_callback
    from runtime.worker_manager import DEFAULT_MANAGER_PORT, WorkerManager

    log_path = setup_file_logging("runtime", base_dir=APP_DIR)
    logger = logging.getLogger("vtuber.runtime")

    presets_dir = None
    if args.presets_dir:
        presets_dir = Path(args.presets_dir).expanduser().resolve()
        os.environ["AI_VTUBER_PRESETS_DIR"] = str(presets_dir)
    runtime_dir = Path(args.runtime_dir).expanduser().resolve() if args.runtime_dir else None
    if runtime_dir is not None:
        os.environ["AI_VTUBER_RUNTIME_DIR"] = str(runtime_dir)

    # 첫 실행: 프리셋 폴더에 아무 프리셋도 없으면 내장 aki(실제 파츠 41장)를 안전 시드한다(이미 있으면 무변경).
    try:
        root = preset_store.resolve_presets_dir()
        if not root.exists() or not any(root.glob("*/preset.json")):
            seed_res = preset_store.seed_default_preset()
            logger.info("기본 프리셋 시드: %s", seed_res)
    except Exception as exc:
        logger.warning("기본 프리셋 시드 실패(제작툴에서 프리셋을 저장하면 표시됩니다): %s", exc)

    manager = WorkerManager(
        presets_dir=None,
        runtime_dir=runtime_dir,
        launcher_path=Path(__file__).resolve() if not getattr(sys, "frozen", False) else None,
    )
    if presets_dir is not None:
        manager.presets_dir = presets_dir

    manager_port = int(args.port) if args.port else _find_free_port(DEFAULT_MANAGER_PORT, span=20)
    os.environ["VTUBER_MANAGER_PORT"] = str(manager_port)
    os.environ["VTUBER_PORT"] = str(manager_port)
    os.environ["PYTHONIOENCODING"] = "utf-8"
    os.environ["PYTHONUTF8"] = "1"
    os.environ["VTUBER_LOG_FILE"] = str(log_path)

    app = create_manager_app(manager)
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=manager_port,
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()
    base_url = f"http://127.0.0.1:{manager_port}"
    if not _wait_ready(f"{base_url}/api/health", timeout_sec=15.0):
        raise RuntimeError(f"매니저 로컬 서버({base_url})가 15초 안에 준비되지 않았습니다.")
    logger.info("AI-Agent-Runtime v%s 매니저 시작 port=%s presets=%s", APP_VERSION, manager_port, manager._root())

    if args.preset:
        try:
            res = manager.start_worker(args.preset, wake_active=True)
            logger.info("시작 프리셋 자동 실행: %s", res.get("worker"))
        except Exception as exc:
            logger.warning("시작 프리셋(%s) 자동 실행 실패: %s", args.preset, exc)

    app_cfg = load_app_config(APP_DIR)
    window_holder: list[object] = []

    def _graceful_shutdown() -> None:
        logger.info("종료 요청 → 실행 중 워커 정리")
        try:
            manager.stop_all()
        except Exception:
            pass
        server.should_exit = True
        for win in list(window_holder):
            destroy_fn = getattr(win, "destroy", None)
            if callable(destroy_fn):
                try:
                    destroy_fn()
                except Exception:
                    pass

    # v3.0.1: 시작 자동 업데이트가 exe 교체를 위해 앱을 종료할 때 워커까지 정리한 뒤 종료하도록 연결
    set_shutdown_callback(_graceful_shutdown)

    try:
        if args.no_browser:
            while srv_thread.is_alive() and not server.should_exit:
                time.sleep(0.5)
        else:
            try:
                import webview  # type: ignore

                bridge = _RuntimeWindowBridge(base_url)
                win_kwargs = {"width": 1180, "height": 840, "min_size": (940, 640), "js_api": bridge}
                if args.minimized:
                    win_kwargs["minimized"] = True
                try:
                    win = webview.create_window(f"AI-Agent-Runtime v{APP_VERSION}", base_url, **win_kwargs)
                except TypeError:
                    win_kwargs.pop("minimized", None)
                    win = webview.create_window(f"AI-Agent-Runtime v{APP_VERSION}", base_url, **win_kwargs)
                window_holder.append(win)
                webview.start()
            except ImportError:
                logger.info("pywebview 미설치 — 기본 웹 브라우저 폴백")
                if bool(app_cfg.get("open_browser", True)) and not args.minimized:
                    webbrowser.open(base_url)
                try:
                    while srv_thread.is_alive() and not server.should_exit:
                        time.sleep(0.5)
                except KeyboardInterrupt:
                    pass
    finally:
        set_shutdown_callback(None)
        try:
            manager.stop_all()
        except Exception:
            pass
        server.should_exit = True
        srv_thread.join(timeout=3.0)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_std_streams()
    try:
        args = parse_launch_args(argv)
        if args.worker:
            return _run_worker(args)
        return _run_manager(args)
    except Exception as exc:
        detail = f"AI-Agent-Runtime 실행 중 오류가 발생했습니다({exc.__class__.__name__}: {exc})."
        logging.getLogger("vtuber.runtime").error("%s\n%s", detail, traceback.format_exc())
        _show_fatal_error_korean(f"AI-Agent-Runtime v{APP_VERSION} 오류", detail)
        return 1


if __name__ == "__main__":
    sys.exit(main())
