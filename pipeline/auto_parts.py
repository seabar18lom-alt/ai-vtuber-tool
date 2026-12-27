"""자동 파츠 생성·분할·배치 파이프라인 (v2.4.0).

흐름:
1) `split_sheet_to_pack` — 파츠 시트 이미지(흰 배경 또는 투명 PNG/JPG)를
   흰 배경 제거 → 연결요소 분리 → 근접 조각 병합 → 읽기순 정렬 → 시트 종류별 슬롯에 자동 배치.
   결과 PNG 는 `appearance/parts/auto/<sheet_type>/<slot>.png` 에 원자 저장하고
   `appearance/rigging.json` 의 `cut_parts_mapping` 을 갱신한다.
2) `import_parts_source` — 이미 잘라 둔 파츠 ZIP/폴더(아키 컷 세트 구조 또는 슬롯 이름 파일명)를
   `appearance/parts/imported/<batch>/<slot>.png` 로 복사하고 매핑한다.
3) `generate_parts_with_ai` — 캐릭터 설명으로 제미나이 이미지 모델에서 파츠 시트를 생성한 뒤
   같은 분할기로 배치한다. API 키는 환경변수에서만 읽고, 키 없음/할당량 초과/오류는
   `AutoPartsError(code, message)` 로 사실 그대로 전달하며 가짜·플레이스홀더 파츠는 절대 만들지 않는다.

설계 원칙:
- 기존 `appearance/parts/` 의 다른 파일과 `rigging.json` 의 다른 설정은 보존한다(원자 덮어쓰기).
- 컷 수가 템플릿 슬롯 수와 다르면 아무것도 저장하지 않고 오류로 알린다.
- 이미지 처리는 Pillow 만 사용한다(PyInstaller exe 용량 절감을 위해 numpy 미사용).
"""
from __future__ import annotations

import base64
import datetime
import io
import json
import math
import os
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from PIL import Image, ImageChops, ImageDraw, ImageOps

from pipeline.live2d_bridge import validate_pack_id
from pipeline.psd_prep import (
    _atomic_write_bytes,
    _atomic_write_json,
    _resolve_pack_appearance_dir,
    validate_png_bytes,
)
from runtime.pack_loader import inspect_appearance_parts
from runtime.paths import resolve_app_dir

MAX_AUTO_PART_PNG_BYTES = 12 * 1024 * 1024
MAX_UPLOAD_BYTES = 40 * 1024 * 1024
MAX_IMPORT_ZIP_BYTES = 40 * 1024 * 1024
MAX_IMPORT_FILES = 160
MAX_IMPORT_TOTAL_BYTES = 80 * 1024 * 1024
MAX_IMAGE_SIDE = 4096

IMAGE_API_ENV_CANDIDATES = ("VTUBER_IMAGE_API_KEY", "GEMINI_API_KEY", "VTUBER_API_KEY")
DEFAULT_IMAGE_MODEL = "gemini-2.5-flash-image"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

RUN_RE = re.compile(rb"\xff+")

# 시트 종류 → 읽기순(왼→오른, 위→아래) 슬롯 순서.
# 아키 컷 세트(README_컷팅목록.md, 2026-12-22)의 시트별 순번과 동일한 순서다.
SHEET_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "face": {
        "label": "얼굴 (두상+코) 2컷",
        "slots": ["head_base", "nose"],
        "prompt": (
            "exactly 2 separate pieces placed side by side on a pure white background with a large empty gap between them: "
            "(1) a bald front-facing anime VTuber head base with face skin, ears, neck and a white hanbok collar (no hair, no eyes, no mouth, no eyebrows), "
            "and (2) one small separate nose piece. Each piece isolated with wide white margin."
        ),
    },
    "eyes": {
        "label": "눈·홍채·눈썹 10컷",
        "slots": [
            "eyes_open", "iris", "eyes_half", "eyes_closed", "eyes_wide",
            "eyes_smile", "brow_neutral", "brow_angry", "brow_sad", "brow_calm",
        ],
        "prompt": (
            "exactly 10 separate pieces arranged in a 2-row x 5-column grid with wide even white gaps, one piece per cell: "
            "row 1 left to right: open eyes pair (white sclera + lashes, no iris), sapphire blue iris pair, half-closed eyes pair, closed eyes pair, wide surprised eyes pair; "
            "row 2 left to right: smiling closed eyes pair (^^ shape), neutral eyebrows pair, angry eyebrows pair, sad eyebrows pair, calm eyebrows pair. "
            "Same scale in every cell, no text, no labels, no grid lines, no frames."
        ),
    },
    "mouth": {
        "label": "입 10컷 (아이우에오+표정)",
        "slots": [
            "mouth_X", "mouth_A", "mouth_I", "mouth_U", "mouth_E",
            "mouth_O", "mouth_happy", "mouth_surprised", "mouth_sad", "mouth_angry",
        ],
        "prompt": (
            "exactly 10 separate anime mouth pieces arranged in a 2-row x 5-column grid with wide even white gaps, one mouth per cell: "
            "row 1 left to right: closed gentle smile (X), open 'ah' mouth (A), wide 'ee' mouth showing upper teeth (I), small rounded 'oo' mouth (U), open 'eh' mouth (E); "
            "row 2 left to right: tall round 'oh' mouth (O), big happy open smile, small round surprised mouth, pouting trembling sad mouth, angry clenched-teeth mouth. "
            "Same scale, same skin-tone lip outline, no face, no text, no labels, no grid lines."
        ),
    },
    "expressions": {
        "label": "표정·볼 13컷",
        "slots": [
            "cheek_L", "cheek_C", "cheek_R", "blush", "blush_shy",
            "tear_line", "tear", "sweat", "sparkle", "sparkle_big",
            "sparkle_silver", "sparkle_cross", "anger_mark",
        ],
        "prompt": (
            "exactly 13 separate small anime expression pieces arranged in a grid with wide even white gaps, one piece per cell: "
            "puffed cheek left, puffed cheek center, puffed cheek right, soft pink blush ovals pair, blushing striped cheek pair, "
            "long tear stream, two teardrops, sweat drop, small yellow sparkle star, big golden sparkle star, silver sparkle star, thin golden cross sparkle, angry vein mark. "
            "Flat sticker style, no face, no text, no labels, no grid lines."
        ),
    },
    "hair": {
        "label": "머리 6컷",
        "slots": [
            "hair_side_L", "hair_front", "hair_side_R",
            "hair_top", "hair_back", "hair_ornament",
        ],
        "prompt": (
            "exactly 6 separate anime hair pieces arranged in a 2-row x 3-column grid with wide even white gaps, one piece per cell: "
            "row 1 left to right: left side lock, front bangs with center part, right side lock; "
            "row 2 left to right: top hair with ahoge, back bob hair, hair ornament (flower + ribbon + tassel). "
            "Consistent silver-white hair color and line art, no face, no head, no text, no labels, no grid lines."
        ),
    },
}

SHEET_TYPE_ORDER = ("face", "eyes", "mouth", "expressions", "hair")

