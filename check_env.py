"""AI 버튜버 제작 툴 v2.0.0 — 한국어 환경·의존성·GPU/CUDA·업데이트 채널 통합 점검 스크립트."""
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

ROOT_DIR_INIT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
if str(ROOT_DIR_INIT) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR_INIT))

from runtime.paths import (  # noqa: E402
    APP_VERSION,
    DEFAULT_UPDATER_TOKEN_ENV,
    load_app_config,
    resolve_app_dir,
    subprocess_no_window_kwargs,
)
from runtime.updater import check_for_update, effective_app_version  # noqa: E402

ROOT_DIR = resolve_app_dir()
FROZEN_EXE = bool(getattr(sys, "frozen", False))


def _parse_requirements(req_path: Path) -> List[Tuple[str, str]]:
    items: List[Tuple[str, str]] = []
    if not req_path.exists():
        return items
    for raw in req_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        if "==" in line:
            name, ver = line.split("==", 1)
            items.append((name.strip(), ver.strip()))
        else:
            items.append((line, ""))
    return items


def _check_gpu() -> Dict[str, Any]:
    cuda_pkg = importlib.util.find_spec("torch") is not None
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                **subprocess_no_window_kwargs(),
            ).strip()
            if out:
                first = out.splitlines()[0]
                parts = [p.strip() for p in first.split(",")]
                name = parts[0] if len(parts) > 0 else "NVIDIA GPU"
                vram_mb = parts[1] if len(parts) > 1 else "0"
                driver = parts[2] if len(parts) > 2 else ""
                return {
                    "detected": True,
                    "name": name,
                    "vram_gb": round(float(vram_mb) / 1024.0, 1),
                    "driver": driver,
                    "torch_installed": cuda_pkg,
                }
        except Exception:
            pass
    return {
        "detected": False,
        "name": "감지되지 않음 (CPU 모드)",
        "vram_gb": 0.0,
        "driver": "",
        "torch_installed": cuda_pkg,
    }


def _check_port(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _check_microphone() -> Dict[str, Any]:
    if platform.system() == "Windows":
        try:
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-CimInstance Win32_PnPEntity -Filter \"PNPClass='AudioEndpoint'\" | "
                    "Where-Object { $_.Name -match 'Microphone|마이크|Mic|Seiren' } | "
                    "Select-Object -ExpandProperty Name",
                ],
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                **subprocess_no_window_kwargs(),
            ).strip()
            devices = [line.strip() for line in out.splitlines() if line.strip()]
            return {"checked": True, "available": len(devices) > 0, "devices": devices[:5]}
        except Exception:
            return {"checked": False, "available": False, "devices": []}
    return {"checked": False, "available": False, "devices": []}


