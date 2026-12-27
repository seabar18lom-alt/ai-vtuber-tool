"""외형·리깅 파이프라인 브리지 v2.1.0 (도구 진단 + 외부 CLI 자동 리깅 실행기 + 검증·원자 배포·롤백).

설계 원칙:
- PyTorch/CUDA/Node/Java 등은 번들에 포함하지 않고 외부 CLI 브리지로 연결한다.
- 더미 `.moc3` 생성이나 확인되지 않은 가짜 CLI 플래그를 성공처럼 꾸미지 않는다.
- 모든 서브프로세스는 `shell=False` 및 Windows `CREATE_NO_WINDOW` 플래그로 실행한다.
- 결과물(`.moc3` + 파싱 가능한 `model3.json` + 참조 텍스처)을 검증한 뒤 임시 스테이징 → `os.replace`로 원자 배포하며,
  기존 `appearance/parts/`는 절대 삭제하지 않고 기존 `live2d/`는 `.backup_prev` 백업 및 실패 시 자동 롤백한다.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

from runtime.paths import (
    load_app_config,
    resolve_app_dir,
    resolve_bundle_dir,
    save_app_config,
    subprocess_no_window_kwargs,
)

logger = logging.getLogger("vtuber.live2d_bridge")

MAX_LOG_LINES = 200
MAX_STORED_JOBS = 50
DEFAULT_TIMEOUT_SEC = 600
MIN_CONFIG_TIMEOUT_SEC = 10
MAX_CONFIG_TIMEOUT_SEC = 7200

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg"}
SUPPORTED_PSD_EXTS = {".psd"}
VALID_MODES = {
    "psd2live": "psd2live",
    "live2d-from-image + psd2live": "live2d-from-image + psd2live",
    "live2d-from-image+psd2live": "live2d-from-image + psd2live",
}

FORBIDDEN_CONFIG_KEYS = {
    "api_key",
    "token",
    "github_token",
    "secret",
    "password",
    "passwd",
    "auth",
    "authorization",
    "bearer",
    "credential",
    "credentials",
}

FORBIDDEN_SHELL_TOKENS = ("&&", "||", ";", "|", "`", "$(", ">", "<", "\n", "\r", "\x00")

FORBIDDEN_EXECUTABLES = {
    "cmd",
    "cmd.exe",
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "bash",
    "sh",
    "zsh",
    "fish",
    "dash",
    "ksh",
    "wsl",
    "wsl.exe",
    "rm",
    "del",
    "erase",
    "rmdir",
    "rd",
    "format",
    "reg",
    "reg.exe",
    "curl",
    "wget",
    "certutil",
    "certutil.exe",
    "mshta",
    "mshta.exe",
    "cscript",
    "cscript.exe",
    "wscript",
    "wscript.exe",
    "rundll32",
    "rundll32.exe",
    "nc",
    "ncat",
    "netcat",
}

SECRET_VALUE_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{12,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{12,}\b", re.IGNORECASE),
]

PACK_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


class RiggingError(RuntimeError):
    """리깅 실행·검증·배포 실패 예외."""

    def __init__(self, message: str, *, rollback_performed: bool = False) -> None:
        super().__init__(message)
        self.rollback_performed = rollback_performed


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _contains_traversal_segment(raw_path: str) -> bool:
    if not raw_path:
        return False
    if "\x00" in raw_path:
        return True
    parts = re.split(r"[\\/]+", raw_path.strip())
    return any(p == ".." for p in parts)


def _check_no_secrets(val: str, field_name: str) -> None:
    for pat in SECRET_VALUE_PATTERNS:
        if pat.search(val):
            raise ValueError(f"보안 정책 위반: '{field_name}' 필드에 API 키나 토큰 형태의 문자열을 저장할 수 없습니다.")


def _check_no_shell_metachars(val: str, field_name: str) -> None:
    for tok in FORBIDDEN_SHELL_TOKENS:
        if tok in val:
            raise ValueError(
                f"보안 정책 위반: '{field_name}'에 허용되지 않는 셸 메타문자({tok!r})가 포함되어 있습니다."
            )


def _split_command_tokens(raw_cmd: str, field_name: str) -> List[str]:
    text = str(raw_cmd or "").strip()
    if not text:
        return []
    _check_no_secrets(text, field_name)
    _check_no_shell_metachars(text, field_name)

    # 공백이 포함된 단일 실행 파일 경로(예: C:\Program Files\...\psd2live.exe)는 그대로 단일 토큰 처리
    try:
        cand = Path(text)
        if cand.is_file():
            if _contains_traversal_segment(text):
                raise ValueError(f"보안 정책 위반: '{field_name}'에 상위 경로 이동(..)은 사용할 수 없습니다.")
            tokens = [text]
        else:
            use_posix = os.name != "nt" and not re.match(r"^[A-Za-z]:\\", text)
            tokens = shlex.split(text, posix=use_posix)
            if not use_posix:
                tokens = [t.strip('"').strip("'") for t in tokens if t.strip()]
    except ValueError as exc:
        if "보안 정책 위반" in str(exc):
            raise
        raise ValueError(f"'{field_name}' 명령 구문을 해석할 수 없습니다: {exc}") from exc

    if not tokens:
        return []

    exe = tokens[0]
    if _contains_traversal_segment(exe):
        raise ValueError(f"보안 정책 위반: '{field_name}' 실행 경로에 상위 경로 이동(..)은 사용할 수 없습니다.")

    exe_name = Path(exe).name.lower()
    exe_stem = Path(exe).stem.lower()
    if exe_name in FORBIDDEN_EXECUTABLES or exe_stem in FORBIDDEN_EXECUTABLES:
        raise ValueError(
            f"보안 정책 위반: '{exe_name}'은(는) 위험한 셸/시스템 명령이므로 리깅 도구로 등록할 수 없습니다."
        )

    for tok in tokens[1:]:
        _check_no_secrets(tok, field_name)
        _check_no_shell_metachars(tok, field_name)
    return tokens


def _normalize_args_template(raw: Any, field_name: str) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        _check_no_secrets(text, field_name)
        _check_no_shell_metachars(text, field_name)
        try:
            items = shlex.split(text, posix=(os.name != "nt"))
        except ValueError as exc:
            raise ValueError(f"'{field_name}' 인자 템플릿 구문 오류: {exc}") from exc
    elif isinstance(raw, list):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        raise ValueError(f"'{field_name}'은(는) 문자열 또는 문자열 목록이어야 합니다.")

    for item in items:
        _check_no_secrets(item, field_name)
        _check_no_shell_metachars(item, field_name)
    return items


def validate_pack_id(pack_id: str) -> str:
    """경로 트래버설·특수문자가 포함된 pack_id를 즉시 차단하고 정규화된 ID를 반환한다."""
    raw = str(pack_id or "").strip()
    if not raw or not PACK_ID_PATTERN.fullmatch(raw):
        raise ValueError(
            f"유효하지 않은 캐릭터 팩 ID입니다: {pack_id!r} (영문·숫자·밑줄·하이픈만 허용되며 경로 이동 문자는 차단됩니다.)"
        )
    return raw.lower()


def normalize_mode(mode: str) -> str:
    key = re.sub(r"\s+", " ", str(mode or "").strip().lower())
    if key in VALID_MODES:
        return VALID_MODES[key]
    raise ValueError(
        f"지원하지 않는 리깅 모드입니다: {mode!r} (지원: 'psd2live', 'live2d-from-image + psd2live')"
    )


def validate_source_path(source_path: str, base_dir: Path | None = None) -> Tuple[Path, str]:
    """원본 경로 안전성 및 지원 형식(이미지 .png/.jpg, 2D 파츠 폴더, .psd)을 검증한다."""
    raw = str(source_path or "").strip()
    if not raw:
        raise ValueError("원본 파일 또는 2D 파츠 폴더 경로를 입력해 주세요.")
    _check_no_shell_metachars(raw, "source_path")
    if _contains_traversal_segment(raw):
        raise ValueError("보안 정책 위반: 원본 경로에 상위 경로 이동(..)은 허용되지 않습니다.")

    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    p = Path(raw)
    if not p.is_absolute():
        resolved = (app_dir / p).resolve()
        try:
            resolved.relative_to(app_dir)
        except ValueError as exc:
            raise ValueError("보안 정책 위반: 상대 원본 경로가 작업 폴더 외부를 가리킵니다.") from exc
    else:
        resolved = p.resolve()

    if not resolved.exists():
        raise ValueError(f"원본 파일 또는 폴더를 찾을 수 없습니다: {resolved}")

    if resolved.is_dir():
        has_images = any(
            f.is_file()
            and f.suffix.lower() in (SUPPORTED_IMAGE_EXTS | SUPPORTED_PSD_EXTS)
            and "_preview" not in f.relative_to(resolved).parts
            for f in resolved.rglob("*")
        )
        if not has_images:
            raise ValueError(
                f"선택한 파츠 폴더에 지원되는 이미지(.png/.jpg) 또는 .psd 파일이 없습니다: {resolved}"
            )
        return resolved, "parts_dir"

    if resolved.is_file():
        ext = resolved.suffix.lower()
        if ext in SUPPORTED_PSD_EXTS:
            return resolved, "psd"
        if ext in SUPPORTED_IMAGE_EXTS:
            return resolved, "image"
        raise ValueError(
            f"지원하지 않는 원본 파일 형식({ext or '확장자 없음'})입니다. "
            "이미지(.png/.jpg), 2D 파츠 폴더, 또는 .psd 파일만 지원합니다."
        )

    raise ValueError(f"읽을 수 없는 원본 경로입니다: {resolved}")


def _default_pipeline_config() -> Dict[str, Any]:
    return {
        "recommended_rigging_path": "live2d-from-image + psd2live",
        "alternative_pipeline": "live2d-auto-pipeline (Mode D)",
        "psd2live_cmd": "",
        "psd2live_args_template": ["{input}", "{output}"],
        "live2d_from_image_dir": "",
        "live2d_from_image_cmd": "",
        "live2d_from_image_args_template": [],
        "segmenter_cmd": "",
        "segmenter_args_template": [],
        "output_dir": "",
        "timeout_sec": DEFAULT_TIMEOUT_SEC,
        "repos": {
            "live2d_auto_pipeline": "https://github.com/CirnoOwO/live2d-auto-pipeline",
            "psd2live": "https://github.com/tsunehimatoi/psd2live",
            "live2d_from_image": "https://github.com/shino369/live2d-from-image",
            "open_llm_vtuber": "https://github.com/Open-LLM-VTuber/Open-LLM-VTuber",
            "airi": "https://github.com/moeru-ai/airi",
        },
    }


def load_pipeline_config(base_dir: Path | None = None) -> Dict[str, Any]:
    """기본 config/live2d_pipeline.json 위에 사용자 config/app_config.json의 live2d_pipeline 설정을 병합한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    bundle_dir = resolve_bundle_dir()
    cfg = _default_pipeline_config()

    for cand in (bundle_dir / "config" / "live2d_pipeline.json", app_dir / "config" / "live2d_pipeline.json"):
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    cfg.update(data)
            except Exception:
                continue

    app_cfg = load_app_config(app_dir)
    user_pipe = app_cfg.get("live2d_pipeline")
    if isinstance(user_pipe, dict):
        for key in (
            "psd2live_cmd",
            "psd2live_args_template",
            "live2d_from_image_dir",
            "live2d_from_image_cmd",
            "live2d_from_image_args_template",
            "segmenter_cmd",
            "segmenter_args_template",
            "output_dir",
            "timeout_sec",
        ):
            if key in user_pipe:
                cfg[key] = user_pipe[key]

    return cfg