# 아키 컷 세트(common ZIP)의 폴더/파일명 → 슬롯 매핑 (기존 rigging.json 과 동일).
DEFAULT_AKI_FILE_MAP: Dict[str, str] = {
    "common-face-eyes/01_01.png": "head_base",
    "common-face-eyes/01_02.png": "nose",
    "common-face-eyes/02_01.png": "eyes_open",
    "common-face-eyes/02_02.png": "iris",
    "common-face-eyes/02_03.png": "eyes_half",
    "common-face-eyes/02_04.png": "eyes_closed",
    "common-face-eyes/02_05.png": "eyes_wide",
    "common-face-eyes/02_06.png": "eyes_smile",
    "common-face-eyes/02_07.png": "brow_neutral",
    "common-face-eyes/02_08.png": "brow_angry",
    "common-face-eyes/02_09.png": "brow_sad",
    "common-face-eyes/02_10.png": "brow_calm",
    "common-mouth-expr/01_01.png": "mouth_X",
    "common-mouth-expr/01_02.png": "mouth_A",
    "common-mouth-expr/01_03.png": "mouth_I",
    "common-mouth-expr/01_04.png": "mouth_U",
    "common-mouth-expr/01_05.png": "mouth_E",
    "common-mouth-expr/01_06.png": "mouth_O",
    "common-mouth-expr/01_07.png": "mouth_happy",
    "common-mouth-expr/01_08.png": "mouth_surprised",
    "common-mouth-expr/01_09.png": "mouth_sad",
    "common-mouth-expr/01_10.png": "mouth_angry",
    "common-mouth-expr/02_01.png": "cheek_L",
    "common-mouth-expr/02_02.png": "cheek_C",
    "common-mouth-expr/02_03.png": "cheek_R",
    "common-mouth-expr/02_04.png": "blush",
    "common-mouth-expr/02_05.png": "blush_shy",
    "common-mouth-expr/02_06.png": "tear_line",
    "common-mouth-expr/02_07.png": "tear",
    "common-mouth-expr/02_08.png": "sweat",
    "common-mouth-expr/02_09.png": "sparkle",
    "common-mouth-expr/02_10.png": "sparkle_big",
    "common-mouth-expr/02_11.png": "sparkle_silver",
    "common-mouth-expr/02_12.png": "sparkle_cross",
    "common-mouth-expr/02_13.png": "anger_mark",
    "common-hair/01_01.png": "hair_side_L",
    "common-hair/01_02.png": "hair_front",
    "common-hair/01_03.png": "hair_side_R",
    "common-hair/01_04.png": "hair_top",
    "common-hair/01_05.png": "hair_back",
    "common-hair/01_06.png": "hair_ornament",
}

ALL_KNOWN_SLOTS: List[str] = sorted(
    {slot for tpl in SHEET_TEMPLATES.values() for slot in tpl["slots"]},
    key=len,
    reverse=True,
)

_DIR_NAME_SHEET_HINTS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("expressions", ("express", "cheek", "blush", "sparkle", "emotion")),
    ("eyes", ("eye", "iris", "brow")),
    ("mouth", ("mouth", "lip", "aiueo")),
    ("hair", ("hair", "bang")),
    ("face", ("face", "head", "base", "body")),
)

_ALLOWED_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_ALLOWED_UPLOAD_SUFFIXES = {".png", ".jpg", ".jpeg", ".zip"}


