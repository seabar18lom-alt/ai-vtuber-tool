"""화이트리스트 기반 원클릭 자동 설치 엔진 (v2.3.0).

보안 원칙:
- 엄격한 화이트리스트(공식 `winget` ID, 허용 Ollama 모델 태그 4종, 고정된 공식 GitHub HTTPS URL 3종)만 허용한다.
- 임의 명령어, 임의 URL, 셸 메타문자(`;`, `&`, `|`, `` ` ``, `$`), 원격 파이프 스크립트(`curl | sh`, `irm | iex`)는 절대 실행하지 않는다.
- 모든 서브프로세스는 `shell=False`, Windows `CREATE_NO_WINDOW`, 타임아웃으로 실행한다.
- 설치 시작 전 `confirmed=True`가 필수이며, 외부 오픈소스 도구 3종 포함 시 `third_party_consent=True`와 최소 15GB 디스크 여유를 백엔드에서 강제 검증한다.
- `winget` 미설치 또는 비-Windows 환경에서 가짜 성공을 반환하지 않고 명확한 한국어 안내를 제공한다.
"""
from __future__ import annotations

import collections
import datetime
import importlib.util
import logging
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

from pipeline.live2d_bridge import FORBIDDEN_SHELL_TOKENS, save_pipeline_config
from runtime.hardware import get_disk_free_gb
from runtime.paths import resolve_app_dir, save_app_config, subprocess_no_window_kwargs

logger = logging.getLogger("vtuber.installer")

MAX_LOG_LINES = 200
MAX_STORED_JOBS = 30
MIN_EXTERNAL_TOOLS_DISK_GB = 15.0
STEP_TIMEOUT_SEC = 1800.0

ALLOWED_OLLAMA_MODELS: Tuple[str, ...] = (
    "qwen2.5:3b",
    "llama3.2:3b",
    "qwen2.5:7b",
    "qwen2.5:14b",
)

