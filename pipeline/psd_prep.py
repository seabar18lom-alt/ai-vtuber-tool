"""외형 스튜디오 PSD 준비 · 필수 레이어 체크리스트 · 수동 드로잉 프레임 원자 저장 · rig_manifest 내보내기 (v2.2.0).

설계 원칙:
- 기존 `character-pack/<pack_id>/appearance/parts/` 폴더는 절대 삭제·수정하지 않고 보존한다.
- 수동 드로잉 레이어/중간 프레임은 `character-pack/<pack_id>/appearance/studio/`에 PNG 시그니처·용량 검증 후 원자 저장(`os.replace`)한다.
- 외부 AI 자동 분할/인페인팅 도구는 CLI 브리지 훅으로만 연결하며, 미설치 시 가짜 더미 이미지를 생성하지 않고 한국어로 명확히 안내한다.
- 모든 외부 프로세스 실행은 `shell=False` 및 Windows `CREATE_NO_WINDOW` 플래그를 사용한다.
"""
from __future__ import annotations

import logging

import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pipeline.live2d_bridge import (
    _expand_args_template,
    _resolve_configured_command,
    load_pipeline_config,
    validate_pack_id,
    validate_pipeline_config_updates,
    validate_source_path,
)
from runtime.paths import resolve_app_dir, resolve_packs_root, subprocess_no_window_kwargs

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
logger = logging.getLogger("vtuber.psd_prep")
MAX_FRAME_PNG_BYTES = 10 * 1024 * 1024  # 10 MB
STUDIO_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")

REQUIRED_LAYER_SPECS: List[Dict[str, Any]] = [
    {"key": "face", "label": "얼굴 베이스", "hints": ("face", "head", "01_01", "skin")},
    {"key": "hair_front", "label": "앞머리", "hints": ("hair_front", "bang", "front_hair", "common-hair")},
    {"key": "hair_back", "label": "뒷머리", "hints": ("hair_back", "back_hair", "01_05")},
    {"key": "eye_white", "label": "눈 흰자", "hints": ("eye_white", "sclera", "eyes_open", "02_01")},
    {"key": "iris", "label": "눈동자 / 홍채", "hints": ("iris", "pupil", "eye_ball", "02_02")},
    {"key": "eyelid", "label": "눈꺼풀 / 속눈썹", "hints": ("eyelid", "lash", "eyes_closed", "blink")},
    {"key": "mouth_upper", "label": "윗입술", "hints": ("mouth_upper", "upper_lip", "mouth_x", "common-mouth")},
    {"key": "mouth_inner", "label": "입 안쪽", "hints": ("mouth_inner", "mouth_a", "mouth_o", "mouth_open")},
    {"key": "mouth_lower", "label": "아랫입술", "hints": ("mouth_lower", "lower_lip", "mouth_half")},
    {"key": "body", "label": "몸통 / 의상", "hints": ("body", "torso", "outfit", "cloth")},
    {"key": "expressions", "label": "표정 파츠", "hints": ("expression", "blush", "tear", "sparkle", "brow", "expr")},
]

VALID_PART_TAGS = {item["key"] for item in REQUIRED_LAYER_SPECS} | {"custom", "accessory", "background"}

STANDARD_FRAME_SLOTS = (
    "base",
    "eye_open",
    "eye_half",
    "eye_closed",
    "mouth_closed",
    "mouth_half",
    "mouth_open",
    "mouth_a",
    "mouth_i",
    "mouth_u",
    "mouth_e",
    "mouth_o",
)


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def validate_studio_identifier(value: str, field_name: str = "layer_id") -> str:
    """레이어 ID·프레임 슬롯 이름에서 경로 트래버설 및 위험 문자를 차단한다."""
    raw = str(value or "").strip()
    if not raw or not STUDIO_ID_PATTERN.fullmatch(raw):
        raise ValueError(
            f"유효하지 않은 {field_name}입니다: {value!r} "
            "(영문·숫자·밑줄·하이픈 1~64자만 허용되며 경로 이동 문자는 차단됩니다.)"
        )
    return raw


