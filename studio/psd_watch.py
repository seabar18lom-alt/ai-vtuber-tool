"""외부 그림툴(Krita / Clip Studio Paint) PSD 자동 감시 리로드 + 순수 Python PSD 레이어 추출기 (v3.0.1).

- 지정한 PSD 파일의 (mtime, size) → 안정화(연속 동일 폴링) → SHA-256 변화를 감지한다.
  (`~$*.psd`, `*.psd~`, `*.tmp`, `*.part`, `.lock` 같은 임시/잠금 파일은 무시)
- 변경이 확인되면 PSD 레이어를 읽어 레이어 이름(또는 그룹 이름)을 파츠 슬롯에 매핑하고
  `<preset>/appearance/parts/psd/<slot>.png` 로 원자 저장 + `rigging.json` 의 cut_parts_mapping 을 갱신한다.
  → Studio 가 WebSocket `pack_updated` 이벤트를 브로드캐스트해 뷰포트가 즉시 새 파츠로 리로드된다.
- 읽기 실패·불완전 PSD(저장 중)라면 마지막 정상본을 유지하고 상태에 오류만 기록한다.
- Krita / Clip Studio Paint 실행은 설치 경로가 감지될 때만 허용하고, 없으면 설치 안내를 반환한다.
- 외부 의존물: Pillow(이미 요구사항에 고정)만 사용. PSD 파싱은 표준 PSD(v1, 8/16bit RGB·Grayscale, RAW/RLE/ZIP)
  레이어 레코드만 직접 읽는다(psd-tools 같은 무거운 의존성 없음).
"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from runtime.paths import resolve_app_dir, subprocess_no_window_kwargs

# 아키 컷 세트 41개 슬롯 (pipeline.auto_parts 와 동일 이름)
ALL_SLOTS: Tuple[str, ...] = (
    "head_base", "nose", "eyes_open", "iris", "eyes_half", "eyes_closed", "eyes_wide", "eyes_smile",
    "brow_neutral", "brow_angry", "brow_sad", "brow_calm",
    "mouth_X", "mouth_A", "mouth_I", "mouth_U", "mouth_E", "mouth_O",
    "mouth_happy", "mouth_surprised", "mouth_sad", "mouth_angry",
    "cheek_L", "cheek_C", "cheek_R", "blush", "blush_shy", "tear_line", "tear", "sweat",
    "sparkle", "sparkle_big", "sparkle_silver", "sparkle_cross", "anger_mark",
    "hair_side_L", "hair_front", "hair_side_R", "hair_top", "hair_back", "hair_ornament",
)
_SLOT_LOOKUP = {s.lower(): s for s in ALL_SLOTS}
_SLOT_ALIASES = {
    "eye_open": "eyes_open", "eyesopen": "eyes_open", "eyeopen": "eyes_open",
    "eye_closed": "eyes_closed", "eyesclosed": "eyes_closed", "eyeclosed": "eyes_closed",
    "eye_half": "eyes_half", "eye_wide": "eyes_wide", "eye_smile": "eyes_smile",
    "face_base": "head_base", "headbase": "head_base", "face": "head_base", "head": "head_base",
    "mouth_closed": "mouth_X", "mouthx": "mouth_X", "mouth_default": "mouth_X",
    "mouth_a": "mouth_A", "mouth_i": "mouth_I", "mouth_u": "mouth_U", "mouth_e": "mouth_E", "mouth_o": "mouth_O",
    "bangs": "hair_front", "hairfront": "hair_front", "back_hair": "hair_back", "hairback": "hair_back",
    "side_hair_l": "hair_side_L", "side_hair_r": "hair_side_R", "top_hair": "hair_top",
    "ornament": "hair_ornament", "hair_ornament": "hair_ornament",
    "brow_neutral": "brow_neutral", "brow_normal": "brow_neutral", "eyebrows": "brow_neutral",
    "anger": "anger_mark", "angry_mark": "anger_mark", "blush_shy": "blush_shy",
}
_TEMP_PSD_RE = re.compile(r"^(~\$|\.~|~)|(\.tmp|\.part|\.lock|~)$", re.IGNORECASE)
MAX_PSD_BYTES = 400 * 1024 * 1024
MAX_EXTRACT_LAYER_BYTES = 24 * 1024 * 1024


class PsdError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": False, "code": self.code, "message": self.message}


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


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


# ---------------------------------------------------------------------------
# 순수 Python PSD 레이어 파서 (v1, 8/16bit, RAW/RLE/ZIP)
# ---------------------------------------------------------------------------


def _read_pascal_string(buf: bytes, pos: int) -> Tuple[str, int]:
    ln = buf[pos]
    pos += 1
    raw = buf[pos:pos + ln]
    pos += ln
    # 4바이트 경계 맞춤
    pad = (4 - ((ln + 1) % 4)) % 4
    pos += pad
    return raw.decode("latin-1", errors="replace"), pos


def _packbits_decode(data: bytes, expected: int) -> bytes:
    out = bytearray()
    i = 0
    n = len(data)
    while i < n and len(out) < expected:
        h = data[i]
        i += 1
        if h < 128:
            cnt = h + 1
            out.extend(data[i:i + cnt])
            i += cnt
        elif h > 128:
            cnt = 257 - h
            if i < n:
                out.extend(bytes([data[i]]) * cnt)
                i += 1
        # h == 128: no-op
    if len(out) < expected:
        out.extend(b"\x00" * (expected - len(out)))
    return bytes(out[:expected])


def _decode_channel(raw: bytes, width: int, height: int, *, depth: int) -> bytes:
    """채널 평면 데이터(RAW/RLE/ZIP)를 8비트 평면(width*height)으로 변환한다."""
    bytes_per_sample = 2 if depth == 16 else 1
    expected = width * height * bytes_per_sample
    if len(raw) < expected:
        raw = raw + b"\x00" * (expected - len(raw))
    if depth == 16:
        # 상위 바이트만 사용
        return bytes(raw[i] for i in range(0, expected, 2))
    return raw[:expected]


def _decode_zip(data: bytes, width: int, height: int) -> bytes:
    try:
        out = zlib.decompress(data)
    except Exception as exc:
        raise PsdError("CORRUPT_PSD", f"PSD 레이어 ZIP 압축 해제 실패: {exc}") from exc
    return out


def parse_psd_layers(psd_path: Path | str) -> Dict[str, Any]:
    """PSD 파일에서 픽셀 레이어를 읽어 RGBA PNG 바이트로 추출한다.

    반환: {"width", "height", "color_mode", "depth", "layers": [{name, group, bounds, png, width, height, blend, opacity, clipping, visible, is_group}]}
    layers 순서는 파일 저장 순서(아래→위)다.
    """
    path = Path(psd_path)
    if not path.is_file():
        raise PsdError("NOT_FOUND", f"PSD 파일을 찾을 수 없습니다: {path}")
    size = path.stat().st_size
    if size > MAX_PSD_BYTES:
        raise PsdError("TOO_LARGE", f"PSD 파일이 너무 큽니다({size // (1024 * 1024)}MB > {MAX_PSD_BYTES // (1024 * 1024)}MB)")
    try:
        data = path.read_bytes()
    except Exception as exc:
        raise PsdError("READ_ERROR", f"PSD 파일을 읽을 수 없습니다(저장 중일 수 있음): {exc}") from exc
    if len(data) < 26 or data[:4] != b"8BPS":
        raise PsdError("INVALID_PSD", "PSD 시그니처(8BPS)가 없습니다. 일반 PSD 파일이 맞는지 확인해 주세요.")
    version = struct.unpack_from(">H", data, 4)[0]
    if version != 1:
        raise PsdError("UNSUPPORTED_PSD", f"PSD 버전 {version} 은 지원하지 않습니다(PSB v2 미지원).")
    channels, height, width, depth, color_mode = struct.unpack_from(">HIIHH", data, 12)
    if depth not in (8, 16):
        raise PsdError("UNSUPPORTED_PSD", f"{depth}비트 PSD 는 지원하지 않습니다(8/16비트 RGB 지원).")
    if color_mode not in (1, 3):  # Grayscale / RGB
        raise PsdError("UNSUPPORTED_PSD", f"색상 모드 {color_mode} 은 지원하지 않습니다(RGB/그레이스케일 지원).")
    pos = 26
    # Color mode data
    (cm_len,) = struct.unpack_from(">I", data, pos)
    pos += 4 + cm_len
    # Image resources
    (ir_len,) = struct.unpack_from(">I", data, pos)
    pos += 4 + ir_len
    if pos + 4 > len(data):
        raise PsdError("CORRUPT_PSD", "PSD 헤더 이후 데이터가 잘려 있습니다.")
    (lm_len,) = struct.unpack_from(">I", data, pos)
    pos += 4
    lm_end = pos + lm_len
    if lm_len == 0:
        return {"width": width, "height": height, "color_mode": color_mode, "depth": depth, "layers": []}
    if pos + 4 > len(data):
        raise PsdError("CORRUPT_PSD", "레이어 정보가 없습니다.")
    (li_len,) = struct.unpack_from(">I", data, pos)
    pos += 4
    li_end = pos + li_len
    if li_len == 0:
        return {"width": width, "height": height, "color_mode": color_mode, "depth": depth, "layers": []}
    (raw_count,) = struct.unpack_from(">h", data, pos)
    pos += 2
    layer_count = abs(int(raw_count))
    if layer_count <= 0 or layer_count > 2000:
        return {"width": width, "height": height, "color_mode": color_mode, "depth": depth, "layers": []}

    records: List[Dict[str, Any]] = []
    for _idx in range(layer_count):
        if pos + 18 > len(data):
            raise PsdError("CORRUPT_PSD", "PSD 레이어 레코드가 잘려 있습니다.")
        top, left, bottom, right = struct.unpack_from(">iiii", data, pos)
        pos += 16
        (chn,) = struct.unpack_from(">H", data, pos)
        pos += 2
        chan_info = []
        for _c in range(chn):
            cid, clen = struct.unpack_from(">hI", data, pos)
            pos += 6
            chan_info.append((cid, clen))
        sig = data[pos:pos + 4]
        pos += 4
        blend = data[pos:pos + 4].decode("latin-1", errors="replace")
        pos += 4
        opacity, clipping, flags, _filler = struct.unpack_from(">BBBB", data, pos)
        pos += 4
        (extra_len,) = struct.unpack_from(">I", data, pos)
        pos += 4
        extra_end = pos + extra_len
        if pos + 4 <= len(data):
            (mask_len,) = struct.unpack_from(">I", data, pos)
            pos += 4 + mask_len
        if pos + 4 <= len(data):
            (br_len,) = struct.unpack_from(">I", data, pos)
            pos += 4 + br_len
        name, pos = _read_pascal_string(data, pos)
        section_type = 0
        while pos + 12 <= extra_end and data[pos:pos + 4] in (b"8BIM", b"8B64"):
            key = data[pos + 4:pos + 8].decode("latin-1", errors="replace")
            (blk_len,) = struct.unpack_from(">I", data, pos + 8)
            pos += 12
            blk = data[pos:pos + blk_len]
            if key == "luni" and blk_len >= 4:
                (char_count,) = struct.unpack_from(">I", blk, 0)
                try:
                    name = blk[4:4 + char_count * 2].decode("utf-16-be", errors="replace").rstrip("\x00")
                except Exception:
                    pass
            elif key == "lsct" and blk_len >= 4:
                (section_type,) = struct.unpack_from(">I", blk, 0)
            elif key == "lspf" and blk_len >= 4:
                (lock_flags,) = struct.unpack_from(">I", blk, 0)
                flags = flags | (0x80 if (lock_flags & 0x1) else 0)  # 투명 픽셀 잠금
            pos += blk_len
            if blk_len % 2 == 1:
                pos += 1  # even padding
        pos = extra_end
        records.append({
            "name": name,
            "top": top, "left": left, "bottom": bottom, "right": right,
            "channels": chan_info,
            "blend": blend,
            "opacity": opacity,
            "clipping": clipping,
            "flags": flags,
            "section_type": section_type,
            "is_group": section_type in (1, 2),
            "is_group_end": section_type == 3,
        })

    if pos > li_end + 8:
        raise PsdError("CORRUPT_PSD", "PSD 레이어 레코드 파싱 위치가 손상되었습니다.")

    # 채널 이미지 데이터
    layers: List[Dict[str, Any]] = []
    for rec in records:
        is_divider = rec["is_group"] or rec["is_group_end"]
        w = int(rec["right"] - rec["left"])
        h = int(rec["bottom"] - rec["top"])
        channel_bytes: Dict[int, bytes] = {}
        for cid, clen in rec["channels"]:
            if clen < 2:
                continue
            if pos + clen > len(data):
                raise PsdError("CORRUPT_PSD", f"PSD 채널 데이터가 잘려 있습니다(레이어 '{rec['name']}').")
            chunk = data[pos:pos + clen]
            pos += clen
            if is_divider:
                continue
            if w <= 0 or h <= 0:
                continue
            (comp,) = struct.unpack_from(">H", chunk, 0)
            body = chunk[2:]
            try:
                if comp == 0:
                    plane = _decode_channel(body, w, h, depth=depth)
                elif comp == 1:
                    row_lens = struct.unpack_from(f">{h}H", body, 0) if h > 0 else ()
                    p = 2 * h
                    plane_parts = []
                    for rl in row_lens:
                        row_raw = body[p:p + rl]
                        p += rl
                        plane_parts.append(_packbits_decode(row_raw, w * (2 if depth == 16 else 1)))
                    plane_bytes = b"".join(plane_parts)
                    plane = _decode_channel(plane_bytes, w, h, depth=depth)
                elif comp in (2, 3):
                    unzipped = _decode_zip(body, w, h)
                    if comp == 3:
                        # ZIP with prediction: delta 복원 (행 단위)
                        bps = 2 if depth == 16 else 1
                        stride = w * bps
                        out = bytearray(unzipped)
                        for r in range(h):
                            base = r * stride
                            for i in range(bps, stride):
                                out[base + i] = (out[base + i] + out[base + i - bps]) & 0xFF
                        unzipped = bytes(out)
                    plane = _decode_channel(unzipped, w, h, depth=depth)
                else:
                    continue
            except PsdError:
                raise
            except Exception as exc:
                raise PsdError("CORRUPT_PSD", f"PSD 채널 압축 해제 실패(레이어 '{rec['name']}', comp={comp}): {exc}") from exc
            channel_bytes[cid] = plane

        if is_divider:
            layers.append({**rec, "w": 0, "h": 0, "png": b""})
            continue
        if w <= 0 or h <= 0:
            layers.append({**rec, "w": 0, "h": 0, "png": b""})
            continue
        try:
            from PIL import Image  # type: ignore

            px = w * h
            r = channel_bytes.get(0, b"\x00" * px)
            if color_mode == 3:
                g = channel_bytes.get(1, r)
                b = channel_bytes.get(2, r)
            else:
                g = r
                b = r
            a = channel_bytes.get(-1, b"\xff" * px)
            rgba = bytearray(px * 4)
            rgba[0::4] = r
            rgba[1::4] = g
            rgba[2::4] = b
            rgba[3::4] = a
            im = Image.frombytes("RGBA", (w, h), bytes(rgba))
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            png = buf.getvalue()
        except PsdError:
            raise
        except Exception as exc:
            raise PsdError("EXTRACT_FAILED", f"PSD 레이어 '{rec['name']}' PNG 변환 실패: {exc}") from exc
        if len(png) > MAX_EXTRACT_LAYER_BYTES:
            continue
        layers.append({**rec, "w": w, "h": h, "png": png})

    # 그룹 이름 부여: PSD 파일 순서는 아래→위. 위→아래(역순)에서 폴더 헤더(lsct 1/2) → 자식들 → 종료 경계(lsct 3)
    group_stack: List[str] = []
    for rec in reversed(layers):
        if rec.get("is_group"):
            group_stack.append(rec.get("name") or "")
        elif rec.get("is_group_end"):
            if group_stack:
                group_stack.pop()
        else:
            rec["group"] = group_stack[-1] if group_stack else ""
    for rec in layers:
        rec.setdefault("group", "")

    return {"width": width, "height": height, "color_mode": color_mode, "depth": depth, "layers": layers}


# ---------------------------------------------------------------------------
# 레이어 이름 → 파츠 슬롯 매핑
# ---------------------------------------------------------------------------


def _normalize_token(text: str) -> str:
    s = str(text or "").strip().lower()
    s = re.sub(r"^@+", "", s)
    s = re.sub(r"[\s\.\-]+", "_", s)
    s = re.sub(r"[^a-z0-9_가-힣]", "", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s


def map_layer_name_to_slot(name: str, group: str = "") -> str:
    """레이어/그룹 이름을 파츠 슬롯으로 정규화한다. 못 찾으면 빈 문자열."""
    for raw in (name, group):
        tok = _normalize_token(raw)
        if not tok:
            continue
        if tok in _SLOT_LOOKUP:
            return _SLOT_LOOKUP[tok]
        if tok in _SLOT_ALIASES:
            return _SLOT_ALIASES[tok]
        # 접두/접미 태그(예: "part_eyes_open" / "eyes_open_v2")
        for slot_key, slot in sorted(_SLOT_LOOKUP.items(), key=lambda kv: -len(kv[0])):
            if slot_key in tok:
                return slot
        for alias, slot in _SLOT_ALIASES.items():
            if alias in tok:
                return slot
    return ""


def _resolve_preset_dir(preset_id: str, presets_root: Path | str) -> Path:
    from shared.preset_store import resolve_presets_dir, validate_preset_id

    pid = validate_preset_id(preset_id)
    return resolve_presets_dir(presets_root) / pid


def apply_psd_to_preset(
    preset_id: str,
    psd_path: Path | str,
    *,
    presets_dir: Path | str | None = None,
    base_dir: Path | str | None = None,
) -> Dict[str, Any]:
    """PSD 레이어를 추출해 프리셋(작업 사본)의 parts/psd/<slot>.png 로 반영하고 매핑을 갱신한다.

    presets_dir 우선, 없으면 AI_VTUBER_PACKS_ROOT(=Studio 작업 사본 루트) → 그 프리셋 폴더를 사용한다.
    """
    if presets_dir is not None:
        preset_dir = _resolve_preset_dir(preset_id, presets_dir)
    else:
        root = Path(base_dir).resolve() if base_dir else None
        if root is None:
            from runtime.paths import resolve_packs_root

            root = resolve_packs_root()
        from shared.preset_store import validate_preset_id

        preset_dir = root / validate_preset_id(preset_id)
    if not preset_dir.is_dir():
        raise PsdError("PRESET_NOT_FOUND", f"프리셋 작업 폴더를 찾을 수 없습니다: {preset_dir.name}")
    parsed = parse_psd_layers(psd_path)
    appearance_dir = preset_dir / "appearance"
    parts_out = appearance_dir / "parts" / "psd"
    rig_path = appearance_dir / "rigging.json"
    rigging: Dict[str, Any] = {}
    if rig_path.is_file():
        try:
            loaded = json.loads(rig_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                rigging = loaded
        except Exception as exc:
            raise PsdError("CORRUPT_JSON", f"rigging.json 이 손상되어 PSD를 반영할 수 없습니다: {exc}") from exc
    mapping = rigging.get("cut_parts_mapping") if isinstance(rigging.get("cut_parts_mapping"), dict) else {}
    mapping = dict(mapping)

    applied: List[Dict[str, Any]] = []
    unmapped: List[str] = []
    written_files: List[Path] = []
    for layer in parsed["layers"]:
        if layer.get("is_group") or layer.get("is_group_end"):
            continue
        if not layer.get("png"):
            continue
        slot = map_layer_name_to_slot(layer["name"], layer.get("group") or "")
        if not slot:
            unmapped.append(layer["name"])
            continue
        rel = f"psd/{slot}.png"
        target = parts_out / f"{slot}.png"
        _atomic_write_bytes(target, layer["png"])
        written_files.append(target)
        mapping[slot] = rel
        applied.append({"slot": slot, "layer": layer["name"], "group": layer.get("group") or "", "file": rel, "width": layer["w"], "height": layer["h"]})
    if not applied:
        raise PsdError(
            "NO_MAPPED_LAYERS",
            "PSD에서 파츠 슬롯으로 인식된 레이어가 없습니다. 레이어 이름을 eyes_open·mouth_A·hair_front 같은 슬롯 이름으로 바꿔 주세요.",
        )
    rigging["cut_parts_mapping"] = mapping
    _atomic_write_json(rig_path, rigging)
    # appearance.json 의 parts_mapping 도 함께 맞춘다(있으면)
    spec_path = appearance_dir / "appearance.json"
    if spec_path.is_file():
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
            if isinstance(spec, dict):
                spec["parts_mapping"] = dict(mapping)
                _atomic_write_json(spec_path, spec)
        except Exception:
            pass
    return {
        "ok": True,
        "preset_id": str(preset_id).lower(),
        "psd": str(Path(psd_path).resolve()),
        "psd_width": parsed["width"],
        "psd_height": parsed["height"],
        "applied_slots": [a["slot"] for a in applied],
        "applied": applied,
        "unmapped_layers": unmapped,
        "layer_count": len([l for l in parsed["layers"] if not l.get("is_group") and not l.get("is_group_end")]),
        "files_written": len(written_files),
    }


# ---------------------------------------------------------------------------
# PSD 파일 감시자 (mtime/size 안정화 + sha256 변화 감지)
# ---------------------------------------------------------------------------


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class PsdWatcher:
    """지정 PSD 파일 하나를 폴링 감시하고, 저장이 끝나면 파츠를 자동 재추출한다."""

    def __init__(
        self,
        preset_id: str,
        watch_path: Path | str | None = None,
        *,
        presets_dir: Path | str | None = None,
        interval_sec: float = 1.5,
        stable_polls: int = 2,
        on_change: Optional[Callable[[Dict[str, Any]], None]] = None,
        apply_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    ) -> None:
        self.preset_id = str(preset_id or "").strip().lower()
        self.watch_path: Optional[Path] = Path(watch_path).resolve() if watch_path else None
        self.presets_dir = presets_dir
        self.interval_sec = max(0.05, float(interval_sec))
        self.stable_polls = max(1, int(stable_polls))
        self.on_change = on_change
        self._apply_fn = apply_fn or apply_psd_to_preset
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()
        self._last_stat: Optional[Tuple[int, int]] = None
        self._pending_stat: Optional[Tuple[int, int]] = None
        self._pending_count = 0
        self._last_hash = ""
        self._last_event_at = ""
        self._last_result: Dict[str, Any] = {}
        self._last_error = ""
        self._last_error_at = ""
        self._events: List[Dict[str, Any]] = []
        self._auto = False

    # --- 상태 ---
    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "preset_id": self.preset_id,
                "watching": bool(self._thread and self._thread.is_alive() and self._auto),
                "auto": self._auto,
                "path": str(self.watch_path) if self.watch_path else "",
                "exists": bool(self.watch_path and self.watch_path.is_file()),
                "interval_sec": self.interval_sec,
                "stable_polls": self.stable_polls,
                "last_hash": self._last_hash,
                "last_event_at": self._last_event_at,
                "last_error": self._last_error,
                "last_error_at": self._last_error_at,
                "last_result": self._last_result,
                "events": self._events[-20:],
            }

    # --- 설정 ---
    def set_path(self, psd_path: Path | str | None) -> None:
        with self._lock:
            self.watch_path = Path(psd_path).resolve() if psd_path else None
            self._last_stat = None
            self._pending_stat = None
            self._pending_count = 0
            self._last_hash = ""
            self._last_result = {}
            self._last_error = ""
        if self.watch_path is not None and not self._auto:
            # 첫 기준선 설정(이미 파일이 있으면 현재 해시만 기록, 자동 반영은 reload_now 로 명시 실행)
            try:
                if self.watch_path.is_file():
                    st = self.watch_path.stat()
                    self._last_stat = (int(st.st_mtime_ns), int(st.st_size))
                    self._last_hash = file_sha256(self.watch_path)
            except Exception:
                pass

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self.watch_path is None:
                raise PsdError("NO_PATH", "감시할 PSD 파일 경로가 지정되지 않았습니다.")
            self._auto = True
            self._stop_evt.clear()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="psd-watcher", daemon=True)
                self._thread.start()
        return self.status()

    def stop(self) -> Dict[str, Any]:
        self._auto = False
        self._stop_evt.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        with self._lock:
            self._thread = None
        return self.status()

    def _loop(self) -> None:
        while not self._stop_evt.wait(self.interval_sec):
            if not self._auto:
                continue
            try:
                self.poll_once()
            except Exception:
                pass

    # --- 핵심 감지 ---
    def poll_once(self) -> Optional[Dict[str, Any]]:
        """1회 폴링. 새 저장이 안정화되어 반영까지 끝나면 결과 dict 를 반환한다."""
        with self._lock:
            path = self.watch_path
            if path is None:
                return None
            name = path.name
            if _TEMP_PSD_RE.search(name) or name.startswith("~$") or name.startswith("."):
                return None
            if not path.is_file():
                return None
            try:
                st = path.stat()
            except Exception:
                return None
            cur_stat = (int(st.st_mtime_ns), int(st.st_size))
            if cur_stat == self._last_stat:
                self._pending_stat = None
                self._pending_count = 0
                return None
            if cur_stat != self._pending_stat:
                # 저장 중일 수 있으니 같은 상태가 stable_polls 번 연속이어야 확정
                self._pending_stat = cur_stat
                self._pending_count = 1
                if self.stable_polls > 1:
                    return None
            else:
                self._pending_count += 1
                if self._pending_count < self.stable_polls:
                    return None
        # 안정화됨 → 해시 확인 후 반영
        try:
            digest = file_sha256(path)
        except Exception as exc:
            with self._lock:
                self._last_error = f"PSD 파일 읽기 실패(저장 중일 수 있음): {exc.__class__.__name__}"
                self._last_error_at = _now_iso()
            return None
        with self._lock:
            if digest == self._last_hash:
                self._last_stat = cur_stat
                self._pending_stat = None
                self._pending_count = 0
                return None
        try:
            result = self._apply_fn(self.preset_id, path, presets_dir=self.presets_dir)
            event = {
                "type": "psd_reloaded",
                "preset_id": self.preset_id,
                "psd": str(path),
                "sha256": digest,
                "at": _now_iso(),
                **{k: result.get(k) for k in ("applied_slots", "unmapped_layers", "layer_count", "files_written")},
            }
            with self._lock:
                self._last_stat = cur_stat
                self._pending_stat = None
                self._pending_count = 0
                self._last_hash = digest
                self._last_event_at = event["at"]
                self._last_result = event
                self._last_error = ""
                self._events.append(event)
                self._events = self._events[-20:]
            if self.on_change:
                try:
                    self.on_change(event)
                except Exception:
                    pass
            return event
        except PsdError as exc:
            with self._lock:
                self._last_error = f"{exc.code}: {exc.message}"
                self._last_error_at = _now_iso()
            return None
        except Exception as exc:
            with self._lock:
                self._last_error = f"{exc.__class__.__name__}: {exc}"
                self._last_error_at = _now_iso()
            return None

    def reload_now(self) -> Dict[str, Any]:
        """변경 여부와 무관하게 지금 즉시 PSD를 다시 읽어 반영한다."""
        with self._lock:
            path = self.watch_path
            if path is None or not path.is_file():
                raise PsdError("NOT_FOUND", "감시 중인 PSD 파일이 없습니다.")
            self._last_stat = None
            self._last_hash = ""
            self._pending_stat = None
            self._pending_count = 0
        # stable_polls 와 무관하게 즉시 1회 반영
        try:
            digest = file_sha256(path)
            result = self._apply_fn(self.preset_id, path, presets_dir=self.presets_dir)
            event = {
                "type": "psd_reloaded",
                "preset_id": self.preset_id,
                "psd": str(path),
                "sha256": digest,
                "at": _now_iso(),
                "manual": True,
                **{k: result.get(k) for k in ("applied_slots", "unmapped_layers", "layer_count", "files_written")},
            }
            with self._lock:
                st = path.stat()
                self._last_stat = (int(st.st_mtime_ns), int(st.st_size))
                self._last_hash = digest
                self._last_event_at = event["at"]
                self._last_result = event
                self._last_error = ""
                self._events.append(event)
                self._events = self._events[-20:]
            if self.on_change:
                try:
                    self.on_change(event)
                except Exception:
                    pass
            return {"ok": True, **event}
        except PsdError as exc:
            with self._lock:
                self._last_error = f"{exc.code}: {exc.message}"
                self._last_error_at = _now_iso()
            raise


# ---------------------------------------------------------------------------
# 외부 그림툴(Krita / Clip Studio Paint) 감지 · 실행
# ---------------------------------------------------------------------------


def detect_external_editors() -> Dict[str, Any]:
    """설치된 외부 그림툴 경로를 감지한다(없으면 None + 안내). 절대경로를 하드코딩하지 않고 표준 설치 위치만 탐색."""
    result: Dict[str, Any] = {"krita": {"found": False, "path": "", "download_url": "https://krita.org/en/download/"}, "csp": {"found": False, "path": "", "note": ""}}
    krita_cands: List[Path] = []
    csp_cands: List[Path] = []
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        for base in (pf, pf86, local):
            if not base:
                continue
            krita_cands.extend([
                Path(base) / "Krita (x64)" / "bin" / "krita.exe",
                Path(base) / "Krita (x86)" / "bin" / "krita.exe",
                Path(base) / "Programs" / "Krita" / "bin" / "krita.exe",
            ])
            for ver in ("CLIP STUDIO 1.5", "CLIP STUDIO"):
                csp_cands.extend([
                    Path(base) / "CELSYS" / ver / "CLIP STUDIO PAINT" / "CLIPStudioPaint.exe",
                    Path(base) / "CELSYS" / ver / "CLIP STUDIO 1.5" / "CLIP STUDIO PAINT" / "CLIPStudioPaint.exe",
                ])
    elif sys.platform == "darwin":
        krita_cands.append(Path("/Applications/krita.app/Contents/MacOS/krita"))
        csp_cands.append(Path("/Applications/CLIP STUDIO PAINT.app/Contents/MacOS/CLIPStudioPaint"))
    for name, cands in (("krita", ["krita"]), ("csp", ["krita"])):
        which = shutil.which(cands[0])
        if which:
            (krita_cands if name == "krita" else csp_cands).append(Path(which))
    for cand in krita_cands:
        try:
            if cand.is_file():
                result["krita"] = {"found": True, "path": str(cand.resolve()), "download_url": "https://krita.org/en/download/"}
                break
        except Exception:
            continue
    for cand in csp_cands:
        try:
            if cand.is_file():
                result["csp"] = {"found": True, "path": str(cand.resolve()), "note": "설치된 Clip Studio Paint"}
                break
        except Exception:
            continue
    if not result["csp"]["found"]:
        result["csp"]["note"] = "Clip Studio Paint 설치 경로를 자동 감지하지 못했습니다. PSD를 직접 열어 저장하면 자동 감시로 반영됩니다."
    return result


def open_in_external_editor(app: str, file_path: Path | str) -> Dict[str, Any]:
    """설치 경로가 감지된 외부 그림툴로 파일을 연다. 미설치면 가짜 실행 없이 안내를 반환한다."""
    key = "krita" if str(app or "").strip().lower() == "krita" else "csp"
    editors = detect_external_editors()
    info = editors[key]
    if not info.get("found"):
        name = "Krita" if key == "krita" else "Clip Studio Paint"
        msg = (
            f"{name} 설치 경로를 감지하지 못했습니다. {name}를 설치하거나, "
            f"{name}에서 직접 PSD를 열어 저장하면 Studio 자동 감시가 변경을 반영합니다."
        )
        return {"ok": False, "code": "NOT_INSTALLED", "app": key, "message": msg, "editors": editors}
    path = Path(file_path)
    if not path.is_file():
        return {"ok": False, "code": "NOT_FOUND", "app": key, "message": f"열 파일이 없습니다: {path.name}", "editors": editors}
    try:
        subprocess.Popen([str(info["path"]), str(path)], shell=False, **subprocess_no_window_kwargs())
        return {"ok": True, "app": key, "path": str(info["path"]), "opened": str(path), "message": f"{'Krita' if key == 'krita' else 'Clip Studio Paint'}로 열었습니다."}
    except Exception as exc:
        return {"ok": False, "code": "LAUNCH_FAILED", "app": key, "message": f"외부 프로그램 실행 실패: {exc.__class__.__name__}: {exc}", "editors": editors}