INSTALL_CATALOG: Dict[str, Dict[str, Any]] = {
    "ollama": {
        "id": "ollama",
        "name": "Ollama (무료 로컬 LLM 서버)",
        "category": "runtime",
        "method": "winget",
        "winget_id": "Ollama.Ollama",
        "binary": "ollama",
        "source_url": "https://ollama.com/download",
        "estimated_size_gb": 1.0,
        "estimated_size_label": "약 1.0 GB",
        "estimated_time": "2~5분",
        "requires_third_party_consent": False,
        "license_note": "MIT License (Ollama 공식 배포판)",
        "description": "로컬 PC에서 무료 AI 대화 모델(qwen2.5 등)을 실행합니다.",
    },
    "ollama_model": {
        "id": "ollama_model",
        "name": "Ollama 대화 모델 다운로드",
        "category": "runtime",
        "method": "ollama_pull",
        "binary": "ollama",
        "allowed_tags": list(ALLOWED_OLLAMA_MODELS),
        "source_url": "https://ollama.com/library/qwen2.5",
        "estimated_size_gb": 4.7,
        "estimated_size_label": "2.0 ~ 9.0 GB (선택 태그에 따라 다름)",
        "estimated_time": "3~15분",
        "requires_third_party_consent": False,
        "license_note": "모델별 오픈 웨이트 라이선스(Qwen / Llama)",
        "description": "허용된 공식 모델 태그(qwen2.5:3b / llama3.2:3b / qwen2.5:7b / qwen2.5:14b)를 내려받습니다.",
    },
    "edge_tts": {
        "id": "edge_tts",
        "name": "Edge-TTS (무료 한국어 음성 점검)",
        "category": "runtime",
        "method": "builtin_check",
        "source_url": "https://github.com/rany2/edge-tts",
        "estimated_size_gb": 0.0,
        "estimated_size_label": "내장 (추가 용량 없음)",
        "estimated_time": "즉시",
        "requires_third_party_consent": False,
        "license_note": "LGPL-3.0 (앱 내장/환경 점검 전용)",
        "description": "앱에 포함된 무료 한국어 신경망 TTS 및 브라우저 폴백 상태를 점검합니다.",
    },
    "node_lts": {
        "id": "node_lts",
        "name": "Node.js LTS",
        "category": "toolchain",
        "method": "winget",
        "winget_id": "OpenJS.NodeJS.LTS",
        "binary": "node",
        "source_url": "https://nodejs.org/",
        "estimated_size_gb": 0.2,
        "estimated_size_label": "약 0.2 GB",
        "estimated_time": "1~3분",
        "requires_third_party_consent": False,
        "license_note": "MIT License (OpenJS Foundation)",
        "description": "psd2live 등 외부 Live2D 리깅 도구 실행에 필요한 Node.js LTS입니다.",
    },
    "uv": {
        "id": "uv",
        "name": "uv (고속 Python 환경 도구)",
        "category": "toolchain",
        "method": "winget",
        "winget_id": "astral-sh.uv",
        "binary": "uv",
        "source_url": "https://docs.astral.sh/uv/",
        "estimated_size_gb": 0.1,
        "estimated_size_label": "약 0.1 GB",
        "estimated_time": "1분",
        "requires_third_party_consent": False,
        "license_note": "Apache-2.0 / MIT (Astral)",
        "description": "live2d-from-image 등 외부 Python 도구 실행에 사용됩니다.",
    },
    "java_lts": {
        "id": "java_lts",
        "name": "Eclipse Temurin Java 21 LTS",
        "category": "toolchain",
        "method": "winget",
        "winget_id": "EclipseAdoptium.Temurin.21.JDK",
        "binary": "java",
        "source_url": "https://adoptium.net/",
        "estimated_size_gb": 0.4,
        "estimated_size_label": "약 0.4 GB",
        "estimated_time": "1~3분",
        "requires_third_party_consent": False,
        "license_note": "GPL-2.0 with Classpath Exception (Adoptium)",
        "description": "일부 외부 Live2D/애니메이션 도구에서 요구하는 Java 런타임입니다.",
    },
    "git": {
        "id": "git",
        "name": "Git for Windows",
        "category": "toolchain",
        "method": "winget",
        "winget_id": "Git.Git",
        "binary": "git",
        "source_url": "https://git-scm.com/",
        "estimated_size_gb": 0.3,
        "estimated_size_label": "약 0.3 GB",
        "estimated_time": "1~3분",
        "requires_third_party_consent": False,
        "license_note": "GPL-2.0 (Git 공식 배포판)",
        "description": "외부 오픈소스 도구 저장소(live2d-from-image, psd2live, GPT-SoVITS)를 tools/ 폴더에 내려받는 데 필요합니다.",
    },
    "live2d_from_image": {
        "id": "live2d_from_image",
        "name": "live2d-from-image (외부 이미지→PSD 분할 도구)",
        "category": "third_party",
        "method": "git_clone",
        "repo_url": "https://github.com/shino369/live2d-from-image.git",
        "source_url": "https://github.com/shino369/live2d-from-image",
        "install_subdir": "live2d-from-image",
        "estimated_size_gb": 2.0,
        "estimated_size_label": "약 2~4 GB (가상환경/모델 포함 시 증가)",
        "estimated_time": "3~10분",
        "requires_third_party_consent": True,
        "license_note": "제3자 오픈소스 — 원작자 저장소(shino369/live2d-from-image) 라이선스 준수",
        "description": "단일 일러스트 이미지를 Live2D용 레이어/PSD로 준비하는 외부 오픈소스 도구입니다.",
    },
    "psd2live": {
        "id": "psd2live",
        "name": "psd2live (외부 PSD→.moc3 리깅 도구)",
        "category": "third_party",
        "method": "git_clone",
        "repo_url": "https://github.com/tsunehimatoi/psd2live.git",
        "source_url": "https://github.com/tsunehimatoi/psd2live",
        "install_subdir": "psd2live",
        "estimated_size_gb": 1.5,
        "estimated_size_label": "약 1.5~3 GB",
        "estimated_time": "2~8분",
        "requires_third_party_consent": True,
        "license_note": "제3자 오픈소스 — 원작자 저장소(tsunehimatoi/psd2live) 라이선스 준수",
        "description": "준비된 PSD/레이어를 Cubism Live2D .moc3 모델로 변환하는 외부 CLI 도구입니다.",
    },
    "gpt_sovits": {
        "id": "gpt_sovits",
        "name": "GPT-SoVITS (외부 로컬 음성 추론 서버)",
        "category": "third_party",
        "method": "git_clone",
        "repo_url": "https://github.com/RVC-Boss/GPT-SoVITS.git",
        "source_url": "https://github.com/RVC-Boss/GPT-SoVITS",
        "install_subdir": "gpt-sovits",
        "estimated_size_gb": 11.0,
        "estimated_size_label": "약 11 GB+ (추론 모델 및 PyTorch 별도 설치 시)",
        "estimated_time": "10~25분",
        "requires_third_party_consent": True,
        "license_note": "MIT License — 제3자 오픈소스(RVC-Boss/GPT-SoVITS) 정책 준수",
        "description": "로컬 GPU에서 고품질 맞춤형 목소리 추론 서버를 실행하기 위한 외부 오픈소스 도구입니다.",
    },
}