def validate_pipeline_config_updates(
    updates: Dict[str, Any],
    *,
    allow_short_timeout: bool = False,
) -> Dict[str, Any]:
    """도구 경로/명령/타임아웃 설정을 검증하고 위험한 명령·트래버설·시크릿을 차단한다."""
    if not isinstance(updates, dict):
        raise ValueError("파이프라인 설정 요청 형식이 올바르지 않습니다.")

    for key in updates.keys():
        if str(key).strip().lower() in FORBIDDEN_CONFIG_KEYS:
            raise ValueError(f"보안 정책 위반: '{key}' 같은 시크릿/토큰 필드는 파이프라인 설정에 저장할 수 없습니다.")

    sanitized: Dict[str, Any] = {}

    if "psd2live_cmd" in updates and updates["psd2live_cmd"] is not None:
        raw_cmd = str(updates["psd2live_cmd"]).strip()
        if raw_cmd:
            _split_command_tokens(raw_cmd, "psd2live_cmd")
        sanitized["psd2live_cmd"] = raw_cmd

    if "live2d_from_image_cmd" in updates and updates["live2d_from_image_cmd"] is not None:
        raw_cmd = str(updates["live2d_from_image_cmd"]).strip()
        if raw_cmd:
            _split_command_tokens(raw_cmd, "live2d_from_image_cmd")
        sanitized["live2d_from_image_cmd"] = raw_cmd

    if "segmenter_cmd" in updates and updates["segmenter_cmd"] is not None:
        raw_cmd = str(updates["segmenter_cmd"]).strip()
        if raw_cmd:
            _split_command_tokens(raw_cmd, "segmenter_cmd")
        sanitized["segmenter_cmd"] = raw_cmd

    for dir_key in ("live2d_from_image_dir", "output_dir"):
        if dir_key in updates and updates[dir_key] is not None:
            raw_dir = str(updates[dir_key]).strip()
            if raw_dir:
                _check_no_secrets(raw_dir, dir_key)
                _check_no_shell_metachars(raw_dir, dir_key)
                if _contains_traversal_segment(raw_dir):
                    raise ValueError(f"보안 정책 위반: '{dir_key}'에 상위 경로 이동(..)은 허용되지 않습니다.")
            sanitized[dir_key] = raw_dir

    if "psd2live_args_template" in updates and updates["psd2live_args_template"] is not None:
        sanitized["psd2live_args_template"] = _normalize_args_template(
            updates["psd2live_args_template"], "psd2live_args_template"
        )

    if "live2d_from_image_args_template" in updates and updates["live2d_from_image_args_template"] is not None:
        sanitized["live2d_from_image_args_template"] = _normalize_args_template(
            updates["live2d_from_image_args_template"], "live2d_from_image_args_template"
        )

    if "segmenter_args_template" in updates and updates["segmenter_args_template"] is not None:
        sanitized["segmenter_args_template"] = _normalize_args_template(
            updates["segmenter_args_template"], "segmenter_args_template"
        )

    if "timeout_sec" in updates and updates["timeout_sec"] is not None:
        try:
            tval = float(updates["timeout_sec"])
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout_sec는 숫자여야 합니다.") from exc
        min_t = 0.05 if allow_short_timeout else float(MIN_CONFIG_TIMEOUT_SEC)
        if not (min_t <= tval <= float(MAX_CONFIG_TIMEOUT_SEC)):
            raise ValueError(
                f"타임아웃(timeout_sec)은 {MIN_CONFIG_TIMEOUT_SEC}~{MAX_CONFIG_TIMEOUT_SEC}초 범위여야 합니다."
            )
        sanitized["timeout_sec"] = tval if allow_short_timeout else int(tval)

    return sanitized


