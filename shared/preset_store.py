"""공용 프리셋 저장소 계약 v1 (v3.2.0 — Studio 쓰기 / Runtime 읽기 전용).

한눈에 보는 계약:
- 기본 폴더: `%LOCALAPPDATA%\\AI-VTuber-Tool\\Presets\\` (환경변수 `AI_VTUBER_PRESETS_DIR` 우선,
  그다음 `settings.json` 의 `presets_dir`, 그다음 기본값).
- 캐릭터 1명 = 폴더 1개(`<preset_id>/preset.json` 이 유일한 진입점).
    <preset_id>/
      preset.json               매니페스트(스키마·엔진·참조 상대경로·파일 해시 목록)
      thumbnail.png             목록 카드용 512×512 (선택)
      appearance/               rigging.json · appearance.json · parts/**.png (character-pack 과 동일 레이아웃)
      voice/voice.json
      brain/brain.json · brain/character.json
      memory/memory.json        기본 기억 템플릿(실제 대화 기억은 Runtime 전용 worker 폴더에 격리)
- Studio 는 `.studio-work/<id>` 작업 사본에서 편집한 뒤 **스테이징 → 원자적 교체**로 `Presets/<id>` 에 저장한다.
  (`.staging-*`, `.backup`, `.trash`, `.studio-work` 처럼 점으로 시작하는 폴더는 Runtime 스캔에서 제외)
- Runtime 은 프리셋 폴더를 **읽기 전용**으로 스캔·검증·로드한다. 손상 JSON·경로 트래버설·절대경로는 차단한다.
- 첫 실행 시 내장 `aki`(실제 파츠 41장 포함) 를 기본 프리셋으로 안전 시드한다(이미 있으면 덮어쓰지 않음).
"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from shared.safety import PRESET_ID_PATTERN, find_secret_violation, validate_preset_id as _validate_id_strict

SCHEMA_VERSION = 1
PRESET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,47}$")
DEFAULT_PRESET_ID = "aki"
CORE_RENDER_SLOTS = ("head_base", "eyes_open", "eyes_closed", "mouth_X", "hair_front", "hair_back")
NESTED_CUT_ROOT_NAMES = ("aki-live2d-parts-cut-common", "aki-live2d-parts-cut")
ALLOWED_ASSET_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".json"}
SKIP_COPY_NAMES = {"__pycache__", ".studio_state.json", ".studio_manifest.json", ".DS_Store"}
THUMBNAIL_SIZE = 512
# v3.0.1: 매니페스트가 가리키는 선택 파일들. 파일이 없으면 손상으로 단정하지 않고
# 템플릿(시드)으로 복구하거나 참조만 무시한다(구버전 프리셋의 voice/voice.json 누락 자동 복구).
MANIFEST_OPTIONAL_REFS = ("voice", "brain", "memory", "thumbnail")
_DEFAULT_REF_PATHS = {
    "voice": "voice/voice.json",
    "brain": "brain/brain.json",
    "memory": "memory/memory.json",
    "thumbnail": "thumbnail.png",
}
_REPAIR_TEMPLATE_RELS = {
    "voice": ("voice/voice.json",),
    "brain": ("brain/brain.json", "brain.json"),
    "memory": ("memory/memory.json",),
    "thumbnail": ("thumbnail.png",),
    "character": ("brain/character.json", "character.json"),
}
_LOCK = threading.RLock()


class PresetError(RuntimeError):
    """프리셋 계약 위반(손상·경로 이탈·시크릿·시드 실패 등)을 구조화해 전달한다."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = str(code or "PRESET_ERROR")
        self.message = str(message or "프리셋 처리 오류")

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": False, "code": self.code, "message": self.message}


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def _read_json(path: Path) -> Any:
    raw = path.read_text(encoding="utf-8")
    return json.loads(raw)


def _write_json_atomic(target: Path, data: Any) -> None:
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


# ---------------------------------------------------------------------------
# 경로 계약 (데이터 루트 · Presets · Runtime · Studio 작업 사본)
# ---------------------------------------------------------------------------