def validate_png_bytes(raw: bytes, *, max_bytes: int = MAX_FRAME_PNG_BYTES) -> Tuple[int, int]:
    """PNG 시그니처, IHDR 헤더, 파일 용량 상한을 검증하고 (width, height)를 반환한다."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) == 0:
        raise ValueError("PNG 데이터가 비어 있습니다.")
    if len(raw) > int(max_bytes):
        limit_mb = round(max_bytes / (1024 * 1024), 2)
        raise ValueError(f"PNG 파일 크기가 제한({limit_mb}MB)을 초과했습니다 ({len(raw)} bytes).")
    if len(raw) < 24 or raw[:8] != PNG_SIGNATURE or raw[12:16] != b"IHDR":
        raise ValueError("유효한 PNG 파일이 아닙니다(PNG 시그니처 또는 IHDR 헤더 불일치).")
    width, height = struct.unpack(">II", raw[16:24])
    if width <= 0 or height <= 0 or width > 8192 or height > 8192:
        raise ValueError(f"지원하지 않는 PNG 해상도입니다: {width}x{height} (1~8192px 범위만 허용).")
    return int(width), int(height)


def decode_png_base64(data_url_or_b64: str, *, max_bytes: int = MAX_FRAME_PNG_BYTES) -> bytes:
    """data:image/png;base64,... 또는 순수 base64 문자열을 안전하게 디코딩한다."""
    text = str(data_url_or_b64 or "").strip()
    if not text:
        raise ValueError("이미지 데이터가 비어 있습니다.")
    if text.startswith("data:"):
        header, _, b64_part = text.partition(",")
        if "image/png" not in header.lower() or ";base64" not in header.lower():
            raise ValueError("PNG base64 데이터 URL만 허용됩니다.")
        text = b64_part.strip()
    # base64 대략 크기 선차단 (DoS 방지)
    max_b64_len = int(max_bytes * 4 / 3) + 64
    if len(text) > max_b64_len:
        raise ValueError("업로드된 PNG 데이터가 허용 용량 상한을 초과했습니다.")
    try:
        raw = base64.b64decode(text, validate=True)
    except Exception as exc:
        raise ValueError(f"PNG base64 디코딩에 실패했습니다: {exc}") from exc
    validate_png_bytes(raw, max_bytes=max_bytes)
    return raw


def _resolve_pack_appearance_dir(pack_id: str, base_dir: Path | None = None) -> Tuple[str, Path, Path]:
    pid = validate_pack_id(pack_id)
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    packs_root = resolve_packs_root(app_dir)
    pack_dir = (packs_root / pid).resolve()
    try:
        pack_dir.relative_to(packs_root)
    except ValueError as exc:
        raise ValueError("보안 정책 위반: 팩 경로가 허용 범위를 벗어났습니다.") from exc
    if not pack_dir.exists() or not pack_dir.is_dir():
        raise FileNotFoundError(f"캐릭터 팩을 찾을 수 없습니다: {pid}")
    appearance_dir = pack_dir / "appearance"
    appearance_dir.mkdir(parents=True, exist_ok=True)
    return pid, app_dir, appearance_dir


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(target))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


def _atomic_write_json(target: Path, payload: Dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write_bytes(target, raw)


def _default_studio_doc(pack_id: str) -> Dict[str, Any]:
    return {
        "schema_version": "2.2.0",
        "pack_id": pack_id,
        "canvas": {"width": 540, "height": 720},
        "layers": [
            {
                "id": "layer_face",
                "name": "얼굴 베이스",
                "part_tag": "face",
                "visible": True,
                "locked": False,
                "opacity": 1.0,
                "order": 0,
                "frames": {},
            },
            {
                "id": "layer_eyes",
                "name": "눈 / 깜빡임",
                "part_tag": "eyelid",
                "visible": True,
                "locked": False,
                "opacity": 1.0,
                "order": 1,
                "frames": {},
            },
            {
                "id": "layer_mouth",
                "name": "입 / 립싱크",
                "part_tag": "mouth_inner",
                "visible": True,
                "locked": False,
                "opacity": 1.0,
                "order": 2,
                "frames": {},
            },
            {
                "id": "layer_hair_front",
                "name": "앞머리",
                "part_tag": "hair_front",
                "visible": True,
                "locked": False,
                "opacity": 1.0,
                "order": 3,
                "frames": {},
            },
        ],
        "updated_at": _now_iso(),
    }


def _sanitize_layer_entry(entry: Dict[str, Any], index: int, studio_dir: Path, pack_id: str) -> Dict[str, Any]:
    if not isinstance(entry, dict):
        raise ValueError("레이어 항목은 객체여야 합니다.")
    lid = validate_studio_identifier(str(entry.get("id") or f"layer_{index + 1}"), "layer_id")
    raw_name = str(entry.get("name") or lid).strip()
    if not raw_name or len(raw_name) > 80:
        raise ValueError("레이어 이름은 1~80자여야 합니다.")
    if "\x00" in raw_name or ".." in raw_name:
        raise ValueError("레이어 이름에 허용되지 않는 문자가 포함되어 있습니다.")

    part_tag = str(entry.get("part_tag") or "custom").strip().lower()
    if part_tag not in VALID_PART_TAGS:
        part_tag = "custom"

    try:
        opacity = float(entry.get("opacity", 1.0))
    except (TypeError, ValueError):
        opacity = 1.0
    opacity = max(0.0, min(1.0, round(opacity, 3)))

    frames_clean: Dict[str, str] = {}
    frames_raw = entry.get("frames")
    if isinstance(frames_raw, dict):
        for slot_k, rel_v in frames_raw.items():
            slot = validate_studio_identifier(str(slot_k), "frame_slot")
            rel_str = str(rel_v or "").strip()
            if not rel_str:
                continue
            rel_path = Path(rel_str)
            if rel_path.is_absolute() or ".." in rel_path.parts:
                raise ValueError(f"안전하지 않은 프레임 경로입니다: {rel_str!r}")
            # studio/frames/<lid>/<slot>.png 형태로 실제 존재 여부 확인
            cand = (studio_dir.parent / rel_path).resolve()
            try:
                cand.relative_to(studio_dir.resolve())
            except ValueError as exc:
                raise ValueError(f"프레임 경로가 studio 폴더 외부를 가리킵니다: {rel_str!r}") from exc
            if cand.is_file():
                frames_clean[slot] = f"studio/{cand.relative_to(studio_dir.resolve()).as_posix()}"

    return {
        "id": lid,
        "name": raw_name,
        "part_tag": part_tag,
        "visible": bool(entry.get("visible", True)),
        "locked": bool(entry.get("locked", False)),
        "opacity": opacity,
        "order": int(entry.get("order", index)),
        "frames": frames_clean,
        "frame_urls": {
            slot: f"/pack-assets/{pack_id}/appearance/{rel}"
            for slot, rel in frames_clean.items()
        },
    }


def load_studio_layers(pack_id: str, base_dir: Path | None = None) -> Dict[str, Any]:
    """캐릭터 팩의 수동 드로잉 레이어 메타데이터와 프레임 URL 목록을 불러온다."""
    pid, _app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    studio_dir = appearance_dir / "studio"
    meta_path = studio_dir / "layers.json"

    if not meta_path.exists():
        doc = _default_studio_doc(pid)
        for idx, layer in enumerate(doc["layers"]):
            layer["frame_urls"] = {}
            layer["order"] = idx
        return doc

    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_studio_doc(pid)
    except Exception:
        return _default_studio_doc(pid)

    raw_layers = raw.get("layers") if isinstance(raw.get("layers"), list) else []
    sanitized: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw_layers):
        try:
            clean = _sanitize_layer_entry(entry, idx, studio_dir, pid)
            if clean["id"] not in seen_ids:
                seen_ids.add(clean["id"])
                sanitized.append(clean)
        except ValueError:
            continue

    sanitized.sort(key=lambda item: item["order"])
    canvas = raw.get("canvas") if isinstance(raw.get("canvas"), dict) else {}
    return {
        "schema_version": "2.2.0",
        "pack_id": pid,
        "canvas": {
            "width": max(64, min(4096, int(canvas.get("width", 540) or 540))),
            "height": max(64, min(4096, int(canvas.get("height", 720) or 720))),
        },
        "layers": sanitized,
        "updated_at": str(raw.get("updated_at") or _now_iso()),
    }


def save_studio_layers(
    pack_id: str,
    layers: List[Dict[str, Any]],
    *,
    canvas_size: Optional[Dict[str, int]] = None,
    base_dir: Path | None = None,
) -> Dict[str, Any]:
    """수동 드로잉 레이어 메타데이터를 appearance/studio/layers.json에 원자 저장한다(기존 parts/ 보존)."""
    pid, _app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    studio_dir = appearance_dir / "studio"
    studio_dir.mkdir(parents=True, exist_ok=True)

    if not isinstance(layers, list):
        raise ValueError("layers는 리스트여야 합니다.")
    if len(layers) > 64:
        raise ValueError("레이어는 최대 64개까지 저장할 수 있습니다.")

    existing = load_studio_layers(pid, base_dir=base_dir)
    canvas = dict(existing.get("canvas") or {"width": 540, "height": 720})
    if isinstance(canvas_size, dict):
        if "width" in canvas_size:
            canvas["width"] = max(64, min(4096, int(canvas_size["width"])))
        if "height" in canvas_size:
            canvas["height"] = max(64, min(4096, int(canvas_size["height"])))

    cleaned_for_disk: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(layers):
        clean = _sanitize_layer_entry(entry, idx, studio_dir, pid)
        if clean["id"] in seen_ids:
            raise ValueError(f"중복된 레이어 ID입니다: {clean['id']}")
        seen_ids.add(clean["id"])
        disk_entry = dict(clean)
        disk_entry.pop("frame_urls", None)
        disk_entry["order"] = idx
        cleaned_for_disk.append(disk_entry)

    payload = {
        "schema_version": "2.2.0",
        "pack_id": pid,
        "canvas": canvas,
        "layers": cleaned_for_disk,
        "updated_at": _now_iso(),
    }
    _atomic_write_json(studio_dir / "layers.json", payload)
    return load_studio_layers(pid, base_dir=base_dir)


def save_studio_frame(
    pack_id: str,
    layer_id: str,
    frame_slot: str,
    png_bytes: bytes,
    *,
    layer_name: str = "",
    part_tag: str = "",
    base_dir: Path | None = None,
    max_bytes: int = MAX_FRAME_PNG_BYTES,
) -> Dict[str, Any]:
    """단일 레이어·중간 프레임 PNG를 검증 후 appearance/studio/frames/<layer_id>/<slot>.png에 원자 저장한다."""
    pid, _app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    lid = validate_studio_identifier(layer_id, "layer_id")
    slot = validate_studio_identifier(frame_slot or "base", "frame_slot")
    width, height = validate_png_bytes(png_bytes, max_bytes=max_bytes)

    studio_dir = (appearance_dir / "studio").resolve()
    target = (studio_dir / "frames" / lid / f"{slot}.png").resolve()
    try:
        target.relative_to(studio_dir)
    except ValueError as exc:
        raise ValueError("보안 정책 위반: 프레임 저장 경로가 studio 폴더 외부를 가리킵니다.") from exc

    _atomic_write_bytes(target, png_bytes)
    rel_from_appearance = f"studio/frames/{lid}/{slot}.png"

    doc = load_studio_layers(pid, base_dir=base_dir)
    layers = doc["layers"]
    matched = None
    for item in layers:
        if item["id"] == lid:
            matched = item
            break
    if matched is None:
        tag = str(part_tag or "custom").strip().lower()
        if tag not in VALID_PART_TAGS:
            tag = "custom"
        matched = {
            "id": lid,
            "name": (layer_name or lid).strip()[:80],
            "part_tag": tag,
            "visible": True,
            "locked": False,
            "opacity": 1.0,
            "order": len(layers),
            "frames": {},
        }
        layers.append(matched)
    else:
        if layer_name and layer_name.strip():
            matched["name"] = layer_name.strip()[:80]
        if part_tag and part_tag.strip().lower() in VALID_PART_TAGS:
            matched["part_tag"] = part_tag.strip().lower()

    matched.setdefault("frames", {})[slot] = rel_from_appearance
    updated_doc = save_studio_layers(pid, layers, canvas_size=doc["canvas"], base_dir=base_dir)

    return {
        "ok": True,
        "pack_id": pid,
        "layer_id": lid,
        "frame_slot": slot,
        "width": width,
        "height": height,
        "size_bytes": len(png_bytes),
        "sha256": hashlib.sha256(png_bytes).hexdigest(),
        "relative_path": rel_from_appearance,
        "asset_url": f"/pack-assets/{pid}/appearance/{rel_from_appearance}",
        "studio": updated_doc,
    }


def get_layer_checklist(pack_id: str, base_dir: Path | None = None) -> Dict[str, Any]:
    """필수 Live2D 리깅 레이어 11종의 충족 여부와 외부 자동 분할 도구 준비 상태를 점검한다."""
    pid, app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    studio_doc = load_studio_layers(pid, base_dir=base_dir)
    parts_dir = appearance_dir / "parts"

    existing_part_files: List[str] = []
    if parts_dir.exists():
        existing_part_files = sorted(
            p.relative_to(parts_dir).as_posix()
            for p in parts_dir.rglob("*.png")
            if p.is_file() and "_preview" not in p.parts
        )

    # v3.0.3: layout(원본 좌표 레이어)이 있으면 그 레이어 id·파일도 체크리스트 근거로 센다.
    layout_tokens: List[str] = []
    layout_assigned: Dict[str, List[str]] = {}
    try:
        rig_path = appearance_dir / "rigging.json"
        if rig_path.is_file():
            rig_doc = json.loads(rig_path.read_text(encoding="utf-8"))
            lay = rig_doc.get("layout") if isinstance(rig_doc, dict) else None
            if isinstance(lay, dict) and isinstance(lay.get("layers"), list):
                for lay_item in lay["layers"]:
                    if isinstance(lay_item, dict) and lay_item.get("id"):
                        layout_tokens.append(f"layout:{str(lay_item.get('id')).lower()} {str(lay_item.get('file') or '').lower()}")
                        ck = str(lay_item.get("checklist_key") or "").strip()
                        if ck:
                            # v3.1.0: 사용자가 Studio 레이어에서 필수 슬롯으로 직접 지정한 레이어
                            layout_assigned.setdefault(ck, []).append(f"layout:{lay_item.get('id')} (지정)")
    except Exception:
        layout_tokens = []
        layout_assigned = {}

    items: List[Dict[str, Any]] = []
    missing_keys: List[str] = []

    for spec in REQUIRED_LAYER_SPECS:
        key = spec["key"]
        hints = spec["hints"]
        sources: List[str] = []

        # 1) 수동 스튜디오 레이어에서 part_tag 일치 + 실제 저장된 PNG 프레임 존재 확인
        for layer in studio_doc.get("layers", []):
            if layer.get("part_tag") == key and layer.get("frames"):
                for slot, rel in layer["frames"].items():
                    sources.append(f"studio:{layer['id']}/{slot} ({rel})")

        # 2) 기존 appearance/parts/ 내 PNG 파일명 힌트 매칭 (읽기 전용 점검)
        for rel in existing_part_files:
            low = rel.lower()
            if any(h in low for h in hints):
                sources.append(f"parts:{rel}")

        for tok in layout_tokens:
            if any(h in tok for h in hints):
                sources.append(tok)
        # 사용자가 레이어에서 직접 지정한 슬롯이 있으면 목록 맨 앞에(6개 제한에 잘리지 않게)
        for tok in reversed(layout_assigned.get(key, [])):
            sources.insert(0, tok)
        present = len(sources) > 0
        if not present:
            missing_keys.append(key)
        items.append({
            "key": key,
            "label": spec["label"],
            "required": True,
            "present": present,
            "sources": sources[:6],
        })

    cfg = load_pipeline_config(app_dir)
    seg_cmd_raw = str(cfg.get("segmenter_cmd") or "").strip()
    seg_exe, _ = _resolve_configured_command(seg_cmd_raw, fallback_binary="")
    l2i_dir_raw = str(cfg.get("live2d_from_image_dir") or "").strip()
    l2i_ready = bool(l2i_dir_raw and Path(l2i_dir_raw).is_dir())

    return {
        "pack_id": pid,
        "required_layers": items,
        "completed_count": len(REQUIRED_LAYER_SPECS) - len(missing_keys),
        "total_required": len(REQUIRED_LAYER_SPECS),
        "missing_keys": missing_keys,
        "ready_for_rigging": len(missing_keys) == 0,
        # v3.0.3: 체크리스트는 참고용 — 부족한 슬롯이 있어도 자동 분리·저장·내보내기를 막지 않는다.
        "advisory": True,
        "blocking": False,
        "note": "참고 체크리스트입니다. 부족한 슬롯이 있어도 작업을 막지 않으며, Studio 레이어에서 직접 지정할 수 있습니다.",
        "studio_layer_count": len(studio_doc.get("layers", [])),
        "parts_png_count": len(existing_part_files),
        "external_segmenter": {
            "configured": bool(seg_cmd_raw),
            "installed": bool(seg_exe),
            "resolved_path": seg_exe,
            "live2d_from_image_ready": l2i_ready,
            "guide": (
                "외부 자동 분할/인페인팅 CLI가 설정되어 있습니다."
                if seg_exe
                else "외부 AI 자동 분할/인페인팅 도구가 설치·설정되지 않았습니다. "
                     "수동 드로잉 에디터로 레이어를 직접 그리거나, 외부 도구(예: live2d-from-image)를 설치한 뒤 "
                     "파이프라인 설정의 `segmenter_cmd`와 `segmenter_args_template`을 지정해 주세요."
            ),
        },
    }


def run_external_auto_segment(
    pack_id: str,
    source_path: str,
    *,
    options: Optional[Dict[str, Any]] = None,
    base_dir: Path | None = None,
) -> Dict[str, Any]:
    """외부 AI 파츠 분할/인페인팅 CLI 브리지 훅을 실행한다.

    - 도구가 미설치/미설정이면 더미 이미지를 만들지 않고 명확한 한국어 오류를 반환한다.
    - `shell=False` 및 Windows `CREATE_NO_WINDOW` 플래그로 실행한다.
    - 기존 `appearance/parts/`는 절대 수정하지 않는다.
    """
    pid, app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    resolved_src, src_type = validate_source_path(source_path, base_dir=app_dir)
    if src_type not in ("image", "psd"):
        raise ValueError("자동 분할 원본은 단일 이미지(.png/.jpg) 또는 .psd 파일이어야 합니다.")

    cfg = load_pipeline_config(app_dir)
    if options:
        cfg.update(validate_pipeline_config_updates(options, allow_short_timeout=True))

    seg_cmd_raw = str(cfg.get("segmenter_cmd") or "").strip()
    seg_exe, seg_base_args = _resolve_configured_command(seg_cmd_raw, fallback_binary="")
    seg_tpl = list(cfg.get("segmenter_args_template") or [])

    if not seg_exe:
        raise RuntimeError(
            "외부 AI 자동 분할/인페인팅 도구가 설치되어 있지 않거나 `segmenter_cmd` 경로가 설정되지 않았습니다. "
            "경량 단일 .exe에는 PyTorch/CUDA 모델이 포함되지 않으며, 더미 파츠 이미지는 생성하지 않습니다. "
            "외부 분할 도구(예: live2d-from-image)를 설치하고 도구 경로를 설정하거나, 아래 내장 드로잉 에디터로 직접 파츠를 그려 주세요."
        )
    if not seg_tpl:
        raise RuntimeError(
            "외부 자동 분할 도구의 CLI 인자 템플릿(`segmenter_args_template`)이 비어 있습니다. "
            "설치한 외부 도구의 실제 인자 형식(예: `{input}`, `{output}`)을 지정해 주세요."
        )

    timeout_sec = float(cfg.get("timeout_sec") or 300)
    work_dir = (app_dir / ".rigging_work" / f"seg_{uuid.uuid4().hex[:8]}").resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        args = _expand_args_template(
            seg_tpl,
            input_path=resolved_src,
            output_path=work_dir,
            pack_id=pid,
            mode="auto_segment",
            source_type=src_type,
        )
        cmd = [seg_exe, *seg_base_args, *args]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
            shell=False,
            cwd=str(work_dir),
            **subprocess_no_window_kwargs(),
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
            raise RuntimeError(
                f"외부 자동 분할 도구가 오류 코드({proc.returncode})로 종료되었습니다: {' | '.join(detail)}"
            )

        out_pngs = sorted(p for p in work_dir.rglob("*.png") if p.is_file())
        if not out_pngs:
            raise RuntimeError("외부 자동 분할 도구가 완료되었지만 유효한 PNG 레이어가 생성되지 않았습니다.")

        imported: List[Dict[str, Any]] = []
        for idx, png_path in enumerate(out_pngs):
            raw = png_path.read_bytes()
            validate_png_bytes(raw)
            stem = re.sub(r"[^a-zA-Z0-9_-]", "_", png_path.stem).strip("_") or f"part_{idx + 1}"
            if not stem[0].isalnum():
                stem = f"p_{stem}"
            lid = stem[:64]
            inferred_tag = "custom"
            low = stem.lower()
            for spec in REQUIRED_LAYER_SPECS:
                if spec["key"] in low or any(h in low for h in spec["hints"]):
                    inferred_tag = spec["key"]
                    break
            saved = save_studio_frame(
                pid,
                lid,
                "base",
                raw,
                layer_name=png_path.stem,
                part_tag=inferred_tag,
                base_dir=app_dir,
            )
            imported.append({
                "layer_id": saved["layer_id"],
                "part_tag": inferred_tag,
                "asset_url": saved["asset_url"],
            })

        return {
            "ok": True,
            "pack_id": pid,
            "imported_count": len(imported),
            "imported": imported,
            "checklist": get_layer_checklist(pid, base_dir=app_dir),
        }
    finally:
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)
            parent = app_dir / ".rigging_work"
            try:
                if parent.exists() and not any(parent.iterdir()):
                    parent.rmdir()
            except Exception:
                pass


def export_rig_pack(
    pack_id: str,
    *,
    allow_incomplete: bool = True,
    base_dir: Path | None = None,
) -> Dict[str, Any]:
    """`psd2live` 투입 가능한 `rig_manifest.json` + 표준 레이어 PNG 묶음을 원자적으로 검증·내보낸다.

    - 기존 `appearance/parts/`는 읽기 전용으로만 참조하며 절대 수정·삭제하지 않는다.
    """
    pid, app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    studio_doc = load_studio_layers(pid, base_dir=app_dir)
    checklist = get_layer_checklist(pid, base_dir=app_dir)

    export_id = f"rigpack_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    exports_root = appearance_dir / "rig_export"
    exports_root.mkdir(parents=True, exist_ok=True)
    staging_dir = exports_root / f".staging_{export_id}"
    final_dir = exports_root / export_id
    layers_out_dir = staging_dir / "layers"
    layers_out_dir.mkdir(parents=True, exist_ok=True)

    exported_layers: List[Dict[str, Any]] = []

    try:
        # 1) 스튜디오 수동/분할 레이어 복사 및 PNG 재검증
        for layer in studio_doc.get("layers", []):
            frames_map = layer.get("frames") or {}
            if not frames_map:
                continue
            lid = layer["id"]
            tag = layer.get("part_tag", "custom")
            exported_frames: Dict[str, Dict[str, Any]] = {}
            for slot, rel in frames_map.items():
                src_file = (appearance_dir / rel).resolve()
                if not src_file.is_file():
                    continue
                raw = src_file.read_bytes()
                w, h = validate_png_bytes(raw)
                dst_rel = f"layers/{tag}_{lid}_{slot}.png"
                dst_file = staging_dir / dst_rel
                dst_file.write_bytes(raw)
                exported_frames[slot] = {
                    "file": dst_rel,
                    "width": w,
                    "height": h,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            if exported_frames:
                primary = exported_frames.get("base") or next(iter(exported_frames.values()))
                exported_layers.append({
                    "id": lid,
                    "name": layer["name"],
                    "part_tag": tag,
                    "visible": bool(layer.get("visible", True)),
                    "opacity": float(layer.get("opacity", 1.0)),
                    "order": int(layer.get("order", len(exported_layers))),
                    "source": "studio",
                    "file": primary["file"],
                    "frames": exported_frames,
                })

        # 2) 기존 appearance/parts/의 PNG도 읽기 전용 복사(원본 parts/ 미수정)
        parts_dir = appearance_dir / "parts"
        if parts_dir.exists():
            for idx, png in enumerate(sorted(parts_dir.rglob("*.png"))):
                if not png.is_file() or "_preview" in png.parts:
                    continue
                raw = png.read_bytes()
                try:
                    w, h = validate_png_bytes(raw)
                except ValueError:
                    continue
                rel_name = png.relative_to(parts_dir).as_posix()
                safe_flat = re.sub(r"[^a-zA-Z0-9_-]", "_", rel_name[:-4]).strip("_") or f"part_{idx}"
                dst_rel = f"layers/parts_{safe_flat}.png"
                (staging_dir / dst_rel).write_bytes(raw)
                inferred_tag = "custom"
                low = rel_name.lower()
                for spec in REQUIRED_LAYER_SPECS:
                    if spec["key"] in low or any(h_tok in low for h_tok in spec["hints"]):
                        inferred_tag = spec["key"]
                        break
                exported_layers.append({
                    "id": f"parts_{idx}_{safe_flat[:32]}",
                    "name": rel_name,
                    "part_tag": inferred_tag,
                    "visible": True,
                    "opacity": 1.0,
                    "order": len(exported_layers),
                    "source": "parts",
                    "file": dst_rel,
                    "frames": {
                        "base": {
                            "file": dst_rel,
                            "width": w,
                            "height": h,
                            "sha256": hashlib.sha256(raw).hexdigest(),
                        }
                    },
                })

        if not exported_layers:
            raise ValueError(
                "내보낼 유효한 PNG 레이어가 없습니다. 내장 드로잉 에디터에서 레이어를 저장하거나 "
                "appearance/parts/에 유효한 PNG 파츠를 준비해 주세요."
            )

        # v3.0.3: 체크리스트 미충족은 참고 표시일 뿐 내보내기를 막지 않는다(allow_incomplete=False 명시 시에도 기록만).
        if checklist["missing_keys"]:
            logger.info("참고 체크리스트 미충족(작업 계속): %s", ", ".join(checklist["missing_keys"]))

        manifest = {
            "schema_version": "2.2.0",
            "format": "ai-vtuber-tool-rig-pack",
            "target_pipeline": "psd2live",
            "pack_id": pid,
            "export_id": export_id,
            "created_at": _now_iso(),
            "canvas": studio_doc.get("canvas", {"width": 540, "height": 720}),
            "ready_for_psd2live": len(checklist["missing_keys"]) == 0,
            "missing_required_layers": checklist["missing_keys"],
            "required_checklist": checklist["required_layers"],
            "layer_count": len(exported_layers),
            "layers": exported_layers,
        }
        _atomic_write_json(staging_dir / "rig_manifest.json", manifest)

        # 원자적 승격 (staging -> final_dir)
        os.replace(str(staging_dir), str(final_dir))

        manifest_path = final_dir / "rig_manifest.json"
        if not manifest_path.is_file():
            raise RuntimeError("내보낸 rig_manifest.json 검증에 실패했습니다.")

        return {
            "ok": True,
            "pack_id": pid,
            "export_id": export_id,
            "export_dir": str(final_dir),
            "manifest_path": str(manifest_path),
            "layer_count": len(exported_layers),
            "ready_for_psd2live": manifest["ready_for_psd2live"],
            "missing_required_layers": manifest["missing_required_layers"],
            "manifest": manifest,
        }
    except Exception:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise
