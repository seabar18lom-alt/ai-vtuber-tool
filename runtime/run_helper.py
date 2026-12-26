"""run.bat에서 호출되는 한국어 실행 도우미. 사전 점검 + /api/health 대기 후 브라우저 오픈(C7) + 자식 정리(C6) + UTF-8(C10)."""
import argparse
import datetime
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from check_env import print_korean_report, run_checks  # noqa: E402
from runtime.paths import APP_VERSION, load_app_config  # noqa: E402

LOGS_DIR = ROOT_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOGS_DIR / f"run_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.log"


def _wait_health_and_open(health_url: str, open_url: str, timeout_sec: float = 15.0) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    webbrowser.open(open_url)
                    return
        except Exception:
            time.sleep(0.3)
    try:
        webbrowser.open(open_url)
    except Exception:
        pass


def main() -> int:
    app_cfg = load_app_config(ROOT_DIR)
    default_pack = str(app_cfg.get("default_pack") or "aki")
    default_port = int(app_cfg.get("port") or 8765)

    parser = argparse.ArgumentParser(description=f"AI 버튜버 제작 툴 v{APP_VERSION} 실행기")
    parser.add_argument("--check-only", action="store_true", help="환경 점검만 수행하고 종료")
    parser.add_argument("--text", action="store_true", help="마이크 없이 텍스트 모드로 시작")
    parser.add_argument("--no-api", action="store_true", help="API 호출을 완전히 끄고 로컬/오프라인만 사용")
    parser.add_argument("--pack", default=default_pack, help=f"기본 캐릭터 팩 ID (기본: {default_pack})")
    parser.add_argument("--port", type=int, default=default_port, help=f"로컬 서버 포트 (기본: {default_port})")
    parser.add_argument("--no-browser", action="store_true", help="브라우저 자동 열기 비활성화")
    args = parser.parse_args()

    print(f"실행 로그 위치: {LOG_FILE}", flush=True)
    result = run_checks(pack_id=args.pack, port=args.port, strict_packages=False)
    print_korean_report(result)

    with LOG_FILE.open("a", encoding="utf-8") as fp:
        fp.write(f"=== Run started at {datetime.datetime.now().isoformat()} ===\n")
        fp.write(f"Args: {vars(args)}\n")
        for c in result["checks"]:
            fp.write(f"[{c['status']}] {c['name']}: {c['detail']}\n")

    if args.check_only:
        return 0 if result["ok"] else 1

    if not result["ok"]:
        print("\n[실행 중단] 환경 점검에서 [실패] 항목이 있어 서버를 시작하지 않았습니다.")
        print(f"로그 파일: {LOG_FILE}")
        return 1

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["VTUBER_DEFAULT_PACK"] = args.pack
    env["VTUBER_PORT"] = str(args.port)
    env["VTUBER_TEXT_ONLY"] = "1" if args.text else "0"
    env["VTUBER_NO_API"] = "1" if args.no_api else "0"
    env["VTUBER_LOG_FILE"] = str(LOG_FILE)

    base = f"http://127.0.0.1:{args.port}"
    url = f"{base}/?pack={args.pack}" + ("&text=1" if args.text else "")

    print(f"\n[시작] AI 버튜버 제작 툴 v{APP_VERSION} 서버를 엽니다: {url}", flush=True)
    print(f"       OBS 브라우저 소스 주소: {base}/obs?pack={args.pack}", flush=True)
    print("       종료하려면 이 창에서 Ctrl+C를 누르세요.\n", flush=True)

    if not args.no_browser:
        threading.Thread(
            target=_wait_health_and_open,
            args=(f"{base}/api/health", url),
            daemon=True,
        ).start()

    proc = None
    try:
        with LOG_FILE.open("a", encoding="utf-8") as fp:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "runtime.server:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(args.port),
                ],
                cwd=str(ROOT_DIR),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                print(line, flush=True)
                fp.write(line + "\n")
                fp.flush()
            return proc.wait()
    except KeyboardInterrupt:
        print("\n[종료] 사용자 요청으로 서버를 안전하게 종료합니다...")
        return 0
    except Exception as exc:
        msg = f"[실패] 한 줄 요약: 서버 실행 중 오류 ({exc.__class__.__name__}: {exc})"
        print(msg)
        with LOG_FILE.open("a", encoding="utf-8") as fp:
            fp.write(msg + "\n" + traceback.format_exc() + "\n")
        return 1
    finally:
        # C6: Ensure child uvicorn process never lingers as an orphan
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)


if __name__ == "__main__":
    sys.exit(main())