def _check_ollama(url: str = "http://127.0.0.1:11434") -> Dict[str, Any]:
    try:
        import urllib.request

        with urllib.request.urlopen(f"{url.rstrip('/')}/api/tags", timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            models = [m.get("name", "") for m in data.get("models", [])]
            return {"connected": True, "models": models}
    except Exception:
        return {"connected": False, "models": []}


def _load_pack_brain(pack_id: str, base_dir: Path | None = None) -> Dict[str, Any]:
    root = Path(base_dir).resolve() if base_dir else ROOT_DIR
    p = root / "character-pack" / pack_id / "brain.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def check_updater_channel(
    app_cfg: Dict[str, Any],
    *,
    check_remote: bool = True,
    http_get: Callable[..., Any] | None = None,
) -> Dict[str, str]:
    """자동 업데이트 채널 설정 및 원격 연결 상태를 한국어로 진단한다."""
    upd = app_cfg.get("updater") if isinstance(app_cfg.get("updater"), dict) else {}
    enabled = bool(upd.get("enabled", False))
    manifest_url = str(upd.get("manifest_url") or "").strip()
    auto_apply = bool(upd.get("auto_apply", False))
    token_env = str(upd.get("token_env") or DEFAULT_UPDATER_TOKEN_ENV).strip() or DEFAULT_UPDATER_TOKEN_ENV
    has_token = bool(os.environ.get(token_env, "").strip())
    cur_ver = effective_app_version(app_cfg.get("version"), APP_VERSION)

    if not enabled:
        return {
            "status": "WARN",
            "detail": "업데이트 채널 비활성 (enabled=false)",
            "cause": "자동 업데이트 확인이 꺼져 있습니다.",
            "fix": "GUI [6. 환경 점검 & 업데이트] 탭에서 자동 업데이트 확인을 켜세요.",
        }
    if not manifest_url:
        return {
            "status": "WARN",
            "detail": "업데이트 URL(manifest_url)이 비어 있습니다.",
            "cause": "릴리즈 확인 대상 주소가 지정되지 않았습니다.",
            "fix": "설정에서 GitHub Releases API URL을 입력하세요.",
        }

    mode_str = f"enabled=true, auto_apply={'true' if auto_apply else 'false'}, 토큰({token_env})={'설정됨' if has_token else '미설정(Public 무인증)'}"
    if not check_remote:
        return {
            "status": "OK",
            "detail": f"설정 완료 ({mode_str})",
            "cause": "",
            "fix": "",
        }

    probe_cfg = dict(upd)
    probe_cfg["timeout_sec"] = min(float(upd.get("timeout_sec", 4.0) or 4.0), 4.0)
    try:
        info = check_for_update(probe_cfg, cur_ver, http_get=http_get)
    except Exception as exc:
        return {
            "status": "WARN",
            "detail": f"설정 완료 ({mode_str}) / 원격 확인 불가: {exc}",
            "cause": "오프라인 환경이거나 Private 저장소 토큰 미설정, 또는 GitHub API 일시 제한일 수 있습니다.",
            "fix": f"Private 저장소라면 환경 변수 {token_env}를 설정하고, Public 저장소라면 인터넷 연결을 확인하세요.",
        }

    if info is None:
        return {
            "status": "WARN",
            "detail": f"응답 없음 ({manifest_url})",
            "cause": "원격 릴리즈 응답을 받지 못했습니다.",
            "fix": "네트워크 상태와 manifest_url을 확인하세요.",
        }
    if info.has_update:
        sha_note = "SHA-256 있음" if info.sha256 else "SHA-256 누락(차단됨)"
        return {
            "status": "OK",
            "detail": f"새 버전 {info.latest_version} 감지 (현재 v{cur_ver}, {sha_note}, {mode_str})",
            "cause": "",
            "fix": "",
        }
    return {
        "status": "OK",
        "detail": f"정상 연결 · 최신 버전 유지 중 (현재 v{cur_ver}, 원격 {info.latest_version}, {mode_str})",
        "cause": "",
        "fix": "",
    }


def run_checks(
    pack_id: str = "aki",
    port: int = 8765,
    strict_packages: bool = False,
    ignore_port_in_use: bool = False,
    check_remote_updater: bool = True,
    updater_http_get: Callable[..., Any] | None = None,
    base_dir: Path | None = None,
) -> Dict[str, Any]:
    root = Path(base_dir).resolve() if base_dir else ROOT_DIR
    checks: List[Dict[str, Any]] = []

    def add(name: str, status: str, detail: str, cause: str = "", fix: str = ""):
        checks.append({
            "name": name,
            "status": status,  # OK | WARN | FAIL
            "detail": detail,
            "cause": cause,
            "fix": fix,
        })

    # 1. OS
    sys_name = platform.system()
    sys_ver = platform.release()
    if sys_name == "Windows":
        add("운영체제", "OK", f"Windows {sys_ver}")
    else:
        add(
            "운영체제",
            "WARN",
            f"{sys_name} {sys_ver} (원격/비-Windows 환경)",
            "기준 환경은 Windows 11입니다. .exe/.bat 실행과 마이크 장치는 Windows 실기기에서 확인해야 합니다.",
            "Windows PC에서 AI-VTuber-Tool.exe 또는 install.bat -> run.bat 순서로 실행하세요.",
        )

    # 2. Python version
    v = sys.version_info
    py_str = f"{v.major}.{v.minor}.{v.micro}"
    if v.major == 3 and v.minor in (10, 11):
        add("Python 버전", "OK", f"Python {py_str} (권장 범위 3.10~3.11)")
    elif v.major == 3 and v.minor >= 12:
        add(
            "Python 버전",
            "WARN",
            f"Python {py_str} (일부 선택 AI 패키지가 3.12+에서 호환 문제를 낼 수 있음)",
            "Python 3.11.9 사용을 권장합니다.",
            "py -3.11 -m venv .venv",
        )
    else:
        add(
            "Python 버전",
            "FAIL",
            f"Python {py_str} (지원하지 않는 버전)",
            "Python 3.10 이상이 필요합니다.",
            "https://www.python.org/downloads/ 에서 Python 3.11.9 설치 후 install.bat 재실행",
        )

    # 3. Path safety
    root_str = str(root)
    if any(ord(ch) > 127 for ch in root_str) or " " in root_str:
        add(
            "설치 경로",
            "WARN",
            f"경로에 한글 또는 공백 포함: {root_str}",
            "0단계 본체는 동작하지만, 추후 Live2D/음성 학습 도구는 한글·공백 경로에서 오류가 날 수 있습니다.",
            r"권장 경로 예시: C:\ai-vtuber-tool",
        )
    else:
        add("설치 경로", "OK", root_str)

    # 4. .venv
    venv_dir = root / ".venv"
    if FROZEN_EXE:
        add("가상환경(.venv)", "OK", "단일 .exe 번들 실행 — 별도 .venv 불필요")
    elif venv_dir.exists():
        add("가상환경(.venv)", "OK", str(venv_dir))
    else:
        add(
            "가상환경(.venv)",
            "WARN" if not strict_packages else "FAIL",
            ".venv 폴더 없음",
            "install.bat이 아직 실행되지 않았습니다.",
            "install.bat 더블클릭 또는: python -m venv .venv",
        )

    # 5. Pinned requirements
    reqs = _parse_requirements(root / "requirements.txt")
    missing_pkgs: List[str] = []
    mismatch_pkgs: List[str] = []
    core_required = {
        "fastapi", "uvicorn", "websockets", "pydantic", "httpx",
        "python-multipart", "psutil", "edge-tts", "Pillow", "numpy",
    }
    for pkg_name, pinned_ver in reqs:
        try:
            installed_ver = importlib.metadata.version(pkg_name)
            if pinned_ver and installed_ver != pinned_ver:
                mismatch_pkgs.append(f"{pkg_name}({installed_ver}!={pinned_ver})")
        except importlib.metadata.PackageNotFoundError:
            missing_pkgs.append(f"{pkg_name}=={pinned_ver}" if pinned_ver else pkg_name)

    missing_core = [m for m in missing_pkgs if m.split("==")[0] in core_required]
    pip_fix_cmd = r".venv\Scripts\python.exe -m pip install -r requirements.txt"
    if FROZEN_EXE:
        add("필수 패키지", "OK", "단일 .exe에 필수 패키지 내장 — 별도 설치 불필요")
    elif strict_packages and missing_core:
        add(
            "필수 패키지",
            "FAIL",
            f"누락: {', '.join(missing_pkgs)}",
            "requirements.txt의 필수 패키지가 설치되지 않았습니다.",
            pip_fix_cmd,
        )
    elif missing_pkgs or mismatch_pkgs:
        server_essentials = {"fastapi", "uvicorn", "websockets", "pydantic", "httpx"}
        missing_essential = [m for m in missing_pkgs if m.split("==")[0] in server_essentials]
        status = "FAIL" if missing_essential else "WARN"
        notes = []
        if missing_pkgs:
            notes.append(f"누락: {', '.join(missing_pkgs)}")
        if mismatch_pkgs:
            notes.append(f"버전 차이: {', '.join(mismatch_pkgs[:4])}")
        add(
            "필수 패키지",
            status,
            " / ".join(notes),
            "고정 버전(edge-tts==7.4.2 포함)과 일부 차이가 있습니다.",
            pip_fix_cmd,
        )
    else:
        add("필수 패키지", "OK", f"requirements.txt {len(reqs)}종 모두 일치")

    # 6. GPU / CUDA (선택)
    gpu = _check_gpu()
    cuda_note = "선택 CUDA 패키지(torch) 설치됨" if gpu.get("torch_installed") else "선택 GPU 패키지 미설치(기본 모드 불필요)"
    if gpu["detected"]:
        vram = gpu["vram_gb"]
        drv = f", 드라이버 {gpu['driver']}" if gpu.get("driver") else ""
        if vram >= 10:
            add("GPU / CUDA (선택)", "OK", f"{gpu['name']} ({vram}GB VRAM{drv}) · {cuda_note}")
        elif vram >= 6:
            add(
                "GPU / CUDA (선택)",
                "WARN",
                f"{gpu['name']} ({vram}GB VRAM{drv}) · {cuda_note}",
                "7B 모델과 게임 동시 실행 시 VRAM이 부족할 수 있습니다.",
                "ollama pull qwen2.5:3b (경량 모델 권장)",
            )
        else:
            add(
                "GPU / CUDA (선택)",
                "WARN",
                f"{gpu['name']} ({vram}GB VRAM{drv}) · {cuda_note}",
                "VRAM이 6GB 미만입니다. 소형 로컬 모델 또는 API 하이브리드를 권장합니다.",
                "두뇌 설정에서 API 하이브리드 또는 소형 모델 선택",
            )
    else:
        add(
            "GPU / CUDA (선택)",
            "WARN",
            f"NVIDIA GPU/CUDA 미감지 (CPU 모드) · {cuda_note}",
            "로컬 GPU 가속 없이 CPU/오프라인 또는 선택형 API 모드로 정상 동작합니다.",
            "GPU PC에서는 nvidia-smi 정상 동작 여부를 확인하고, 필요 시 requirements-optional-gpu.txt를 참고하세요.",
        )

    # 7. FFmpeg
    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        add("FFmpeg", "OK", ffmpeg_path)
    else:
        add(
            "FFmpeg",
            "WARN",
            "ffmpeg 명령을 찾을 수 없음",
            "음성 변환/녹음 기능에 FFmpeg가 필요합니다.",
            "winget install Gyan.FFmpeg",
        )

    # 8. Disk space
    try:
        free_gb = round(shutil.disk_usage(root).free / (1024 ** 3), 1)
        if free_gb >= 5.0:
            add("디스크 여유 공간", "OK", f"{free_gb} GB 여유")
        else:
            add(
                "디스크 여유 공간",
                "WARN",
                f"{free_gb} GB 남음 (권장 5GB 이상)",
                "로컬 LLM 모델(약 4.7GB) 저장 공간이 부족할 수 있습니다.",
                "불필요한 파일을 정리해 10GB 이상 확보하세요.",
            )
    except Exception:
        add("디스크 여유 공간", "WARN", "확인 실패")

    # 9. Port availability
    if ignore_port_in_use:
        add(f"포트 ({port})", "OK", f"현재 실행 중인 서버 포트 ({port})")
    elif _check_port(port):
        add(
            f"포트 ({port})",
            "FAIL",
            f"포트 {port}가 이미 사용 중입니다.",
            "이전 서버가 아직 켜져 있거나 다른 프로그램이 해당 포트를 점유 중입니다.",
            f"run.bat --port {port + 1}",
        )
    else:
        add(f"포트 ({port})", "OK", f"포트 {port} 사용 가능")

    # 10. Microphone
    mic = _check_microphone()
    if mic["checked"] and mic["available"]:
        add("마이크 장치", "OK", f"입력 마이크 감지됨: {', '.join(mic['devices'][:2])}")
    else:
        add(
            "마이크 장치",
            "WARN",
            "마이크 자동 감지 불가 또는 없음 (텍스트 모드로 정상 실행 가능)",
            "원격 환경이거나 마이크가 연결되지 않았습니다.",
            "마이크 없이 테스트하려면: run.bat --text",
        )

    # 11. Character pack & appearance parts
    pack_dir = root / "character-pack" / pack_id
    char_json = pack_dir / "character.json"
    parts_dir = pack_dir / "appearance" / "parts"
    if not char_json.exists():
        add(
            f"캐릭터 팩 ({pack_id})",
            "FAIL",
            f"character.json 없음: {char_json}",
            "캐릭터 팩 폴더가 손상되었거나 이름이 잘못되었습니다.",
            f"character-pack/{pack_id}/character.json 존재 여부를 확인하세요.",
        )
    else:
        pngs = [p for p in parts_dir.rglob("*.png") if "_preview" not in p.parts] if parts_dir.exists() else []
        if pngs:
            add(f"캐릭터 팩 ({pack_id})", "OK", f"설정 확인 완료 · 파츠 PNG {len(pngs)}장 감지")
        else:
            add(
                f"캐릭터 팩 ({pack_id})",
                "WARN",
                f"appearance/parts/ 폴더에 파츠 PNG가 없습니다 ({parts_dir})",
                "파츠 PNG가 없어도 깨지지 않고 기본 벡터 아바타 + 안내 배너로 실행됩니다.",
                f"외형 파츠 PNG 묶음을 character-pack/{pack_id}/appearance/parts/에 압축 해제하세요.",
            )

    # 12. Local LLM (Ollama) + target model existence check
    brain_cfg = _load_pack_brain(pack_id, base_dir=root)
    target_model = brain_cfg.get("model") or "qwen2.5:7b"
    ollama_url = brain_cfg.get("ollama_url") or "http://127.0.0.1:11434"
    ollama = _check_ollama(ollama_url)
    if ollama["connected"]:
        models = ollama["models"]
        has_target = any(m == target_model or m.startswith(f"{target_model}:") for m in models)
        if has_target:
            add("로컬 LLM (Ollama)", "OK", f"연결됨 · 대상 모델 '{target_model}' 설치 확인")
        else:
            installed_str = ", ".join(models[:4]) if models else "없음"
            add(
                "로컬 LLM (Ollama)",
                "WARN",
                f"Ollama 실행 중이나 대상 모델 '{target_model}' 미설치 (설치된 모델: {installed_str})",
                "모델이 없으면 오프라인 정형문 응답으로 동작합니다.",
                f"ollama pull {target_model}",
            )
    else:
        add(
            "로컬 LLM (Ollama)",
            "WARN",
            "Ollama 미실행 (API 키 없어도 오프라인 테스트 모드로 정상 동작)",
            "진짜 AI 대화를 쓰려면 Ollama 설치 후 모델 다운로드가 필요합니다(최초 1회 약 4.7GB).",
            f"https://ollama.com 설치 후: ollama pull {target_model}",
        )

    # 13. Auto-update channel
    app_cfg = load_app_config(root)
    upd_diag = check_updater_channel(
        app_cfg,
        check_remote=check_remote_updater,
        http_get=updater_http_get,
    )
    add(
        "업데이트 채널",
        upd_diag["status"],
        upd_diag["detail"],
        upd_diag.get("cause", ""),
        upd_diag.get("fix", ""),
    )

    has_fail = any(c["status"] == "FAIL" for c in checks)
    return {
        "ok": not has_fail,
        "version": APP_VERSION,
        "pack_id": pack_id,
        "port": port,
        "gpu": gpu,
        "checks": checks,
    }


def print_korean_report(result: Dict[str, Any]) -> None:
    ver = result.get("version", APP_VERSION)
    print("=" * 64)
    print(f"  AI 버튜버 제작 툴 v{ver} — 환경 점검 결과")
    print("=" * 64)
    icons = {"OK": "[정상]", "WARN": "[안내]", "FAIL": "[실패]"}
    for c in result["checks"]:
        print(f" {icons[c['status']]} {c['name']}: {c['detail']}")
        if c["status"] != "OK":
            if c["cause"]:
                print(f"        원인: {c['cause']}")
            if c["fix"]:
                print(f"        해결: {c['fix']}")
    print("-" * 64)
    if result["ok"]:
        print("  종합 결과: [통과] 바로 실행할 수 있습니다.")
    else:
        print("  종합 결과: [중단] 위 [실패] 항목을 먼저 해결한 뒤 다시 실행하세요.")
    print("=" * 64)


def main() -> int:
    parser = argparse.ArgumentParser(description=f"AI 버튜버 제작 툴 v{APP_VERSION} 환경 점검")
    parser.add_argument("--check-only", action="store_true", help="점검만 수행하고 종료")
    parser.add_argument("--json", action="store_true", help="JSON 형식으로 출력")
    parser.add_argument("--pack", default="aki", help="점검할 캐릭터 팩 ID (기본: aki)")
    parser.add_argument("--port", type=int, default=8765, help="사용할 로컬 포트 (기본: 8765)")
    parser.add_argument("--strict", action="store_true", help="requirements.txt 전체 설치를 필수로 검사")
    parser.add_argument("--ignore-port", action="store_true", help="실행 중인 자기 포트 점유를 무시")
    parser.add_argument("--no-remote-update", action="store_true", help="업데이트 원격 연결 확인 생략")
    args = parser.parse_args()

    result = run_checks(
        pack_id=args.pack,
        port=args.port,
        strict_packages=args.strict,
        ignore_port_in_use=args.ignore_port,
        check_remote_updater=not args.no_remote_update,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_korean_report(result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
