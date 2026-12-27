"""지능 스튜디오 에이전트 프리셋 CRUD · 헤드리스/버튜버 실행 관리기 (v2.2.0).

설계 원칙:
- 프리셋은 `<app_dir>/agent-presets/<preset_id>.json`에 원자 저장(`os.replace`)되며, `.gitignore` 대상이므로 PUBLIC 저장소에 커밋되지 않는다.
- 프리셋 하나에 `appearance_pack_id`(비워 두면 헤드리스/모습 없음 모드) + `persona` + `memory` + `knowledge_docs` + `brain_profile` + `voice_profile` + `tools_whitelist`를 묶어 관리한다.
- 원시 API 키·토큰 저장과 원시 셸(`raw_shell`) 권한 활성화는 즉시 차단한다.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from pipeline.live2d_bridge import FORBIDDEN_CONFIG_KEYS, SECRET_VALUE_PATTERNS, validate_pack_id
from runtime.paths import resolve_app_dir

PRESET_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
VALID_PRESET_MODES = {"headless", "vtuber"}
VALID_BRAIN_PROVIDERS = {"ollama", "hybrid", "api", "offline"}
VALID_VOICE_PROVIDERS = {"edge_tts", "browser", "melotts", "gptsovits", "silent"}

FORBIDDEN_TOOL_PERMISSIONS = {"raw_shell", "shell", "exec", "cmd", "powershell", "bash"}

DEFAULT_TOOLS_WHITELIST: Dict[str, bool] = {
    "memory_read": True,
    "memory_write": True,
    "knowledge_read": True,
    "tts_speak": True,
    "obs_control": False,
    "web_fetch": False,
    "file_read_workspace": False,
    "raw_shell": False,
}

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_STATE: Optional[Dict[str, Any]] = None


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def validate_preset_id(preset_id: str) -> str:
    """경로 트래버설 및 특수문자가 포함된 preset_id를 즉시 차단한다."""
    raw = str(preset_id or "").strip()
    if not raw or not PRESET_ID_PATTERN.fullmatch(raw):
        raise ValueError(
            f"유효하지 않은 프리셋 ID입니다: {preset_id!r} "
            "(영문·숫자·밑줄·하이픈 1~64자만 허용되며 경로 이동 문자는 차단됩니다.)"
        )
    return raw.lower()


def _assert_no_raw_secrets(obj: Any, path: str = "preset") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_low = str(k).strip().lower()
            if key_low in FORBIDDEN_CONFIG_KEYS:
                if v not in (None, "", False):
                    raise ValueError(
                        f"보안 정책 위반: '{path}.{k}' 같은 원시 API 키/토큰 필드는 프리셋에 저장할 수 없습니다. "
                        "환경 변수명(`api_key_env`, 예: VTUBER_API_KEY)만 지정하세요."
                    )
            _assert_no_raw_secrets(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_raw_secrets(item, f"{path}[{idx}]")
    elif isinstance(obj, str):
        for pat in SECRET_VALUE_PATTERNS:
            if pat.search(obj):
                raise ValueError(
                    f"보안 정책 위반: '{path}'에 원시 API 키/토큰 형태의 값이 감지되어 저장을 차단했습니다."
                )


def _presets_dir(base_dir: Path | None = None) -> Path:
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    pdir = app_dir / "agent-presets"
    pdir.mkdir(parents=True, exist_ok=True)
    return pdir


def _preset_file(preset_id: str, base_dir: Path | None = None) -> Path:
    pid = validate_preset_id(preset_id)
    root = _presets_dir(base_dir).resolve()
    target = (root / f"{pid}.json").resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("보안 정책 위반: 프리셋 경로가 허용 폴더 외부를 가리킵니다.") from exc
    return target


def _atomic_write_json(target: Path, data: Dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(target))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


def _sanitize_tools_whitelist(raw: Any) -> Dict[str, bool]:
    wl = dict(DEFAULT_TOOLS_WHITELIST)
    if isinstance(raw, dict):
        for k, v in raw.items():
            key = str(k).strip().lower()
            if key in FORBIDDEN_TOOL_PERMISSIONS:
                if bool(v):
                    raise ValueError(
                        f"보안 정책 위반: 원시 셸 권한('{k}')은 에이전트 프리셋에서 활성화할 수 없습니다."
                    )
                continue
            if key in wl:
                wl[key] = bool(v)
    wl["raw_shell"] = False
    return wl


def _sanitize_knowledge_docs(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    docs: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw[:20]):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or f"문서_{idx + 1}.md").strip()[:120]
        content = str(item.get("content") or "").strip()[:20000]
        if not title and not content:
            continue
        doc_id = str(item.get("id") or f"doc_{uuid.uuid4().hex[:8]}").strip()
        if not PRESET_ID_PATTERN.fullmatch(doc_id):
            doc_id = f"doc_{idx + 1}_{uuid.uuid4().hex[:6]}"
        docs.append({
            "id": doc_id,
            "title": title,
            "content": content,
            "updated_at": str(item.get("updated_at") or _now_iso()),
        })
    return docs


def _normalize_preset_payload(
    payload: Dict[str, Any],
    *,
    existing: Optional[Dict[str, Any]] = None,
    forced_id: Optional[str] = None,
) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("프리셋 데이터는 JSON 객체여야 합니다.")
    _assert_no_raw_secrets(payload)

    pid = validate_preset_id(forced_id or payload.get("id") or (existing or {}).get("id") or "")
    name = str(payload.get("name") or (existing or {}).get("name") or pid).strip()[:80]
    if not name:
        raise ValueError("프리셋 이름을 입력해 주세요.")

    description = str(
        payload.get("description") if "description" in payload else (existing or {}).get("description", "")
    ).strip()[:300]

    raw_pack = (
        payload.get("appearance_pack_id")
        if "appearance_pack_id" in payload
        else (existing or {}).get("appearance_pack_id", "")
    )
    appearance_pack_id = ""
    if raw_pack is not None and str(raw_pack).strip():
        appearance_pack_id = validate_pack_id(str(raw_pack).strip())

    raw_mode = str(
        payload.get("mode") if "mode" in payload else (existing or {}).get("mode", "")
    ).strip().lower()
    if not raw_mode:
        mode = "vtuber" if appearance_pack_id else "headless"
    elif raw_mode in VALID_PRESET_MODES:
        mode = raw_mode
    else:
        raise ValueError(f"지원하지 않는 실행 모드입니다: {raw_mode!r} (지원: 'headless', 'vtuber')")

    if mode == "vtuber" and not appearance_pack_id:
        raise ValueError(
            "버튜버/OBS(vtuber) 모드는 연결할 외형 팩(appearance_pack_id)이 필요합니다. "
            "모습 없이 실행하려면 'headless' 모드를 선택해 주세요."
        )

    base_persona = dict((existing or {}).get("persona") or {})
    in_persona = payload.get("persona") if isinstance(payload.get("persona"), dict) else {}
    merged_persona = {**base_persona, **in_persona}
    forbidden_raw = merged_persona.get("forbidden", [])
    if isinstance(forbidden_raw, str):
        forbidden_list = [s.strip() for s in forbidden_raw.split(",") if s.strip()]
    elif isinstance(forbidden_raw, list):
        forbidden_list = [str(s).strip() for s in forbidden_raw if str(s).strip()]
    else:
        forbidden_list = []

    persona = {
        "display_name": str(merged_persona.get("display_name") or name).strip()[:60],
        "speech_style": str(merged_persona.get("speech_style") or "밝고 친근한 해요체, 1~2문장").strip()[:200],
        "persona_prompt": str(merged_persona.get("persona_prompt") or "").strip()[:3000],
        "safety_rules": str(merged_persona.get("safety_rules") or "개인정보·민감정보 비공개, 방송 안전 규칙 준수").strip()[:1000],
        "forbidden": forbidden_list[:50],
    }

    base_mem = dict((existing or {}).get("memory") or {"summary": "", "user_notes": [], "history": []})
    in_mem = payload.get("memory") if isinstance(payload.get("memory"), dict) else {}
    clear_hist = bool(in_mem.get("clear_history", False))
    history = [] if clear_hist else (
        in_mem.get("history") if isinstance(in_mem.get("history"), list) and len(in_mem["history"]) >= len(base_mem.get("history") or [])
        else (base_mem.get("history") or [])
    )
    user_notes = in_mem.get("user_notes") if isinstance(in_mem.get("user_notes"), list) else (base_mem.get("user_notes") or [])
    memory = {
        "summary": str(in_mem.get("summary") if "summary" in in_mem else base_mem.get("summary", "")).strip()[:4000],
        "user_notes": [str(n).strip()[:300] for n in user_notes if str(n).strip()][:50],
        "history": history[-40:],
    }

    base_brain = dict((existing or {}).get("brain_profile") or {})
    in_brain = payload.get("brain_profile") if isinstance(payload.get("brain_profile"), dict) else {}
    merged_brain = {**base_brain, **in_brain}
    b_provider = str(merged_brain.get("provider") or "ollama").strip().lower()
    if b_provider not in VALID_BRAIN_PROVIDERS:
        b_provider = "ollama"
    api_key_env = str(merged_brain.get("api_key_env") or "VTUBER_API_KEY").strip() or "VTUBER_API_KEY"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", api_key_env):
        raise ValueError(f"유효하지 않은 환경 변수명(api_key_env)입니다: {api_key_env!r}")

    brain_profile = {
        "provider": b_provider,
        "ollama_url": str(merged_brain.get("ollama_url") or "http://127.0.0.1:11434").strip()[:200],
        "model": str(merged_brain.get("model") or "qwen2.5:7b").strip()[:100],
        "api_base_url": str(
            merged_brain.get("api_base_url") or "https://generativelanguage.googleapis.com/v1beta/openai"
        ).strip()[:300],
        "api_model": str(merged_brain.get("api_model") or "gemini-2.0-flash").strip()[:100],
        "api_key_env": api_key_env,
        "daily_call_limit": max(1, min(10000, int(merged_brain.get("daily_call_limit") or 50))),
        "daily_cost_limit_usd": max(0.01, min(100.0, float(merged_brain.get("daily_cost_limit_usd") or 0.5))),
        "min_interval_sec": max(0.0, min(60.0, float(merged_brain.get("min_interval_sec") or 2.0))),
        "daily_usage": dict(merged_brain.get("daily_usage") or {"date": "", "api_calls": 0, "estimated_cost_usd": 0.0}),
    }

    base_voice = dict((existing or {}).get("voice_profile") or {})
    in_voice = payload.get("voice_profile") if isinstance(payload.get("voice_profile"), dict) else {}
    merged_voice = {**base_voice, **in_voice}
    v_provider = str(merged_voice.get("provider") or "edge_tts").strip().lower()
    if v_provider not in VALID_VOICE_PROVIDERS:
        v_provider = "edge_tts"
    voice_profile = {
        "provider": v_provider,
        "model": str(merged_voice.get("model") or "ko-KR-SunHiNeural").strip()[:100],
        "rate": max(0.5, min(2.0, float(merged_voice.get("rate") or 1.05))),
        "pitch": max(0.5, min(2.0, float(merged_voice.get("pitch") or 1.1))),
        "local_endpoint": str(merged_voice.get("local_endpoint") or "http://127.0.0.1:9880").strip()[:200],
        "ref_audio_path": str(merged_voice.get("ref_audio_path") or "").strip()[:300],
    }

    knowledge_docs = _sanitize_knowledge_docs(
        payload.get("knowledge_docs") if "knowledge_docs" in payload else (existing or {}).get("knowledge_docs", [])
    )
    tools_whitelist = _sanitize_tools_whitelist(
        payload.get("tools_whitelist") if "tools_whitelist" in payload else (existing or {}).get("tools_whitelist", {})
    )

    now = _now_iso()
    return {
        "id": pid,
        "name": name,
        "description": description,
        "mode": mode,
        "appearance_pack_id": appearance_pack_id,
        "persona": persona,
        "memory": memory,
        "knowledge_docs": knowledge_docs,
        "brain_profile": brain_profile,
        "voice_profile": voice_profile,
        "tools_whitelist": tools_whitelist,
        "created_at": str((existing or {}).get("created_at") or now),
        "updated_at": now,
    }


def list_presets(base_dir: Path | None = None) -> List[Dict[str, Any]]:
    pdir = _presets_dir(base_dir)
    items: List[Dict[str, Any]] = []
    for fp in sorted(pdir.glob("*.json")):
        if not fp.is_file() or fp.name.startswith("."):
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("id"):
                items.append(data)
        except Exception:
            continue
    return items


def get_preset(preset_id: str, base_dir: Path | None = None) -> Dict[str, Any]:
    fp = _preset_file(preset_id, base_dir)
    if not fp.is_file():
        raise FileNotFoundError(f"에이전트 프리셋을 찾을 수 없습니다: {preset_id}")
    data = json.loads(fp.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"프리셋 파일이 손상되었습니다: {preset_id}")
    return data


def create_preset(payload: Dict[str, Any], base_dir: Path | None = None) -> Dict[str, Any]:
    pid = validate_preset_id(payload.get("id") or "")
    fp = _preset_file(pid, base_dir)
    if fp.exists():
        raise ValueError(f"이미 존재하는 프리셋 ID입니다: {pid}")
    normalized = _normalize_preset_payload(payload, forced_id=pid)
    _atomic_write_json(fp, normalized)
    return normalized


def update_preset(preset_id: str, payload: Dict[str, Any], base_dir: Path | None = None) -> Dict[str, Any]:
    pid = validate_preset_id(preset_id)
    fp = _preset_file(pid, base_dir)
    existing = get_preset(pid, base_dir) if fp.exists() else None
    if existing is None:
        raise FileNotFoundError(f"에이전트 프리셋을 찾을 수 없습니다: {pid}")
    normalized = _normalize_preset_payload(payload, existing=existing, forced_id=pid)
    _atomic_write_json(fp, normalized)
    return normalized


def delete_preset(preset_id: str, base_dir: Path | None = None) -> Dict[str, Any]:
    pid = validate_preset_id(preset_id)
    fp = _preset_file(pid, base_dir)
    if not fp.is_file():
        raise FileNotFoundError(f"에이전트 프리셋을 찾을 수 없습니다: {pid}")
    fp.unlink()
    with _ACTIVE_LOCK:
        global _ACTIVE_STATE
        if _ACTIVE_STATE and _ACTIVE_STATE.get("preset_id") == pid:
            _ACTIVE_STATE = None
    return {"ok": True, "deleted_id": pid}


def start_preset(
    preset_id: str,
    *,
    mode: Optional[str] = None,
    base_dir: Path | None = None,
) -> Dict[str, Any]:
    """선택한 에이전트 프리셋을 headless(모습 없음) 또는 vtuber(OBS) 모드로 활성화한다."""
    preset = get_preset(preset_id, base_dir)
    eff_mode = str(mode or preset.get("mode") or "headless").strip().lower()
    if eff_mode not in VALID_PRESET_MODES:
        raise ValueError(f"지원하지 않는 실행 모드입니다: {eff_mode!r}")

    pack_id = str(preset.get("appearance_pack_id") or "").strip()
    if eff_mode == "vtuber" and not pack_id:
        raise ValueError(
            "이 프리셋에는 연결된 외형 팩이 없어 버튜버/OBS 모드로 실행할 수 없습니다. "
            "모습 없음(headless) 모드로 실행하거나 지능 스튜디오에서 외형 팩을 연결해 주세요."
        )

    state = {
        "running": True,
        "preset_id": preset["id"],
        "name": preset["name"],
        "mode": eff_mode,
        "render_avatar": eff_mode == "vtuber",
        "appearance_pack_id": pack_id if eff_mode == "vtuber" else "",
        "started_at": _now_iso(),
        "preset": preset,
    }
    with _ACTIVE_LOCK:
        global _ACTIVE_STATE
        _ACTIVE_STATE = state
        return dict(_ACTIVE_STATE)


def stop_preset(preset_id: Optional[str] = None) -> Dict[str, Any]:
    """현재 실행 중인 에이전트 프리셋을 중지한다."""
    with _ACTIVE_LOCK:
        global _ACTIVE_STATE
        if _ACTIVE_STATE is None:
            return {"ok": True, "stopped": False, "active": None}
        if preset_id:
            pid = validate_preset_id(preset_id)
            if _ACTIVE_STATE.get("preset_id") != pid:
                return {"ok": True, "stopped": False, "active": dict(_ACTIVE_STATE)}
        stopped_id = _ACTIVE_STATE.get("preset_id")
        _ACTIVE_STATE = None
        return {"ok": True, "stopped": True, "stopped_preset_id": stopped_id, "active": None}


def get_active_preset() -> Optional[Dict[str, Any]]:
    with _ACTIVE_LOCK:
        return dict(_ACTIVE_STATE) if _ACTIVE_STATE else None


def preset_to_runtime_pack(preset: Dict[str, Any]) -> Dict[str, Any]:
    """프리셋 설정을 runtime.brain_router / runtime.tts_engine이 바로 소비할 수 있는 팩 구조로 변환한다."""
    return {
        "id": preset["id"],
        "character": dict(preset.get("persona") or {}),
        "brain": dict(preset.get("brain_profile") or {}),
        "voice": dict(preset.get("voice_profile") or {}),
        "memory": dict(preset.get("memory") or {"summary": "", "user_notes": [], "history": []}),
        "knowledge_docs": list(preset.get("knowledge_docs") or []),
    }