def default_data_root() -> Path:
    env = os.environ.get("AI_VTUBER_DATA_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return (Path(local) / "AI-VTuber-Tool").resolve()
    if os.name == "nt":  # pragma: no cover - Windows without LOCALAPPDATA (rare)
        return (Path.home() / "AppData" / "Local" / "AI-VTuber-Tool").resolve()
    return (Path.home() / ".local" / "share" / "AI-VTuber-Tool").resolve()


def _data_root(data_root: Path | None = None) -> Path:
    return Path(data_root).expanduser().resolve() if data_root else default_data_root()


def settings_path(data_root: Path | None = None) -> Path:
    return _data_root(data_root) / "settings.json"


def load_settings(data_root: Path | None = None) -> Dict[str, Any]:
    path = settings_path(data_root)
    base = {"schema_version": SCHEMA_VERSION, "presets_dir": "", "shared_servers": {}}
    if not path.is_file():
        return base
    try:
        data = _read_json(path)
        if isinstance(data, dict):
            base.update(data)
    except Exception:
        pass
    return base


def save_settings(updates: Dict[str, Any], data_root: Path | None = None) -> Dict[str, Any]:
    with _LOCK:
        cur = load_settings(data_root)
        for key, val in (updates or {}).items():
            if key in {"api_key", "token", "secret", "password"}:
                continue
            if key == "presets_dir":
                cur[key] = str(val or "").strip()
            elif key == "shared_servers" and isinstance(val, dict):
                merged = dict(cur.get("shared_servers") or {})
                for sk in ("ollama_url", "gpt_sovits_url"):
                    if sk in val:
                        merged[sk] = str(val.get(sk) or "").strip()
                cur["shared_servers"] = merged
            else:
                cur[key] = val
        cur["schema_version"] = SCHEMA_VERSION
        _write_json_atomic(settings_path(data_root), cur)
        return cur


def set_presets_dir(path: str, data_root: Path | None = None) -> Dict[str, Any]:
    text = str(path or "").strip()
    if not text:
        raise PresetError("INVALID_PATH", "프리셋 폴더 경로가 비어 있습니다.")
    if "\x00" in text:
        raise PresetError("INVALID_PATH", "허용되지 않는 문자가 경로에 포함되어 있습니다.")
    resolved = Path(text).expanduser()
    try:
        resolved = resolved.resolve()
    except Exception as exc:  # pragma: no cover
        raise PresetError("INVALID_PATH", f"경로를 해석할 수 없습니다: {exc}") from exc
    saved = save_settings({"presets_dir": str(resolved)}, data_root)
    return {"ok": True, "presets_dir": str(resolved), "settings": saved}


def resolve_presets_dir(presets_dir: Path | str | None = None, data_root: Path | None = None) -> Path:
    """프리셋 루트 해석 우선순위: 인자 → 환경변수 → settings.json → 기본값."""
    if presets_dir:
        return Path(presets_dir).expanduser().resolve()
    env = os.environ.get("AI_VTUBER_PRESETS_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    st = load_settings(data_root)
    configured = str(st.get("presets_dir") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return (_data_root(data_root) / "Presets").resolve()


def presets_dir_source(data_root: Path | None = None) -> str:
    if os.environ.get("AI_VTUBER_PRESETS_DIR", "").strip():
        return "env"
    if str(load_settings(data_root).get("presets_dir") or "").strip():
        return "settings"
    return "default"


def resolve_runtime_dir(runtime_dir: Path | str | None = None, data_root: Path | None = None) -> Path:
    if runtime_dir:
        return Path(runtime_dir).expanduser().resolve()
    env = os.environ.get("AI_VTUBER_RUNTIME_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (_data_root(data_root) / "Runtime").resolve()


def worker_dir(preset_id: str, runtime_dir: Path | str | None = None, data_root: Path | None = None) -> Path:
    pid = validate_preset_id(preset_id)
    return resolve_runtime_dir(runtime_dir, data_root) / "workers" / pid


def ensure_worker_dirs(preset_id: str, runtime_dir: Path | str | None = None, data_root: Path | None = None) -> Dict[str, Path]:
    """Runtime 워커 전용 쓰기 영역(프리셋 폴더 밖). """
    root = worker_dir(preset_id, runtime_dir, data_root)
    dirs = {
        "root": root,
        "memory": root / "memory",
        "logs": root / "logs",
        "cache": root / "cache",
        "state": root / "state",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    return dirs


def runtime_root(runtime_dir: Path | str | None = None, data_root: Path | None = None) -> Path:
    root = resolve_runtime_dir(runtime_dir, data_root)
    root.mkdir(parents=True, exist_ok=True)
    return root


def work_root(presets_dir: Path | str | None = None, data_root: Path | None = None) -> Path:
    """Studio 작업 사본 루트 (`<Presets>/.studio-work`). 점으로 시작해 Runtime 스캔에서 제외된다."""
    return resolve_presets_dir(presets_dir, data_root) / ".studio-work"


# ---------------------------------------------------------------------------
# ID · 상대경로 안전 검증
# ---------------------------------------------------------------------------


def validate_preset_id(preset_id: str) -> str:
    """`[a-z0-9][a-z0-9_-]{1,47}` (소문자 정규화) — 경로 이동 문자 즉시 차단."""
    raw = str(preset_id or "").strip().lower()
    if not raw or not PRESET_ID_RE.fullmatch(raw):
        raise PresetError(
            "INVALID_PRESET_ID",
            f"유효하지 않은 프리셋 ID입니다: {preset_id!r} (영문 소문자·숫자·밑줄·하이픈 2~48자만 허용되며 경로 이동 문자는 차단됩니다.)",
        )
    return raw


def safe_rel_path(rel: str, *, field: str = "path") -> str:
    """프리셋 기준 상대 경로만 허용한다(절대경로·드라이브·`..`·NUL 차단)."""
    text = str(rel or "").strip().replace("\\", "/")
    if not text or "\x00" in text:
        raise PresetError("INVALID_PATH", f"보안 정책 위반: {field} 가 비어 있거나 허용되지 않는 문자를 포함합니다.")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or ":" in text:
        raise PresetError("INVALID_PATH", f"보안 정책 위반: {field} 에 절대 경로/드라이브 경로는 사용할 수 없습니다.")
    if text.startswith("~"):
        raise PresetError("INVALID_PATH", f"보안 정책 위반: {field} 에 홈 디렉터리 축약 경로는 사용할 수 없습니다.")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise PresetError("INVALID_PATH", f"보안 정책 위반: {field} 에 상위 폴더 이동(..)은 사용할 수 없습니다.")
    return "/".join(parts)


def resolve_inside(base_dir: Path | str, rel: str, *, field: str = "path") -> Path:
    """base_dir 내부로 해석되는 경로만 반환한다(심볼릭 링크 탈출 포함 차단)."""
    rel_norm = safe_rel_path(rel, field=field)
    base = Path(base_dir).resolve()
    target = (base / rel_norm).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise PresetError("INVALID_PATH", f"보안 정책 위반: {field} 가 프리셋 폴더 밖을 가리킵니다.") from exc
    return target


def assert_no_secrets(obj: Any, path: str = "preset") -> None:
    found = find_secret_violation(obj, path)
    if found:
        raise PresetError("SECRET_BLOCKED", f"보안 정책 위반: {found}")


# ---------------------------------------------------------------------------
# 검증 · 로드 · 스캔
# ---------------------------------------------------------------------------


def compute_file_manifest(root: Path, *, exclude: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """프리셋 폴더의 파일 목록 + sha256 + 크기(변조 확인·변경 감지용). 점으로 시작하는 파일은 제외."""
    skip = set(exclude or ()) | {"preset.json"}
    items: List[Dict[str, Any]] = []
    root = Path(root)
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if rel in skip:
            continue
        if any(part.startswith(".") or part in SKIP_COPY_NAMES for part in Path(rel).parts):
            continue
        if p.suffix.lower() in {".pyc", ".pyo"}:
            continue
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        items.append({"path": rel, "sha256": h.hexdigest(), "size": p.stat().st_size})
    return items


def _normalize_wake_phrases(raw: Any, default_name: str) -> List[str]:
    if isinstance(raw, str):
        raw = [s.strip() for s in raw.split(",")]
    if not isinstance(raw, list):
        raw = []
    out = [str(s).strip()[:40] for s in raw if str(s).strip()]
    if not out:
        base = re.sub(r"[\(（].*?[\)）]", "", default_name).strip() or default_name
        out = [f"{base}야"] if base else []
    return out[:10]


def _summarize_missing_refs(preset_dir: Path, manifest: Dict[str, Any]) -> List[str]:
    missing: List[str] = []
    for key in MANIFEST_OPTIONAL_REFS:
        val = manifest.get(key)
        if not val:
            continue
        try:
            rel = safe_rel_path(str(val), field=key)
        except PresetError:
            raise
        if not (preset_dir / rel).is_file():
            missing.append(key)
    return missing


def _summary_from_manifest(manifest: Dict[str, Any], preset_dir: Path) -> Dict[str, Any]:
    try:
        missing_refs = _summarize_missing_refs(preset_dir, manifest)
    except PresetError:
        missing_refs = []
    return {
        "id": manifest.get("id") or preset_dir.name,
        "name": manifest.get("name") or preset_dir.name,
        "description": manifest.get("description") or "",
        "version": manifest.get("version") or "",
        "engine": manifest.get("engine") or {},
        "tags": manifest.get("tags") or [],
        "wake_phrases": manifest.get("wake_phrases") or [],
        "concurrency": manifest.get("concurrency") or {},
        "thumbnail": manifest.get("thumbnail") or "",
        "has_thumbnail": bool(manifest.get("thumbnail")) and (preset_dir / str(manifest.get("thumbnail"))).is_file(),
        "created_by": manifest.get("created_by") or "",
        "created_at": manifest.get("created_at") or "",
        "updated_at": manifest.get("updated_at") or "",
        "missing_files": missing_refs,
        "needs_repair": bool(missing_refs),
        "status": "ok",
        "error": "",
        "error_code": "",
    }


def _load_preset_manifest(preset_dir: Path, expected_id: Optional[str] = None, folder_check: bool = True) -> Tuple[Dict[str, Any], str]:
    """preset.json 을 읽고 단일 진입점 계약을 검증한다. 반환: (manifest, 정규화 id).

    `.staging-*` 같은 스테이징 폴더는 폴더 이름 대신 expected_id 와 매니페스트 id 를 비교한다.
    """
    pid_dir = preset_dir.name
    is_staging = (not folder_check) or pid_dir.startswith(".") or pid_dir.startswith("~")
    if not is_staging:
        if expected_id is not None and pid_dir.lower() != expected_id.lower():
            raise PresetError("INVALID_PRESET_ID", "프리셋 폴더 이름과 요청 ID가 다릅니다.")
        try:
            validate_preset_id(pid_dir)
        except PresetError:
            raise PresetError("INVALID_PRESET_ID", f"허용되지 않는 프리셋 폴더 이름입니다: {pid_dir!r}")
    mf_path = preset_dir / "preset.json"
    if not mf_path.is_file():
        raise PresetError("MISSING_MANIFEST", "preset.json 이 없습니다.")
    try:
        manifest = _read_json(mf_path)
    except Exception as exc:
        raise PresetError("CORRUPT_JSON", f"preset.json 을 읽을 수 없습니다(손상된 JSON): {exc.__class__.__name__}") from exc
    if not isinstance(manifest, dict):
        raise PresetError("INVALID_MANIFEST", "preset.json 은 JSON 객체여야 합니다.")
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise PresetError(
            "SCHEMA_VERSION_MISMATCH",
            f"지원하지 않는 프리셋 스키마 버전입니다: {manifest.get('schema_version')!r} (지원: {SCHEMA_VERSION})",
        )
    pid = str(manifest.get("id") or "").strip().lower()
    try:
        validate_preset_id(pid)
    except PresetError as exc:
        raise PresetError("INVALID_MANIFEST", "preset.json 의 id 가 유효하지 않습니다.") from exc
    if is_staging:
        if expected_id is not None and pid != str(expected_id).strip().lower():
            raise PresetError("INVALID_MANIFEST", "staging 폴더의 요청 ID 와 preset.json 의 id 가 다릅니다.")
    elif pid != pid_dir.lower():
        raise PresetError("INVALID_MANIFEST", "preset.json 의 id 와 폴더 이름이 다릅니다.")
    if not str(manifest.get("name") or "").strip():
        raise PresetError("INVALID_MANIFEST", "preset.json 에 name 이 없습니다.")
    engine = manifest.get("engine")
    if not isinstance(engine, dict) or not str(engine.get("renderer") or "").strip():
        raise PresetError("INVALID_MANIFEST", "preset.json 에 engine.renderer 정보가 없습니다.")
    # 참조 상대경로 안전성 + 존재 확인 (실행 코드 필드 금지)
    for key in ("entry", "params", "fallback"):
        val = engine.get(key)
        if isinstance(val, str) and val.strip():
            _ = resolve_inside(preset_dir, val, field=f"engine.{key}")
    # 참조 상대경로 안전성 확인 (실행 코드 필드 금지).
    # v3.0.1: voice/brain/memory/thumbnail 파일이 없어도 손상으로 단정하지 않는다.
    #   구버전 프리셋에 voice/voice.json 이 빠진 경우가 대표적이며, load_preset 은 템플릿 폴백으로
    #   읽고 Studio 는 repair_preset_folder() 로 빠진 파일만 보충한다. 경로 이탈(../, 절대경로)은 계속 차단.
    for key in MANIFEST_OPTIONAL_REFS:
        val = manifest.get(key)
        if val:
            _ = safe_rel_path(str(val), field=key)
    # 실행 코드/스크립트 필드 금지(데이터 전용 계약)
    for forbidden in ("script", "exec", "command", "entrypoint", "before_start", "after_start", "plugin"):
        if manifest.get(forbidden):
            raise PresetError("FORBIDDEN_FIELD", f"프리셋 매니페스트에 실행 필드('{forbidden}')는 허용되지 않습니다.")
    return manifest, pid


def _generic_section_default(key: str) -> Dict[str, Any]:
    """시드 템플릿이 없는 프리셋의 빠진 참조 파일을 채울 때 쓰는 안전 기본값."""
    if key == "voice":
        return {
            "schema_version": SCHEMA_VERSION,
            "provider": "edge_tts",
            "model": "ko-KR-SunHiNeural",
            "rate": 1.05,
            "pitch": 1.1,
            "local_endpoint": "http://127.0.0.1:9880",
        }
    if key == "brain":
        return {
            "schema_version": SCHEMA_VERSION,
            "provider": "ollama",
            "model": "qwen2.5:7b",
            "ollama_url": "http://127.0.0.1:11434",
            "api_key": "",
            "api_fallback": False,
            "daily_call_limit": 50,
            "daily_cost_limit_usd": 0.5,
            "estimated_cost_per_call_usd": 0.002,
            "min_interval_sec": 2.0,
            "daily_usage": {"date": "", "api_calls": 0, "estimated_cost_usd": 0.0},
        }
    if key == "memory":
        return {"schema_version": SCHEMA_VERSION, "summary": "", "user_notes": [], "history": []}
    return {}


def _seed_template_file(pid: str, key: str) -> Optional[Path]:
    """내장 시드(seed/<pid> 또는 character-pack/<pid>)에서 해당 섹션 템플릿 파일을 찾는다."""
    try:
        src = resolve_seed_pack_dir(pid)
    except Exception:
        src = None
    if src is None:
        return None
    for rel in _REPAIR_TEMPLATE_RELS.get(key, ()):
        cand = src / rel
        if cand.is_file():
            return cand
    return None


def _fallback_json_section(pid: str, key: str) -> Dict[str, Any]:
    """참조 파일이 없을 때 읽기 전용 폴백: 같은 id 의 시드 템플릿 → 없으면 안전 기본값."""
    tpl = _seed_template_file(pid, key)
    if tpl is not None and key in ("voice", "brain", "memory", "character"):
        try:
            data = _read_json(tpl)
            if isinstance(data, dict):
                out = dict(data)
                out.setdefault("schema_version", SCHEMA_VERSION)
                if key == "character":
                    out["id"] = pid
                if key == "brain":
                    out["api_key"] = ""
                return out
        except Exception:
            pass
    return _generic_section_default(key)


def copy_missing_appearance_files(
    source_preset_dir: Path | str,
    target_preset_dir: Path | str,
    *,
    created_files: Optional[List[str]] = None,
) -> Dict[str, int]:
    """v3.0.2 — `source_preset_dir/appearance` 아래 파일 중 대상 프리셋에 **없는 파일만** 복사한다.

    - 이미 있는 사용자 파츠·rigging.json·appearance.json 은 절대 덮어쓰지 않는다(멱등).
    - 숨김 파일·`__pycache__`·`_preview`·프리셋 폴더 밖을 가리키는 심볼릭 링크는 건너뛴다.
    - 반환: {"pngs": 복사한 PNG 수, "meta": PNG 외 파일 수, "total": 전체 복사 수}
    """
    stats: Dict[str, int] = {"pngs": 0, "meta": 0, "total": 0}
    try:
        src_preset = Path(source_preset_dir).resolve()
        src_root = (src_preset / "appearance").resolve()
        dst_preset = Path(target_preset_dir).resolve()
        src_root.relative_to(src_preset)
    except Exception:
        return stats
    if not src_root.is_dir():
        return stats
    for src in sorted(src_root.rglob("*")):
        try:
            if not src.is_file():
                continue
            if not _is_within(src.resolve(), src_root):
                continue
            rel_path = src.relative_to(src_root)
            if any(part.startswith(".") or part in SKIP_COPY_NAMES or part == "_preview" for part in rel_path.parts):
                continue
            rel = safe_rel_path(rel_path.as_posix(), field="appearance")
            dest = dst_preset / "appearance" / rel
            if not _is_within(dest, dst_preset):
                continue
            if dest.exists() or src.resolve() == dest.resolve():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.parent / f".{dest.name}.{uuid.uuid4().hex[:8]}.tmp"
            try:
                shutil.copy2(src, tmp)
                os.replace(str(tmp), str(dest))
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
            if created_files is not None:
                created_files.append(f"appearance/{rel}")
            stats["total"] += 1
            if dest.suffix.lower() == ".png":
                stats["pngs"] += 1
            else:
                stats["meta"] += 1
        except Exception:
            continue  # 파일 하나 실패가 전체 복구·프리셋 열기를 막지 않는다
    return stats


# v3.2.0: v3.0.3~v3.1.0 아키 기본 레이아웃(머리카락이 길게 떠 있던 보정값)의 지문.
# 사용자가 Studio 에서 한 번도 편집하지 않은 순정 레이아웃만 새 보정값으로 올린다.
AKI_LAYOUT_LEGACY_V1_SHA256 = "7efe617e9e539b119bb9fd0ff328f513731aaef70dba3df35b309393777f38da"


def aki_layout_fingerprint(layout: Any) -> str:
    """v3.2.0 — layout 의 rect·z·표시·그룹·투명도·흔들림만으로 만든 순서 무관 지문(origin_rect·name 등 무시)."""
    rows = []

    def _num(v: Any) -> float:
        try:
            return round(float(v), 2)
        except Exception:
            return 0.0

    for l in (layout or {}).get("layers") or [] if isinstance(layout, dict) else []:
        if not isinstance(l, dict):
            continue
        r = l.get("rect") if isinstance(l.get("rect"), dict) else {}
        rows.append({
            "id": str(l.get("id") or ""),
            "file": str(l.get("file") or ""),
            "rect": [_num(r.get("x")), _num(r.get("y")), _num(r.get("w")), _num(r.get("h"))],
            "z": _num(l.get("z")),
            "visible": bool(l.get("visible", True)),
            "group": str(l.get("group") or "static"),
            "opacity": _num(l.get("opacity", 1.0)),
            "sway": _num(l.get("sway")) if l.get("sway") is not None else None,
        })
    rows.sort(key=lambda r: r["id"])
    raw = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def ensure_aki_layout(preset_dir: Path | str, *, seed_dir: Path | str | None = None) -> bool:
    """v3.0.3 — aki 프리셋 rigging.json 에 시드의 `layout`(원본 캔버스 좌표 레이어)을 병합한다.

    - 기존 사용자 설정(eyeSize·기존 매핑·임의 키)은 보존하고, `layout`·`layout_version` 만 보충한다.
    - v3.2.0: layout 이 없거나, 사용자가 편집하지 않은(v3.0.3~v3.1.0 순정 지문) 구버전 보정값이면
      시드의 새 보정값(layout_version 2 — 머리카락을 얼굴에 붙게 재보정 + headTurn 기본값)으로 올린다.
      Studio 에서 저장해 `layout_user_edited` 가 붙은 layout 은 절대 덮지 않는다.
    - 구 기본값 `hair_top: common-hair/01_04.png`(아호게 포함) 는 새 파일이 대상 프리셋에 실제로 있을 때만
      시드의 아호게 제거 파일(`common-hair/01_04_noahoge.png`)로 바꾼다.
    - 시드 없음·rigging.json 없음·쓰기 실패 시 예외 없이 False.
    """
    try:
        if seed_dir is None:
            seed_dir = resolve_seed_pack_dir(DEFAULT_PRESET_ID)
        if seed_dir is None:
            return False
        seed_rig_path = Path(seed_dir) / "appearance" / "rigging.json"
        tgt_rig_path = Path(preset_dir) / "appearance" / "rigging.json"
        if not tgt_rig_path.is_file():
            return False
        seed_rig = _read_json(seed_rig_path)
        if not isinstance(seed_rig, dict) or not isinstance(seed_rig.get("layout"), dict):
            return False
        seed_lay = seed_rig["layout"]
        if not isinstance(seed_lay.get("layers"), list) or not seed_lay["layers"]:
            return False
        cur = _read_json(tgt_rig_path)
        if not isinstance(cur, dict):
            return False
        changed = False
        seed_ver = int(seed_rig.get("layout_version") or 1)
        cur_ver = int(cur.get("layout_version") or 1)
        cur_layout = cur.get("layout")
        has_layout = isinstance(cur_layout, dict) and isinstance(cur_layout.get("layers"), list) and bool(cur_layout["layers"])
        upgraded_layout = False
        if not has_layout:
            cur["layout"] = seed_lay
            cur["layout_version"] = seed_ver
            upgraded_layout = True
            changed = True
        elif (
            seed_ver > cur_ver
            and not cur.get("layout_user_edited")
            and aki_layout_fingerprint(cur_layout) in (AKI_LAYOUT_LEGACY_V1_SHA256,)
        ):
            # v3.2.0: 사용자가 편집하지 않은 순정 v3.0.3~v3.1.0 레이아웃만 새 보정값으로 올린다.
            cur["layout"] = seed_lay
            cur["layout_version"] = seed_ver
            upgraded_layout = True
            changed = True
        if upgraded_layout:
            for key in ("headTurn", "headTurnRange"):
                if key not in cur and key in seed_rig:
                    cur[key] = seed_rig[key]
        old_default = "common-hair/01_04.png"
        seed_map = seed_rig.get("cut_parts_mapping") if isinstance(seed_rig.get("cut_parts_mapping"), dict) else {}
        new_top = seed_map.get("hair_top")
        mapping = cur.get("cut_parts_mapping") if isinstance(cur.get("cut_parts_mapping"), dict) else {}
        if new_top and mapping.get("hair_top") == old_default:
            exists = False
            for cand in (
                tgt_rig_path.parent / "parts" / str(new_top),
                tgt_rig_path.parent / "parts" / "aki-live2d-parts-cut-common" / str(new_top),
            ):
                if cand.is_file():
                    exists = True
                    break
            if exists:
                mapping["hair_top"] = new_top
                cur["cut_parts_mapping"] = mapping
                changed = True
        if changed:
            _write_json_atomic(tgt_rig_path, cur)
        return changed
    except Exception:
        return False


def repair_preset_folder(preset_id: str, presets_dir: Path | str | None = None, *, allow_write: bool = True) -> Dict[str, Any]:
    """v3.0.2 — 구버전 프리셋의 빠진 참조 파일과 aki appearance 자산을 자동 복구한다.

    - 이미 있는 사용자 파일·파츠·설정은 절대 건드리지 않는다(빠진 파일만 생성).
    - 시드/템플릿으로 채울 수 있으면 채우고, 썸네일처럼 채울 수 없는 참조는 매니페스트에서만 무시한다.
    - 기본 프리셋 aki 는 `appearance/parts/**.png` 41장·`rigging.json`·`appearance.json`(시드에 있으면)·`README_PARTS.md`
      중 대상 프리셋에 없는 파일만 시드에서 보충한다(`repaired` 에 "appearance:41" 형식으로 기록).
    - 매니페스트를 바꿀 땐 원본을 `.backup/repair-<id>/preset.json` 에 보관하고 `files` 해시 목록을 갱신한다.
    - Runtime 은 읽기 전용 계약이므로 `allow_write=False`(아무것도 쓰지 않음 · 기본 호출은 Studio/시드 측만).
    """
    pid = validate_preset_id(preset_id)
    root = resolve_presets_dir(presets_dir).resolve()
    pdir = (root / pid).resolve()
    try:
        pdir.relative_to(root)
    except ValueError as exc:
        raise PresetError("INVALID_PATH", "보안 정책 위반: 프리셋 경로가 Presets 폴더 밖을 가리킵니다.") from exc
    res: Dict[str, Any] = {"ok": False, "preset_id": pid, "repaired": [], "ignored": [], "files": [], "changed": False}
    mf_path = pdir / "preset.json"
    if not mf_path.is_file():
        return res
    try:
        manifest = _read_json(mf_path)
    except Exception:
        return res  # JSON 자체가 손상된 경우는 별개(자동 복구 대상 아님)
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        return res
    try:
        original_sig = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
    except Exception:
        return res

    created_files: List[str] = []

    def _restore_file(key: str, rel: str, *, force_generic: bool = False) -> bool:
        """빠진 파일을 시드 템플릿(또는 안전 기본값)으로 생성한다. 성공 시 True."""
        dest = pdir / rel
        if dest.is_file():
            return True
        payload: Optional[Dict[str, Any]] = None
        if not force_generic:
            tpl = _seed_template_file(pid, key)
            if tpl is not None:
                try:
                    data = _read_json(tpl)
                    if isinstance(data, dict):
                        payload = dict(data)
                except Exception:
                    payload = None
        if payload is None:
            payload = _generic_section_default(key)
        if not payload:
            return False
        if key == "character":
            payload["id"] = pid
        if key == "brain":
            payload["api_key"] = ""
        payload.setdefault("schema_version", SCHEMA_VERSION)
        if not allow_write:
            return False
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            _write_json_atomic(dest, payload)
            created_files.append(rel)
            return True
        except Exception:
            return False

    # 1) manifest 의 voice/brain/memory 참조: 빠졌으면 템플릿으로 채우고, 실패하면 참조만 무시
    for key in ("voice", "brain", "memory"):
        val = manifest.get(key)
        if val:
            rel = safe_rel_path(str(val), field=key)
        else:
            if pid != DEFAULT_PRESET_ID:
                continue
            rel = _DEFAULT_REF_PATHS[key]
        dest = pdir / rel
        if dest.is_file():
            if not val:
                manifest[key] = rel
            continue
        if _restore_file(key, rel):
            res["repaired"].append(key)
            if not val:
                manifest[key] = rel
        elif val:
            # ② 복구 불가 → 그 참조만 선택적으로 무시(프리셋은 유효하게 열림)
            manifest.pop(key, None)
            res["ignored"].append(key)

    # 2) aki 기본 템플릿의 보조 파일(brain/character.json) 중 빠진 것만 보충(사용자 파일은 그대로)
    if pid == DEFAULT_PRESET_ID:
        char_rel = "brain/character.json"
        if not (pdir / char_rel).is_file() and _seed_template_file(pid, "character") is not None:
            if _restore_file("character", char_rel):
                res["repaired"].append("character")

    # 2.5) v3.0.2: 기본 프리셋 aki 의 appearance 자산(파츠 PNG·rigging.json·appearance.json·README) 중
    #   대상 프리셋에 없는 파일만 시드에서 보충한다(사용자 파츠·설정은 덮지 않음, 멱등).
    layout_upgraded = False
    if pid == DEFAULT_PRESET_ID and allow_write:
        try:
            seed_dir = resolve_seed_pack_dir(pid)
            if seed_dir is not None:
                app_stats = copy_missing_appearance_files(seed_dir, pdir, created_files=created_files)
                if app_stats.get("pngs"):
                    res["repaired"].append(f"appearance:{app_stats['pngs']}")
                if app_stats.get("meta"):
                    res["repaired"].append(f"appearance-meta:{app_stats['meta']}")
                # v3.0.3: 옛 rigging.json 에 layout(원본 좌표 레이어)이 없으면 시드 layout 병합(사용자 설정 보존)
                if ensure_aki_layout(pdir, seed_dir=seed_dir):
                    layout_upgraded = True
                    res["repaired"].append("appearance-layout")
        except Exception:
            pass  # 시드 없음·쓰기 불가 시 조용히 건너뛰고 프리셋은 정상 열림

    # 3) thumbnail 참조가 깨졌으면 참조만 정리(파일은 자동 생성하지 않음 — UI에도 표시하지 않음)
    tval = manifest.get("thumbnail")
    if tval:
        rel_t = safe_rel_path(str(tval), field="thumbnail")
        if not (pdir / rel_t).is_file():
            manifest.pop("thumbnail", None)
            res["ignored"].append("thumbnail")

    try:
        changed_sig = json.dumps(manifest, ensure_ascii=False, sort_keys=True) != original_sig
    except Exception:
        changed_sig = False
    if changed_sig or created_files or layout_upgraded:
        res["changed"] = True
        if allow_write:
            try:
                backup_dir = root / ".backup" / f"repair-{pid}"
                backup_dir.mkdir(parents=True, exist_ok=True)
                if not (backup_dir / "preset.json").is_file():
                    shutil.copy2(mf_path, backup_dir / "preset.json")
            except Exception:
                pass
            manifest["files"] = compute_file_manifest(pdir, exclude={"preset.json"})
            _write_json_atomic(mf_path, manifest)
    res["files"] = created_files
    res["ok"] = True
    return res


def repair_all_presets(presets_dir: Path | str | None = None) -> Dict[str, Dict[str, Any]]:
    """Presets 폴더 안의 모든 프리셋을 검사해 빠진 참조 파일만 보충한다(Studio 전용, Runtime 은 부르지 않음)."""
    root = resolve_presets_dir(presets_dir)
    out: Dict[str, Dict[str, Any]] = {}
    if not root.is_dir():
        return out
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except Exception:
        return out
    for child in children:
        if not child.is_dir():
            continue
        if child.name.startswith((".", "~", "$")):
            continue
        try:
            pid = validate_preset_id(child.name)
            rep = repair_preset_folder(pid, root)
        except Exception:
            continue
        if rep.get("changed") or rep.get("repaired") or rep.get("ignored"):
            out[pid] = rep
    return out


def load_preset(preset_id: str, presets_dir: Path | str | None = None, *, verify_files: bool = False) -> Dict[str, Any]:
    """프리셋 1개를 읽기 전용으로 검증·로드한다(손상 시 PresetError)."""
    pid = validate_preset_id(preset_id)
    root = resolve_presets_dir(presets_dir).resolve()
    preset_dir = (root / pid).resolve()
    try:
        preset_dir.relative_to(root)
    except ValueError as exc:  # pragma: no cover - validate_preset_id already blocks
        raise PresetError("INVALID_PATH", "보안 정책 위반: 프리셋 경로가 Presets 폴더 밖을 가리킵니다.") from exc
    if not preset_dir.is_dir():
        raise PresetError("NOT_FOUND", f"프리셋을 찾을 수 없습니다: {pid}")
    manifest, pid = _load_preset_manifest(preset_dir, expected_id=None)
    if verify_files and isinstance(manifest.get("files"), list):
        tolerated_missing = {"brain/character.json"}
        for key in MANIFEST_OPTIONAL_REFS:
            val = manifest.get(key)
            if val:
                try:
                    tolerated_missing.add(safe_rel_path(str(val), field=key))
                except PresetError:
                    pass
        for item in manifest["files"]:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            rel = safe_rel_path(item["path"], field="files.path")
            fp = preset_dir / rel
            if not fp.is_file():
                if rel in tolerated_missing:
                    continue  # 선택 파일 누락은 템플릿 폴백/복구 대상으로 허용
                raise PresetError("HASH_MISMATCH", f"프리셋 파일이 누락되었습니다: {rel}")
            h = hashlib.sha256(fp.read_bytes()).hexdigest()
            if item.get("sha256") and h != item["sha256"]:
                raise PresetError("HASH_MISMATCH", f"프리셋 파일 해시가 다릅니다(변조 의심): {rel}")
    appearance_rel = ""
    if isinstance(manifest.get("engine"), dict):
        appearance_rel = str(manifest["engine"].get("params") or "")
    appearance_path = resolve_inside(preset_dir, appearance_rel) if appearance_rel else None
    rigging_path = preset_dir / "appearance" / "rigging.json"
    appearance_spec: Dict[str, Any] = {}
    rigging: Dict[str, Any] = {}
    if appearance_path is not None and appearance_path.is_file():
        try:
            loaded = _read_json(appearance_path)
            if isinstance(loaded, dict):
                appearance_spec = loaded
        except Exception as exc:
            raise PresetError("CORRUPT_JSON", f"appearance 설정 JSON 이 손상되었습니다: {exc.__class__.__name__}") from exc
    if rigging_path.is_file():
        try:
            loaded = _read_json(rigging_path)
            if isinstance(loaded, dict):
                rigging = loaded
        except Exception as exc:
            raise PresetError("CORRUPT_JSON", f"appearance/rigging.json 이 손상되었습니다: {exc.__class__.__name__}") from exc
    if not rigging and appearance_spec.get("parts_mapping"):
        rigging = {"cut_parts_mapping": dict(appearance_spec.get("parts_mapping") or {}), "renderer_mode": "auto"}

    def _opt_dict(rel_val: Any) -> Dict[str, Any]:
        if not rel_val:
            return {}
        p = resolve_inside(preset_dir, str(rel_val))
        if not p.is_file():
            return {}
        try:
            data = _read_json(p)
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            raise PresetError("CORRUPT_JSON", f"{rel_val} JSON 이 손상되었습니다: {exc.__class__.__name__}") from exc

    voice = _opt_dict(manifest.get("voice"))
    if not voice:
        voice = _fallback_json_section(pid, "voice")
    brain = _opt_dict(manifest.get("brain"))
    if not brain:
        brain = _fallback_json_section(pid, "brain")
    character = _opt_dict("brain/character.json")
    if not character:
        character = _fallback_json_section(pid, "character")
    memory = _opt_dict(manifest.get("memory"))
    if not memory:
        memory = {"summary": "", "user_notes": [], "history": []}
    return {
        "id": pid,
        "name": str(manifest.get("name") or pid),
        "dir": str(preset_dir),
        "manifest": manifest,
        "appearance": rigging,
        "appearance_spec": appearance_spec,
        "character": character,
        "voice": voice,
        "brain": brain,
        "memory": memory,
        "knowledge_docs": list(manifest.get("knowledge_docs") or []) if isinstance(manifest.get("knowledge_docs"), list) else [],
    }


def scan_presets(presets_dir: Path | str | None = None, *, include_corrupt: bool = True) -> List[Dict[str, Any]]:
    """Presets 폴더 전체를 읽기 전용으로 스캔한다(점 폴더 제외 → 임시 스테이징 카드가 뜨지 않음)."""
    root = resolve_presets_dir(presets_dir)
    if not root.is_dir():
        return []
    cards: List[Dict[str, Any]] = []
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except Exception:
        return []
    for child in children:
        if not child.is_dir():
            continue
        if child.name.startswith(".") or child.name.startswith("~") or child.name.startswith("$"):
            continue
        try:
            pid = validate_preset_id(child.name)
            manifest, _ = _load_preset_manifest(child, expected_id=pid)
            cards.append(_summary_from_manifest(manifest, child))
        except PresetError as exc:
            if include_corrupt:
                cards.append(
                    {
                        "id": child.name,
                        "name": child.name,
                        "description": "",
                        "version": "",
                        "engine": {},
                        "tags": [],
                        "wake_phrases": [],
                        "concurrency": {},
                        "thumbnail": "",
                        "has_thumbnail": False,
                        "status": "corrupt",
                        "error": exc.message,
                        "error_code": exc.code,
                        "created_at": "",
                        "updated_at": "",
                    }
                )
        except Exception as exc:  # pragma: no cover - defensive
            if include_corrupt:
                cards.append(
                    {
                        "id": child.name,
                        "name": child.name,
                        "status": "corrupt",
                        "error": f"프리셋을 읽을 수 없습니다: {exc.__class__.__name__}",
                        "error_code": "READ_ERROR",
                        "tags": [],
                        "wake_phrases": [],
                        "engine": {},
                        "has_thumbnail": False,
                    }
                )
    return cards


# ---------------------------------------------------------------------------
# 파츠 인덱스 · Runtime 재생용 팩 빌더
# ---------------------------------------------------------------------------


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def inspect_preset_parts(preset_id: str, presets_dir: Path | str | None = None) -> Dict[str, Any]:
    """프리셋의 2D 컷 파츠 PNG 를 수집하고 렌더 가능 여부를 판정한다."""
    pid = validate_preset_id(preset_id)
    root = resolve_presets_dir(presets_dir).resolve()
    preset_dir = root / pid
    app_dir = preset_dir / "appearance"
    parts_dir = app_dir / "parts"
    nested_root = None
    for folder_name in NESTED_CUT_ROOT_NAMES:
        cand = parts_dir / folder_name
        if cand.exists() and (cand / "common-face-eyes").exists():
            nested_root = cand
            break
    found_files: Dict[str, str] = {}
    if parts_dir.is_dir():
        for png in sorted(parts_dir.rglob("*.png")):
            if not png.is_file() or "_preview" in png.parts:
                continue
            if nested_root is not None and _is_within(png, nested_root):
                rel = png.relative_to(nested_root).as_posix()
            else:
                rel = png.relative_to(parts_dir).as_posix()
            if rel in found_files:
                continue
            url_rel = png.relative_to(preset_dir).as_posix()
            found_files[rel] = f"/preset-assets/{pid}/{url_rel}"
    mapping: Dict[str, Any] = {}
    rig_path = app_dir / "rigging.json"
    if rig_path.is_file():
        try:
            rig = _read_json(rig_path)
            if isinstance(rig, dict) and isinstance(rig.get("cut_parts_mapping"), dict):
                mapping = rig["cut_parts_mapping"]
        except Exception:
            mapping = {}
    if mapping:
        missing = []
        for slot in CORE_RENDER_SLOTS:
            rel = mapping.get(slot)
            if not isinstance(rel, str) or not rel.strip() or rel not in found_files:
                missing.append(f"{slot} ({rel or '미매핑'})")
    else:
        missing = ["head_base (미매핑)"]
    has_cut_pack = len(missing) == 0
    if not found_files:
        warning = f"프리셋 '{pid}'에 파츠 PNG 가 없습니다 (appearance/parts/)."
    elif missing:
        warning = f"일부 파츠가 누락되었습니다({len(missing)}개): {', '.join(str(m) for m in missing[:3])}"
    else:
        warning = ""
    return {
        "has_cut_pack": has_cut_pack,
        "total_pngs": len(found_files),
        "parts_dir": str(parts_dir),
        "files": found_files,
        "missing": missing,
        "warning": warning,
    }


def build_runtime_pack(
    preset_id: str,
    presets_dir: Path | str | None = None,
    *,
    memory_override: Dict[str, Any] | None = None,
    brain_override: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Runtime 워커/아바타 뷰어가 소비하는 팩 구조(v2.4.0 `get_pack` 과 동일 형태)로 변환한다."""
    loaded = load_preset(preset_id, presets_dir)
    pid = loaded["id"]
    parts_status = inspect_preset_parts(pid, presets_dir)
    character = dict(loaded.get("character") or {})
    appearance = dict(loaded.get("appearance") or {})
    if not character:
        character = {"id": pid, "display_name": loaded["name"]}
    memory = dict(memory_override if memory_override is not None else loaded.get("memory") or {})
    memory.setdefault("summary", "")
    memory.setdefault("user_notes", [])
    memory.setdefault("history", [])
    brain = dict(brain_override if brain_override is not None else loaded.get("brain") or {})
    return {
        "id": pid,
        "name": loaded["name"],
        "character": character,
        "appearance": appearance,
        "appearance_spec": loaded.get("appearance_spec") or {},
        "parts_status": parts_status,
        "voice": dict(loaded.get("voice") or {}),
        "brain": brain,
        "memory": memory,
        "knowledge_docs": list(loaded.get("knowledge_docs") or []),
        "wake_phrases": list((loaded.get("manifest") or {}).get("wake_phrases") or []),
        "engine": dict((loaded.get("manifest") or {}).get("engine") or {}),
    }


# ---------------------------------------------------------------------------
# 시드 (character-pack/aki → Presets/aki)
# ---------------------------------------------------------------------------


def bundle_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")).resolve()
    return Path(__file__).resolve().parent.parent


def resolve_seed_pack_dir(preset_id: str = DEFAULT_PRESET_ID) -> Optional[Path]:
    """내장 시드 팩(character-pack/aki 41장) 이 있는 폴더를 찾는다. 없으면 None."""
    pid = str(preset_id or DEFAULT_PRESET_ID).strip().lower()
    cands: List[Path] = []
    env = os.environ.get("AI_VTUBER_SEED_DIR", "").strip()
    if env:
        base = Path(env).expanduser().resolve()
        cands.extend([base / pid, base])
    bd = bundle_dir()
    cands.extend([
        bd / "seed" / pid,
        bd / "seed_presets" / pid,
        bd / "character-pack" / pid,
    ])
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        cands.extend([exe_dir / "seed" / pid, exe_dir / "character-pack" / pid])
    cands.extend([
        Path(__file__).resolve().parent.parent / "character-pack" / pid,
        Path.cwd() / "character-pack" / pid,
    ])
    for cand in cands:
        try:
            cand = cand.resolve()
        except Exception:
            continue
        if (cand / "appearance" / "rigging.json").is_file() and (cand / "character.json").is_file():
            return cand
        # 이미 완성된 프리셋 폴더(preset.json 존재)면 그대로 시드 소스로 사용
        if (cand / "preset.json").is_file():
            return cand
    return None


def _parts_index(pack_dir: Path) -> Dict[str, Path]:
    parts_dir = pack_dir / "appearance" / "parts"
    nested_root = None
    for folder_name in NESTED_CUT_ROOT_NAMES:
        cand = parts_dir / folder_name
        if cand.exists() and (cand / "common-face-eyes").exists():
            nested_root = cand
            break
    index: Dict[str, Path] = {}
    if parts_dir.is_dir():
        for png in sorted(parts_dir.rglob("*.png")):
            if not png.is_file() or "_preview" in png.parts:
                continue
            if nested_root is not None and _is_within(png, nested_root):
                rel = png.relative_to(nested_root).as_posix()
            else:
                rel = png.relative_to(parts_dir).as_posix()
            index.setdefault(rel, png)
    return index


def render_thumbnail_from_pack(pack_dir: Path, rigging: Dict[str, Any], out_path: Path) -> bool:
    """아키 파츠(avatar.js 배치 좌표와 동일) 로 512×512 썸네일을 합성한다. 실패 시 False."""
    try:
        from PIL import Image  # type: ignore
    except Exception:
        return False
    try:
        index = _parts_index(pack_dir)
        mapping = rigging.get("cut_parts_mapping") if isinstance(rigging.get("cut_parts_mapping"), dict) else {}

        def _img(slot: str):
            rel = mapping.get(slot)
            if not rel or rel not in index:
                return None
            try:
                return Image.open(index[rel]).convert("RGBA")
            except Exception:
                return None

        base_w, base_h = 540, 720
        canvas = Image.new("RGBA", (base_w, base_h), (17, 24, 39, 255))
        cx, cy = base_w // 2, int(base_h * 0.56)
        eye_size = float(rigging.get("eyeSize") or 1.0)
        mouth_size = float(rigging.get("mouthSize") or 1.0)
        # (slot, dx, dy, width) — avatar.js _renderCutParts 와 같은 순서/비율
        layers = [
            ("hair_back", 0, -18, 345),
            ("head_base", 0, 26, 365),
            ("blush", 0, -28, 170),
            ("eyes_open", 0, -58, 195 * eye_size),
            ("iris", 0, -56, 195 * eye_size * 0.73),
            ("brow_neutral", 0, -104, 155),
            ("nose", 0, -28, 22),
            ("mouth_X", 0, 12, 54 * mouth_size),
            ("hair_side_L", -112, -18, 128),
            ("hair_side_R", 112, -18, 128),
            ("hair_front", 0, -104, 210),
            ("hair_top", 0, -172, 235),
            ("hair_ornament", 108, -106, 72),
        ]
        drew = 0
        for slot, dx, dy, width in layers:
            im = _img(slot)
            if im is None:
                continue
            w = max(1, int(round(width)))
            h = max(1, int(round(w * im.height / max(im.width, 1))))
            im = im.resize((w, h), Image.LANCZOS)
            canvas.alpha_composite(im, (int(cx + dx - w / 2), int(cy + dy - h / 2)))

            drew += 1
        if drew == 0:
            return False
        # 512×512: 540×720 을 비율 유지로 줄여 중앙 배치
        scale = THUMBNAIL_SIZE / base_h
        small = canvas.resize((int(base_w * scale), THUMBNAIL_SIZE), Image.LANCZOS)
        thumb = Image.new("RGBA", (THUMBNAIL_SIZE, THUMBNAIL_SIZE), (17, 24, 39, 255))
        thumb.alpha_composite(small, ((THUMBNAIL_SIZE - small.width) // 2, 0))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
        thumb.convert("RGB").save(tmp, format="PNG", optimize=True)
        os.replace(str(tmp), str(out_path))
        return True
    except Exception:
        return False


def _build_appearance_spec(rigging: Dict[str, Any], renderer: str = "parts2d") -> Dict[str, Any]:
    mapping = rigging.get("cut_parts_mapping") if isinstance(rigging.get("cut_parts_mapping"), dict) else {}
    return {
        "schema_version": SCHEMA_VERSION,
        "renderer": renderer,
        "canvas": [540, 720],
        "defaults": {
            "eyeSize": float(rigging.get("eyeSize") or 1.0),
            "mouthSize": float(rigging.get("mouthSize") or 1.0),
            "headTilt": float(rigging.get("headTilt") or 0.0),
            "breathAmount": float(rigging.get("breathAmount") or 1.0),
            "hairSway": float(rigging.get("hairSway") or 1.0),
            "blinkRate": float(rigging.get("blinkRate") or 3.8),
        },
        "blink": {"interval_sec": float(rigging.get("blinkRate") or 3.8), "duration_sec": 0.22},
        "lipsync": {"mode": "viseme", "vowels": ["A", "I", "U", "E", "O"]},
        "expressions": {
            "neutral": [],
            "happy": ["blush"],
            "shy": ["blush_shy"],
            "surprised": ["eyes_wide"],
            "sad": ["tear"],
            "angry": ["anger_mark"],
            "singing": ["sparkle"],
        },
        "hotkeys": {"1": "neutral", "2": "happy", "3": "shy", "4": "surprised", "5": "sad", "6": "angry"},
        "parts_mapping": dict(mapping),
    }


def build_preset_from_pack(
    pack_dir: Path | str,
    preset_id: str,
    *,
    out_dir: Path | str,
    name: Optional[str] = None,
    description: str = "",
    wake_phrases: Optional[List[str]] = None,
    tags: Optional[List[str]] = None,
    created_by: str = "AI-Character-Studio 3.2.0",
) -> Dict[str, Any]:
    """character-pack 레이아웃 폴더(또는 이미 완성된 프리셋 폴더)를 프리셋 계약 폴더로 변환해 out_dir 에 쓴다."""
    pid = validate_preset_id(preset_id)
    src = Path(pack_dir).resolve()
    dst = Path(out_dir).resolve()
    if not src.is_dir():
        raise PresetError("SEED_FAILED", f"시드 소스 폴더가 없습니다: {src}")
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True, exist_ok=True)

    # 이미 완성된 프리셋 폴더면 그대로 복사 후 메타만 갱신
    if (src / "preset.json").is_file():
        shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*SKIP_COPY_NAMES))
        manifest = _read_json(dst / "preset.json")
        manifest["id"] = pid
        manifest["schema_version"] = SCHEMA_VERSION
        if name:
            manifest["name"] = name
        manifest["updated_at"] = _now_iso()
        manifest["files"] = compute_file_manifest(dst, exclude={"preset.json"})
        _write_json_atomic(dst / "preset.json", manifest)
        _validate_preset_dir(dst, expected_id=pid, folder_check=False)
        return manifest

    character = _read_json(src / "character.json") if (src / "character.json").is_file() else {}
    rigging = _read_json(src / "appearance" / "rigging.json") if (src / "appearance" / "rigging.json").is_file() else {}
    voice = _read_json(src / "voice" / "voice.json") if (src / "voice" / "voice.json").is_file() else {}
    brain = _read_json(src / "brain.json") if (src / "brain.json").is_file() else {}
    mem_src = src / "memory" / "memory.json"
    memory_src = _read_json(mem_src) if mem_src.is_file() else {}
    if not isinstance(character, dict):
        character = {}
    if not isinstance(rigging, dict):
        rigging = {}
    if not isinstance(voice, dict):
        voice = {}
    if not isinstance(brain, dict):
        brain = {}
    assert_no_secrets({"voice": voice, "brain": brain, "character": character}, "preset")
    # 원시 api_key 필드는 빈 값으로 강제(저장 금지 계약)
    if "api_key" in brain:
        brain["api_key"] = ""
    character.setdefault("id", pid)
    pname = str(name or character.get("display_name") or pid).strip() or pid
    character["display_name"] = pname

    # appearance/
    (dst / "appearance").mkdir(parents=True, exist_ok=True)
    _write_json_atomic(dst / "appearance" / "rigging.json", rigging)
    _write_json_atomic(dst / "appearance" / "appearance.json", _build_appearance_spec(rigging))
    if (src / "appearance" / "README_PARTS.md").is_file():
        shutil.copy2(src / "appearance" / "README_PARTS.md", dst / "appearance" / "README_PARTS.md")
    parts_src = src / "appearance" / "parts"
    if parts_src.is_dir():
        shutil.copytree(
            parts_src,
            dst / "appearance" / "parts",
            ignore=shutil.ignore_patterns(*SKIP_COPY_NAMES, "_preview"),
        )
    else:
        (dst / "appearance" / "parts").mkdir(parents=True, exist_ok=True)

    # voice/ · brain/ · memory/
    (dst / "voice").mkdir(parents=True, exist_ok=True)
    voice_out = dict(voice)
    voice_out.setdefault("schema_version", SCHEMA_VERSION)
    _write_json_atomic(dst / "voice" / "voice.json", voice_out)

    (dst / "brain").mkdir(parents=True, exist_ok=True)
    brain_out = dict(brain)
    brain_out.setdefault("schema_version", SCHEMA_VERSION)
    if isinstance(brain_out.get("daily_usage"), dict):
        brain_out["daily_usage"] = {"date": "", "api_calls": 0, "estimated_cost_usd": 0.0}
    _write_json_atomic(dst / "brain" / "brain.json", brain_out)
    _write_json_atomic(dst / "brain" / "character.json", character)

    (dst / "memory").mkdir(parents=True, exist_ok=True)
    mem_out = {
        "schema_version": SCHEMA_VERSION,
        "summary": str(memory_src.get("summary") or "") if isinstance(memory_src, dict) else "",
        "user_notes": [str(n) for n in (memory_src.get("user_notes") or [])][:50] if isinstance(memory_src, dict) else [],
        "history": [],  # 실제 대화 기억은 Runtime worker 폴더에 격리
    }
    _write_json_atomic(dst / "memory" / "memory.json", mem_out)

    # thumbnail (실패해도 프리셋은 유효)
    thumb_rel = ""
    if render_thumbnail_from_pack(dst, rigging, dst / "thumbnail.png"):
        thumb_rel = "thumbnail.png"

    engine: Dict[str, Any] = {
        "renderer": "parts2d",
        "entry": "appearance/rigging.json",
        "params": "appearance/appearance.json",
        "fallback": [],
    }
    if (dst / "appearance" / "live2d").is_dir():
        engine["live2d_dir"] = "appearance/live2d"
    now = _now_iso()
    if wake_phrases is None and pid == DEFAULT_PRESET_ID:
        wake_phrases = ["아키야", "아키아", "아기야"]
    manifest: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "id": pid,
        "name": pname,
        "description": str(description or character.get("role") or "").strip()[:300],
        "version": str(time.strftime("%Y.%m.%d")),
        "engine": engine,
        "voice": "voice/voice.json",
        "brain": "brain/brain.json",
        "memory": "memory/memory.json",
        "wake_phrases": _normalize_wake_phrases(wake_phrases, pname),
        "concurrency": {"heavy": ["llm", "tts"], "mic": "shared", "estimated_ram_mb": 380},
        "tags": [str(t).strip()[:24] for t in (tags or ["기본", "2D"]) if str(t).strip()][:12],
        "knowledge_docs": [],
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
    }
    if thumb_rel:
        manifest["thumbnail"] = thumb_rel
    manifest["files"] = compute_file_manifest(dst, exclude={"preset.json"})
    _write_json_atomic(dst / "preset.json", manifest)
    _validate_preset_dir(dst, expected_id=pid, folder_check=False)
    return manifest


def _validate_preset_dir(preset_dir: Path, expected_id: Optional[str] = None, *, folder_check: bool = True) -> Dict[str, Any]:
    manifest, _pid = _load_preset_manifest(Path(preset_dir), expected_id=expected_id, folder_check=folder_check)
    return manifest


def seed_default_preset(
    presets_dir: Path | str | None = None,
    *,
    preset_id: str = DEFAULT_PRESET_ID,
    seed_pack_dir: Path | str | None = None,
    name: Optional[str] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """내장 aki 캐릭터를 기본 프리셋으로 안전 시드한다(이미 있으면 덮어쓰지 않음)."""
    pid = validate_preset_id(preset_id)
    root = resolve_presets_dir(presets_dir)
    target = root / pid
    if (target / "preset.json").is_file() and not overwrite:
        # v3.0.1: 이미 있는 구버전/부분 손상 프리셋도 빠진 참조 파일만 조용히 보충한다(사용자 수정 유지).
        rep: Dict[str, Any] = {}
        try:
            rep = repair_preset_folder(pid, root)
        except Exception:
            rep = {}
        out = {"ok": True, "seeded": False, "reason": "exists", "preset_id": pid, "presets_dir": str(root)}
        if rep.get("repaired"):
            out["repaired"] = rep["repaired"]
        if rep.get("ignored"):
            out["ignored_refs"] = rep["ignored"]
        return out
    src = Path(seed_pack_dir).resolve() if seed_pack_dir else resolve_seed_pack_dir(pid)
    if src is None or not src.is_dir():
        raise PresetError(
            "SEED_SOURCE_MISSING",
            f"내장 시드 캐릭터('{pid}')를 찾을 수 없습니다. 제작툴에서 프리셋을 저장해 주세요.",
        )
    root.mkdir(parents=True, exist_ok=True)
    staging = root / f".staging-seed-{pid}-{uuid.uuid4().hex[:8]}"
    try:
        manifest = build_preset_from_pack(src, pid, out_dir=staging, name=name)
        if target.exists():
            backup = root / ".backup" / pid
            backup.parent.mkdir(parents=True, exist_ok=True)
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
            os.replace(str(target), str(backup))
        os.replace(str(staging), str(target))
        return {
            "ok": True,
            "seeded": True,
            "preset_id": pid,
            "presets_dir": str(root),
            "path": str(target),
            "files_count": len(manifest.get("files") or []),
            "parts_pngs": inspect_preset_parts(pid, root)["total_pngs"],
        }
    except PresetError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise PresetError("SEED_FAILED", f"기본 프리셋 시드 중 오류: {exc}") from exc


# ---------------------------------------------------------------------------
# 원자적 저장 · Studio 작업 사본 · 삭제 · 내보내기
# ---------------------------------------------------------------------------


def save_preset_from_dir(
    preset_id: str,
    source_dir: Path | str,
    presets_dir: Path | str | None = None,
    *,
    keep_backup: bool = True,
) -> Dict[str, Any]:
    """source_dir(작업 사본)를 스테이징에 검증·매니페스트 갱신한 뒤 Presets/<id> 로 원자적 교체한다."""
    pid = validate_preset_id(preset_id)
    src = Path(source_dir).resolve()
    if not src.is_dir():
        raise PresetError("NOT_FOUND", f"저장할 작업 폴더가 없습니다: {src}")
    root = resolve_presets_dir(presets_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if src == (root / pid).resolve():
        raise PresetError("INVALID_PATH", "작업 사본이 아닌 실제 프리셋 폴더를 직접 덮어쓸 수 없습니다.")
    staging = root / f".staging-{pid}-{uuid.uuid4().hex[:8]}"
    target = root / pid
    backup_target = root / ".backup" / pid
    with _LOCK:
        try:
            shutil.copytree(src, staging, ignore=shutil.ignore_patterns(*SKIP_COPY_NAMES))
            mf_path = staging / "preset.json"
            if not mf_path.is_file():
                raise PresetError("MISSING_MANIFEST", "작업 폴더에 preset.json 이 없습니다.")
            try:
                manifest = _read_json(mf_path)
            except Exception as exc:
                raise PresetError("CORRUPT_JSON", f"preset.json 이 손상되었습니다: {exc}") from exc
            if not isinstance(manifest, dict):
                raise PresetError("INVALID_MANIFEST", "preset.json 은 JSON 객체여야 합니다.")
            manifest["schema_version"] = SCHEMA_VERSION
            manifest["id"] = pid
            manifest["updated_at"] = _now_iso()
            if not manifest.get("created_at"):
                manifest["created_at"] = manifest["updated_at"]
            manifest["files"] = compute_file_manifest(staging, exclude={"preset.json"})
            _write_json_atomic(mf_path, manifest)
            _validate_preset_dir(staging, expected_id=pid)

            moved_old = False
            if target.exists():
                backup_target.parent.mkdir(parents=True, exist_ok=True)
                if backup_target.exists():
                    shutil.rmtree(backup_target)
                os.replace(str(target), str(backup_target))
                moved_old = True
            try:
                os.replace(str(staging), str(target))
            except Exception:
                if moved_old and not target.exists():
                    os.replace(str(backup_target), str(target))
                raise
            if moved_old and not keep_backup and backup_target.exists():
                shutil.rmtree(backup_target, ignore_errors=True)
            return {
                "ok": True,
                "preset_id": pid,
                "path": str(target),
                "backup": str(backup_target) if (moved_old and keep_backup) else "",
                "saved_at": manifest["updated_at"],
                "files_count": len(manifest["files"]),
            }
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)


def _snapshot_file(preset_id: str, presets_dir: Path | str | None = None) -> Path:
    return work_root(presets_dir) / ".manifests" / f"{validate_preset_id(preset_id)}.json"


def _write_work_snapshot(preset_id: str, work_dir: Path, presets_dir: Path | str | None = None) -> Dict[str, Any]:
    manifest = compute_file_manifest(work_dir, exclude={"preset.json"})
    snap = {"preset_id": validate_preset_id(preset_id), "taken_at": _now_iso(), "files": manifest}
    _write_json_atomic(_snapshot_file(preset_id, presets_dir), snap)
    return snap


def open_work_copy(preset_id: str, presets_dir: Path | str | None = None, *, reload: bool = False) -> Path:
    """저장된 프리셋을 Studio 작업 사본(`.studio-work/<id>`)으로 연다. 이미 열려 있으면 유지."""
    pid = validate_preset_id(preset_id)
    root = resolve_presets_dir(presets_dir)
    src = root / pid
    if not (src / "preset.json").is_file():
        raise PresetError("NOT_FOUND", f"프리셋을 찾을 수 없습니다: {pid}")
    _load_preset_manifest(src, expected_id=pid)
    work = work_root(presets_dir) / pid
    if work.exists() and not reload:
        return work
    work.parent.mkdir(parents=True, exist_ok=True)
    staging = work.parent / f".{pid}.{uuid.uuid4().hex[:6]}"
    try:
        shutil.copytree(src, staging, ignore=shutil.ignore_patterns(*SKIP_COPY_NAMES))
        if work.exists():
            shutil.rmtree(work)
        os.replace(str(staging), str(work))
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    _write_work_snapshot(pid, work, presets_dir)
    return work


def work_copy_exists(preset_id: str, presets_dir: Path | str | None = None) -> bool:
    pid = validate_preset_id(preset_id)
    return (work_root(presets_dir) / pid / "preset.json").is_file()


def is_work_dirty(preset_id: str, presets_dir: Path | str | None = None) -> bool:
    pid = validate_preset_id(preset_id)
    work = work_root(presets_dir) / pid
    snap_path = _snapshot_file(pid, presets_dir)
    if not work.is_dir() or not snap_path.is_file():
        return False
    try:
        snap = _read_json(snap_path)
    except Exception:
        return True
    old = {f["path"]: f.get("sha256") for f in snap.get("files") or [] if isinstance(f, dict) and f.get("path")}
    cur = {f["path"]: f["sha256"] for f in compute_file_manifest(work, exclude={"preset.json"})}
    if old != cur:
        return True
    # preset.json 자체의 내용 변화도 감지
    work_manifest = work / "preset.json"
    saved_manifest = resolve_presets_dir(presets_dir) / pid / "preset.json"
    try:
        a = _read_json(work_manifest) if work_manifest.is_file() else {}
        b = _read_json(saved_manifest) if saved_manifest.is_file() else {}
        for d in (a, b):
            d.pop("updated_at", None)
            d.pop("files", None)
        return a != b
    except Exception:
        return True


def save_work_copy(preset_id: str, presets_dir: Path | str | None = None, *, keep_backup: bool = True) -> Dict[str, Any]:
    """작업 사본을 실제 Presets/<id> 로 원자적 저장하고 변경 감지 스냅샷을 갱신한다."""
    pid = validate_preset_id(preset_id)
    work = work_root(presets_dir) / pid
    if not (work / "preset.json").is_file():
        raise PresetError("NOT_FOUND", f"'{pid}' 작업 사본이 열려 있지 않습니다. 먼저 프리셋을 여세요.")
    res = save_preset_from_dir(pid, work, presets_dir, keep_backup=keep_backup)
    _write_work_snapshot(pid, work, presets_dir)
    return res


def discard_work_copy(preset_id: str, presets_dir: Path | str | None = None) -> Dict[str, Any]:
    pid = validate_preset_id(preset_id)
    work = work_root(presets_dir) / pid
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    snap = _snapshot_file(pid, presets_dir)
    if snap.exists():
        try:
            snap.unlink()
        except Exception:
            pass
    return {"ok": True, "preset_id": pid, "discarded": True}


def delete_preset(preset_id: str, presets_dir: Path | str | None = None) -> Dict[str, Any]:
    """프리셋을 삭제 대신 `.trash/<id>-<시각>` 으로 옮겨 복구 가능하게 보관한다."""
    pid = validate_preset_id(preset_id)
    root = resolve_presets_dir(presets_dir)
    target = root / pid
    if not target.is_dir():
        raise PresetError("NOT_FOUND", f"프리셋을 찾을 수 없습니다: {pid}")
    trash = root / ".trash"
    trash.mkdir(parents=True, exist_ok=True)
    dest = trash / f"{pid}-{time.strftime('%Y%m%d-%H%M%S')}"
    os.replace(str(target), str(dest))
    discard_work_copy(pid, presets_dir)
    return {"ok": True, "deleted_id": pid, "trash_path": str(dest)}


def export_preset_zip(preset_id: str, presets_dir: Path | str | None = None) -> bytes:
    """프리셋 폴더 하나를 `<id>/...` 구조 ZIP 으로 내보낸다(점 파일 제외)."""
    pid = validate_preset_id(preset_id)
    root = resolve_presets_dir(presets_dir)
    target = root / pid
    if not (target / "preset.json").is_file():
        raise PresetError("NOT_FOUND", f"프리셋을 찾을 수 없습니다: {pid}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(target.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(target).as_posix()
            if any(part.startswith(".") or part in SKIP_COPY_NAMES for part in Path(rel).parts):
                continue
            if p.name == "preset.json":
                try:
                    mf = _read_json(p)
                    assert_no_secrets(mf, "preset.json")
                except PresetError:
                    raise
                except Exception:
                    pass
            zf.write(p, arcname=f"{pid}/{rel}")
    return buf.getvalue()


def refresh_thumbnail(preset_id: str, presets_dir: Path | str | None = None) -> bool:
    """Studio 작업 사본의 현재 파츠로 thumbnail.png 를 다시 합성한다."""
    pid = validate_preset_id(preset_id)
    work = work_root(presets_dir) / pid
    if not (work / "appearance" / "rigging.json").is_file():
        return False
    try:
        rigging = _read_json(work / "appearance" / "rigging.json")
    except Exception:
        return False
    return render_thumbnail_from_pack(work, rigging if isinstance(rigging, dict) else {}, work / "thumbnail.png")
