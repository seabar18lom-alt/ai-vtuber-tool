"""공용 보안 상수·ID 검증 (Studio·Runtime 공통, pipeline 의존 0).

Runtime(AI-Agent-Runtime.exe)이 `pipeline/` 을 번들하지 않고도 자동 실행·프리셋 검증에
필요한 셸 메타문자 차단 목록과 시크릿 패턴을 쓸 수 있도록 경량 공용 모듈로 분리했다.
기존 `pipeline.live2d_bridge` / `runtime.presets` 는 이 모듈의 값을 재수출한다(호환 유지).
"""
from __future__ import annotations

import re
from typing import Any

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

SECRET_VALUE_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{12,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{12,}\b", re.IGNORECASE),
]

PACK_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
PRESET_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


def validate_pack_id(pack_id: str) -> str:
    """경로 트래버설·특수문자가 포함된 pack_id를 즉시 차단하고 정규화된 ID를 반환한다."""
    raw = str(pack_id or "").strip()
    if not raw or not PACK_ID_PATTERN.fullmatch(raw):
        raise ValueError(
            f"유효하지 않은 캐릭터 팩 ID입니다: {pack_id!r} "
            "(영문·숫자·밑줄·하이픈만 허용되며 경로 이동 문자는 차단됩니다.)"
        )
    return raw.lower()


def validate_preset_id(preset_id: str) -> str:
    """경로 트래버설 및 특수문자가 포함된 preset_id를 즉시 차단한다(기존 v2.2.0 규칙)."""
    raw = str(preset_id or "").strip()
    if not raw or not PRESET_ID_PATTERN.fullmatch(raw):
        raise ValueError(
            f"유효하지 않은 프리셋 ID입니다: {preset_id!r} "
            "(영문·숫자·밑줄·하이픈 1~64자만 허용되며 경로 이동 문자는 차단됩니다.)"
        )
    return raw.lower()


def find_secret_violation(obj: Any, path: str = "preset") -> str:
    """원시 API 키/토큰 필드·패턴이 있으면 위반 설명 문자열을, 없으면 빈 문자열을 반환한다."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_low = str(k).strip().lower()
            if key_low in FORBIDDEN_CONFIG_KEYS and v not in (None, "", False):
                return (
                    f"'{path}.{k}' 같은 원시 API 키/토큰 필드는 저장할 수 없습니다. "
                    "환경 변수명(`api_key_env`, 예: VTUBER_API_KEY)만 지정하세요."
                )
            found = find_secret_violation(v, f"{path}.{k}")
            if found:
                return found
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            found = find_secret_violation(item, f"{path}[{idx}]")
            if found:
                return found
    elif isinstance(obj, str):
        for pat in SECRET_VALUE_PATTERNS:
            if pat.search(obj):
                return f"'{path}'에 원시 API 키/토큰 형태의 값이 감지되어 저장을 차단했습니다."
    return ""
