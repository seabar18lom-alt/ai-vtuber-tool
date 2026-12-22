"""install.bat에서 호출되는 한국어 설치 도우미. 모든 출력을 콘솔과 logs/setup_*.log에 동시 저장합니다."""
import datetime
import os
import subprocess
import sys
import traceback
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
LOGS_DIR = ROOT_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOGS_DIR / f"setup_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.log"


class TeeLogger:
    def __init__(self, log_path: Path):
        self.log_path = log_path
        self.fp = log_path.open("a", encoding="utf-8")

    def log(self, text: str) -> None:
        print(text, flush=True)
        self.fp.write(text + "\n")
        self.fp.flush()

    def run_cmd(self, cmd, step_title: str) -> int:
        self.log(f"\n[{step_title}] 실행: {' '.join(cmd)}")
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        proc = subprocess.Popen(
            cmd,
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
            self.fp.write(line + "\n")
        proc.wait()
        self.fp.flush()
        return proc.returncode

    def close(self) -> None:
        self.fp.close()


def main() -> int:
    logger = TeeLogger(LOG_FILE)
    try:
        logger.log(f"로그 파일 위치: {LOG_FILE}")
        v = sys.version_info
        logger.log(f"[1/4] Python 버전 확인: {v.major}.{v.minor}.{v.micro}")
        if v.major < 3 or (v.major == 3 and v.minor < 10):
            logger.log("[실패] 원인: Python 3.10 이상이 필요합니다.")
            logger.log("       해결: https://www.python.org/downloads/ 에서 Python 3.11.9 설치 후 install.bat 재실행")
            return 1
        if v.minor >= 12:
            logger.log("[안내] Python 3.12+가 감지되었습니다. 0단계 핵심은 동작하지만 3.11.9를 권장합니다.")

        venv_dir = ROOT_DIR / ".venv"
        venv_python = venv_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        if not venv_python.exists():
            rc = logger.run_cmd([sys.executable, "-m", "venv", str(venv_dir)], "2/4 가상환경 생성")
            if rc != 0:
                logger.log("[실패] 원인: 가상환경(.venv) 생성에 실패했습니다.")
                logger.log("       해결: 폴더 쓰기 권한 또는 백신 차단 여부를 확인하고 다시 실행하세요.")
                return 1
        else:
            logger.log("[2/4] 기존 .venv 가상환경을 재사용합니다.")

        rc = logger.run_cmd([str(venv_python), "-m", "pip", "install", "--upgrade", "pip"], "3/4 pip 업데이트")
        if rc != 0:
            logger.log("[안내] pip 업그레이드 실패(네트워크 일시 오류 가능). 패키지 설치를 계속 시도합니다.")

        rc = logger.run_cmd(
            [str(venv_python), "-m", "pip", "install", "-r", str(ROOT_DIR / "requirements.txt")],
            "3/4 버전 고정 패키지 설치 (edge-tts==7.4.2 포함)",
        )
        if rc != 0:
            logger.log("[실패] 원인: requirements.txt 패키지 설치에 실패했습니다.")
            logger.log("       해결: 인터넷 연결을 확인하거나 아래 명령을 직접 실행해 오류를 확인하세요.")
            logger.log(f"             {venv_python} -m pip install -r requirements.txt")
            logger.log(f"       로그: {LOG_FILE}")
            return 1

        rc = logger.run_cmd(
            [str(venv_python), str(ROOT_DIR / "check_env.py"), "--check-only", "--strict"],
            "4/4 환경 자동 점검",
        )
        if rc != 0:
            logger.log("[실패] 원인: 위 환경 점검에서 [실패] 항목이 발견되었습니다.")
            logger.log(f"       해결: 위 항목의 '해결' 명령을 실행한 뒤 run.bat을 실행하세요. (로그: {LOG_FILE})")
            return 1

        logger.log("\n[성공] 모든 기본 설치와 환경 점검이 완료되었습니다!")
        logger.log("       무료 로컬 AI 대화를 쓰려면 https://ollama.com 설치 후 'ollama pull qwen2.5:7b'를 한 번 실행하세요.")
        logger.log("       다음 단계: run.bat을 더블클릭하면 http://127.0.0.1:8765 가 열립니다.")
        logger.log(f"       로그 저장됨: {LOG_FILE}")
        return 0
    except Exception as exc:
        logger.log(f"\n[실패] 한 줄 요약: 설치 도중 예기치 않은 오류가 발생했습니다 ({exc.__class__.__name__}: {exc})")
        logger.log(traceback.format_exc())
        logger.log(f"로그 파일 위치: {LOG_FILE}")
        return 1
    finally:
        logger.close()


if __name__ == "__main__":
    sys.exit(main())
