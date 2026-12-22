"""범용 character-pack/ 로더·저장기·파츠 무결성 검사기 (Bugs #7, #8, #9 fixed)."""
import io
import json
import logging
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List

if getattr(sys, "frozen", False):
    # PyInstaller single-file exe: __file__ points inside the temp _MEIPASS folder,
    # so the external character-pack/ must be resolved next to AI-VTuber-Tool.exe.
    ROOT_DIR = Path(sys.executable).resolve().parent
else:
    ROOT_DIR = Path(__file__).resolve().parent.parent
PACKS_DIR = ROOT_DIR / "character-pack"
PACKS_DIR.mkdir(parents=True, exist_ok=True)
logger = logging.getLogger("vtuber.pack")

API_KEY_MASK = "***SET***"

AKI_CUT_EXPECTED = [
    "common-face-eyes/01_01.png",
    "common-face-eyes/02_01.png",
    "common-face-eyes/02_02.png",
    "common-mouth-expr/01_01.png",
    "common-mouth-expr/01_02.png",
    "common-hair/01_02.png",
    "common-hair/01_05.png",
]


def safe_pack_id(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", (name or "").lower())
    return cleaned or "character"


def _read_json(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def sanitize_pack_for_client(pack: Dict[str, Any]) -> Dict[str, Any]:
    """Bug #8: API 응답 및 WebSocket 브로드캐스트에서 api_key 평문 노출을 차단합니다."""
    cloned = json.loads(json.dumps(pack, ensure_ascii=False))
    brain = cloned.get("brain")
    if isinstance(brain, dict):
        raw_key = (brain.get("api_key") or "").strip()
        brain["has_api_key"] = bool(raw_key)
        brain["api_key"] = API_KEY_MASK if raw_key else ""
    return cloned


def inspect_appearance_parts(pack_id: str) -> Dict[str, Any]:
    """Bug #9: aki-live2d-parts-cut-all.zip (aki-live2d-parts-cut/)과 common.zip 모두 지원, _preview 제외."""
    pid = safe_pack_id(pack_id)
    app_dir = PACKS_DIR / pid / "appearance"
    parts_dir = app_dir / "parts"

    effective_root = parts_dir
    for folder_name in ("aki-live2d-parts-cut-common", "aki-live2d-parts-cut"):
        cand = parts_dir / folder_name
        if cand.exists() and (cand / "common-face-eyes").exists():
            effective_root = cand
            break

    found_files: Dict[str, str] = {}
    if effective_root.exists():
        for png in effective_root.rglob("*.png"):
            if "_preview" in png.parts:
                continue
            rel = png.relative_to(effective_root).as_posix()
            url_rel = png.relative_to(PACKS_DIR / pid).as_posix()
            found_files[rel] = f"/pack-assets/{pid}/{url_rel}"

    missing = [rel for rel in AKI_CUT_EXPECTED if rel not in found_files]
    has_cut_pack = len(missing) == 0

    if not found_files:
        msg = (
            f"외형 파츠 이미지가 없습니다. 위치: character-pack/{pid}/appearance/parts/ "
            "(기본 벡터 아바타로 안전 폴백 중 — Drive의 aki-live2d-parts-cut-common.zip 또는 all.zip을 이 폴더에 압축 해제하세요.)"
        )
        logger.warning("[예외3-파츠누락] pack=%s path=%s", pid, parts_dir)
    elif missing:
        msg = (
            f"일부 파츠가 누락되었습니다({len(missing)}개): {', '.join(missing[:3])}. "
            f"위치: character-pack/{pid}/appearance/parts/"
        )
        logger.warning("[예외3-파츠일부누락] pack=%s missing=%s", pid, missing)
    else:
        msg = ""

    return {
        "has_cut_pack": has_cut_pack,
        "total_pngs": len(found_files),
        "parts_dir": str(parts_dir),
        "files": found_files,
        "missing": missing,
        "warning": msg,
    }


def list_packs() -> List[Dict[str, Any]]:
    packs: List[Dict[str, Any]] = []
    for item in sorted(PACKS_DIR.iterdir()):
        if item.is_dir() and (item / "character.json").exists():
            char = _read_json(item / "character.json", {})
            packs.append({
                "id": item.name,
                "display_name": char.get("display_name") or char.get("name") or item.name,
                "role": char.get("role", ""),
            })
    return packs


def get_pack(pack_id: str) -> Dict[str, Any]:
    pid = safe_pack_id(pack_id)
    pdir = PACKS_DIR / pid
    if not pdir.exists():
        raise FileNotFoundError(f"캐릭터 팩을 찾을 수 없습니다: {pid} (위치: {pdir})")

    character = _read_json(pdir / "character.json", {"id": pid, "display_name": pid})
    appearance = _read_json(pdir / "appearance" / "rigging.json", {})
    voice = _read_json(pdir / "voice" / "voice.json", {})
    brain = _read_json(pdir / "brain.json", {})
    memory = _read_json(pdir / "memory" / "memory.json", {"summary": "", "user_notes": [], "history": []})
    parts_status = inspect_appearance_parts(pid)

    return {
        "id": pid,
        "character": character,
        "appearance": appearance,
        "parts_status": parts_status,
        "voice": voice,
        "brain": brain,
        "memory": memory,
    }


def save_pack_section(
    pack_id: str,
    section: str,
    data: Dict[str, Any],
    *,
    internal_update: bool = False,
) -> Dict[str, Any]:
    """Bug #7 & #8: 클라이언트 저장 시 서버의 최신 history/daily_usage/마스킹된 api_key를 보존합니다."""
    pid = safe_pack_id(pack_id)
    pdir = PACKS_DIR / pid
    pdir.mkdir(parents=True, exist_ok=True)
    mapping = {
        "character": pdir / "character.json",
        "appearance": pdir / "appearance" / "rigging.json",
        "voice": pdir / "voice" / "voice.json",
        "brain": pdir / "brain.json",
        "memory": pdir / "memory" / "memory.json",
    }
    if section not in mapping:
        raise ValueError(f"지원하지 않는 섹션입니다: {section}")

    target_path = mapping[section]
    existing = _read_json(target_path, {})
    merged = dict(data)

    if not internal_update:
        if section == "memory":
            # Preserve server-side chat history unless clear_history=True is explicitly requested
            if not merged.pop("clear_history", False):
                if "history" not in merged or len(merged.get("history") or []) < len(existing.get("history") or []):
                    merged["history"] = existing.get("history", [])
        elif section == "brain":
            # Preserve server-side daily_usage counter so UI save cannot reset cost caps
            if "daily_usage" in existing and not merged.pop("_force_usage_override", False):
                merged["daily_usage"] = existing["daily_usage"]
            # Preserve existing real api_key when UI sends back the masked placeholder
            if merged.get("api_key") == API_KEY_MASK:
                merged["api_key"] = existing.get("api_key", "")
            merged.pop("has_api_key", None)

    _write_json(target_path, merged)
    return get_pack(pid)


def create_pack(pack_id: str, display_name: str, clone_from: str = "aki") -> Dict[str, Any]:
    pid = safe_pack_id(pack_id)
    target = PACKS_DIR / pid
    if target.exists():
        raise ValueError(f"이미 존재하는 캐릭터 팩 ID입니다: {pid}")
    src = PACKS_DIR / safe_pack_id(clone_from)
    if src.exists():
        shutil.copytree(src, target, ignore=shutil.ignore_patterns("parts", "custom"))
    else:
        target.mkdir(parents=True, exist_ok=True)

    (target / "appearance" / "parts").mkdir(parents=True, exist_ok=True)
    (target / "appearance" / "parts" / ".gitkeep").write_text("", encoding="utf-8")

    char = _read_json(target / "character.json", {})
    char["id"] = pid
    char["display_name"] = display_name.strip() or pid
    _write_json(target / "character.json", char)
    _write_json(target / "memory" / "memory.json", {"summary": "", "user_notes": [], "history": []})
    return get_pack(pid)


def export_pack_zip(pack_id: str) -> bytes:
    pid = safe_pack_id(pack_id)
    pdir = PACKS_DIR / pid
    if not pdir.exists():
        raise FileNotFoundError(pid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for file_path in pdir.rglob("*"):
            if file_path.is_file():
                # Never export raw api_key in exported zip
                if file_path.name == "brain.json":
                    b = _read_json(file_path, {})
                    b["api_key"] = ""
                    zf.writestr(f"{pid}/brain.json", json.dumps(b, ensure_ascii=False, indent=2))
                else:
                    zf.write(file_path, arcname=f"{pid}/{file_path.relative_to(pdir)}")
    return buf.getvalue()