def save_pipeline_config(updates: Dict[str, Any], base_dir: Path | None = None) -> Dict[str, Any]:
    """검증된 파이프라인 도구 설정을 사용자 config/app_config.json에 원자 저장한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    sanitized = validate_pipeline_config_updates(updates, allow_short_timeout=False)
    save_app_config({"live2d_pipeline": sanitized}, base_dir=app_dir)
    return load_pipeline_config(app_dir)


def _probe_tool_version(binary_or_path: str, args: List[str]) -> str:
    if not binary_or_path:
        return ""
    found = binary_or_path if Path(binary_or_path).is_file() else (shutil.which(binary_or_path) or "")
    if not found:
        return ""
    try:
        proc = subprocess.run(
            [found, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
            shell=False,
            **subprocess_no_window_kwargs(),
        )
        raw = (proc.stdout or proc.stderr or "").strip().splitlines()
        return raw[0].strip() if raw else found
    except Exception:
        return found


def _resolve_configured_command(raw_cmd: str, fallback_binary: str = "") -> Tuple[str, List[str]]:
    """설정된 명령 또는 기본 바이너리의 실제 존재 여부를 확인하고 (실행경로, 기본인자)를 반환한다."""
    text = str(raw_cmd or "").strip()
    if text:
        try:
            tokens = _split_command_tokens(text, "command")
        except ValueError:
            return "", []
        if not tokens:
            return "", []
        exe = tokens[0]
        base_args = tokens[1:]
        exe_path = Path(exe)
        if exe_path.is_file():
            return str(exe_path.resolve()), base_args
        found = shutil.which(exe)
        return (found or ""), base_args

    if fallback_binary:
        found = shutil.which(fallback_binary)
        return (found or ""), []
    return "", []


def check_rigging_tools(base_dir: Path | None = None) -> Dict[str, Any]:
    cfg = load_pipeline_config(base_dir)
    node_path = shutil.which("node") or ""
    pnpm_path = shutil.which("pnpm") or ""
    uv_path = shutil.which("uv") or ""
    java_path = shutil.which("java") or ""

    psd2live_cmd_cfg = str(cfg.get("psd2live_cmd") or "").strip()
    psd2live_path, _ = _resolve_configured_command(psd2live_cmd_cfg, fallback_binary="psd2live")

    l2i_dir_cfg = str(cfg.get("live2d_from_image_dir") or "").strip()
    l2i_dir_resolved = ""
    if l2i_dir_cfg and not _contains_traversal_segment(l2i_dir_cfg):
        cand_dir = Path(l2i_dir_cfg)
        if cand_dir.exists() and cand_dir.is_dir():
            l2i_dir_resolved = str(cand_dir.resolve())

    l2i_cmd_cfg = str(cfg.get("live2d_from_image_cmd") or "").strip()
    l2i_cmd_resolved, _ = _resolve_configured_command(l2i_cmd_cfg, fallback_binary="")

    versions = {
        "node": _probe_tool_version("node", ["-v"]) if node_path else "",
        "pnpm": _probe_tool_version("pnpm", ["-v"]) if pnpm_path else "",
        "uv": _probe_tool_version("uv", ["--version"]) if uv_path else "",
        "java": _probe_tool_version("java", ["-version"]) if java_path else "",
        "psd2live": _probe_tool_version(psd2live_path, ["--version"]) if psd2live_path else "",
    }

    ready_for_psd2live = bool(psd2live_path)
    l2i_args_tpl = cfg.get("live2d_from_image_args_template") or []
    ready_for_image_pipeline = bool(
        ready_for_psd2live and l2i_dir_resolved and (l2i_cmd_resolved or (uv_path and l2i_args_tpl))
    )

    safe_config = {
        "psd2live_cmd": psd2live_cmd_cfg,
        "psd2live_args_template": list(cfg.get("psd2live_args_template") or ["{input}", "{output}"]),
        "live2d_from_image_dir": l2i_dir_cfg,
        "live2d_from_image_cmd": l2i_cmd_cfg,
        "live2d_from_image_args_template": list(l2i_args_tpl),
        "output_dir": str(cfg.get("output_dir") or "").strip(),
        "timeout_sec": int(cfg.get("timeout_sec") or DEFAULT_TIMEOUT_SEC),
    }

    return {
        "node": node_path,
        "pnpm": pnpm_path,
        "uv": uv_path,
        "java": java_path,
        "psd2live": psd2live_path,
        "live2d_from_image": l2i_dir_resolved,
        "versions": versions,
        "ready_for_moc3": ready_for_psd2live,
        "ready_for_psd2live": ready_for_psd2live,
        "ready_for_image_pipeline": ready_for_image_pipeline,
        "toolchain_ready": all([node_path, pnpm_path, uv_path]),
        "config": safe_config,
        "recommended_rigging_path": cfg.get("recommended_rigging_path", "live2d-from-image + psd2live"),
        "alternative_pipeline": cfg.get("alternative_pipeline", "live2d-auto-pipeline (Mode D)"),
        "repos": cfg.get("repos", {}),
        "note": (
            "0단계(대화+음성+모음 입싱크+2D 파츠 렌더링)에는 외부 리깅 도구가 필요하지 않습니다. "
            "Cubism 5 `.moc3` 자동 리깅을 실행하려면 외부 도구(Node, pnpm, uv, psd2live / live2d-from-image)를 설치하고 "
            "아래 도구 경로 설정을 저장한 뒤 실행하세요."
        ),
    }


def _safe_child_path(root: Path, rel_str: str) -> Path:
    raw = str(rel_str or "").strip()
    if not raw or _contains_traversal_segment(raw):
        raise RiggingError(f"안전하지 않은 참조 경로가 감지되었습니다: {rel_str!r}")
    rel = Path(raw)
    if rel.is_absolute():
        raise RiggingError(f"model3.json에 절대 경로 참조는 허용되지 않습니다: {rel_str!r}")
    root_resolved = root.resolve()
    target = (root_resolved / rel).resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise RiggingError(f"참조 파일이 출력 폴더 외부를 가리킵니다: {rel_str!r}") from exc
    return target


def verify_live2d_output(output_dir: Path) -> Dict[str, Any]:
    """출력 폴더에 유효한 .moc3 + 파싱 가능한 model3.json + 참조 텍스처가 모두 존재하는지 검증한다."""
    out_root = Path(output_dir).resolve()
    if not out_root.exists() or not out_root.is_dir():
        raise RiggingError(f"리깅 출력 폴더가 존재하지 않습니다: {out_root}")

    moc3_candidates = sorted(
        p for p in out_root.rglob("*.moc3")
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(out_root).parts)
    )
    if not moc3_candidates:
        raise RiggingError("출력 폴더에서 `.moc3` 파일을 찾을 수 없어 배포를 차단했습니다.")

    model3_candidates = sorted(
        p for p in out_root.rglob("*model3.json")
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(out_root).parts)
    )
    if not model3_candidates:
        raise RiggingError("출력 폴더에서 `model3.json` 파일을 찾을 수 없어 배포를 차단했습니다.")

    model3_path = model3_candidates[0]
    model_root = model3_path.parent.resolve()
    try:
        model_data = json.loads(model3_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RiggingError(f"`model3.json` JSON 파싱에 실패하여 배포를 차단했습니다: {exc}") from exc

    if not isinstance(model_data, dict):
        raise RiggingError("`model3.json` 최상위 구조가 올바른 JSON 객체가 아닙니다.")

    refs = model_data.get("FileReferences")
    if not isinstance(refs, dict):
        raise RiggingError("`model3.json`에 `FileReferences` 항목이 누락되어 배포를 차단했습니다.")

    moc_ref = str(refs.get("Moc") or "").strip()
    if not moc_ref:
        raise RiggingError("`model3.json`의 `FileReferences.Moc` 항목이 비어 있어 배포를 차단했습니다.")

    moc_path = _safe_child_path(model_root, moc_ref)
    if not moc_path.is_file() or moc_path.stat().st_size <= 0:
        raise RiggingError(f"`model3.json`이 참조하는 `.moc3` 파일이 없거나 비어 있습니다: {moc_ref}")

    textures_ref = refs.get("Textures")
    if not isinstance(textures_ref, list) or not textures_ref:
        raise RiggingError("`model3.json`의 `FileReferences.Textures` 목록이 비어 있어 배포를 차단했습니다.")

    verified_textures: List[str] = []
    for tex in textures_ref:
        tex_str = str(tex or "").strip()
        tex_path = _safe_child_path(model_root, tex_str)
        if not tex_path.is_file() or tex_path.stat().st_size <= 0:
            raise RiggingError(f"`model3.json`이 참조하는 텍스처 파일이 없거나 비어 있습니다: {tex_str}")
        verified_textures.append(tex_path.relative_to(model_root).as_posix())

    # 선택적 보조 참조 경로 안전성 검사
    for opt_key in ("Physics", "Pose", "DisplayInfo", "UserData"):
        opt_val = refs.get(opt_key)
        if isinstance(opt_val, str) and opt_val.strip():
            _safe_child_path(model_root, opt_val.strip())

    return {
        "model_root": model_root,
        "moc3_file": moc_path.relative_to(model_root).as_posix(),
        "model3_json": model3_path.relative_to(model_root).as_posix(),
        "textures": verified_textures,
    }


def _copy_tree_safe(src_root: Path, dst_root: Path) -> None:
    src_resolved = src_root.resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    for item in src_resolved.rglob("*"):
        rel = item.relative_to(src_resolved)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if item.is_symlink():
            raise RiggingError(f"보안 정책 위반: 출력물에 심볼릭 링크가 포함되어 있습니다({rel}).")
        target = dst_root / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def deploy_live2d_atomically(
    pack_id: str,
    verified_model_root: Path,
    base_dir: Path | None = None,
) -> Dict[str, Any]:
    """검증된 Live2D 모델 폴더를 character-pack/<pack_id>/appearance/live2d/로 원자 교체한다.

    - 기존 `appearance/parts/`는 절대 수정하거나 삭제하지 않는다.
    - 기존 `appearance/live2d/`가 있으면 `appearance/.backup_prev`로 백업 후 `os.replace`로 교체한다.
    - 교체 또는 배포 후 재검증 중 오류가 발생하면 `.backup_prev`에서 자동 롤백한다.
    """
    pid = validate_pack_id(pack_id)
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    packs_root = (app_dir / "character-pack").resolve()
    pack_dir = (packs_root / pid).resolve()
    try:
        pack_dir.relative_to(packs_root)
    except ValueError as exc:
        raise RiggingError("보안 정책 위반: 팩 경로가 허용 범위를 벗어났습니다.") from exc
    if not pack_dir.exists():
        raise RiggingError(f"캐릭터 팩을 찾을 수 없습니다: {pid}")

    appearance_dir = pack_dir / "appearance"
    appearance_dir.mkdir(parents=True, exist_ok=True)
    live2d_dir = appearance_dir / "live2d"
    backup_dir = appearance_dir / ".backup_prev"
    staging_dir = appearance_dir / f".live2d_staging_{uuid.uuid4().hex[:8]}"
    prev_backup_aside = appearance_dir / f".backup_prev_old_{uuid.uuid4().hex[:8]}"

    backed_up_current = False
    moved_old_backup = False

    try:
        # 1. 동일 파일시스템 임시 스테이징 복사 및 사전 무결성 검증
        _copy_tree_safe(Path(verified_model_root), staging_dir)
        verify_live2d_output(staging_dir)

        # 2. 기존 live2d/가 있으면 .backup_prev로 안전 백업
        if live2d_dir.exists():
            if backup_dir.exists():
                os.replace(str(backup_dir), str(prev_backup_aside))
                moved_old_backup = True
            os.replace(str(live2d_dir), str(backup_dir))
            backed_up_current = True

        # 3. 임시 스테이징 -> live2d/ 원자 교체
        os.replace(str(staging_dir), str(live2d_dir))

        # 4. 배포 직후 최종 무결성 재검증
        verified = verify_live2d_output(live2d_dir)

        # 이전 구버전 백업 잔여물 정리
        if moved_old_backup and prev_backup_aside.exists():
            shutil.rmtree(prev_backup_aside, ignore_errors=True)

        return {
            "deployed_dir": str(live2d_dir),
            "backup_created": backed_up_current,
            "backup_dir": str(backup_dir) if backed_up_current else "",
            "moc3_file": verified["moc3_file"],
            "model3_json": verified["model3_json"],
            "textures": verified["textures"],
        }
    except Exception as exc:
        rollback_performed = False
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

        if backed_up_current:
            if live2d_dir.exists():
                shutil.rmtree(live2d_dir, ignore_errors=True)
            if backup_dir.exists():
                try:
                    os.replace(str(backup_dir), str(live2d_dir))
                    rollback_performed = True
                except Exception:
                    logger.exception("live2d .backup_prev 롤백 실패")
            if moved_old_backup and prev_backup_aside.exists() and not backup_dir.exists():
                try:
                    os.replace(str(prev_backup_aside), str(backup_dir))
                except Exception:
                    pass
        elif moved_old_backup and prev_backup_aside.exists() and not backup_dir.exists():
            try:
                os.replace(str(prev_backup_aside), str(backup_dir))
            except Exception:
                pass

        if rollback_performed:
            msg = f"Live2D 배포 검증에 실패하여 이전 모델을 `.backup_prev`에서 자동 복원했습니다: {exc}"
        else:
            msg = f"Live2D 원자 배포에 실패했습니다(기존 파츠/모델 보존됨): {exc}"
        raise RiggingError(msg, rollback_performed=rollback_performed) from exc


class _RiggingJob:
    def __init__(
        self,
        *,
        job_id: str,
        pack_id: str,
        source_path: str,
        source_type: str,
        mode: str,
        base_dir: Path,
    ) -> None:
        now = _now_iso()
        self.job_id = job_id
        self.pack_id = pack_id
        self.source_path = source_path
        self.source_type = source_type
        self.mode = mode
        self.base_dir = base_dir
        self.stage = "validating"
        self.status = "running"
        self.progress = 5
        self.command: List[str] = []
        self.logs: Deque[str] = collections.deque(maxlen=MAX_LOG_LINES)
        self.error = ""
        self.rollback_performed = False
        self.deployed_dir = ""
        self.verified_files: Dict[str, Any] = {}
        self.created_at = now
        self.updated_at = now
        self.finished_at = ""
        self.exit_code: Optional[int] = None
        self.cancel_event = threading.Event()
        self.proc: Optional[subprocess.Popen] = None
        self.thread: Optional[threading.Thread] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "pack_id": self.pack_id,
            "source_path": self.source_path,
            "source_type": self.source_type,
            "mode": self.mode,
            "stage": self.stage,
            "status": self.status,
            "progress": self.progress,
            "command": list(self.command),
            "logs": list(self.logs),
            "error": self.error,
            "rollback_performed": self.rollback_performed,
            "deployed_dir": self.deployed_dir,
            "verified_files": dict(self.verified_files),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
            "exit_code": self.exit_code,
        }


_JOBS_LOCK = threading.Lock()
_JOBS: Dict[str, _RiggingJob] = {}
_JOB_ORDER: List[str] = []


def _append_log(job: _RiggingJob, line: str) -> None:
    text = str(line).rstrip("\r\n")
    if not text:
        return
    with _JOBS_LOCK:
        job.logs.append(text)
        job.updated_at = _now_iso()


def _set_stage(job: _RiggingJob, stage: str, progress: int, *, status: Optional[str] = None) -> None:
    with _JOBS_LOCK:
        job.stage = stage
        job.progress = progress
        if status is not None:
            job.status = status
            if status in ("done", "failed", "canceled"):
                job.finished_at = _now_iso()
        job.updated_at = _now_iso()


def _finish_error(job: _RiggingJob, message: str, *, canceled: bool = False, rollback: bool = False) -> None:
    with _JOBS_LOCK:
        job.stage = "canceled" if canceled else "failed"
        job.status = "canceled" if canceled else "failed"
        job.error = message
        job.rollback_performed = rollback
        job.updated_at = _now_iso()
        job.finished_at = job.updated_at
        job.logs.append(f"[{'취소' if canceled else '오류'}] {message}")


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


def _expand_args_template(
    template: List[str],
    *,
    input_path: Path,
    output_path: Path,
    pack_id: str,
    mode: str,
    source_type: str,
) -> List[str]:
    mapping = {
        "{input}": str(input_path),
        "{output}": str(output_path),
        "{pack_id}": pack_id,
        "{mode}": mode,
        "{source_type}": source_type,
    }
    out: List[str] = []
    for raw in template:
        val = str(raw)
        for placeholder, repl in mapping.items():
            val = val.replace(placeholder, repl)
        out.append(val)
    return out


def _run_external_step(
    job: _RiggingJob,
    cmd: List[str],
    *,
    cwd: Path,
    timeout_sec: float,
    step_label: str,
) -> int:
    with _JOBS_LOCK:
        job.command = list(cmd)
        job.updated_at = _now_iso()

    _append_log(job, f"[{step_label}] 외부 CLI 실행 시작 (shell=False): {' '.join(cmd)}")
    try:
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
    except FileNotFoundError as exc:
        raise RiggingError(f"실행 파일을 찾을 수 없습니다: {cmd[0]} ({exc})") from exc
    except Exception as exc:
        raise RiggingError(f"외부 리깅 프로세스를 시작하지 못했습니다: {exc}") from exc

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

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()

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
        reader_thread.join(timeout=2.0)

    if canceled or job.cancel_event.is_set():
        raise _CanceledError("사용자 요청으로 리깅 작업이 취소되었습니다. 기존 appearance/parts/ 파츠는 보존되었습니다.")

    if timed_out:
        raise RiggingError(
            f"외부 리깅 도구({step_label}) 실행이 제한 시간({timeout_sec:g}초)을 초과하여 중단되었습니다. "
            "기존 appearance/parts/ 파츠는 안전하게 보존되었습니다."
        )

    rc = proc.returncode if proc.returncode is not None else -1
    with _JOBS_LOCK:
        job.exit_code = rc
    if rc != 0:
        raise RiggingError(
            f"외부 리깅 도구({step_label})가 비정상 종료 코드({rc})를 반환했습니다. "
            "실시간 로그를 확인해 주세요. 기존 appearance/parts/ 파츠는 안전하게 보존되었습니다."
        )
    _append_log(job, f"[{step_label}] 외부 CLI 정상 종료 (exit=0)")
    return rc


class _CanceledError(Exception):
    pass


def _execute_rigging_worker(
    job: _RiggingJob,
    resolved_source: Path,
    merged_cfg: Dict[str, Any],
) -> None:
    app_dir = job.base_dir
    custom_out = str(merged_cfg.get("output_dir") or "").strip()
    is_ephemeral_work = not bool(custom_out)
    if custom_out:
        out_base = Path(custom_out)
        if not out_base.is_absolute():
            out_base = (app_dir / out_base).resolve()
        else:
            out_base = out_base.resolve()
        work_dir = out_base / job.job_id
    else:
        work_dir = (app_dir / ".rigging_work" / job.job_id).resolve()

    try:
        _set_stage(job, "validating", 10)
        _append_log(job, f"[검증] 팩={job.pack_id}, 모드={job.mode}, 원본={resolved_source} ({job.source_type})")

        if job.cancel_event.is_set():
            raise _CanceledError("작업 시작 전 취소 요청을 받았습니다.")

        # 모드-원본 호환성 확인
        if job.mode == "psd2live" and job.source_type == "image":
            raise RiggingError(
                "`psd2live` 단독 모드는 `.psd` 파일 또는 2D 파츠 폴더 입력용입니다. "
                "단일 이미지(.png/.jpg)는 `live2d-from-image + psd2live` 모드를 선택해 주세요."
            )

        # 외부 도구 존재 검증 (가짜 CLI 플래그/더미 변환 절대 금지)
        psd2live_cmd_raw = str(merged_cfg.get("psd2live_cmd") or "").strip()
        psd2live_exe, psd2live_base_args = _resolve_configured_command(psd2live_cmd_raw, fallback_binary="psd2live")
        if not psd2live_exe:
            raise RiggingError(
                "외부 리깅 도구(psd2live)가 설치되어 있지 않거나 실행 경로를 찾을 수 없습니다. "
                "Node/pnpm과 psd2live를 설치한 뒤 '외형 작업실 > 외부 도구 설정'에 psd2live 실행 경로를 등록해 주세요. "
                "(참고: https://github.com/tsunehimatoi/psd2live) — 기존 appearance/parts/ 파츠는 보존됩니다."
            )

        psd2live_tpl = merged_cfg.get("psd2live_args_template") or ["{input}", "{output}"]
        timeout_sec = float(merged_cfg.get("timeout_sec") or DEFAULT_TIMEOUT_SEC)

        need_l2i_step = job.mode == "live2d-from-image + psd2live" and job.source_type in ("image", "parts_dir")
        l2i_dir_path: Optional[Path] = None
        l2i_exe = ""
        l2i_base_args: List[str] = []
        l2i_tpl: List[str] = []

        if need_l2i_step:
            l2i_dir_raw = str(merged_cfg.get("live2d_from_image_dir") or "").strip()
            if not l2i_dir_raw or _contains_traversal_segment(l2i_dir_raw):
                raise RiggingError(
                    "`live2d-from-image + psd2live` 모드를 사용하려면 먼저 `live2d-from-image` 설치 폴더 경로를 "
                    "'외형 작업실 > 외부 도구 설정'에 지정해야 합니다. "
                    "(참고: https://github.com/shino369/live2d-from-image) — 기존 appearance/parts/ 파츠는 보존됩니다."
                )
            l2i_dir_path = Path(l2i_dir_raw).resolve()
            if not l2i_dir_path.exists() or not l2i_dir_path.is_dir():
                raise RiggingError(
                    f"`live2d-from-image` 폴더를 찾을 수 없습니다: {l2i_dir_path}. "
                    "설치 경로를 다시 확인해 주세요. 기존 appearance/parts/ 파츠는 보존됩니다."
                )

            l2i_cmd_raw = str(merged_cfg.get("live2d_from_image_cmd") or "").strip()
            l2i_tpl = list(merged_cfg.get("live2d_from_image_args_template") or [])
            if l2i_cmd_raw:
                l2i_exe, l2i_base_args = _resolve_configured_command(l2i_cmd_raw)
            else:
                l2i_exe, l2i_base_args = _resolve_configured_command("", fallback_binary="uv")

            if not l2i_exe:
                raise RiggingError(
                    "`live2d-from-image` 실행기(`uv` 또는 사용자 지정 명령)를 찾을 수 없습니다. "
                    "uv를 설치하거나 `live2d_from_image_cmd`를 설정해 주세요. 기존 appearance/parts/ 파츠는 보존됩니다."
                )
            if not l2i_tpl:
                raise RiggingError(
                    "`live2d-from-image` CLI 인자 템플릿(`live2d_from_image_args_template`)이 비어 있습니다. "
                    "설치한 `live2d-from-image` 버전의 실제 실행 인자 템플릿(예: `{input}`, `{output}`)을 설정한 뒤 실행해 주세요. "
                    "(미검증 가짜 CLI 플래그는 자동 실행하지 않습니다.)"
                )

        # 작업 스테이징 디렉터리 생성
        work_dir.mkdir(parents=True, exist_ok=True)
        _set_stage(job, "running", 25)

        psd2live_input = resolved_source
        if need_l2i_step and l2i_dir_path is not None:
            step1_out = work_dir / "step1_psd"
            step1_out.mkdir(parents=True, exist_ok=True)
            step1_args = _expand_args_template(
                l2i_tpl,
                input_path=resolved_source,
                output_path=step1_out,
                pack_id=job.pack_id,
                mode=job.mode,
                source_type=job.source_type,
            )
            step1_cmd = [l2i_exe, *l2i_base_args, *step1_args]
            _run_external_step(job, step1_cmd, cwd=l2i_dir_path, timeout_sec=timeout_sec, step_label="live2d-from-image")

            generated_psds = sorted(p for p in step1_out.rglob("*.psd") if p.is_file())
            if not generated_psds:
                raise RiggingError(
                    "`live2d-from-image` 단계가 완료되었지만 출력 폴더에서 `.psd` 파일을 찾을 수 없습니다."
                )
            psd2live_input = generated_psds[0]
            _append_log(job, f"[진행] 1단계 PSD 생성 확인: {psd2live_input.name}")
            _set_stage(job, "running", 55)
        elif job.mode == "live2d-from-image + psd2live" and job.source_type == "psd":
            _append_log(job, "[안내] 입력이 이미 .psd 파일이므로 1단계(live2d-from-image)를 건너뛰고 psd2live를 실행합니다.")

        step2_out = work_dir / "step2_moc3"
        step2_out.mkdir(parents=True, exist_ok=True)
        step2_args = _expand_args_template(
            list(psd2live_tpl),
            input_path=psd2live_input,
            output_path=step2_out,
            pack_id=job.pack_id,
            mode=job.mode,
            source_type=job.source_type,
        )
        step2_cmd = [psd2live_exe, *psd2live_base_args, *step2_args]
        _run_external_step(job, step2_cmd, cwd=work_dir, timeout_sec=timeout_sec, step_label="psd2live")

        if job.cancel_event.is_set():
            raise _CanceledError("배포 전 취소 요청을 받아 중단했습니다.")

        # 결과물 무결성 검증
        _set_stage(job, "verifying", 75)
        _append_log(job, "[검증] 출력 폴더의 .moc3 / model3.json / 참조 텍스처 무결성을 검증 중...")
        verified = verify_live2d_output(step2_out)
        _append_log(
            job,
            f"[검증] 통과 — moc3={verified['moc3_file']}, model3={verified['model3_json']}, "
            f"텍스처={len(verified['textures'])}개",
        )

        if job.cancel_event.is_set():
            raise _CanceledError("배포 직전 취소 요청을 받아 중단했습니다.")

        # 원자적 배포
        _set_stage(job, "deploying", 90)
        _append_log(job, f"[배포] character-pack/{job.pack_id}/appearance/live2d/ 원자 배포 진행 중 (기존 parts/ 보존)...")
        deploy_res = deploy_live2d_atomically(job.pack_id, verified["model_root"], base_dir=app_dir)

        with _JOBS_LOCK:
            job.deployed_dir = deploy_res["deployed_dir"]
            job.verified_files = {
                "moc3_file": deploy_res["moc3_file"],
                "model3_json": deploy_res["model3_json"],
                "textures": deploy_res["textures"],
                "backup_created": deploy_res["backup_created"],
            }
        _append_log(job, f"[완료] Live2D 모델 원자 배포 성공! ({deploy_res['moc3_file']})")
        _set_stage(job, "done", 100, status="done")

    except _CanceledError as exc:
        _finish_error(job, str(exc), canceled=True, rollback=False)
    except RiggingError as exc:
        _finish_error(job, str(exc), canceled=False, rollback=exc.rollback_performed)
    except Exception as exc:
        logger.exception("리깅 작업 처리 중 예기치 않은 오류 job_id=%s", job.job_id)
        _finish_error(job, f"리깅 처리 중 예기치 않은 오류가 발생했습니다: {exc}", canceled=False, rollback=False)
    finally:
        if is_ephemeral_work and work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)
            parent_work = app_dir / ".rigging_work"
            try:
                if parent_work.exists() and not any(parent_work.iterdir()):
                    parent_work.rmdir()
            except Exception:
                pass


def start_rigging_job(
    pack_id: str,
    source_path: str,
    mode: str = "psd2live",
    options: Optional[Dict[str, Any]] = None,
    *,
    base_dir: Path | None = None,
) -> Dict[str, Any]:
    """비동기 외부 CLI 리깅 작업을 시작하고 작업 메타데이터를 반환한다."""
    pid = validate_pack_id(pack_id)
    norm_mode = normalize_mode(mode)
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()

    pack_dir = (app_dir / "character-pack" / pid).resolve()
    if not pack_dir.exists() or not pack_dir.is_dir():
        raise ValueError(f"캐릭터 팩을 찾을 수 없습니다: {pid}")

    resolved_source, source_type = validate_source_path(source_path, base_dir=app_dir)

    merged_cfg = load_pipeline_config(app_dir)
    if options:
        opt_sanitized = validate_pipeline_config_updates(options, allow_short_timeout=True)
        merged_cfg.update(opt_sanitized)

    with _JOBS_LOCK:
        for existing in _JOBS.values():
            if existing.pack_id == pid and existing.status == "running":
                raise RuntimeError(
                    f"캐릭터 팩 '{pid}'에 이미 진행 중인 리깅 작업({existing.job_id})이 있습니다. 완료 또는 취소 후 다시 시도하세요."
                )

        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        job_id = f"rig_{stamp}_{uuid.uuid4().hex[:8]}"
        job = _RiggingJob(
            job_id=job_id,
            pack_id=pid,
            source_path=str(resolved_source),
            source_type=source_type,
            mode=norm_mode,
            base_dir=app_dir,
        )
        _JOBS[job_id] = job
        _JOB_ORDER.append(job_id)
        while len(_JOB_ORDER) > MAX_STORED_JOBS:
            old_id = _JOB_ORDER.pop(0)
            old_job = _JOBS.get(old_id)
            if old_job and old_job.status != "running":
                _JOBS.pop(old_id, None)

        worker = threading.Thread(
            target=_execute_rigging_worker,
            args=(job, resolved_source, merged_cfg),
            name=f"rig-worker-{job_id}",
            daemon=True,
        )
        job.thread = worker
        snapshot = job.to_dict()

    worker.start()
    return snapshot


def get_rigging_job_status(job_id: str) -> Optional[Dict[str, Any]]:
    """지정한 job_id의 실시간 상태·단계·로그를 반환한다."""
    with _JOBS_LOCK:
        job = _JOBS.get(str(job_id or "").strip())
        return job.to_dict() if job else None


def cancel_rigging_job(job_id: str) -> Optional[Dict[str, Any]]:
    """진행 중인 리깅 작업을 안전하게 취소(종료)한다."""
    with _JOBS_LOCK:
        job = _JOBS.get(str(job_id or "").strip())
        if job is None:
            return None
        if job.status != "running":
            return job.to_dict()
        job.cancel_event.set()
        proc = job.proc
        job.logs.append("[취소] 사용자 취소 요청 접수 — 외부 프로세스를 종료하는 중...")
        job.updated_at = _now_iso()

    _terminate_proc(proc)
    with _JOBS_LOCK:
        return job.to_dict()


def get_latest_rigging_job(pack_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """가장 최근 리깅 작업 상태를 반환한다(pack_id 지정 시 해당 팩 기준)."""
    pid = validate_pack_id(pack_id) if pack_id else None
    with _JOBS_LOCK:
        for jid in reversed(_JOB_ORDER):
            job = _JOBS.get(jid)
            if job is None:
                continue
            if pid is None or job.pack_id == pid:
                return job.to_dict()
        return None


def inspect_pipeline_readiness(pack_id: str = "aki", base_dir: Path | None = None) -> Dict[str, Any]:
    """캐릭터 팩의 2D 파츠/.moc3 준비 상태와 외부 리깅 도구·최근 작업 상태를 함께 점검한다."""
    pid = validate_pack_id(pack_id)
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    tools = check_rigging_tools(app_dir)
    pack_dir = app_dir / "character-pack" / pid
    app_sub = pack_dir / "appearance"
    parts_dir = app_sub / "parts"
    live2d_dir = app_sub / "live2d"
    backup_dir = app_sub / ".backup_prev"
    rigging_file = app_sub / "rigging.json"

    png_count = 0
    if parts_dir.exists():
        png_count = sum(1 for p in parts_dir.rglob("*.png") if "_preview" not in p.parts)

    moc3_files: List[str] = []
    if app_sub.exists():
        moc3_files = sorted(
            str(p.relative_to(app_sub).as_posix())
            for p in app_sub.rglob("*.moc3")
            if not any(part.startswith(".") for part in p.relative_to(app_sub).parts)
        )

    if moc3_files:
        stage = "live2d_moc3"
        summary = f"Live2D .moc3 모델 감지 ({len(moc3_files)}개)"
    elif png_count > 0:
        stage = "2d_cut_parts"
        summary = f"2D 컷팅 파츠 연결됨 (PNG {png_count}장)"
    else:
        stage = "vector_fallback"
        summary = "기본 벡터 아바타 모드 (appearance/parts/에 파츠 PNG를 넣으면 2D 파츠로 자동 전환)"

    latest_job = get_latest_rigging_job(pid)
    active_job_id = latest_job["job_id"] if (latest_job and latest_job.get("status") == "running") else ""

    return {
        "pack_id": pid,
        "stage": stage,
        "summary": summary,
        "rigging_json_exists": rigging_file.exists(),
        "parts_png_count": png_count,
        "moc3_files": moc3_files,
        "live2d_dir_exists": live2d_dir.exists(),
        "backup_exists": backup_dir.exists(),
        "tools": tools,
        "rigging": {
            "active_job_id": active_job_id,
            "latest_job": latest_job,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Live2D 리깅 파이프라인 도구 점검")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--pack", default="aki", help="점검할 캐릭터 팩 ID (기본: aki)")
    args = parser.parse_args()
    status = inspect_pipeline_readiness(pack_id=args.pack)
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        print("=== Live2D / 외형 파이프라인 점검 ===")
        print(f"  팩 상태: [{status['stage']}] {status['summary']}")
        tools = status["tools"]
        for k in ("node", "pnpm", "uv", "java", "psd2live"):
            ver = tools["versions"].get(k) or ""
            label = f"{tools[k]} ({ver})" if tools[k] and ver and ver != tools[k] else (tools[k] or "미설치")
            print(f"  {k:8s}: {label}")
        print("  안내    :", tools["note"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
