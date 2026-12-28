"""AI-Character-Studio v3.2.0 전용 API 라우터 (`/api/studio/*`, `/preset-assets/*`, `/api/studio/paint/*`).

- 공용 프리셋 저장소(`shared.preset_store`)의 작업 사본(`Presets/.studio-work/<id>`)을 편집한다.
- `save` 는 스테이징 → 원자적 교체(`save_work_copy`)로 `Presets/<id>` 에 저장한다.
- 기존 v2.4.0 파이프라인(`pipeline.auto_parts`, `pipeline.psd_prep`, `pipeline.live2d_bridge`)은
  `AI_VTUBER_PACKS_ROOT=<작업 사본 루트>` 환경변수를 통해 같은 작업 사본을 팩으로 취급한다.
- 그리기 워크벤치(paint.html/paint.js)의 문서 로드·저장·Studio 즉시 반영, 외부 툴 PSD 자동 감시를 담당한다.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from pipeline.psd_prep import decode_png_base64, get_layer_checklist
from runtime.pack_loader import get_pack, inspect_appearance_parts, sanitize_pack_for_client
from runtime.paths import APP_VERSION, app_product, resolve_app_dir
from shared import preset_store
from shared.preset_store import PresetError
from studio import psd_watch

logger = logging.getLogger("vtuber.studio_api")
router = APIRouter()

_STATE_LOCK = threading.RLock()
_ACTIVE_PRESET = {"id": ""}
_WATCHERS: Dict[str, psd_watch.PsdWatcher] = {}

ALLOWED_BLEND_MODES = {"normal", "multiply", "screen", "overlay", "add", "darken", "lighten", "soft_light"}
SLOT_RE = re.compile(r"^[A-Za-z0-9_]{1,40}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
PAINT_MAX_LAYERS = 24
PAINT_MAX_CANVAS_SIDE = 4096


# ---------------------------------------------------------------------------
# 공통 헬퍼
# ---------------------------------------------------------------------------


def _presets_root() -> Path:
    return preset_store.resolve_presets_dir()


def _work_root() -> Path:
    return preset_store.work_root()


def ensure_studio_env() -> Path:
    """Studio 파이프라인 함수들이 작업 사본을 character-pack 대신 팩으로 쓰도록 환경변수를 맞춘다."""
    wr = _work_root()
    wr.mkdir(parents=True, exist_ok=True)
    os.environ["AI_VTUBER_PACKS_ROOT"] = str(wr)
    return wr


def _preset_error(exc: PresetError, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status, content=exc.to_dict())


def _now_iso() -> str:
    return preset_store._now_iso()


def _atomic_json(target: Path, data: Any) -> None:
    preset_store._write_json_atomic(target, data)


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _broadcast_pack(preset_id: str, extra: Optional[Dict[str, Any]] = None) -> None:
    """Studio 뷰포트·그리기 창이 즉시 새 파츠를 다시 읽도록 pack_updated 를 보낸다."""
    try:
        from runtime.server import ws_manager
    except Exception:
        return
    try:
        wr = _work_root()
        pack = preset_store.build_runtime_pack(preset_id, wr)
        # v2.4.0 레거시 뷰포트 호환 필드(brain/memory 등) 포함 그대로 전달
        message: Dict[str, Any] = {
            "type": "pack_updated",
            "pack_id": preset_id,
            "pack": pack,
            "appearance_changed": True,
            "at": _now_iso(),
        }
        if extra:
            message.update(extra)
        ws_manager.broadcast_threadsafe(message)
    except Exception as exc:  # pragma: no cover - broadcast best effort
        logger.warning("pack_updated 브로드캐스트 실패 preset=%s: %s", preset_id, exc)


def _slot_from_name(raw: str) -> str:
    slot = psd_watch.map_layer_name_to_slot(raw)
    if not slot and SLOT_RE.fullmatch(str(raw or "").strip()):
        slot = psd_watch.map_layer_name_to_slot(str(raw).strip())
    if not slot:
        raise HTTPException(status_code=400, detail=f"알 수 없는 파츠 슬롯입니다: {raw!r}")
    return slot


# ---------------------------------------------------------------------------
# 세션 · 프리셋 목록/열기/생성/저장
# ---------------------------------------------------------------------------


def _card_with_state(card: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(card.get("id") or "")
    enriched = dict(card)
    if card.get("status") == "ok":
        enriched["opened"] = preset_store.work_copy_exists(pid)
        enriched["dirty"] = preset_store.is_work_dirty(pid)
        enriched["thumbnail_url"] = (
            f"/preset-assets/{pid}/{card.get('thumbnail')}" if card.get("has_thumbnail") else ""
        )
        # v3.0.2: 복구 직후 세션 응답에도 파츠 경고·장수를 최신으로 실어 보낸다.
        try:
            parts = preset_store.inspect_preset_parts(pid, _presets_root())
            enriched["parts_status"] = {
                "has_cut_pack": bool(parts.get("has_cut_pack")),
                "total_pngs": int(parts.get("total_pngs") or 0),
                "warning": str(parts.get("warning") or ""),
            }
        except Exception:
            pass
    else:
        enriched["opened"] = False
        enriched["dirty"] = False
        enriched["thumbnail_url"] = ""
    return enriched


def _list_cards(include_corrupt: bool = True) -> List[Dict[str, Any]]:
    # v3.0.1: 구버전 프리셋(voice/voice.json 누락 등)의 빠진 참조 파일만 조용히 보충한다.
    # Studio 는 Presets 쓰기 권한이 있는 쪽이고, Runtime 은 읽기 전용 계약이라 호출하지 않는다.
    ensure_studio_env()
    try:
        repaired = preset_store.repair_all_presets()
        for pid, rep in repaired.items():
            if rep.get("repaired") or rep.get("ignored"):
                logger.info("프리셋 자동 복구 preset=%s repaired=%s ignored=%s", pid, rep.get("repaired"), rep.get("ignored"))
    except Exception as exc:  # pragma: no cover - 복구 실패가 목록 조회를 막지 않는다
        logger.warning("프리셋 자동 복구 점검 실패: %s", exc)
    return [_card_with_state(c) for c in preset_store.scan_presets(include_corrupt=include_corrupt)]


def _pack_for_studio(preset_id: str) -> Dict[str, Any]:
    """Studio 뷰포트/AvatarRenderer용 팩(작업 사본 기준)."""
    wr = _work_root()
    pack = preset_store.build_runtime_pack(preset_id, wr)
    return sanitize_pack_for_client(pack)


def _sync_work_copy_after_repair(pid: str) -> bool:
    """v3.0.2 — 저장본에 appearance 자산이 복구됐는데 기존 작업 사본이 비어 있으면 작업 사본을 최신화한다.

    - 저장하지 않은 변경이 없는 작업 사본은 복구된 저장본에서 다시 연다.
    - 저장하지 않은 변경이 있는 작업 사본은 편집을 보존한 채 빠진 appearance 파일만 보충한다.
    """
    root = _presets_root()
    wr = _work_root()
    if not preset_store.work_copy_exists(pid) or not (root / pid / "preset.json").is_file():
        return False
    try:
        saved_parts = preset_store.inspect_preset_parts(pid, root)
        work_parts = preset_store.inspect_preset_parts(pid, wr)
    except Exception:
        return False
    if saved_parts.get("total_pngs", 0) <= work_parts.get("total_pngs", 0) and not (
        saved_parts.get("has_cut_pack") and not work_parts.get("has_cut_pack")
    ):
        return False
    try:
        if not preset_store.is_work_dirty(pid):
            preset_store.open_work_copy(pid, reload=True)
            logger.info(
                "복구된 저장본에서 작업 사본을 다시 열었습니다 preset=%s pngs=%s→%s",
                pid, work_parts.get("total_pngs", 0), saved_parts.get("total_pngs", 0),
            )
            return True
        stats = preset_store.copy_missing_appearance_files(root / pid, wr / pid)
        try:
            preset_store.ensure_aki_layout(wr / pid, seed_dir=root / pid)
        except Exception:
            pass
        if stats.get("total"):
            logger.info("미저장 작업 사본에 빠진 appearance %s개를 보충했습니다 preset=%s", stats["total"], pid)
            return True
    except Exception as exc:
        logger.warning("작업 사본 appearance 동기화 실패 preset=%s: %s", pid, exc)
    return False


def _bundle(preset_id: str) -> Dict[str, Any]:
    pid = preset_store.validate_preset_id(preset_id)
    ensure_studio_env()
    wr = _work_root()
    if not preset_store.work_copy_exists(pid):
        preset_store.open_work_copy(pid)
    else:
        _sync_work_copy_after_repair(pid)
    # v3.0.3: 작업 사본 rigging.json 에도 시드 layout(원본 좌표 레이어)을 병합한다(사용자 설정·편집 보존).
    if pid == preset_store.DEFAULT_PRESET_ID:
        try:
            if preset_store.ensure_aki_layout(wr / pid):
                logger.info("작업 사본 rigging.json 에 aki layout 병합 preset=%s", pid)
        except Exception as exc:
            logger.warning("작업 사본 layout 병합 실패 preset=%s: %s", pid, exc)
    loaded = preset_store.load_preset(pid, wr)
    work_dir = wr / pid
    pack = _pack_for_studio(pid)
    try:
        checklist = get_layer_checklist(pid, base_dir=resolve_app_dir())
    except Exception as exc:
        checklist = {"error": f"{exc.__class__.__name__}: {exc}"}
    manifest = loaded["manifest"]
    thumb_url = ""
    if manifest.get("thumbnail") and (work_dir / str(manifest["thumbnail"])).is_file():
        thumb_url = f"/preset-assets/{pid}/{manifest['thumbnail']}?t={int((work_dir / str(manifest['thumbnail'])).stat().st_mtime)}"
    return {
        "ok": True,
        "preset_id": pid,
        "preset": manifest,
        "pack": pack,
        "appearance": loaded["appearance"],
        "appearance_spec": loaded["appearance_spec"],
        "character": loaded["character"],
        "voice": loaded["voice"],
        "brain": loaded["brain"],
        "memory": loaded["memory"],
        "knowledge_docs": loaded["knowledge_docs"],
        "checklist": checklist,
        "dirty": preset_store.is_work_dirty(pid),
        "thumbnail_url": thumb_url,
        "parts_status": pack.get("parts_status") or {},
    }


@router.get("/api/studio/session")
async def api_studio_session():
    ensure_studio_env()
    presets_dir = _presets_root()
    return {
        "ok": True,
        "version": APP_VERSION,
        "product": app_product(),
        "presets_dir": str(presets_dir),
        "presets_dir_source": preset_store.presets_dir_source(),
        "work_root": str(_work_root()),
        "presets": _list_cards(),
        "active_preset": _ACTIVE_PRESET["id"],
        "editors": psd_watch.detect_external_editors(),
        "seed_available": preset_store.resolve_seed_pack_dir() is not None,
    }


@router.post("/api/studio/presets/seed")
async def api_studio_seed(payload: Optional[Dict[str, Any]] = None):
    ensure_studio_env()
    overwrite = bool((payload or {}).get("overwrite", False))
    try:
        res = preset_store.seed_default_preset(overwrite=overwrite)
        return {"ok": True, **res, "presets": _list_cards()}
    except PresetError as exc:
        return _preset_error(exc)


@router.post("/api/studio/presets/open")
async def api_studio_open(payload: Dict[str, Any]):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(payload.get("preset_id") or "")
        reload_flag = bool(payload.get("reload", False))
        root = _presets_root()
        if not (root / pid / "preset.json").is_file():
            if pid == preset_store.DEFAULT_PRESET_ID:
                preset_store.seed_default_preset()
            else:
                raise PresetError("NOT_FOUND", f"프리셋을 찾을 수 없습니다: {pid}")
        # v3.0.1: 열기 전에 구버전에서 빠진 참조 파일(voice/brain/memory 등)만 보충한다.
        try:
            rep = preset_store.repair_preset_folder(pid, root)
            if rep.get("repaired") or rep.get("ignored"):
                logger.info("프리셋 열기 전 자동 복구 preset=%s repaired=%s ignored=%s", pid, rep.get("repaired"), rep.get("ignored"))
        except Exception as exc:
            logger.warning("프리셋 자동 복구 실패 preset=%s: %s", pid, exc)
        preset_store.open_work_copy(pid, reload=reload_flag)
        with _STATE_LOCK:
            _ACTIVE_PRESET["id"] = pid
        return _bundle(pid)
    except PresetError as exc:
        return _preset_error(exc)


@router.get("/api/studio/presets/{preset_id}/bundle")
async def api_studio_bundle(preset_id: str):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(preset_id)
        root = _presets_root()
        if (root / pid / "preset.json").is_file():
            try:
                preset_store.repair_preset_folder(pid, root)
            except Exception as exc:
                logger.warning("프리셋 자동 복구 실패 preset=%s: %s", pid, exc)
        if not preset_store.work_copy_exists(pid):
            preset_store.open_work_copy(pid)
        with _STATE_LOCK:
            _ACTIVE_PRESET["id"] = pid
        return _bundle(pid)
    except PresetError as exc:
        return _preset_error(exc)


@router.post("/api/studio/presets/create")
async def api_studio_create(payload: Dict[str, Any]):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(payload.get("preset_id") or "")
        name = str(payload.get("name") or "").strip()[:80] or pid
        clone_from = str(payload.get("clone_from") or "aki").strip().lower()
        root = _presets_root()
        if (root / pid).exists():
            raise PresetError("ALREADY_EXISTS", f"이미 존재하는 프리셋 ID입니다: {pid}")
        src_dir: Optional[Path] = None
        if clone_from:
            if (root / clone_from / "preset.json").is_file():
                src_dir = root / clone_from
            elif clone_from == preset_store.DEFAULT_PRESET_ID:
                preset_store.seed_default_preset()
                if (root / clone_from / "preset.json").is_file():
                    src_dir = root / clone_from
            if src_dir is None:
                raise PresetError("NOT_FOUND", f"복제할 원본 프리셋이 없습니다: {clone_from}")
        wr = _work_root()
        work_dir = wr / pid
        if work_dir.exists():
            preset_store.discard_work_copy(pid)
        if src_dir is not None:
            loaded = preset_store.load_preset(src_dir.name, root)
            import shutil

            work_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src_dir, work_dir, ignore=shutil.ignore_patterns(*preset_store.SKIP_COPY_NAMES))
            manifest = dict(loaded["manifest"])
            manifest["id"] = pid
            manifest["name"] = name
            manifest["created_at"] = _now_iso()
            manifest["updated_at"] = _now_iso()
            manifest["created_by"] = f"AI-Character-Studio {APP_VERSION}"
            _atomic_json(work_dir / "preset.json", manifest)
            char = _read_json(work_dir / "brain" / "character.json", {})
            if isinstance(char, dict):
                char["id"] = pid
                char["display_name"] = name
                _atomic_json(work_dir / "brain" / "character.json", char)
            # 새 프리셋은 기존 대화 기억 템플릿만 가진 초기 상태로 시작
            mem = _read_json(work_dir / "memory" / "memory.json", {})
            if isinstance(mem, dict):
                mem["history"] = []
                _atomic_json(work_dir / "memory" / "memory.json", mem)
        else:
            seed = preset_store.resolve_seed_pack_dir()
            if seed is None:
                raise PresetError("SEED_SOURCE_MISSING", "새 프리셋을 만들 기본 캐릭터 시드가 없습니다.")
            preset_store.build_preset_from_pack(seed, pid, out_dir=work_dir, name=name)
        # 작업 사본 스냅샷 기준 생성(아직 저장 전이므로 dirty)
        preset_store._write_work_snapshot(pid, work_dir)
        _atomic_json(work_dir / "preset.json", {**_read_json(work_dir / "preset.json", {}), "name": name})
        with _STATE_LOCK:
            _ACTIVE_PRESET["id"] = pid
        bundle = _bundle(pid)
        bundle["created"] = True
        return bundle
    except PresetError as exc:
        return _preset_error(exc)


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        f = float(val)
    except Exception:
        return default
    return max(lo, min(hi, f))


_LAYOUT_GROUPS = {"body", "hair", "face", "eyes", "iris", "brow", "mouth", "blush", "fx", "static", "original"}


def _sanitize_layout(lay_in: Dict[str, Any], work: Path) -> Dict[str, Any]:
    """v3.2.0 — Studio 가 보낸 layout(레이어 rect·visible·z 등)을 검증해 안전한 값만 통과시킨다."""
    if not isinstance(lay_in, dict):
        raise PresetError("INVALID_VALUE", "layout 형식이 올바르지 않습니다.")
    canvas_in = lay_in.get("canvas") if isinstance(lay_in.get("canvas"), dict) else {}
    try:
        cw = float(canvas_in.get("w", 1024)); ch = float(canvas_in.get("h", 1024))
    except Exception:
        raise PresetError("INVALID_VALUE", "layout.canvas 크기가 숫자가 아닙니다.")
    if not (16 <= cw <= 8192 and 16 <= ch <= 8192):
        raise PresetError("INVALID_VALUE", "layout.canvas 크기 범위를 벗어났습니다.")
    layers_in = lay_in.get("layers")
    if not isinstance(layers_in, list) or len(layers_in) > 200:
        raise PresetError("INVALID_VALUE", "layout.layers 는 200개 이하의 목록이어야 합니다.")
    parts_root = work / "appearance" / "parts"
    clean_layers: List[Dict[str, Any]] = []
    seen_ids = set()
    for item in layers_in:
        if not isinstance(item, dict):
            continue
        lid = re.sub(r"[^a-zA-Z0-9_.-]", "_", str(item.get("id") or "").strip())[:64]
        if not lid or lid in seen_ids:
            raise PresetError("INVALID_VALUE", f"layout 레이어 id 가 비었거나 중복입니다: {item.get('id')!r}")
        seen_ids.add(lid)
        rect_in = item.get("rect") if isinstance(item.get("rect"), dict) else {}
        try:
            x = _clamp_float(rect_in.get("x"), -8192.0, 8192.0, 0.0)
            y = _clamp_float(rect_in.get("y"), -8192.0, 8192.0, 0.0)
            w = _clamp_float(rect_in.get("w"), 1.0, 8192.0, 100.0)
            h = _clamp_float(rect_in.get("h"), 1.0, 8192.0, 100.0)
            z = _clamp_float(item.get("z"), -1000.0, 1000.0, 0.0)
        except Exception:
            raise PresetError("INVALID_VALUE", f"layout 레이어 {lid} 의 rect/z 가 숫자가 아닙니다.")
        row: Dict[str, Any] = {
            "id": lid,
            "rect": {"x": round(x, 2), "y": round(y, 2), "w": round(w, 2), "h": round(h, 2)},
            "z": round(z, 2),
            "visible": bool(item.get("visible", True)),
            "group": str(item.get("group") or "static") if str(item.get("group") or "static") in _LAYOUT_GROUPS else "static",
            "opacity": round(_clamp_float(item.get("opacity", 1.0), 0.0, 1.0, 1.0), 3),
        }
        file_rel = str(item.get("file") or "").strip()
        if file_rel:
            rel = preset_store.safe_rel_path(file_rel, field="layout.file")
            ok_file = (parts_root / rel).is_file() or (parts_root / "aki-live2d-parts-cut-common" / rel).is_file()
            if not ok_file:
                raise PresetError("MISSING_FILE", f"layout 레이어 파일이 없습니다: {lid} → {rel}")
            row["file"] = rel
        if item.get("sway") is not None:
            row["sway"] = round(_clamp_float(item.get("sway"), -2.0, 2.0, 0.0), 3)
        if item.get("yaw") is not None:
            # v3.2.0: 고개 돌리기(yaw) 패럴랙스 가중치(레이어별 선택 값)
            row["yaw"] = round(_clamp_float(item.get("yaw"), -2.0, 2.0, 0.0), 3)
        origin = item.get("origin_rect")
        if isinstance(origin, dict):
            try:
                row["origin_rect"] = {
                    "x": round(_clamp_float(origin.get("x"), -8192.0, 8192.0, 0.0), 2),
                    "y": round(_clamp_float(origin.get("y"), -8192.0, 8192.0, 0.0), 2),
                    "w": round(_clamp_float(origin.get("w"), 1.0, 8192.0, 100.0), 2),
                    "h": round(_clamp_float(origin.get("h"), 1.0, 8192.0, 100.0), 2),
                }
            except Exception:
                pass
        if item.get("name"):
            row["name"] = str(item["name"])[:60]
        if item.get("locked"):
            row["locked"] = True
        ck = str(item.get("checklist_key") or "").strip()
        if ck:
            row["checklist_key"] = ck[:32]
        clean_layers.append(row)
    fit_in = lay_in.get("fit") if isinstance(lay_in.get("fit"), dict) else {}
    pivot_in = lay_in.get("pivot") if isinstance(lay_in.get("pivot"), dict) else {}
    out: Dict[str, Any] = {
        "version": 1,
        "coordinate_space": str(lay_in.get("coordinate_space") or "canvas")[:16],
        "canvas": {"w": round(cw, 2), "h": round(ch, 2)},
        "fit": {
            "scale": round(_clamp_float(fit_in.get("scale", 1.0), 0.05, 12.0, 1.0), 4),
            "offset_x": round(_clamp_float(fit_in.get("offset_x", 0.0), -8192.0, 8192.0, 0.0), 2),
            "offset_y": round(_clamp_float(fit_in.get("offset_y", 0.0), -8192.0, 8192.0, 0.0), 2),
        },
        "pivot": {
            "x": round(_clamp_float(pivot_in.get("x", cw / 2), -8192.0, 8192.0, cw / 2), 2),
            "y": round(_clamp_float(pivot_in.get("y", ch * 0.62), -8192.0, 8192.0, ch * 0.62), 2),
        },
        "layers": clean_layers,
    }
    if lay_in.get("source"):
        out["source"] = str(lay_in["source"])[:160]
    return out


def _apply_edits_to_work(preset_id: str, edits: Dict[str, Any]) -> None:
    """Studio 지능·외형 편집 payload 를 작업 사본 JSON 에 안전 병합한다(원시 키 저장 금지)."""
    work = _work_root() / preset_id
    manifest_path = work / "preset.json"
    manifest = _read_json(manifest_path, {})
    if not isinstance(manifest, dict):
        raise PresetError("CORRUPT_JSON", "작업 사본 preset.json 이 손상되었습니다.")
    if "name" in edits and str(edits.get("name") or "").strip():
        manifest["name"] = str(edits["name"]).strip()[:80]
    if "description" in edits:
        manifest["description"] = str(edits.get("description") or "").strip()[:300]
    if "wake_phrases" in edits:
        manifest["wake_phrases"] = preset_store._normalize_wake_phrases(edits.get("wake_phrases"), manifest.get("name") or preset_id)
    if "tags" in edits:
        tags_raw = edits.get("tags")
        if isinstance(tags_raw, str):
            tags_raw = [t.strip() for t in tags_raw.split(",")]
        manifest["tags"] = [str(t).strip()[:24] for t in (tags_raw or []) if str(t).strip()][:12]
    if "knowledge_docs" in edits and isinstance(edits.get("knowledge_docs"), list):
        docs = []
        for idx, item in enumerate(edits["knowledge_docs"][:20]):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or f"문서_{idx + 1}").strip()[:120]
            content = str(item.get("content") or "").strip()[:20000]
            if not title and not content:
                continue
            docs.append({"id": str(item.get("id") or f"doc_{idx + 1}"), "title": title, "content": content})
        manifest["knowledge_docs"] = docs
    preset_store.assert_no_secrets(edits, "edits")

    # appearance (rigging.json + appearance.json)
    if isinstance(edits.get("appearance"), dict):
        rig_path = work / "appearance" / "rigging.json"
        rig = _read_json(rig_path, {})
        if not isinstance(rig, dict):
            rig = {}
        app_edit = edits["appearance"]
        numeric = {
            "eyeSize": (0.7, 1.35), "mouthSize": (0.7, 1.4), "headTilt": (-12.0, 12.0),
            "headTurn": (-20.0, 20.0), "headTurnRange": (5.0, 45.0),
            "breathAmount": (0.0, 2.0), "hairSway": (0.0, 2.0), "blinkRate": (1.5, 8.0),
            "eyeMoveX": (-1.0, 1.0), "eyeMoveY": (-1.0, 1.0),
        }
        for key, (lo, hi) in numeric.items():
            if key in app_edit:
                rig[key] = round(_clamp_float(app_edit[key], lo, hi, float(rig.get(key) or 1.0)), 4)
        color_keys = {"hairColor", "hairHighlight", "eyeColor", "skinColor", "outfitColor", "accentColor"}
        for key in color_keys:
            if key in app_edit and re.fullmatch(r"#[0-9a-fA-F]{6}", str(app_edit[key])):
                rig[key] = str(app_edit[key])
        if "renderer_mode" in app_edit and str(app_edit["renderer_mode"]) in {"auto", "cut_parts", "vector"}:
            rig["renderer_mode"] = str(app_edit["renderer_mode"])
        if isinstance(app_edit.get("layout"), dict):
            # v3.2.0: Studio 레이어 편집(rect·visible·z·opacity·checklist_key) 저장 — 검증 후 rigging.json 에 기록
            rig["layout"] = _sanitize_layout(app_edit["layout"], work)
            # v3.2.0: 사용자가 직접 편집한 layout 은 시드 업그레이드(ensure_aki_layout)로 덮지 않는다.
            rig["layout_version"] = max(int(rig.get("layout_version") or 1), 2)
            rig["layout_user_edited"] = True
        if isinstance(app_edit.get("cut_parts_mapping"), dict):
            mapping = dict(rig.get("cut_parts_mapping") or {})
            for slot, rel in app_edit["cut_parts_mapping"].items():
                slot_key = _slot_from_name(str(slot))
                rel_norm = preset_store.safe_rel_path(str(rel), field="cut_parts_mapping")
                candidate = work / "appearance" / "parts" / rel_norm
                # 중첩 파츠 루트(aki-live2d-parts-cut-common) 상대 경로도 허용
                if not candidate.is_file():
                    nested = work / "appearance" / "parts" / "aki-live2d-parts-cut-common" / rel_norm
                    if not nested.is_file():
                        raise PresetError("MISSING_FILE", f"파츠 파일이 없습니다: {slot_key} → {rel_norm}")
                mapping[slot_key] = rel_norm
            rig["cut_parts_mapping"] = mapping
        _atomic_json(rig_path, rig)
        spec_path = work / "appearance" / "appearance.json"
        spec = _read_json(spec_path, {})
        if isinstance(spec, dict):
            spec.setdefault("schema_version", preset_store.SCHEMA_VERSION)
            defaults = dict(spec.get("defaults") or {})
            for key in numeric:
                if key in rig:
                    defaults[key] = rig[key]
            spec["defaults"] = defaults
            spec["blink"] = {"interval_sec": float(rig.get("blinkRate") or 3.8), "duration_sec": 0.22}
            spec["parts_mapping"] = dict(rig.get("cut_parts_mapping") or {})
            _atomic_json(spec_path, spec)

    # character
    if isinstance(edits.get("character"), dict):
        cpath = work / "brain" / "character.json"
        char = _read_json(cpath, {})
        if not isinstance(char, dict):
            char = {}
        cin = edits["character"]
        for key, limit in (("display_name", 60), ("speech_style", 200), ("persona_prompt", 3000), ("safety_rules", 1000), ("role", 200)):
            if key in cin:
                char[key] = str(cin.get(key) or "").strip()[:limit]
        if "forbidden" in cin:
            f = cin["forbidden"]
            if isinstance(f, str):
                f = [s.strip() for s in f.split(",")]
            char["forbidden"] = [str(s).strip()[:60] for s in (f or []) if str(s).strip()][:50]
        _atomic_json(cpath, char)

    # brain
    if isinstance(edits.get("brain"), dict):
        bpath = work / "brain" / "brain.json"
        brain = _read_json(bpath, {})
        if not isinstance(brain, dict):
            brain = {}
        bin_ = edits["brain"]
        if "provider" in bin_:
            prov = str(bin_.get("provider") or "ollama").strip().lower()
            if prov not in {"ollama", "hybrid", "api", "offline"}:
                raise PresetError("INVALID_VALUE", f"지원하지 않는 두뇌 방식입니다: {prov!r}")
            brain["provider"] = prov
        for key, limit in (("ollama_url", 200), ("model", 100), ("api_base_url", 300), ("api_model", 100)):
            if key in bin_:
                val = str(bin_.get(key) or "").strip()[:limit]
                if key.endswith("_url"):
                    if not (val.startswith("http://") or val.startswith("https://")) or any(t in val for t in ("\n", "\r", " ")):
                        raise PresetError("INVALID_VALUE", f"{key} 는 http(s) 주소여야 합니다.")
                brain[key] = val
        if "api_key_env" in bin_:
            env_name = str(bin_.get("api_key_env") or "VTUBER_API_KEY").strip() or "VTUBER_API_KEY"
            if not ENV_NAME_RE.fullmatch(env_name):
                raise PresetError("INVALID_VALUE", f"유효하지 않은 환경 변수명(api_key_env)입니다: {env_name!r}")
            brain["api_key_env"] = env_name
        if "daily_call_limit" in bin_:
            brain["daily_call_limit"] = int(max(1, min(10000, _clamp_float(bin_.get("daily_call_limit"), 1, 10000, 50))))
        if "daily_cost_limit_usd" in bin_:
            brain["daily_cost_limit_usd"] = round(_clamp_float(bin_.get("daily_cost_limit_usd"), 0.01, 100.0, 0.5), 4)
        if "min_interval_sec" in bin_:
            brain["min_interval_sec"] = round(_clamp_float(bin_.get("min_interval_sec"), 0.0, 60.0, 2.0), 3)
        if "temperature" in bin_:
            brain["temperature"] = round(_clamp_float(bin_.get("temperature"), 0.0, 2.0, 0.7), 3)
        brain["api_key"] = ""  # 원시 키는 프리셋에 절대 저장하지 않는다
        _atomic_json(bpath, brain)

    # voice
    if isinstance(edits.get("voice"), dict):
        vpath = work / "voice" / "voice.json"
        voice = _read_json(vpath, {})
        if not isinstance(voice, dict):
            voice = {}
        vin = edits["voice"]
        if "provider" in vin:
            prov = str(vin.get("provider") or "edge_tts").strip().lower()
            if prov not in {"edge_tts", "browser", "melotts", "gptsovits", "silent"}:
                raise PresetError("INVALID_VALUE", f"지원하지 않는 TTS 엔진입니다: {prov!r}")
            voice["provider"] = prov
        for key, limit in (("model", 100), ("local_endpoint", 200), ("ref_audio_path", 300), ("text_lang", 8), ("prompt_text", 400), ("prompt_lang", 8)):
            if key in vin:
                val = str(vin.get(key) or "").strip()[:limit]
                if key == "local_endpoint" and val and not (val.startswith("http://") or val.startswith("https://")):
                    raise PresetError("INVALID_VALUE", "로컬 TTS 주소는 http(s)여야 합니다.")
                voice[key] = val
        if "rate" in vin:
            voice["rate"] = round(_clamp_float(vin.get("rate"), 0.5, 2.0, 1.05), 3)
        if "pitch" in vin:
            voice["pitch"] = round(_clamp_float(vin.get("pitch"), 0.5, 2.0, 1.1), 3)
        _atomic_json(vpath, voice)

    # memory
    if isinstance(edits.get("memory"), dict):
        mpath = work / "memory" / "memory.json"
        mem = _read_json(mpath, {"summary": "", "user_notes": [], "history": []})
        if not isinstance(mem, dict):
            mem = {"summary": "", "user_notes": [], "history": []}
        min_ = edits["memory"]
        if "summary" in min_:
            mem["summary"] = str(min_.get("summary") or "").strip()[:4000]
        if isinstance(min_.get("user_notes"), list):
            mem["user_notes"] = [str(n).strip()[:300] for n in min_["user_notes"] if str(n).strip()][:50]
        if min_.get("clear_history"):
            mem["history"] = []
        mem.setdefault("schema_version", preset_store.SCHEMA_VERSION)
        _atomic_json(mpath, mem)

    preset_store.assert_no_secrets(manifest, "preset.json")
    _atomic_json(manifest_path, manifest)


@router.post("/api/studio/presets/save")
async def api_studio_save(payload: Dict[str, Any]):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(payload.get("preset_id") or "")
        if not preset_store.work_copy_exists(pid):
            preset_store.open_work_copy(pid)
        edits = payload.get("edits") if isinstance(payload.get("edits"), dict) else {}
        if edits:
            _apply_edits_to_work(pid, edits)
        # 썸네일 갱신(실패해도 저장은 계속)
        try:
            preset_store.refresh_thumbnail(pid)
        except Exception:
            pass
        res = preset_store.save_work_copy(pid)
        cards = presets_root_cards = _list_cards()
        card = next((c for c in cards if c.get("id") == pid), None)
        logger.info("Studio 프리셋 저장 완료 id=%s files=%s", pid, res.get("files_count"))
        return {"ok": True, **res, "card": card, "dirty": False, "presets": presets_root_cards}
    except PresetError as exc:
        return _preset_error(exc)


@router.post("/api/studio/presets/discard")
async def api_studio_discard(payload: Dict[str, Any]):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(payload.get("preset_id") or "")
        preset_store.discard_work_copy(pid)
        return {"ok": True, "preset_id": pid, "presets": _list_cards()}
    except PresetError as exc:
        return _preset_error(exc)


@router.post("/api/studio/presets/delete")
async def api_studio_delete(payload: Dict[str, Any]):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(payload.get("preset_id") or "")
        res = preset_store.delete_preset(pid)
        if _ACTIVE_PRESET["id"] == pid:
            _ACTIVE_PRESET["id"] = ""
        return {"ok": True, **res, "presets": _list_cards()}
    except PresetError as exc:
        return _preset_error(exc)


@router.post("/api/studio/settings/presets-dir")
async def api_studio_set_presets_dir(payload: Dict[str, Any]):
    try:
        res = preset_store.set_presets_dir(str(payload.get("path") or ""))
        ensure_studio_env()
        # 새 폴더에 기본 프리셋(aki)이 없으면 안전 시드
        try:
            if not _presets_root().exists() or not any(_presets_root().glob("*/preset.json")):
                preset_store.seed_default_preset()
        except PresetError:
            pass
        return {**res, "presets_dir_source": preset_store.presets_dir_source(), "presets": _list_cards()}
    except PresetError as exc:
        return _preset_error(exc)


@router.get("/preset-assets/{preset_id}/{asset_path:path}")
async def serve_preset_asset(preset_id: str, asset_path: str):
    """Studio 작업 사본(또는 저장본)의 appearance/ 자산 + thumbnail.png 만 정적 서빙한다."""
    try:
        pid = preset_store.validate_preset_id(preset_id)
        rel = preset_store.safe_rel_path(asset_path, field="asset_path")
    except PresetError as exc:
        raise HTTPException(status_code=403, detail=exc.message)
    if any(part.startswith(".") for part in Path(rel).parts):
        raise HTTPException(status_code=403, detail="숨김 파일에는 접근할 수 없습니다.")
    if rel == "thumbnail.png":
        pass
    elif not (rel.startswith("appearance/") and Path(rel).suffix.lower() in preset_store.ALLOWED_ASSET_EXTS):
        raise HTTPException(status_code=403, detail="appearance 폴더의 허용된 자산만 접근할 수 있습니다.")
    wr = _work_root()
    base = (wr / pid) if preset_store.work_copy_exists(pid) else (_presets_root() / pid)
    try:
        target = preset_store.resolve_inside(base, rel, field="asset_path")
    except PresetError as exc:
        raise HTTPException(status_code=403, detail=exc.message)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="자산 파일을 찾을 수 없습니다.")
    return FileResponse(str(target), headers={"Cache-Control": "no-store, max-age=0"})


# ---------------------------------------------------------------------------
# 그리기 워크벤치(paint.html/paint.js) 문서 · 반영 API
# ---------------------------------------------------------------------------


class PaintLayerModel(BaseModel):
    id: str = ""
    name: str = "레이어"
    visible: bool = True
    opacity: float = 1.0
    blend: str = "normal"
    alphaLock: bool = False
    clipping: bool = False
    png_base64: str = ""


class PaintSaveRequest(BaseModel):
    preset: str
    slot: str
    layers: List[PaintLayerModel] = []
    composite_png_base64: str = ""
    apply: bool = True


def _sanitize_layer_id(raw: str, index: int) -> str:
    lid = re.sub(r"[^a-z0-9_-]", "", str(raw or "").lower())[:24]
    return lid or f"layer{index + 1}"


def _image_size_from_file(path: Path) -> Optional[tuple[int, int]]:
    try:
        from PIL import Image

        with Image.open(path) as im:
            w, h = im.size
        if 1 <= w <= PAINT_MAX_CANVAS_SIDE and 1 <= h <= PAINT_MAX_CANVAS_SIDE:
            return int(w), int(h)
    except Exception:
        return None
    return None


def _slot_asset_url(preset_id: str, slot: str, work_dir: Path) -> tuple[str, Optional[Path]]:
    """현재 rigging 매핑 기준 슬롯 PNG 의 URL 과 실제 파일 경로(중첩 파츠 루트 포함)."""
    rig = _read_json(work_dir / "appearance" / "rigging.json", {})
    mapping = rig.get("cut_parts_mapping") if isinstance(rig, dict) and isinstance(rig.get("cut_parts_mapping"), dict) else {}
    rel = mapping.get(slot)
    if not isinstance(rel, str) or not rel.strip():
        return "", None
    parts_dir = work_dir / "appearance" / "parts"
    cand = parts_dir / rel
    if not cand.is_file():
        for nested in preset_store.NESTED_CUT_ROOT_NAMES:
            alt = parts_dir / nested / rel
            if alt.is_file():
                cand = alt
                break
    if not cand.is_file():
        return "", None
    try:
        inside = cand.resolve().relative_to(work_dir.resolve()).as_posix()
    except ValueError:
        return "", None
    return f"/preset-assets/{preset_id}/{inside}", cand


@router.get("/api/studio/paint/doc")
async def api_paint_doc(preset: str = "aki", slot: str = "head_base"):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(preset)
        root = _presets_root()
        if not (root / pid / "preset.json").is_file():
            if pid == preset_store.DEFAULT_PRESET_ID:
                preset_store.seed_default_preset()
            else:
                raise PresetError("NOT_FOUND", f"프리셋을 찾을 수 없습니다: {pid}")
        if not preset_store.work_copy_exists(pid):
            preset_store.open_work_copy(pid)
        with _STATE_LOCK:
            _ACTIVE_PRESET["id"] = pid
        work_dir = _work_root() / pid
        slot_key = _slot_from_name(slot)
        rig = _read_json(work_dir / "appearance" / "rigging.json", {})
        mapping = rig.get("cut_parts_mapping") if isinstance(rig, dict) and isinstance(rig.get("cut_parts_mapping"), dict) else {}
        parts_dir = work_dir / "appearance" / "parts"
        slots_list: List[Dict[str, Any]] = []
        for s in psd_watch.ALL_SLOTS:
            url, fpath = _slot_asset_url(pid, s, work_dir)
            if s in mapping or s in preset_store.CORE_RENDER_SLOTS:
                slots_list.append({"slot": s, "has_part": bool(url), "url": url})
        url, fpath = _slot_asset_url(pid, slot_key, work_dir)
        canvas = {"width": 1024, "height": 1024}
        if fpath is not None:
            size = _image_size_from_file(fpath)
            if size:
                canvas = {"width": size[0], "height": size[1]}
        doc_path = work_dir / "appearance" / "paint" / f"{slot_key}.json"
        layers: List[Dict[str, Any]] = []
        doc_saved = False
        if doc_path.is_file():
            doc = _read_json(doc_path, {})
            saved_layers = doc.get("layers") if isinstance(doc, dict) else None
            if isinstance(saved_layers, list) and saved_layers:
                ok_all = True
                tmp_layers = []
                for idx, lyr in enumerate(saved_layers):
                    if not isinstance(lyr, dict):
                        continue
                    rel_file = str(lyr.get("file") or "")
                    try:
                        p = preset_store.resolve_inside(work_dir, rel_file)
                    except PresetError:
                        ok_all = False
                        break
                    if not p.is_file():
                        ok_all = False
                        break
                    tmp_layers.append({
                        "id": str(lyr.get("id") or f"layer{idx + 1}"),
                        "name": str(lyr.get("name") or f"레이어 {idx + 1}")[:40],
                        "visible": bool(lyr.get("visible", True)),
                        "opacity": float(lyr.get("opacity", 1.0)),
                        "blend": str(lyr.get("blend") or "normal"),
                        "alphaLock": bool(lyr.get("alphaLock", False)),
                        "clipping": bool(lyr.get("clipping", False)),
                        "url": f"/preset-assets/{pid}/{rel_file}",
                    })
                if ok_all and tmp_layers:
                    layers = tmp_layers
                    doc_saved = True
                    if isinstance(doc.get("canvas"), dict):
                        try:
                            cw = int(doc["canvas"].get("width") or canvas["width"])
                            ch = int(doc["canvas"].get("height") or canvas["height"])
                            if 1 <= cw <= PAINT_MAX_CANVAS_SIDE and 1 <= ch <= PAINT_MAX_CANVAS_SIDE:
                                canvas = {"width": cw, "height": ch}
                        except Exception:
                            pass
        if not layers:
            layers = [{
                "id": "base",
                "name": f"원본 파츠 ({slot_key})",
                "visible": True,
                "opacity": 1.0,
                "blend": "normal",
                "alphaLock": False,
                "clipping": False,
                "url": url,
            }]
        return {
            "ok": True,
            "preset": pid,
            "slot": slot_key,
            "canvas": canvas,
            "layers": layers,
            "doc_saved": doc_saved,
            "slots": slots_list,
            "part_url": url,
            "saved_at": str(_read_json(work_dir / "preset.json", {}).get("updated_at") or ""),
        }
    except PresetError as exc:
        return _preset_error(exc)
    except HTTPException:
        raise


@router.post("/api/studio/paint/apply")
@router.post("/api/studio/paint/save")
async def api_paint_save(req: PaintSaveRequest):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(req.preset)
        if not preset_store.work_copy_exists(pid):
            raise PresetError("NOT_OPEN", f"'{pid}' 프리셋 작업 사본이 열려 있지 않습니다.")
        work_dir = _work_root() / pid
        slot_key = _slot_from_name(req.slot)
        if len(req.layers) > PAINT_MAX_LAYERS:
            raise PresetError("TOO_MANY_LAYERS", f"레이어는 최대 {PAINT_MAX_LAYERS}개까지 저장할 수 있습니다.")
        blend_map = {"normal": "normal", "multiply": "multiply", "screen": "screen", "overlay": "overlay", "add": "add", "darken": "darken", "lighten": "lighten", "soft_light": "soft_light"}
        import base64

        # 1단계: 모든 PNG 를 먼저 검증·디코드한다(실패 시 작업 사본에 빈 폴더/반쪽 파일을 남기지 않음).
        prepared: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, lyr in enumerate(req.layers):
            lid = _sanitize_layer_id(lyr.id, idx)
            while lid in seen_ids:
                lid = f"{lid}_{idx}"
            seen_ids.add(lid)
            if not lyr.png_base64:
                raise PresetError("INVALID_IMAGE", f"레이어 '{lyr.name}' PNG 데이터가 비어 있습니다.")
            raw = decode_png_base64(lyr.png_base64)
            if not raw:
                raise PresetError("INVALID_IMAGE", f"레이어 '{lyr.name}' PNG 데이터가 비어 있습니다.")
            blend = blend_map.get(str(lyr.blend or "normal").strip().lower(), "normal")
            prepared.append({
                "id": lid,
                "name": str(lyr.name or f"레이어 {idx + 1}").strip()[:40],
                "visible": bool(lyr.visible),
                "opacity": round(max(0.0, min(1.0, float(lyr.opacity))), 3),
                "blend": blend,
                "alphaLock": bool(lyr.alphaLock),
                "clipping": bool(lyr.clipping),
                "file": f"appearance/paint/{slot_key}/{lid}.png",
                "raw": raw,
            })
        comp_raw = b""
        if req.composite_png_base64:
            comp_raw = decode_png_base64(req.composite_png_base64)
        elif req.apply:
            raise PresetError("MISSING_COMPOSITE", "Studio에 반영하려면 합성 PNG(composite_png_base64)가 필요합니다.")

        # 2단계: 검증을 통과한 경우에만 기록
        paint_dir = work_dir / "appearance" / "paint" / slot_key
        paint_dir.mkdir(parents=True, exist_ok=True)
        saved_layers: List[Dict[str, Any]] = []
        for item in prepared:
            target = preset_store.resolve_inside(work_dir, item["file"])
            tmp = target.parent / f".{target.name}.{uuid.uuid4().hex[:6]}.tmp"
            tmp.write_bytes(item.pop("raw"))
            os.replace(str(tmp), str(target))
            saved_layers.append(item)
        # 캔버스 크기(합성 PNG 또는 첫 레이어 기준)
        canvas = {"width": 1024, "height": 1024}
        doc_canvas = canvas
        if comp_raw:
            try:
                from PIL import Image
                import io

                with Image.open(io.BytesIO(comp_raw)) as im:
                    canvas = {"width": int(im.size[0]), "height": int(im.size[1])}
            except Exception:
                pass
            doc_canvas = canvas
            if req.apply:
                rel_part = f"painted/{slot_key}.png"
                part_path = work_dir / "appearance" / "parts" / "painted" / f"{slot_key}.png"
                part_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = part_path.parent / f".{part_path.name}.{uuid.uuid4().hex[:6]}.tmp"
                tmp.write_bytes(comp_raw)
                os.replace(str(tmp), str(part_path))
                rig_path = work_dir / "appearance" / "rigging.json"
                rig = _read_json(rig_path, {})
                if not isinstance(rig, dict):
                    rig = {}
                mapping = dict(rig.get("cut_parts_mapping") or {})
                mapping[slot_key] = rel_part
                rig["cut_parts_mapping"] = mapping
                _atomic_json(rig_path, rig)
                spec_path = work_dir / "appearance" / "appearance.json"
                spec = _read_json(spec_path, {})
                if isinstance(spec, dict):
                    spec["parts_mapping"] = dict(mapping)
                    _atomic_json(spec_path, spec)
        doc = {
            "schema_version": 1,
            "preset_id": pid,
            "slot": slot_key,
            "canvas": doc_canvas,
            "updated_at": _now_iso(),
            "layers": saved_layers,
        }
        _atomic_json(work_dir / "appearance" / "paint" / f"{slot_key}.json", doc)
        pack = None
        if req.apply:
            _broadcast_pack(pid)
            pack = _pack_for_studio(pid)
        logger.info("그리기 워크벤치 저장 preset=%s slot=%s layers=%d apply=%s", pid, slot_key, len(saved_layers), req.apply)
        return {
            "ok": True,
            "preset": pid,
            "slot": slot_key,
            "applied": bool(req.apply),
            "layer_count": len(saved_layers),
            "doc": f"appearance/paint/{slot_key}.json",
            "dirty": preset_store.is_work_dirty(pid),
            "saved_at": doc["updated_at"],
            "pack": pack,
        }
    except PresetError as exc:
        return _preset_error(exc)
    except HTTPException:
        raise
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "code": "INVALID_INPUT", "message": str(exc)})


# ---------------------------------------------------------------------------
# 외부 그림툴 PSD 자동 감시 리로드 API
# ---------------------------------------------------------------------------


def _on_psd_event(event: Dict[str, Any]) -> None:
    pid = str(event.get("preset_id") or "")
    if pid:
        logger.info(
            "PSD 자동 감시 반영 preset=%s slots=%s unmapped=%d",
            pid, event.get("applied_slots"), len(event.get("unmapped_layers") or []),
        )
        _broadcast_pack(pid, extra={"psd_reloaded": True, "psd_event": event})


def _get_watcher(preset_id: str) -> psd_watch.PsdWatcher:
    with _STATE_LOCK:
        w = _WATCHERS.get(preset_id)
        if w is None:
            w = psd_watch.PsdWatcher(
                preset_id,
                presets_dir=None,
                on_change=_on_psd_event,
            )
            # 작업 사본 루트를 presets_dir 로 넘겨 apply_psd_to_preset 이 작업 사본에 반영하게 한다
            w.presets_dir = _work_root()
            _WATCHERS[preset_id] = w
        else:
            w.presets_dir = _work_root()
        return w


def _default_psd_path(preset_id: str) -> Path:
    return _work_root() / preset_id / "appearance" / f"{preset_id}.psd"


@router.get("/api/studio/psd/status")
async def api_psd_status(preset: str = "aki"):
    try:
        pid = preset_store.validate_preset_id(preset)
    except PresetError as exc:
        return _preset_error(exc)
    watcher = _get_watcher(pid)
    st = watcher.status()
    default_path = _default_psd_path(pid)
    return {
        "ok": True,
        **st,
        "default_path": str(st.get("path") or default_path),
        "editors": psd_watch.detect_external_editors(),
    }


@router.post("/api/studio/psd/watch")
async def api_psd_set_watch(payload: Dict[str, Any]):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(payload.get("preset_id") or "")
        if not preset_store.work_copy_exists(pid):
            preset_store.open_work_copy(pid)
        raw = str(payload.get("path") or "").strip()
        if not raw or "\x00" in raw:
            raise PresetError("INVALID_PATH", "감시할 PSD 파일 경로를 입력해 주세요.")
        p = Path(raw).expanduser()
        if p.suffix.lower() != ".psd":
            raise PresetError("INVALID_PATH", "PSD(.psd) 파일만 감시할 수 있습니다.")
        watcher = _get_watcher(pid)
        watcher.set_path(p)
        auto = bool(payload.get("auto", True))
        if auto:
            if not p.is_file():
                raise PresetError("NOT_FOUND", f"PSD 파일이 아직 없습니다: {p.name}")
            watcher.start()
        return {"ok": True, "status": watcher.status(), "editors": psd_watch.detect_external_editors()}
    except PresetError as exc:
        return _preset_error(exc)
    except psd_watch.PsdError as exc:
        return JSONResponse(status_code=400, content=exc.to_dict())


@router.post("/api/studio/psd/stop")
async def api_psd_stop(payload: Dict[str, Any]):
    try:
        pid = preset_store.validate_preset_id(payload.get("preset_id") or "")
    except PresetError as exc:
        return _preset_error(exc)
    watcher = _get_watcher(pid)
    return {"ok": True, "status": watcher.stop()}


@router.post("/api/studio/psd/reload")
async def api_psd_reload(payload: Dict[str, Any]):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(payload.get("preset_id") or "")
        if not preset_store.work_copy_exists(pid):
            preset_store.open_work_copy(pid)
        watcher = _get_watcher(pid)
        if watcher.watch_path is None or not Path(watcher.watch_path).is_file():
            raw = str(payload.get("path") or "").strip()
            if raw:
                watcher.set_path(raw)
            else:
                default_path = _default_psd_path(pid)
                if default_path.is_file():
                    watcher.set_path(default_path)
        if watcher.watch_path is None or not Path(watcher.watch_path).is_file():
            raise psd_watch.PsdError("NOT_FOUND", "감시 중인 PSD 파일이 없습니다. 먼저 PSD 경로를 지정해 주세요.")
        res = watcher.reload_now()
        return {"ok": True, **res, "status": watcher.status(), "pack": _pack_for_studio(pid)}
    except PresetError as exc:
        return _preset_error(exc)
    except psd_watch.PsdError as exc:
        return JSONResponse(status_code=400, content=exc.to_dict())


@router.post("/api/studio/psd/open-external")
async def api_psd_open_external(payload: Dict[str, Any]):
    ensure_studio_env()
    try:
        pid = preset_store.validate_preset_id(payload.get("preset_id") or "aki")
        raw = str(payload.get("path") or "").strip()
        if raw:
            p = Path(raw).expanduser()
        else:
            watcher = _get_watcher(pid)
            p = Path(watcher.watch_path) if watcher.watch_path else _default_psd_path(pid)
        res = psd_watch.open_in_external_editor(str(payload.get("app") or "krita"), p)
        return res
    except PresetError as exc:
        return _preset_error(exc)


@router.get("/api/studio/editors")
async def api_editors():
    return {"ok": True, "editors": psd_watch.detect_external_editors()}


@router.get("/api/studio/version")
async def api_studio_version():
    return {"ok": True, "version": APP_VERSION, "product": app_product()}