THIRD_PARTY_IDS = frozenset(
    k for k, v in INSTALL_CATALOG.items() if v.get("requires_third_party_consent")
)


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _check_no_metachars(val: str, field_name: str) -> None:
    text = str(val or "")
    for tok in FORBIDDEN_SHELL_TOKENS:
        if tok in text:
            raise ValueError(
                f"보안 정책 위반: '{field_name}'에 허용되지 않는 셸 메타문자({tok!r})가 포함되어 있습니다."
            )
    if "&" in text or "$" in text:
        raise ValueError(f"보안 정책 위반: '{field_name}'에 허용되지 않는 특수문자가 포함되어 있습니다.")


def inspect_installed_catalog(base_dir: Path | None = None) -> Dict[str, Dict[str, Any]]:
    """화이트리스트 각 항목의 현재 PC 설치/준비 상태를 반환한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    tools_dir = app_dir / "tools"
    status_map: Dict[str, Dict[str, Any]] = {}

    for item_id, meta in INSTALL_CATALOG.items():
        method = meta["method"]
        if method == "winget":
            binary = meta.get("binary", "")
            found = shutil.which(binary) if binary else None
            status_map[item_id] = {
                "installed": bool(found),
                "path": found or "",
                "detail": f"설치됨 ({found})" if found else "미설치",
            }
        elif method == "ollama_pull":
            found = shutil.which("ollama")
            status_map[item_id] = {
                "installed": False,
                "ollama_ready": bool(found),
                "path": found or "",
                "detail": "Ollama 설치됨 — 모델 선택 후 다운로드 가능" if found else "Ollama 먼저 설치 필요",
            }
        elif method == "builtin_check":
            has_pkg = importlib.util.find_spec("edge_tts") is not None
            status_map[item_id] = {
                "installed": has_pkg,
                "path": "builtin:edge_tts" if has_pkg else "",
                "detail": "사용 가능 (edge-tts 내장)" if has_pkg else "브라우저 한국어 음성 폴백 가능 (edge-tts 미설치)",
            }
        elif method == "git_clone":
            subdir = tools_dir / meta["install_subdir"]
            exists = subdir.is_dir() and any(subdir.iterdir())
            status_map[item_id] = {
                "installed": exists,
                "path": str(subdir) if exists else "",
                "detail": f"설치됨 ({subdir})" if exists else f"미설치 (설치 위치: tools/{meta['install_subdir']})",
            }
    return status_map


def get_install_catalog(base_dir: Path | None = None) -> Dict[str, Any]:
    """화이트리스트 카탈로그 + 현재 설치 상태 + 동의 안내 정책을 반환한다."""
    installed = inspect_installed_catalog(base_dir)
    items: List[Dict[str, Any]] = []
    for item_id, meta in INSTALL_CATALOG.items():
        entry = dict(meta)
        entry["status"] = installed.get(item_id, {"installed": False, "path": "", "detail": "미설치"})
        items.append(entry)
    return {
        "items": items,
        "allowed_ollama_models": list(ALLOWED_OLLAMA_MODELS),
        "third_party_ids": sorted(THIRD_PARTY_IDS),
        "min_external_tools_disk_gb": MIN_EXTERNAL_TOOLS_DISK_GB,
    }


def validate_install_request(
    items: List[str],
    *,
    model_tag: str = "",
    confirmed: bool = False,
    third_party_consent: bool = False,
    base_dir: Path | None = None,
    disk_free_gb_override: Optional[float] = None,
) -> Tuple[List[str], str, bool]:
    """설치 요청을 화이트리스트·동의·디스크 용량 기준으로 엄격히 검증한다."""
    if confirmed is not True:
        raise ValueError("설치를 시작하려면 사용자 확인(confirmed=true)이 필요합니다.")

    if not isinstance(items, list) or not items:
        raise ValueError("설치할 항목을 1개 이상 선택해 주세요.")

    cleaned_items: List[str] = []
    seen: set[str] = set()
    for raw in items:
        if not isinstance(raw, str):
            raise ValueError("설치 항목 ID는 문자열이어야 합니다.")
        item_id = raw.strip()
        _check_no_metachars(item_id, "items")
        if "://" in item_id or "/" in item_id or "\\" in item_id:
            raise ValueError(f"보안 정책 위반: 임의 URL이나 경로는 설치할 수 없습니다: {item_id!r}")
        if item_id not in INSTALL_CATALOG:
            raise ValueError(
                f"허용되지 않은 설치 항목입니다: {item_id!r} (화이트리스트에 등록된 공식 항목만 설치할 수 있습니다.)"
            )
        if item_id not in seen:
            seen.add(item_id)
            cleaned_items.append(item_id)

    clean_tag = str(model_tag or "").strip()
    if clean_tag:
        _check_no_metachars(clean_tag, "model_tag")
        if clean_tag not in ALLOWED_OLLAMA_MODELS:
            raise ValueError(
                f"허용되지 않은 Ollama 모델 태그입니다: {clean_tag!r} "
                f"(허용: {', '.join(ALLOWED_OLLAMA_MODELS)})"
            )
    elif "ollama_model" in cleaned_items:
        clean_tag = "qwen2.5:3b"

    includes_third_party = any(i in THIRD_PARTY_IDS for i in cleaned_items)
    if includes_third_party:
        if third_party_consent is not True:
            raise ValueError(
                "외부 오픈소스 도구(live2d_from_image / psd2live / gpt_sovits)를 설치하려면 "
                "출처·용량·저장 위치·제3자 라이선스 동의(third_party_consent=true)가 필수입니다."
            )
        free_gb = float(disk_free_gb_override) if disk_free_gb_override is not None else get_disk_free_gb(base_dir)
        if free_gb < MIN_EXTERNAL_TOOLS_DISK_GB:
            raise ValueError(
                f"외부 오픈소스 도구 설치에는 최소 {MIN_EXTERNAL_TOOLS_DISK_GB:.0f}GB 이상의 남은 디스크 여유 공간이 필요합니다 "
                f"(현재 여유: {free_gb:.1f}GB). 디스크 공간을 확보한 뒤 다시 시도해 주세요."
            )

    return cleaned_items, clean_tag, includes_third_party


class _InstallJob:
    def __init__(self, *, job_id: str, items: List[str], model_tag: str, base_dir: Path) -> None:
        now = _now_iso()
        self.job_id = job_id
        self.items = list(items)
        self.model_tag = model_tag
        self.base_dir = base_dir
        self.status = "running"  # running | done | failed | canceled | unsupported
        self.progress = 0
        self.current_item = ""
        self.item_results: Dict[str, Dict[str, Any]] = {
            item_id: {"status": "pending", "message": "대기 중"} for item_id in items
        }
        self.logs: Deque[str] = collections.deque(maxlen=MAX_LOG_LINES)
        self.error = ""
        self.created_at = now
        self.updated_at = now
        self.finished_at = ""
        self.cancel_event = threading.Event()
        self.proc: Optional[subprocess.Popen] = None
        self.thread: Optional[threading.Thread] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "items": list(self.items),
            "model_tag": self.model_tag,
            "status": self.status,
            "progress": self.progress,
            "current_item": self.current_item,
            "item_results": {k: dict(v) for k, v in self.item_results.items()},
            "logs": list(self.logs),
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
        }


_JOBS_LOCK = threading.Lock()
_JOBS: Dict[str, _InstallJob] = {}
_JOB_ORDER: List[str] = []


def _append_log(job: _InstallJob, line: str) -> None:
    text = str(line).rstrip("\r\n")
    if not text:
        return
    with _JOBS_LOCK:
        job.logs.append(text)
        job.updated_at = _now_iso()


def _set_item_result(job: _InstallJob, item_id: str, status: str, message: str) -> None:
    with _JOBS_LOCK:
        job.item_results[item_id] = {"status": status, "message": message}
        job.updated_at = _now_iso()


def _terminate_proc(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except Exception:
                if proc.poll() is None:
                    proc.kill()
    except Exception:
        pass


class _InstallCanceled(Exception):
    pass


def _run_subprocess_streaming(
    job: _InstallJob,
    cmd: List[str],
    *,
    cwd: Path,
    timeout_sec: float = STEP_TIMEOUT_SEC,
) -> int:
    _append_log(job, f"[실행] (shell=False) {' '.join(cmd)}")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(cwd),
        shell=False,
        **subprocess_no_window_kwargs(),
    )
    with _JOBS_LOCK:
        job.proc = proc

    def _reader() -> None:
        stream = proc.stdout
        if stream is None:
            return
        try:
            for line in iter(stream.readline, ""):
                if not line:
                    break
                _append_log(job, line)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    deadline = time.monotonic() + float(timeout_sec)
    timed_out = False
    canceled = False
    try:
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            if job.cancel_event.is_set():
                canceled = True
                _terminate_proc(proc)
                break
            if time.monotonic() >= deadline:
                timed_out = True
                _terminate_proc(proc)
                break
            time.sleep(0.05)
    finally:
        with _JOBS_LOCK:
            job.proc = None
        t.join(timeout=2.0)

    if canceled or job.cancel_event.is_set():
        raise _InstallCanceled("사용자 요청으로 설치 작업이 중지되었습니다.")
    if timed_out:
        raise RuntimeError(f"설치 명령이 제한 시간({int(timeout_sec)}초)을 초과하여 중단되었습니다.")
    return proc.returncode if proc.returncode is not None else -1


def _connect_external_tool_config(item_id: str, target_dir: Path, app_dir: Path) -> None:
    """외부 오픈소스 도구 설치 성공 시에만 파이프라인/TTS 경로를 자동 연결한다."""
    if item_id == "live2d_from_image":
        save_pipeline_config({"live2d_from_image_dir": str(target_dir)}, base_dir=app_dir)
    elif item_id == "psd2live":
        cand_cmd = ""
        for cand in (
            target_dir / "psd2live.exe",
            target_dir / "bin" / "psd2live",
            target_dir / "psd2live",
        ):
            if cand.is_file():
                cand_cmd = str(cand)
                break
        if cand_cmd:
            save_pipeline_config({"psd2live_cmd": cand_cmd}, base_dir=app_dir)
        save_app_config({"live2d_tools": {"psd2live_dir": str(target_dir)}}, base_dir=app_dir)
    elif item_id == "gpt_sovits":
        save_app_config(
            {
                "tts_tools": {
                    "gpt_sovits_dir": str(target_dir),
                    "local_endpoint": "http://127.0.0.1:9880",
                }
            },
            base_dir=app_dir,
        )


def _execute_install_worker(job: _InstallJob, platform_name: str, timeout_sec: float) -> None:
    app_dir = job.base_dir
    total = max(1, len(job.items))
    had_failure = False
    unsupported_count = 0

    try:
        _append_log(job, f"[시작] 화이트리스트 설치 작업 시작 ({len(job.items)}개 항목)")

        for idx, item_id in enumerate(job.items):
            if job.cancel_event.is_set():
                raise _InstallCanceled("사용자 요청으로 설치가 중지되었습니다.")

            meta = INSTALL_CATALOG[item_id]
            with _JOBS_LOCK:
                job.current_item = item_id
                job.progress = int((idx / total) * 100)
                job.updated_at = _now_iso()
            _set_item_result(job, item_id, "running", f"{meta['name']} 설치/점검 진행 중...")
            _append_log(job, f"\n--- [{idx + 1}/{total}] {meta['name']} ({item_id}) ---")

            method = meta["method"]

            if method == "builtin_check":
                has_pkg = importlib.util.find_spec("edge_tts") is not None
                if has_pkg:
                    msg = "edge-tts가 이미 설치되어 바로 사용할 수 있습니다."
                    _append_log(job, f"[완료] {msg}")
                    _set_item_result(job, item_id, "done", msg)
                else:
                    msg = "edge-tts 패키지가 현재 Python 환경에 없습니다(브라우저 한국어 음성 폴백으로 동작하며, `pip install edge-tts==7.4.2`로 추가 가능)."
                    _append_log(job, f"[안내] {msg}")
                    _set_item_result(job, item_id, "done", msg)
                continue

            if method == "winget":
                if platform_name != "win32":
                    unsupported_count += 1
                    msg = (
                        f"비-Windows 환경({platform_name})에서는 winget 자동 설치를 지원하지 않습니다. "
                        f"공식 사이트({meta['source_url']})에서 직접 설치해 주세요."
                    )
                    _append_log(job, f"[미지원] {msg}")
                    _set_item_result(job, item_id, "unsupported", msg)
                    continue

                winget_exe = shutil.which("winget")
                if not winget_exe:
                    had_failure = True
                    msg = (
                        f"winget을 찾을 수 없어 '{meta['name']}' 자동 설치를 진행할 수 없습니다. "
                        f"Microsoft Store에서 '앱 설치 관리자(winget)'를 설치하거나 공식 주소({meta['source_url']})에서 직접 설치해 주세요."
                    )
                    _append_log(job, f"[실패] {msg}")
                    _set_item_result(job, item_id, "failed", msg)
                    continue

                cmd = [
                    winget_exe,
                    "install",
                    "--id",
                    meta["winget_id"],
                    "-e",
                    "--silent",
                    "--accept-package-agreements",
                    "--accept-source-agreements",
                ]
                rc = _run_subprocess_streaming(job, cmd, cwd=app_dir, timeout_sec=timeout_sec)
                if rc == 0:
                    msg = f"{meta['name']} 설치 완료 ({meta['winget_id']})"
                    _append_log(job, f"[완료] {msg}")
                    _set_item_result(job, item_id, "done", msg)
                else:
                    had_failure = True
                    msg = (
                        f"{meta['name']} 설치가 오류 코드({rc})로 종료되었습니다. "
                        f"공식 사이트({meta['source_url']})에서 직접 설치를 시도해 주세요."
                    )
                    _append_log(job, f"[실패] {msg}")
                    _set_item_result(job, item_id, "failed", msg)
                continue

            if method == "ollama_pull":
                ollama_exe = shutil.which("ollama")
                if not ollama_exe:
                    had_failure = True
                    msg = (
                        "ollama 명령을 찾을 수 없습니다. 먼저 'Ollama'를 설치한 뒤 PC/앱을 재시작하고 "
                        f"`ollama pull {job.model_tag}`를 실행해 주세요."
                    )
                    _append_log(job, f"[실패] {msg}")
                    _set_item_result(job, item_id, "failed", msg)
                    continue

                cmd = [ollama_exe, "pull", job.model_tag]
                rc = _run_subprocess_streaming(job, cmd, cwd=app_dir, timeout_sec=timeout_sec)
                if rc == 0:
                    msg = f"Ollama 모델 '{job.model_tag}' 다운로드 완료"
                    _append_log(job, f"[완료] {msg}")
                    _set_item_result(job, item_id, "done", msg)
                else:
                    had_failure = True
                    msg = f"Ollama 모델 '{job.model_tag}' 다운로드 실패 (exit={rc}). 네트워크 또는 Ollama 서버 실행 상태를 확인해 주세요."
                    _append_log(job, f"[실패] {msg}")
                    _set_item_result(job, item_id, "failed", msg)
                continue

            if method == "git_clone":
                git_exe = shutil.which("git")
                if not git_exe:
                    had_failure = True
                    msg = (
                        f"git 명령을 찾을 수 없어 외부 도구 '{meta['name']}'을(를) 내려받을 수 없습니다. "
                        "먼저 'Git for Windows'를 설치한 뒤 다시 시도해 주세요. (기존 config/ · character-pack/ 보존됨)"
                    )
                    _append_log(job, f"[실패] {msg}")
                    _set_item_result(job, item_id, "failed", msg)
                    continue

                tools_root = (app_dir / "tools").resolve()
                tools_root.mkdir(parents=True, exist_ok=True)
                target_dir = (tools_root / meta["install_subdir"]).resolve()
                try:
                    target_dir.relative_to(tools_root)
                except ValueError as exc:
                    raise RuntimeError("보안 정책 위반: tools/ 외부 경로는 설치할 수 없습니다.") from exc

                if (target_dir / ".git").exists():
                    cmd = [git_exe, "-C", str(target_dir), "pull", "--ff-only"]
                else:
                    cmd = [git_exe, "clone", "--depth", "1", meta["repo_url"], str(target_dir)]

                rc = _run_subprocess_streaming(job, cmd, cwd=tools_root, timeout_sec=timeout_sec)
                if rc == 0:
                    _connect_external_tool_config(item_id, target_dir, app_dir)
                    msg = f"{meta['name']} 설치 및 경로 자동 연결 완료 ({target_dir})"
                    _append_log(job, f"[완료] {msg}")
                    _set_item_result(job, item_id, "done", msg)
                else:
                    had_failure = True
                    msg = (
                        f"{meta['name']} 내려받기 실패 (exit={rc}). "
                        "기존 config/ 및 character-pack/ 데이터는 안전하게 보존되었습니다."
                    )
                    _append_log(job, f"[실패] {msg}")
                    _set_item_result(job, item_id, "failed", msg)
                continue

        with _JOBS_LOCK:
            job.current_item = ""
            job.progress = 100
            if had_failure:
                job.status = "failed"
                job.error = "일부 항목 설치에 실패했습니다. 상세 로그와 공식 다운로드 안내를 확인해 주세요."
            elif unsupported_count == len(job.items):
                job.status = "unsupported"
                job.error = f"현재 OS({platform_name})에서는 선택한 자동 설치 방식을 지원하지 않습니다."
            else:
                job.status = "done"
            job.updated_at = _now_iso()
            job.finished_at = job.updated_at
    except _InstallCanceled as exc:
        with _JOBS_LOCK:
            if job.current_item and job.item_results.get(job.current_item, {}).get("status") == "running":
                job.item_results[job.current_item] = {"status": "canceled", "message": str(exc)}
            job.status = "canceled"
            job.error = str(exc)
            job.updated_at = _now_iso()
            job.finished_at = job.updated_at
            job.logs.append(f"[중지] {exc}")
    except Exception as exc:
        logger.exception("자동 설치 작업 오류 job_id=%s", job.job_id)
        with _JOBS_LOCK:
            if job.current_item and job.item_results.get(job.current_item, {}).get("status") == "running":
                job.item_results[job.current_item] = {"status": "failed", "message": str(exc)}
            job.status = "failed"
            job.error = f"설치 중 오류가 발생했습니다: {exc}"
            job.updated_at = _now_iso()
            job.finished_at = job.updated_at
            job.logs.append(f"[오류] {exc}")


def start_install_job(
    items: List[str],
    *,
    model_tag: str = "",
    confirmed: bool = False,
    third_party_consent: bool = False,
    base_dir: Path | None = None,
    platform_name: Optional[str] = None,
    disk_free_gb_override: Optional[float] = None,
    timeout_sec: float = STEP_TIMEOUT_SEC,
) -> Dict[str, Any]:
    """화이트리스트 검증과 동의 검증 통과 후 비동기 설치 작업을 시작한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    cleaned_items, clean_tag, _has_tp = validate_install_request(
        items,
        model_tag=model_tag,
        confirmed=confirmed,
        third_party_consent=third_party_consent,
        base_dir=app_dir,
        disk_free_gb_override=disk_free_gb_override,
    )
    plat = platform_name or sys.platform

    with _JOBS_LOCK:
        for existing in _JOBS.values():
            if existing.status == "running":
                raise RuntimeError(
                    f"이미 진행 중인 설치 작업({existing.job_id})이 있습니다. 완료되거나 중지한 뒤 다시 시도해 주세요."
                )
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        job_id = f"inst_{stamp}_{uuid.uuid4().hex[:8]}"
        job = _InstallJob(job_id=job_id, items=cleaned_items, model_tag=clean_tag, base_dir=app_dir)
        _JOBS[job_id] = job
        _JOB_ORDER.append(job_id)
        while len(_JOB_ORDER) > MAX_STORED_JOBS:
            old_id = _JOB_ORDER.pop(0)
            old_job = _JOBS.get(old_id)
            if old_job and old_job.status != "running":
                _JOBS.pop(old_id, None)

        worker = threading.Thread(
            target=_execute_install_worker,
            args=(job, plat, float(timeout_sec)),
            name=f"setup-installer-{job_id}",
            daemon=True,
        )
        job.thread = worker
        snapshot = job.to_dict()

    worker.start()
    return snapshot


def get_install_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _JOBS_LOCK:
        job = _JOBS.get(str(job_id or "").strip())
        return job.to_dict() if job else None


def cancel_install_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _JOBS_LOCK:
        job = _JOBS.get(str(job_id or "").strip())
        if job is None:
            return None
        if job.status != "running":
            return job.to_dict()
        job.cancel_event.set()
        proc = job.proc
        job.logs.append("[중지] 사용자 중지 요청 접수 — 진행 중인 프로세스를 종료합니다...")
        job.updated_at = _now_iso()

    _terminate_proc(proc)
    with _JOBS_LOCK:
        return job.to_dict()