class AutoPartsError(RuntimeError):
    """자동 파츠 생성·분할·배치 실패를 코드와 한국어 메시지로 그대로 전달한다."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": False, "code": self.code, "message": self.message, "detail": self.message}


def _now_run_id() -> str:
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]


def _read_json_dict(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def update_rigging_mapping(appearance_dir: Path, updates: Dict[str, str]) -> Dict[str, str]:
    """rigging.json 의 cut_parts_mapping 에 슬롯→상대경로를 병합 저장한다(다른 설정 보존)."""
    path = appearance_dir / "rigging.json"
    rig = _read_json_dict(path)
    mapping = rig.get("cut_parts_mapping")
    merged: Dict[str, str] = dict(mapping) if isinstance(mapping, dict) else {}
    for slot, rel in updates.items():
        merged[str(slot)] = str(rel)
    rig["cut_parts_mapping"] = merged
    rig.setdefault("renderer_mode", "auto")
    _atomic_write_json(path, rig)
    return merged


# v3.1.0: 자동 분리 레이어의 그룹 분류(렌더러 variant 규칙과 동일한 이름 규칙)
LAYOUT_GROUPS = ("body", "hair", "face", "eyes", "iris", "brow", "mouth", "blush", "fx", "static", "original")
ORIGINAL_LAYER_ID = "original_source"


def slot_group(slot: str) -> str:
    s = str(slot or "")
    if s.startswith("eyes_"):
        return "eyes"
    if s == "iris":
        return "iris"
    if s.startswith("brow_"):
        return "brow"
    if s.startswith("mouth_"):
        return "mouth"
    if s in ("blush", "blush_shy"):
        return "blush"
    if s in ("tear", "sparkle", "anger_mark", "tear_line", "sweat", "sparkle_big", "sparkle_silver", "sparkle_cross"):
        return "fx"
    if s.startswith("hair_"):
        return "hair"
    if s == "head_base":
        return "body"
    return "static"


def write_layout(
    appearance_dir: Path,
    *,
    canvas: Tuple[int, int],
    layers: List[Dict[str, Any]],
    coordinate_space: str = "source",
    source: str = "",
    force: bool = False,
) -> Dict[str, Any]:
    """v3.1.0 — rigging.json 에 원본 캔버스 좌표 보존 `layout` 을 원자적으로 기록한다.

    - 이미 캘리브레이션된 캔버스 좌표 layout(예: 아키 1024 캔버스, coordinate_space="canvas")이 있으면
      `force=True` 가 아닌 한 덮지 않는다(사용자 캘리브레이션 보호). 다른 키는 보존한다.
    """
    cw, ch = int(canvas[0]), int(canvas[1])
    path = appearance_dir / "rigging.json"
    rig = _read_json_dict(path)
    existing = rig.get("layout") if isinstance(rig.get("layout"), dict) else None
    existing_space = str((existing or {}).get("coordinate_space") or "canvas")
    if existing and existing.get("layers") and existing_space == "canvas" and not force:
        return {"written": False, "reason": "calibrated_layout_present", "layer_count": len(existing.get("layers") or [])}
    clean_layers: List[Dict[str, Any]] = []
    for idx, l in enumerate(layers):
        if not isinstance(l, dict) or not l.get("id"):
            continue
        rect = l.get("rect") or {}
        try:
            x, y, w, h = float(rect["x"]), float(rect["y"]), float(rect["w"]), float(rect["h"])
        except Exception:
            continue
        if w <= 0 or h <= 0:
            continue
        item: Dict[str, Any] = {
            "id": str(l["id"]),
            "file": str(l.get("file") or ""),
            "rect": {"x": round(x, 2), "y": round(y, 2), "w": round(w, 2), "h": round(h, 2)},
            "z": float(l.get("z", 10 + idx)),
            "visible": bool(l.get("visible", True)),
            "group": str(l.get("group") or slot_group(l["id"])),
        }
        if l.get("opacity") is not None:
            item["opacity"] = round(float(l["opacity"]), 3)
        if l.get("origin_rect") is not None:
            item["origin_rect"] = l["origin_rect"]
        if l.get("name"):
            item["name"] = str(l["name"])
        if l.get("sway") is not None:
            item["sway"] = float(l["sway"])
        if l.get("locked"):
            item["locked"] = True
        clean_layers.append(item)
    layout: Dict[str, Any] = {
        "version": 1,
        "coordinate_space": coordinate_space,
        "canvas": {"w": cw, "h": ch},
        "fit": {"scale": 1.0, "offset_x": 0.0, "offset_y": 0.0},
        "pivot": {"x": round(cw / 2.0, 2), "y": round(ch * 0.62, 2)},
        "layers": clean_layers,
    }
    if source:
        layout["source"] = str(source)[:160]
    rig["layout"] = layout
    rig["layout_version"] = 1
    rig.setdefault("renderer_mode", "auto")
    _atomic_write_json(path, rig)
    return {"written": True, "layer_count": len(clean_layers), "canvas": {"w": cw, "h": ch}, "coordinate_space": coordinate_space}


def _resolve_source_path(
    raw: str,
    app_dir: Path,
    allowed_suffixes: set,
    *,
    allow_dir: bool = False,
) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise AutoPartsError("MISSING_SOURCE", "원본 파일 경로를 입력하거나 파일을 선택해 주세요.")
    if "\x00" in text or any(part == ".." for part in re.split(r"[\\/]+", text)):
        raise AutoPartsError("INVALID_PATH", "보안 정책 위반: 경로에 상위 폴더 이동(..)은 사용할 수 없습니다.")
    p = Path(text)
    if not p.is_absolute():
        resolved = (app_dir / p).resolve()
        try:
            resolved.relative_to(app_dir.resolve())
        except ValueError as exc:
            raise AutoPartsError("INVALID_PATH", "보안 정책 위반: 상대 경로가 작업 폴더 밖을 가리킵니다.") from exc
    else:
        resolved = p.resolve()
    if not resolved.exists():
        raise AutoPartsError("NOT_FOUND", f"파일을 찾을 수 없습니다: {resolved}")
    if resolved.is_dir():
        if not allow_dir:
            raise AutoPartsError("UNSUPPORTED_SOURCE", "폴더가 아니라 파일(.png/.jpg/.zip)을 선택해 주세요.")
        return resolved
    suffix = resolved.suffix.lower()
    if suffix not in allowed_suffixes:
        raise AutoPartsError(
            "UNSUPPORTED_SOURCE",
            f"지원하지 않는 파일 형식({suffix or '확장자 없음'})입니다. 지원: {', '.join(sorted(allowed_suffixes))}",
        )
    return resolved


# ---------------------------------------------------------------------------
# 이미지 분할 (Pillow 전용)
# ---------------------------------------------------------------------------


def _load_rgba(path: Path) -> Image.Image:
    try:
        with Image.open(path) as probe:
            probe.verify()
        im = Image.open(path)
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGBA")
    except Exception as exc:
        raise AutoPartsError(
            "INVALID_IMAGE",
            f"이미지 파일을 열 수 없습니다: {path.name} ({exc.__class__.__name__})",
        ) from exc
    w, h = im.size
    if w <= 0 or h <= 0:
        raise AutoPartsError("INVALID_IMAGE", f"이미지 크기가 올바르지 않습니다: {path.name}")
    if max(w, h) > MAX_IMAGE_SIDE:
        scale = MAX_IMAGE_SIDE / float(max(w, h))
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    return im


def _white_mask(rgb_img: Image.Image, threshold: int = 244) -> Image.Image:
    """모든 RGB 채널이 threshold 이상인 '흰색 후보' 마스크(255=흰색)."""
    r, g, b = rgb_img.split()
    lut = [255 if v >= threshold else 0 for v in range(256)]
    return ImageChops.darker(r.point(lut), ImageChops.darker(g.point(lut), b.point(lut)))


def _runs_per_row(mask_img: Image.Image) -> List[List[Tuple[int, int]]]:
    w, h = mask_img.size
    data = mask_img.tobytes()
    rows: List[List[Tuple[int, int]]] = []
    for y in range(h):
        row = data[y * w:(y + 1) * w]
        rows.append([(m.start(), m.end()) for m in RUN_RE.finditer(row)])
    return rows


def _label_components(mask_img: Image.Image) -> List[Dict[str, Any]]:
    """255 픽셀의 8-연결 성분을 스캔라인 run + union-find 로 찾는다."""
    rows = _runs_per_row(mask_img)
    parent: List[int] = []

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    entries: List[Tuple[int, int, int]] = []  # (x0, x1, y)
    prev: List[int] = []
    for y, runs in enumerate(rows):
        cur: List[int] = []
        j = 0
        for (x0, x1) in runs:
            idx = len(entries)
            entries.append((x0, x1, y))
            parent.append(idx)
            while j < len(prev) and entries[prev[j]][1] < x0:
                j += 1
            k = j
            while k < len(prev) and entries[prev[k]][0] <= x1:
                union(idx, prev[k])
                k += 1
            cur.append(idx)
        prev = cur

    comps: Dict[int, Dict[str, Any]] = {}
    for idx, (x0, x1, y) in enumerate(entries):
        root = find(idx)
        comp = comps.get(root)
        if comp is None:
            comps[root] = {
                "x0": x0, "x1": x1, "y0": y, "y1": y + 1,
                "area": x1 - x0, "runs": [(x0, x1, y)],
            }
        else:
            if x0 < comp["x0"]:
                comp["x0"] = x0
            if x1 > comp["x1"]:
                comp["x1"] = x1
            if y < comp["y0"]:
                comp["y0"] = y
            comp["y1"] = y + 1
            comp["area"] += x1 - x0
            comp["runs"].append((x0, x1, y))
    return list(comps.values())


def _runs_to_mask(runs: List[Tuple[int, int, int]], size: Tuple[int, int]) -> Image.Image:
    img = Image.new("L", size, 0)
    draw = ImageDraw.Draw(img)
    for (x0, x1, y) in runs:
        if x1 > x0:
            draw.line([(x0, y), (x1 - 1, y)], fill=255)
    return img


def _foreground_mask(im: Image.Image, white_threshold: int = 244) -> Tuple[Image.Image, bool]:
    """전경 마스크(255=파츠)를 만든다. 반환: (mask, has_transparency).

    - 투명 PNG: 알파 > 16 을 전경으로 사용.
    - 불투명(흰 배경) 이미지: 외곽 테두리와 연결된 흰색 성분만 배경으로 보고 투명 처리.
      파츠 안쪽의 흰자·흰 옷처럼 테두리에서 갇힌 흰색은 전경으로 보존한다.
    """
    alpha = im.getchannel("A")
    if alpha.getextrema()[0] < 250:
        return alpha.point(lambda a: 255 if a > 16 else 0), True

    white = _white_mask(im.convert("RGB"), white_threshold)
    w, h = im.size
    comps = _label_components(white)
    enclosed_runs: List[Tuple[int, int, int]] = []
    for comp in comps:
        touches_border = comp["x0"] == 0 or comp["y0"] == 0 or comp["x1"] == w or comp["y1"] == h
        if not touches_border:
            enclosed_runs.extend(comp["runs"])
    nonwhite = ImageChops.invert(white)
    if enclosed_runs:
        enclosed = _runs_to_mask(enclosed_runs, (w, h))
        return ImageChops.lighter(nonwhite, enclosed), False
    return nonwhite, False


def _merge_cells(comps: List[Dict[str, Any]], gap: int) -> List[Dict[str, Any]]:
    """서로 gap 이내로 가까운 조각(예: 눈썹+분홍 포인트)을 하나의 파츠 셀로 합친다."""
    cells = [
        {"x0": c["x0"], "x1": c["x1"], "y0": c["y0"], "y1": c["y1"], "area": c["area"]}
        for c in comps
    ]
    parent = list(range(len(cells)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(len(cells)):
        a = cells[i]
        for j in range(i + 1, len(cells)):
            b = cells[j]
            dx = max(0, max(a["x0"], b["x0"]) - min(a["x1"], b["x1"]))
            dy = max(0, max(a["y0"], b["y0"]) - min(a["y1"], b["y1"]))
            if dx <= gap and dy <= gap:
                ra, rb = find(i), find(j)
                if ra != rb:
                    parent[rb] = ra

    merged: Dict[int, Dict[str, Any]] = {}
    for i, c in enumerate(cells):
        r = find(i)
        m = merged.get(r)
        if m is None:
            merged[r] = dict(c)
        else:
            m["x0"] = min(m["x0"], c["x0"])
            m["x1"] = max(m["x1"], c["x1"])
            m["y0"] = min(m["y0"], c["y0"])
            m["y1"] = max(m["y1"], c["y1"])
            m["area"] += c["area"]
    return list(merged.values())


def _reading_order(cells: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """세로 구간이 겹치는 셀을 한 행으로 묶고, 행은 위→아래·행 안은 왼→오른으로 정렬한다."""
    n = len(cells)
    if n == 0:
        return []
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(n):
        for j in range(i + 1, n):
            a, b = cells[i], cells[j]
            overlap = min(a["y1"], b["y1"]) - max(a["y0"], b["y0"])
            if overlap > 0:
                ra, rb = find(i), find(j)
                if ra != rb:
                    parent[rb] = ra

    rows: Dict[int, List[Dict[str, Any]]] = {}
    for i, c in enumerate(cells):
        rows.setdefault(find(i), []).append(c)

    ordered: List[Dict[str, Any]] = []
    for row in rows.values():
        row.sort(key=lambda c: (c["x0"] + c["x1"]) / 2.0)
        ordered.extend(row)
    # 각 행의 최소 y 기준 정렬 (ordered 를 행 단위로 다시 묶기 위해 첫 셀의 y 사용)
    row_list = list(rows.values())
    row_list.sort(key=lambda r: min(c["y0"] for c in r))
    ordered = []
    for row in row_list:
        row.sort(key=lambda c: (c["x0"] + c["x1"]) / 2.0)
        ordered.extend(row)
    return ordered


def _detect_cells(
    fg_mask: Image.Image,
    *,
    merge_gap: int = 12,
    min_area: int = 12,
) -> List[Dict[str, Any]]:
    """근접 조각 병합 + 읽기순 정렬로 파츠 셀을 찾는다(격자 추정 실패 시 폴백)."""
    comps = [c for c in _label_components(fg_mask) if c["area"] >= min_area]
    cells = _merge_cells(comps, merge_gap)
    cells = [c for c in cells if c["area"] >= min_area]
    return _reading_order(cells)


def _proj_spans(proj_img: Image.Image) -> List[Tuple[int, int]]:
    vals = proj_img.tobytes()
    spans: List[Tuple[int, int]] = []
    start: Optional[int] = None
    for i, v in enumerate(vals):
        if v > 0 and start is None:
            start = i
        elif v == 0 and start is not None:
            spans.append((start, i))
            start = None
    if start is not None:
        spans.append((start, len(vals)))
    return spans


def _merge_small_gaps(spans: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """간격이 뚜렷하게 두 무리(칸 안 조각 사이 / 칸과 칸 사이)로 나뉘면 작은 간격만 합친다."""
    if len(spans) <= 2:
        return spans
    gaps = [spans[i + 1][0] - spans[i][1] for i in range(len(spans) - 1)]
    pos = sorted(g for g in gaps if g > 0)
    if len(pos) < 2:
        return spans
    best_ratio = 0.0
    split_at: Optional[int] = None
    for i in range(len(pos) - 1):
        ratio = pos[i + 1] / float(pos[i])
        if ratio > best_ratio:
            best_ratio = ratio
            split_at = i
    if split_at is None or best_ratio < 1.55:
        return spans
    threshold = math.sqrt(pos[split_at] * pos[split_at + 1])
    merged: List[Tuple[int, int]] = [spans[0]]
    for i, gap in enumerate(gaps):
        nxt = spans[i + 1]
        if gap <= threshold:
            merged[-1] = (merged[-1][0], nxt[1])
        else:
            merged.append(nxt)
    return merged


def _grid_cells(
    fg_mask: Image.Image,
    *,
    min_area: int = 12,
    merge_gaps: bool = False,
) -> Optional[List[Dict[str, Any]]]:
    """가로·세로 빈 여백(gutter)으로 격자 행·열을 추정해 셀 경계 상자를 만든다.

    한 칸 안에 좌우 한 쌍(눈 두 개, 눈썹 두 개)처럼 떨어진 조각이 있어도 같은 셀로 묶인다.
    격자로 보이지 않으면 None 을 반환한다.
    """
    w, h = fg_mask.size
    resample = getattr(Image, "Resampling", Image).BOX
    xs = _proj_spans(fg_mask.resize((w, 1), resample))
    ys = _proj_spans(fg_mask.resize((1, h), resample))
    if merge_gaps:
        xs = _merge_small_gaps(xs)
        ys = _merge_small_gaps(ys)
    if not xs or not ys or len(xs) > 24 or len(ys) > 24 or len(xs) * len(ys) > 120:
        return None
    cells: List[Dict[str, Any]] = []
    for (y0, y1) in ys:
        for (x0, x1) in xs:
            crop = fg_mask.crop((x0, y0, x1, y1))
            bbox = crop.getbbox()
            if bbox is None:
                continue
            area = crop.histogram()[255]
            if area < min_area:
                continue
            bx0, by0, bx1, by1 = bbox
            cells.append({
                "x0": x0 + bx0, "x1": x0 + bx1,
                "y0": y0 + by0, "y1": y0 + by1,
                "area": area,
            })
    return cells or None


def _supported_counts() -> Tuple[int, ...]:
    return tuple(sorted({len(t["slots"]) for t in SHEET_TEMPLATES.values()}))


def _choose_sheet_type(cells: List[Dict[str, Any]]) -> str:
    n = len(cells)
    if n == 2:
        return "face"
    if n == 6:
        return "hair"
    if n == 13:
        return "expressions"
    if n == 10:
        aspects = [max(1, c["x1"] - c["x0"]) / float(max(1, c["y1"] - c["y0"])) for c in cells]
        avg_aspect = sum(aspects) / len(aspects)
        return "eyes" if avg_aspect >= 2.3 else "mouth"
    raise AutoPartsError(
        "UNKNOWN_SHEET_LAYOUT",
        f"파츠 {n}개가 감지됐는데 지원하는 시트 구성(얼굴 2 / 눈 10 / 입 10 / 표정 13 / 머리 6)과 맞지 않습니다. "
        "시트 종류를 직접 선택하거나 그림을 확인해 주세요.",
    )


def split_sheet_to_pack(
    pack_id: str,
    source_path: str,
    *,
    sheet_type: str = "auto",
    padding: int = 16,
    merge_gap: int = 12,
    min_area: int = 12,
    white_threshold: int = 244,
    apply: bool = True,
    base_dir: Path | None = None,
) -> Dict[str, Any]:
    """파츠 시트 이미지 한 장을 분할해 슬롯별 PNG 로 저장하고 rigging.json 에 매핑한다."""
    pid, app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    src = _resolve_source_path(source_path, app_dir, _ALLOWED_IMAGE_SUFFIXES)
    im = _load_rgba(src)
    fg_mask, _has_transparency = _foreground_mask(im, white_threshold=white_threshold)
    gap = max(0, int(merge_gap))
    floor_area = max(1, int(min_area))

    want = str(sheet_type or "auto").strip().lower()
    if want != "auto" and want not in SHEET_TEMPLATES:
        raise AutoPartsError(
            "UNKNOWN_SHEET_TYPE",
            f"지원하지 않는 시트 종류입니다: {sheet_type!r} (지원: auto, {', '.join(SHEET_TYPE_ORDER)})",
        )

    grid_cells = _grid_cells(fg_mask, min_area=floor_area, merge_gaps=False)
    grid_gap_cells = _grid_cells(fg_mask, min_area=floor_area, merge_gaps=True)
    comp_cells = _detect_cells(fg_mask, merge_gap=gap, min_area=floor_area)
    candidates: List[Tuple[str, List[Dict[str, Any]]]] = []
    if grid_cells:
        candidates.append(("grid", grid_cells))
    if grid_gap_cells and (not grid_cells or len(grid_gap_cells) != len(grid_cells)):
        candidates.append(("grid_gap", grid_gap_cells))
    candidates.append(("components", comp_cells))

    def _count_ok(n: int) -> bool:
        if want == "auto":
            return n in _supported_counts()
        return n == len(SHEET_TEMPLATES[want]["slots"])

    chosen_method = ""
    cells: List[Dict[str, Any]] = []
    for method, cand_cells in candidates:
        if _count_ok(len(cand_cells)):
            chosen_method = method
            cells = cand_cells
            break

    if not cells:
        counts = ", ".join(f"{m} {len(c)}" for m, c in candidates)
        if want == "auto":
            raise AutoPartsError(
                "UNKNOWN_SHEET_LAYOUT",
                f"감지된 파츠 수가 지원하는 시트 구성(얼굴 2 / 눈 10 / 입 10 / 표정 13 / 머리 6)과 맞지 않습니다 ({counts}). "
                "아무 파일도 저장하지 않았습니다. 시트 종류를 직접 선택하거나 그림을 확인해 주세요.",
            )
        tpl_want = SHEET_TEMPLATES[want]
        raise AutoPartsError(
            "CELL_COUNT_MISMATCH",
            f"'{tpl_want['label']}' 시트는 {len(tpl_want['slots'])}컷이어야 하는데 맞지 않습니다 ({counts}). "
            "아무 파일도 저장하지 않았습니다. 시트 종류를 바꾸거나 흰 배경/칸 간격을 확인해 주세요.",
        )

    st = _choose_sheet_type(cells) if want == "auto" else want
    tpl = SHEET_TEMPLATES[st]
    slots: List[str] = list(tpl["slots"])
    if len(cells) != len(slots):
        raise AutoPartsError(
            "CELL_COUNT_MISMATCH",
            f"'{tpl['label']}' 시트는 {len(slots)}컷이어야 하는데 {len(cells)}컷이 감지되었습니다. "
            "아무 파일도 저장하지 않았습니다. 시트 종류를 바꾸거나 흰 배경/칸 간격을 확인해 주세요.",
        )

    pad = max(0, min(256, int(padding)))
    result_base: Dict[str, Any] = {
        "ok": True,
        "pack_id": pid,
        "source": src.name,
        "sheet_type": st,
        "sheet_label": tpl["label"],
        "detected_cells": len(cells),
        "expected_cells": len(slots),
        "detection_method": chosen_method,
        "slots": slots,
    }
    if not apply:
        return result_base

    w, h = im.size
    out_root = appearance_dir / "parts" / "auto" / st
    assigned: List[Dict[str, Any]] = []
    layout_layers: List[Dict[str, Any]] = []
    for idx, (slot, cell) in enumerate(zip(slots, cells)):
        # v3.1.0 보수적 분리: 셀 경계를 자르지 않고 감지된 연결요소 전체 + padding 을 원본 좌표 그대로 떼어 낸다.
        x0 = max(0, int(cell["x0"]) - pad)
        y0 = max(0, int(cell["y0"]) - pad)
        x1 = min(w, int(cell["x1"]) + pad)
        y1 = min(h, int(cell["y1"]) + pad)
        crop = im.crop((x0, y0, x1, y1))
        if not _has_transparency:
            crop.putalpha(fg_mask.crop((x0, y0, x1, y1)))
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        raw = buf.getvalue()
        cw, ch = validate_png_bytes(raw, max_bytes=MAX_AUTO_PART_PNG_BYTES)
        rel = f"auto/{st}/{slot}.png"
        target = out_root / f"{slot}.png"
        _atomic_write_bytes(target, raw)
        rect = {"x": round(float(x0), 2), "y": round(float(y0), 2), "w": float(cw), "h": float(ch)}
        assigned.append({
            "slot": slot,
            "file": rel,
            "width": cw,
            "height": ch,
            "size_bytes": len(raw),
            "x": x0,
            "y": y0,
            "origin_rect": rect,
            "url": f"/pack-assets/{pid}/appearance/parts/{rel}",
        })
        layout_layers.append({
            "id": slot,
            "name": slot,
            "file": rel,
            "rect": rect,
            "origin_rect": dict(rect),
            "z": 10 + idx,
            "visible": True,
            "group": slot_group(slot),
        })

    # v3.1.0 비파괴 원본 레이어: 원본 이미지 픽셀을 그대로 보존한 레이어(기본 숨김 · 원클릭 복원용).
    # 어떤 픽셀도 버리지 않는다 — 분리 결과가 마음에 안 들면 이 레이어를 켜서 원본 그대로 되살린다.
    orig_rel = f"auto/{st}/_original/source.png"
    orig_path = out_root / "_original" / "source.png"
    orig_buf = io.BytesIO()
    orig_save = im.convert("RGBA") if _has_transparency else im.convert("RGB")
    orig_save.save(orig_buf, format="PNG")
    orig_raw = orig_buf.getvalue()
    _atomic_write_bytes(orig_path, orig_raw)
    original_layer = {
        "id": ORIGINAL_LAYER_ID,
        "name": "원본 이미지(비파괴 보존)",
        "file": orig_rel,
        "rect": {"x": 0.0, "y": 0.0, "w": round(float(w), 2), "h": round(float(h), 2)},
        "origin_rect": {"x": 0.0, "y": 0.0, "w": round(float(w), 2), "h": round(float(h), 2)},
        "z": 0,
        "visible": False,
        "group": "original",
        "locked": True,
        "opacity": 1.0,
    }
    layout_res = write_layout(
        appearance_dir, canvas=(w, h), layers=[original_layer] + layout_layers,
        coordinate_space="source", source=src.name,
    )

    mapping = update_rigging_mapping(appearance_dir, {a["slot"]: a["file"] for a in assigned})
    ps = inspect_appearance_parts(pid, base_dir=app_dir)
    result_base.update({
        "assigned": assigned,
        "slots_assigned": [a["slot"] for a in assigned],
        "mapping_count": len(mapping),
        "parts_status": ps,
        "layout": layout_res,
        "layout_written": bool(layout_res.get("written")),
        "original_layer": original_layer,
        "layout_note": (
            "원본 좌표 보존 레이어로 저장했습니다. Studio 외형 스튜디오에서 레이어를 드래그·크기·숨김·순서 변경할 수 있고, "
            "원본 이미지 레이어(숨김)를 켜면 원본 픽셀 그대로 복원됩니다."
            if layout_res.get("written")
            else "이 프리셋에는 이미 캘리브레이션된 layout 이 있어 덮지 않았습니다(파츠 매핑만 갱신)."
        ),
    })
    return result_base


# ---------------------------------------------------------------------------
# 잘라 둔 파츠 ZIP/폴더 자동 배치
# ---------------------------------------------------------------------------


def _natural_key(name: str) -> Tuple[Any, ...]:
    parts = re.split(r"(\d+)", name.lower())
    return tuple(int(p) if p.isdigit() else p for p in parts)


def _extract_zip_safely(zip_path: Path, dest_dir: Path) -> None:
    try:
        size = zip_path.stat().st_size
    except OSError:
        size = 0
    if size > MAX_IMPORT_ZIP_BYTES:
        raise AutoPartsError("TOO_LARGE", f"ZIP 파일이 너무 큽니다(최대 {MAX_IMPORT_ZIP_BYTES // (1024 * 1024)}MB).")
    if not zipfile.is_zipfile(zip_path):
        raise AutoPartsError("INVALID_ZIP", "ZIP 파일이 손상되었거나 ZIP 형식이 아닙니다.")
    total = 0
    count = 0
    dest_root = dest_dir.resolve()
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or any(p == ".." for p in name.split("/")):
                    continue
                if "_preview" in name.split("/"):
                    continue
                suffix = Path(name).suffix.lower()
                if suffix not in _ALLOWED_IMAGE_SUFFIXES:
                    continue
                count += 1
                if count > MAX_IMPORT_FILES:
                    raise AutoPartsError("TOO_MANY_FILES", f"ZIP 안 PNG 파츠가 너무 많습니다(최대 {MAX_IMPORT_FILES}개).")
                if info.file_size > MAX_AUTO_PART_PNG_BYTES or info.file_size > MAX_IMPORT_TOTAL_BYTES:
                    continue
                total += info.file_size
                if total > MAX_IMPORT_TOTAL_BYTES:
                    raise AutoPartsError("TOO_LARGE", "ZIP 압축 해제 용량이 너무 큽니다.")
                target = (dest_dir / name).resolve()
                try:
                    target.relative_to(dest_root)
                except ValueError:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src_f, open(target, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
    except zipfile.BadZipFile as exc:
        raise AutoPartsError("INVALID_ZIP", "ZIP 파일이 손상되었습니다.") from exc


def _infer_sheet_type_from_name(name: str) -> str:
    low = name.lower()
    for st, hints in _DIR_NAME_SHEET_HINTS:
        if any(h in low for h in hints):
            return st
    return ""


def _map_files_to_slots(scan_root: Path, pngs: List[Path]) -> Dict[Path, str]:
    """ZIP/폴더 안 PNG 들을 슬롯에 매핑한다(아키 컷 세트 구조 → 파일명 → 폴더 순번)."""
    mapping: Dict[Path, str] = {}
    used_slots: set = set()
    remaining: List[Path] = []

    # 1) 아키 컷 세트 구조(common-face-eyes/01_01.png 등) 정확/접미사 매칭
    for p in pngs:
        rel = p.relative_to(scan_root).as_posix().lower()
        slot = None
        for aki_rel, aki_slot in DEFAULT_AKI_FILE_MAP.items():
            if rel == aki_rel or rel.endswith("/" + aki_rel):
                slot = aki_slot
                break
        if slot and slot not in used_slots:
            mapping[p] = slot
            used_slots.add(slot)
        else:
            remaining.append(p)

    # 2) 파일명에 슬롯 이름이 들어 있는 경우 (eyes_open.png, 01_hair_front.png 등)
    still: List[Path] = []
    for p in remaining:
        stem = p.stem.lower()
        tokens = [t for t in re.split(r"[^a-z0-9]+", stem) if t]
        slot = ""
        for cand in ALL_KNOWN_SLOTS:
            low = cand.lower()
            if stem == low or low in tokens or stem.endswith("_" + low) or stem.startswith(low + "_") or low in stem:
                slot = cand
                break
        if slot and slot not in used_slots:
            mapping[p] = slot
            used_slots.add(slot)
        else:
            still.append(p)

    # 3) 폴더 이름 힌트 + 컷 수가 템플릿과 정확히 같으면 순번 순서로 매핑
    by_dir: Dict[Path, List[Path]] = {}
    for p in still:
        by_dir.setdefault(p.parent, []).append(p)
    for folder, items in by_dir.items():
        st = _infer_sheet_type_from_name(folder.name)
        if not st and folder.parent != scan_root:
            st = _infer_sheet_type_from_name(folder.parent.name)
        if not st:
            continue
        slots = SHEET_TEMPLATES[st]["slots"]
        if len(items) != len(slots):
            continue
        items_sorted = sorted(items, key=lambda x: _natural_key(x.name))
        for p, slot in zip(items_sorted, slots):
            if slot not in used_slots:
                mapping[p] = slot
                used_slots.add(slot)
    return mapping


def import_parts_source(
    pack_id: str,
    source_path: str,
    *,
    base_dir: Path | None = None,
) -> Dict[str, Any]:
    """잘라 둔 파츠 ZIP/폴더를 슬롯에 자동 매핑해 appearance/parts/imported/ 에 배치한다."""
    pid, app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    src = _resolve_source_path(source_path, app_dir, {".zip"}, allow_dir=True)

    temp_dir: Optional[Path] = None
    try:
        if src.is_dir():
            scan_root = src
            batch_source = src.name
        else:
            temp_dir = app_dir / ".auto_parts_upload" / f"unzip_{uuid.uuid4().hex[:8]}"
            temp_dir.mkdir(parents=True, exist_ok=True)
            _extract_zip_safely(src, temp_dir)
            scan_root = temp_dir
            batch_source = src.stem

        pngs = sorted(
            p for p in scan_root.rglob("*")
            if p.is_file() and p.suffix.lower() in _ALLOWED_IMAGE_SUFFIXES and "_preview" not in p.relative_to(scan_root).parts
        )
        if not pngs:
            raise AutoPartsError("NO_PARTS_FOUND", "ZIP/폴더 안에 PNG 파츠 이미지가 없습니다.")

        mapped = _map_files_to_slots(scan_root, pngs)
        if not mapped:
            raise AutoPartsError(
                "NO_SLOT_MATCH",
                "어떤 파츠 파일도 슬롯 이름과 맞지 않아 배치하지 않았습니다. "
                "파일명을 eyes_open.png·hair_front.png 같은 슬롯 이름으로 바꾸거나, "
                "파츠 시트 그림으로 '자동 분할 → 슬롯 배치'를 사용해 주세요.",
            )

        batch = re.sub(r"[^a-zA-Z0-9_-]", "_", batch_source).strip("_-").lower()[:40] or "parts"
        out_root = appearance_dir / "parts" / "imported" / batch
        assigned: List[Dict[str, Any]] = []
        skipped: List[Dict[str, str]] = []
        updates: Dict[str, str] = {}
        for p, slot in sorted(mapped.items(), key=lambda kv: kv[1]):
            try:
                raw = p.read_bytes()
                w, h = validate_png_bytes(raw, max_bytes=MAX_AUTO_PART_PNG_BYTES)
            except Exception as exc:
                skipped.append({"file": p.name, "reason": str(exc)})
                continue
            rel = f"imported/{batch}/{slot}.png"
            _atomic_write_bytes(out_root / f"{slot}.png", raw)
            updates[slot] = rel
            assigned.append({
                "slot": slot,
                "file": rel,
                "width": w,
                "height": h,
                "size_bytes": len(raw),
                "url": f"/pack-assets/{pid}/appearance/parts/{rel}",
            })

        if not updates:
            raise AutoPartsError("NO_VALID_PNG", "매핑된 파일이 있지만 유효한 PNG 가 없어 배치하지 않았습니다.")

        full_map = update_rigging_mapping(appearance_dir, updates)

        # v3.1.0: 미리 나눈 레이어 PNG 묶음이 모두 같은 캔버스 크기(원본 캔버스 레이어)면 원본 좌표를 보존해
        #   layout 으로 저장한다. 크기가 제각각인 낱개 컷 파츠는 원본 위치 정보가 없으므로 좌표를 지어내지 않는다.
        layout_res: Dict[str, Any] = {"written": False, "reason": "layers_not_same_canvas"}
        sizes = {(a["width"], a["height"]) for a in assigned}
        if len(sizes) == 1:
            cw, ch = next(iter(sizes))
            if 32 <= cw <= MAX_IMAGE_SIDE and 32 <= ch <= MAX_IMAGE_SIDE:
                layers: List[Dict[str, Any]] = []
                for idx, a in enumerate(assigned):
                    png_path = out_root / f"{a['slot']}.png"
                    try:
                        layer_im = _load_rgba(png_path)
                        bbox = layer_im.getbbox()
                        if bbox:
                            x0, y0, x1, y1 = bbox
                            # 투명 여백만 잘라내고 픽셀은 그대로(위치는 rect 가 보존)
                            trimmed = layer_im.crop(bbox)
                            buf = io.BytesIO()
                            trimmed.save(buf, format="PNG")
                            raw = buf.getvalue()
                            tw, th = validate_png_bytes(raw, max_bytes=MAX_AUTO_PART_PNG_BYTES)
                            _atomic_write_bytes(png_path, raw)
                            a["width"], a["height"] = tw, th
                            a["origin_rect"] = {"x": float(x0), "y": float(y0), "w": float(tw), "h": float(th)}
                        else:
                            a["origin_rect"] = {"x": 0.0, "y": 0.0, "w": float(a["width"]), "h": float(a["height"])}
                    except Exception:
                        a["origin_rect"] = {"x": 0.0, "y": 0.0, "w": float(a["width"]), "h": float(a["height"])}
                    layers.append({
                        "id": a["slot"], "name": a["slot"], "file": a["file"],
                        "rect": dict(a["origin_rect"]), "origin_rect": dict(a["origin_rect"]),
                        "z": 10 + idx, "visible": True, "group": slot_group(a["slot"]),
                    })
                layout_res = write_layout(appearance_dir, canvas=(cw, ch), layers=layers,
                                          coordinate_space="source", source=src.name)

        unmapped = len(pngs) - len(mapped)
        ps = inspect_appearance_parts(pid, base_dir=app_dir)
        return {
            "ok": True,
            "pack_id": pid,
            "source": src.name,
            "batch": batch,
            "detected_files": len(pngs),
            "mapped_count": len(updates),
            "unmapped_count": max(0, unmapped),
            "skipped": skipped[:10],
            "assigned": assigned,
            "slots_assigned": [a["slot"] for a in assigned],
            "mapping_count": len(full_map),
            "parts_status": ps,
            "layout": layout_res,
            "layout_written": bool(layout_res.get("written")),
            "layout_note": (
                "같은 캔버스 크기의 레이어 PNG 로 인식해 원본 좌표를 보존했습니다(투명 여백만 잘라 rect 로 저장)."
                if layout_res.get("written")
                else "파츠 크기가 제각각이라 원본 위치를 알 수 없어 좌표를 만들지 않았습니다(슬롯 매핑만 갱신). "
                     "원본 좌표를 보존하려면 같은 캔버스 크기의 레이어 PNG 묶음이나 시트 자동 분할을 사용하세요."
            ),
        }
    finally:
        if temp_dir is not None and temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 업로드 (파일 선택 → 서버 저장)
# ---------------------------------------------------------------------------


def save_auto_parts_upload(filename: str, data_base64: str, *, base_dir: Path | None = None) -> Dict[str, Any]:
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    raw_name = str(filename or "").replace("\\", "/").split("/")[-1].strip()
    stem, dot, ext = raw_name.rpartition(".")
    suffix = ("." + ext).lower() if dot else ""
    if suffix not in _ALLOWED_UPLOAD_SUFFIXES:
        raise AutoPartsError("UNSUPPORTED_FILE", "PNG/JPG 파츠 시트 이미지 또는 ZIP 파츠 묶음만 올릴 수 있습니다.")
    safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "_", stem).strip("._")[:40] or "upload"
    text = str(data_base64 or "").strip()
    if not text:
        raise AutoPartsError("EMPTY_UPLOAD", "올린 파일이 비어 있습니다.")
    if text.startswith("data:"):
        _, _, text = text.partition(",")
    text = text.strip()
    max_b64_len = int(MAX_UPLOAD_BYTES * 4 / 3) + 64
    if len(text) > max_b64_len:
        raise AutoPartsError("TOO_LARGE", f"파일이 너무 큽니다(최대 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB).")
    try:
        raw = base64.b64decode(text, validate=True)
    except Exception as exc:
        raise AutoPartsError("BAD_UPLOAD", "파일 데이터를 해석하지 못했습니다(base64).") from exc
    if not raw:
        raise AutoPartsError("EMPTY_UPLOAD", "올린 파일이 비어 있습니다.")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise AutoPartsError("TOO_LARGE", f"파일이 너무 큽니다(최대 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB).")

    if suffix in (".png", ".jpg", ".jpeg"):
        kind = "image"
        try:
            with Image.open(io.BytesIO(raw)) as probe:
                probe.verify()
        except Exception as exc:
            raise AutoPartsError("INVALID_IMAGE", "이미지 파일이 손상되었거나 지원하지 않는 형식입니다.") from exc
    else:
        kind = "zip"
        if not zipfile.is_zipfile(io.BytesIO(raw)):
            raise AutoPartsError("INVALID_ZIP", "ZIP 파일이 손상되었거나 ZIP 형식이 아닙니다.")

    up_dir = app_dir / ".auto_parts_upload"
    up_dir.mkdir(parents=True, exist_ok=True)
    target = up_dir / f"{uuid.uuid4().hex[:8]}_{safe_stem}{suffix}"
    _atomic_write_bytes(target, raw)
    return {
        "ok": True,
        "filename": raw_name,
        "kind": kind,
        "path": str(target),
        "size_bytes": len(raw),
    }


# ---------------------------------------------------------------------------
# AI 이미지 생성 (제미나이 이미지 모델 · 환경변수 키 전용)
# ---------------------------------------------------------------------------


def resolve_image_api_key() -> Tuple[str, str]:
    """이미지 생성 키를 환경변수에서만 찾는다. 반환: (환경변수명, 키). 없으면 ("", "")."""
    for name in IMAGE_API_ENV_CANDIDATES:
        val = (os.environ.get(name) or "").strip()
        if val:
            return name, val
    return "", ""


def resolve_image_model() -> str:
    return (os.environ.get("VTUBER_IMAGE_MODEL") or DEFAULT_IMAGE_MODEL).strip() or DEFAULT_IMAGE_MODEL


def _build_sheet_prompt(description: str, sheet_type: str) -> str:
    tpl = SHEET_TEMPLATES[sheet_type]
    return (
        "You are creating a 2D anime VTuber rigging part sheet as a flat transparent-ready game asset. "
        f"Character description: {description}. "
        f"Layout requirement: {tpl['prompt']} "
        "Pure solid white (#FFFFFF) background, crisp dark line art, clean cel shading, consistent character style and colors, "
        "each piece completely separate and not touching other pieces. "
        "Absolutely no text, no numbers, no labels, no borders, no grid lines, no watermark, no mockup, no full character composite."
    )


def _extract_error_detail(resp: Any, api_key: str, limit: int = 240) -> str:
    detail = ""
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("status") or "")
            elif err:
                detail = str(err)
    except Exception:
        detail = ""
    if not detail:
        detail = str(getattr(resp, "text", "") or "").strip()
    detail = " ".join(detail.split())[:limit]
    if api_key:
        detail = detail.replace(api_key, "***")
    return detail or "세부 메시지 없음"


def _normalize_image_to_png(raw: bytes, mime: str = "") -> bytes:
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
        im = im.convert("RGBA")
    except Exception as exc:
        raise AutoPartsError(
            "BAD_IMAGE",
            f"이미지 생성 API가 반환한 데이터를 이미지로 열 수 없습니다({mime or '알 수 없는 형식'}).",
        ) from exc
    w, h = im.size
    if max(w, h) > MAX_IMAGE_SIDE:
        scale = MAX_IMAGE_SIDE / float(max(w, h))
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def generate_sheet_image(
    description: str,
    sheet_type: str,
    *,
    api_key: str,
    env_name: str,
    model: Optional[str] = None,
    timeout: float = 120.0,
) -> bytes:
    """제미나이 이미지 모델로 파츠 시트 1장(PNG 바이트)을 생성한다. 실패는 AutoPartsError."""
    prompt = _build_sheet_prompt(description, sheet_type)
    use_model = (model or resolve_image_model()).strip() or DEFAULT_IMAGE_MODEL
    url = f"{GEMINI_API_BASE}/{use_model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseModalities": ["IMAGE"]},
    }
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    try:
        resp = httpx.post(url, json=payload, headers=headers, timeout=float(timeout))
    except Exception as exc:
        raise AutoPartsError(
            "NETWORK_ERROR",
            f"이미지 생성 API에 연결하지 못했습니다 ({exc.__class__.__name__}). 인터넷 연결이나 방화벽을 확인해 주세요.",
        ) from exc

    status = int(getattr(resp, "status_code", 0) or 0)
    if status == 429:
        raise AutoPartsError(
            "OUT_OF_QUOTA",
            "이미지 생성 API 할당량이 초과되었습니다(HTTP 429). 오늘 무료 한도를 다 썼다면 내일 다시 시도하거나, "
            "키 없이 바로 되는 '파츠 시트 자동 분할 → 슬롯 배치'를 사용하세요.",
        )
    if status in (401, 403):
        raise AutoPartsError(
            "AUTH_ERROR",
            f"이미지 생성 API가 키를 거부했습니다(HTTP {status}). 환경변수 {env_name} 값을 확인해 주세요.",
        )
    if status >= 400:
        detail = _extract_error_detail(resp, api_key)
        low = detail.lower()
        if "quota" in low or "resource_exhausted" in low or "exceeded" in low:
            raise AutoPartsError(
                "OUT_OF_QUOTA",
                f"이미지 생성 API 할당량이 초과되었습니다(HTTP {status}): {detail}",
            )
        raise AutoPartsError("API_ERROR", f"이미지 생성 API 오류(HTTP {status}): {detail}")

    try:
        data = resp.json()
    except Exception as exc:
        raise AutoPartsError("BAD_RESPONSE", "이미지 생성 API 응답을 해석하지 못했습니다(JSON 아님).") from exc

    if isinstance(data, dict):
        feedback = data.get("promptFeedback") or {}
        candidates = data.get("candidates") or []
        for cand in candidates:
            if not isinstance(cand, dict):
                continue
            content = cand.get("content") or {}
            for part in (content.get("parts") or []):
                if not isinstance(part, dict):
                    continue
                inline = part.get("inlineData") or part.get("inline_data") or {}
                if not isinstance(inline, dict):
                    continue
                b64 = inline.get("data")
                if not b64:
                    continue
                mime = str(inline.get("mimeType") or inline.get("mime_type") or "")
                try:
                    raw = base64.b64decode(b64)
                except Exception:
                    continue
                if raw:
                    return _normalize_image_to_png(raw, mime)
        reason = ""
        if isinstance(feedback, dict):
            reason = str(feedback.get("blockReason") or "")
        if not reason and candidates and isinstance(candidates[0], dict):
            reason = str(candidates[0].get("finishReason") or "")
        raise AutoPartsError(
            "NO_IMAGE",
            f"이미지 생성 응답에 이미지가 없습니다({reason or '이미지 없음'}). "
            "안전 필터에 걸렸거나 설명이 부족할 수 있습니다. 설명을 바꿔 다시 시도해 주세요.",
        )
    raise AutoPartsError("BAD_RESPONSE", "이미지 생성 API 응답 형식이 예상과 다릅니다.")


def generate_parts_with_ai(
    pack_id: str,
    description: str,
    *,
    sheet_types: Optional[List[str]] = None,
    base_dir: Path | None = None,
    model: Optional[str] = None,
    timeout: float = 120.0,
) -> Dict[str, Any]:
    """캐릭터 설명 → AI 파츠 시트 생성 → 자동 분할 → 슬롯 배치. 실패는 숨기지 않는다."""
    pid, app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    desc = str(description or "").strip()
    if len(desc) < 4:
        raise AutoPartsError("EMPTY_DESCRIPTION", "캐릭터 설명을 4자 이상 입력해 주세요 (예: 은발 단발·사파이어 블루 눈·흰 한복 깃의 단정한 2D 버튜버).")
    desc = desc[:1200]

    requested = sheet_types or ["face", "eyes", "mouth", "hair"]
    if isinstance(requested, str):
        requested = [requested]
    clean_types: List[str] = []
    for item in requested:
        key = str(item or "").strip().lower()
        if key not in SHEET_TEMPLATES:
            raise AutoPartsError(
                "UNKNOWN_SHEET_TYPE",
                f"지원하지 않는 시트 종류입니다: {item!r} (지원: {', '.join(SHEET_TYPE_ORDER)})",
            )
        if key not in clean_types:
            clean_types.append(key)
    if not clean_types:
        raise AutoPartsError("NO_SHEET_TYPE", "생성할 파츠 시트 종류를 하나 이상 선택해 주세요.")

    env_name, api_key = resolve_image_api_key()
    if not api_key:
        raise AutoPartsError(
            "NO_API_KEY",
            "이미지 생성 API 키가 없습니다. 환경변수 VTUBER_IMAGE_API_KEY(또는 GEMINI_API_KEY)에 제미나이 API 키를 설정하고 "
            "앱을 다시 시작하면 AI 시트 생성이 켜집니다. 키 없이도 '파츠 시트 자동 분할 → 슬롯 배치'(로컬 무료)는 바로 작동합니다. "
            "아무 파츠도 생성·저장하지 않았습니다.",
        )

    run_id = _now_run_id()
    gen_dir = appearance_dir / ".auto_generation" / run_id
    results: List[Dict[str, Any]] = []
    applied_slots: List[str] = []
    first_error: Optional[AutoPartsError] = None
    stop_error: Optional[AutoPartsError] = None

    for st in clean_types:
        tpl = SHEET_TEMPLATES[st]
        if stop_error is not None:
            results.append({
                "sheet_type": st,
                "label": tpl["label"],
                "ok": False,
                "code": stop_error.code,
                "message": f"앞 단계 실패({stop_error.code})로 이 시트는 요청하지 않았습니다.",
            })
            continue
        try:
            png = generate_sheet_image(
                desc, st, api_key=api_key, env_name=env_name, model=model, timeout=timeout,
            )
            gen_dir.mkdir(parents=True, exist_ok=True)
            gen_path = gen_dir / f"{st}.png"
            _atomic_write_bytes(gen_path, png)
            split_res = split_sheet_to_pack(pid, str(gen_path), sheet_type=st, base_dir=app_dir, apply=True)
            results.append({
                "sheet_type": st,
                "label": tpl["label"],
                "ok": True,
                "detected_cells": split_res["detected_cells"],
                "slots": split_res["slots_assigned"],
                "image_path": str(gen_path),
                "image_url": f"/pack-assets/{pid}/appearance/.auto_generation/{run_id}/{st}.png",
            })
            applied_slots.extend(split_res["slots_assigned"])
        except AutoPartsError as exc:
            if first_error is None:
                first_error = exc
            results.append({
                "sheet_type": st,
                "label": tpl["label"],
                "ok": False,
                "code": exc.code,
                "message": exc.message,
            })
            if exc.code in ("OUT_OF_QUOTA", "AUTH_ERROR", "NETWORK_ERROR"):
                stop_error = exc

    success_count = sum(1 for r in results if r.get("ok"))
    if success_count == 0:
        err = first_error or AutoPartsError("GENERATION_FAILED", "AI 파츠 생성에 실패했습니다.")
        lines = [
            f"- {r['label']}: {r['code']} — {r['message']}"
            for r in results
        ]
        raise AutoPartsError(
            err.code,
            "AI 파츠 시트 생성 실패 — 아무 파츠도 배치하지 않았습니다.\n" + "\n".join(lines),
        )

    ps = inspect_appearance_parts(pid, base_dir=app_dir)
    return {
        "ok": True,
        "pack_id": pid,
        "run_id": run_id,
        "partial": success_count < len(clean_types),
        "results": results,
        "slots_assigned": applied_slots,
        "skipped_sheets": [r["sheet_type"] for r in results if not r.get("ok")],
        "parts_status": ps,
    }


# ---------------------------------------------------------------------------
# 상태 조회
# ---------------------------------------------------------------------------


def get_auto_parts_info(pack_id: str, *, base_dir: Path | None = None) -> Dict[str, Any]:
    pid, app_dir, appearance_dir = _resolve_pack_appearance_dir(pack_id, base_dir)
    env_name, _api_key = resolve_image_api_key()
    ps = inspect_appearance_parts(pid, base_dir=app_dir)
    rig = _read_json_dict(appearance_dir / "rigging.json")
    mapping = rig.get("cut_parts_mapping") if isinstance(rig.get("cut_parts_mapping"), dict) else {}
    model = resolve_image_model()
    if env_name:
        api_note = f"환경변수 {env_name} 감지됨 · 모델 {model}"
    else:
        api_note = (
            "이미지 API 키 없음 — 환경변수 VTUBER_IMAGE_API_KEY(또는 GEMINI_API_KEY)에 제미나이 키를 설정하면 AI 시트 생성이 켜집니다. "
            "키 없이도 파츠 시트 자동 분할(로컬 무료)은 바로 됩니다."
        )
    return {
        "ok": True,
        "pack_id": pid,
        "sheet_types": [
            {"key": k, "label": SHEET_TEMPLATES[k]["label"], "cells": len(SHEET_TEMPLATES[k]["slots"]), "slots": list(SHEET_TEMPLATES[k]["slots"])}
            for k in SHEET_TYPE_ORDER
        ],
        "image_api": {
            "configured": bool(env_name),
            "env_var": env_name,
            "model": model,
            "note": api_note,
        },
        "mapping_count": len(mapping),
        "parts_status": {
            "has_cut_pack": ps["has_cut_pack"],
            "total_pngs": ps["total_pngs"],
            "warning": ps["warning"],
            "missing": ps["missing"],
        },
    }
