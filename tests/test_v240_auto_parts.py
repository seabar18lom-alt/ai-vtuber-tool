"""AI 버튜버 제작 툴 v2.4.0 — 자동 파츠 생성·분할·배치 테스트.

검증 범위:
- 아키 공통 파츠 기본 번들(41장)로 실제 2D 파츠 렌더 조건 충족
- 파츠 시트 이미지 자동 분할(5종 템플릿 자동 감지·슬롯 배치·rigging.json 매핑·원자 저장)
- 컷 수 불일치 시 아무것도 저장하지 않음
- 잘라 둔 파츠 ZIP/폴더 자동 매핑 + ZIP 경로 조작 차단
- 업로드 파일 검증(형식/손상/용량/파일명 정리)
- AI 시트 생성: 키 없음(NO_API_KEY) / 할당량 초과(OUT_OF_QUOTA, 429) / 성공 모의 응답 → 자동 배치
- `/api/parts/auto/*` 엔드포인트
- v2.4.0 UX 수정(마이크 오류 코드 안내, 채팅 버튼 줄바꿈 방지, 자동 파츠 UI 요소) 소스 검증
"""
from __future__ import annotations

import base64
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.auto_parts import (  # noqa: E402
    AutoPartsError,
    DEFAULT_AKI_FILE_MAP,
    SHEET_TEMPLATES,
    SHEET_TYPE_ORDER,
    generate_parts_with_ai,
    get_auto_parts_info,
    import_parts_source,
    save_auto_parts_upload,
    split_sheet_to_pack,
)
from runtime.pack_loader import CORE_RENDER_SLOTS, get_pack, inspect_appearance_parts  # noqa: E402
from runtime.server import app  # noqa: E402


def _make_minimal_png(width: int = 8, height: int = 8) -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw_scanlines = b"".join(b"\x00" + b"\x00\x00\x00\x00" * width for _ in range(height))
    idat = zlib.compress(raw_scanlines)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _setup_pack(root: Path, pack_id: str = "demo", rigging: dict | None = None) -> dict:
    pack_dir = root / "character-pack" / pack_id
    (pack_dir / "appearance" / "parts").mkdir(parents=True, exist_ok=True)
    (pack_dir / "character.json").write_text(
        json.dumps({"id": pack_id, "display_name": "데모"}, ensure_ascii=False), encoding="utf-8"
    )
    rig = {"renderer_mode": "auto", "eyeSize": 1.15, "cut_parts_mapping": {}} if rigging is None else rigging
    (pack_dir / "appearance" / "rigging.json").write_text(json.dumps(rig, ensure_ascii=False), encoding="utf-8")
    return {"root": root, "pack_id": pack_id, "pack_dir": pack_dir, "appearance": pack_dir / "appearance"}


def _new_sheet(cols: int, rows: int, cell_w: int, cell_h: int) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (cols * cell_w, rows * cell_h), (255, 255, 255))
    return img, ImageDraw.Draw(img)


def _cell_center(r: int, c: int, cell_w: int, cell_h: int) -> tuple[int, int]:
    return c * cell_w + cell_w // 2, r * cell_h + cell_h // 2


def build_sheet_image(sheet_type: str) -> Image.Image:
    """Pillow 로 각 템플릿 모양의 테스트용 파츠 시트(흰 배경)를 그린다."""
    if sheet_type == "face":
        img, d = _new_sheet(2, 1, 420, 360)
        cx, cy = _cell_center(0, 0, 420, 360)
        d.ellipse([cx - 120, cy - 150, cx + 120, cy + 150], fill=(250, 220, 205), outline=(60, 40, 40), width=4)
        cx, cy = _cell_center(0, 1, 420, 360)
        d.ellipse([cx - 30, cy - 50, cx + 30, cy + 50], fill=(250, 220, 205), outline=(60, 40, 40), width=4)
    elif sheet_type == "eyes":
        img, d = _new_sheet(5, 2, 200, 140)
        for r in range(2):
            for c in range(5):
                cx, cy = _cell_center(r, c, 200, 140)
                h = 14 if r == 0 else 10
                for dx in (-28, 28):
                    d.ellipse([cx + dx - 22, cy - h // 2, cx + dx + 22, cy + h // 2], fill=(30, 60, 200), outline=(20, 20, 30), width=2)
    elif sheet_type == "mouth":
        img, d = _new_sheet(5, 2, 200, 140)
        for r in range(2):
            for c in range(5):
                cx, cy = _cell_center(r, c, 200, 140)
                d.ellipse([cx - 30, cy - 18, cx + 30, cy + 18], fill=(180, 60, 90), outline=(60, 20, 30), width=2)
    elif sheet_type == "hair":
        img, d = _new_sheet(3, 2, 220, 170)
        for r in range(2):
            for c in range(3):
                cx, cy = _cell_center(r, c, 220, 170)
                d.ellipse([cx - 30, cy - 45, cx + 30, cy + 45], fill=(225, 225, 240), outline=(80, 80, 110), width=3)
    elif sheet_type == "expressions":
        img, d = _new_sheet(5, 3, 180, 140)
        count = 0
        for r in range(3):
            for c in range(5):
                if count >= len(SHEET_TEMPLATES["expressions"]["slots"]):
                    break
                cx, cy = _cell_center(r, c, 180, 140)
                d.ellipse([cx - 24, cy - 20, cx + 24, cy + 20], fill=(240, 150, 170), outline=(90, 30, 50), width=2)
                count += 1
    else:
        raise ValueError(sheet_type)
    return img


def _sheet_png_bytes(sheet_type: str) -> bytes:
    buf = io.BytesIO()
    build_sheet_image(sheet_type).save(buf, format="PNG")
    return buf.getvalue()


class _FakeResp:
    def __init__(self, status_code: int = 200, payload=None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class TestV240BundledAkiParts(unittest.TestCase):
    def test_aki_pack_ships_real_cut_parts_ready_to_render(self):
        ps = inspect_appearance_parts("aki")
        self.assertTrue(ps["has_cut_pack"], ps.get("warning"))
        self.assertGreaterEqual(ps["total_pngs"], 41)
        self.assertEqual(ps["missing"], [])
        self.assertEqual(ps["warning"], "")

        pack = get_pack("aki")
        mapping = pack["appearance"].get("cut_parts_mapping") or {}
        for slot in CORE_RENDER_SLOTS:
            rel = mapping.get(slot)
            self.assertIn(rel, ps["files"], f"{slot} -> {rel} 파일이 parts 에 없음")
            self.assertTrue(ps["files"][rel].startswith("/pack-assets/aki/"))
        # 대표 슬롯 파일이 실제 PNG(시그니처 확인)
        target = ROOT_DIR / "character-pack" / "aki" / "appearance" / "parts" / "aki-live2d-parts-cut-common" / "common-face-eyes" / "01_01.png"
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

        info = get_auto_parts_info("aki")
        self.assertTrue(info["parts_status"]["has_cut_pack"])
        self.assertEqual([x["key"] for x in info["sheet_types"]], list(SHEET_TYPE_ORDER))


class TestV240SheetSplit(unittest.TestCase):
    def test_auto_detect_all_templates_and_apply_updates_mapping(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            for st in ("face", "eyes", "mouth", "hair", "expressions"):
                sheet_path = ws["root"] / f"{st}_sheet.png"
                sheet_path.write_bytes(_sheet_png_bytes(st))
                res = split_sheet_to_pack("demo", str(sheet_path), sheet_type="auto", base_dir=ws["root"])
                self.assertTrue(res["ok"])
                self.assertEqual(res["sheet_type"], st, f"자동 감지 실패: {res}")
                self.assertEqual(res["slots_assigned"], SHEET_TEMPLATES[st]["slots"])
                self.assertEqual(res["detected_cells"], len(SHEET_TEMPLATES[st]["slots"]))
                for item in res["assigned"]:
                    out_file = ws["appearance"] / "parts" / item["file"]
                    self.assertTrue(out_file.is_file())
                    self.assertEqual(out_file.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
                    with Image.open(out_file) as im:
                        self.assertEqual(im.mode, "RGBA")
                        # 흰 배경이 투명으로 바뀌었는지(모서리 알파 0) 확인
                        self.assertEqual(im.getchannel("A").getpixel((0, 0)), 0)

            rig = json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))
            self.assertEqual(rig["eyeSize"], 1.15)  # 기존 설정 보존
            mapping = rig["cut_parts_mapping"]
            self.assertEqual(mapping["eyes_open"], "auto/eyes/eyes_open.png")
            self.assertEqual(mapping["mouth_happy"], "auto/mouth/mouth_happy.png")
            self.assertEqual(mapping["hair_ornament"], "auto/hair/hair_ornament.png")
            self.assertEqual(mapping["anger_mark"], "auto/expressions/anger_mark.png")

            # 4종 핵심 시트(얼굴·눈·입·머리) 배치 후 렌더 가능 상태가 되어야 한다.
            ps = inspect_appearance_parts("demo", base_dir=ws["root"])
            self.assertTrue(ps["has_cut_pack"], ps.get("warning"))
            self.assertIn("auto/eyes/eyes_open.png", ps["files"])
            self.assertEqual(len(ps["missing"]), 0)

    def test_cell_count_mismatch_and_unknown_layout_write_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo", rigging={"cut_parts_mapping": {"eyes_open": "x/y.png"}})
            before = (ws["appearance"] / "rigging.json").read_text(encoding="utf-8")
            eyes_sheet = ws["root"] / "eyes.png"
            eyes_sheet.write_bytes(_sheet_png_bytes("eyes"))

            with self.assertRaises(AutoPartsError) as ctx:
                split_sheet_to_pack("demo", str(eyes_sheet), sheet_type="hair", base_dir=ws["root"])
            self.assertEqual(ctx.exception.code, "CELL_COUNT_MISMATCH")
            self.assertIn("6컷", ctx.exception.message)
            self.assertFalse((ws["appearance"] / "parts" / "auto").exists())
            self.assertEqual((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"), before)

            # 지원 템플릿이 아닌 컷 수(3개) → auto 감지 실패, 역시 아무것도 저장하지 않음
            img = Image.new("RGB", (600, 200), (255, 255, 255))
            d = ImageDraw.Draw(img)
            for i in range(3):
                d.ellipse([i * 200 + 60, 60, i * 200 + 140, 140], fill=(20, 20, 20))
            three = ws["root"] / "three.png"
            img.save(three)
            with self.assertRaises(AutoPartsError) as ctx2:
                split_sheet_to_pack("demo", str(three), sheet_type="auto", base_dir=ws["root"])
            self.assertIn(ctx2.exception.code, ("UNKNOWN_SHEET_LAYOUT", "CELL_COUNT_MISMATCH"))
            self.assertFalse((ws["appearance"] / "parts" / "auto").exists())
            self.assertEqual((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"), before)

    def test_source_path_traversal_and_missing_file_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            with self.assertRaises(AutoPartsError) as ctx:
                split_sheet_to_pack("demo", "../escape.png", base_dir=ws["root"])
            self.assertEqual(ctx.exception.code, "INVALID_PATH")
            with self.assertRaises(AutoPartsError) as ctx2:
                split_sheet_to_pack("demo", str(ws["root"] / "nope.png"), base_dir=ws["root"])
            self.assertEqual(ctx2.exception.code, "NOT_FOUND")


class TestV240ImportAndUpload(unittest.TestCase):
    def test_import_zip_aki_structure_slot_names_and_traversal_block(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo", rigging={"cut_parts_mapping": {}})
            png = _make_minimal_png(12, 12)
            zip_path = ws["root"] / "aki-live2d-parts-cut-common.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                for rel in list(DEFAULT_AKI_FILE_MAP.keys())[:6]:
                    zf.writestr(f"aki-live2d-parts-cut-common/{rel}", png)
                zf.writestr("aki-live2d-parts-cut-common/_preview/skip_me.png", png)
                zf.writestr("../../evil_escape.png", png)
                zf.writestr("notes/readme.txt", "ignore")

            res = import_parts_source("demo", str(zip_path), base_dir=ws["root"])
            self.assertTrue(res["ok"])
            self.assertEqual(res["mapped_count"], 6)
            self.assertIn("head_base", res["slots_assigned"])
            self.assertIn("eyes_open", res["slots_assigned"])
            self.assertNotIn("brow_calm", res["slots_assigned"])  # ZIP 에 넣지 않은 슬롯
            self.assertFalse((ws["root"].parent / "evil_escape.png").exists())
            self.assertFalse(any("_preview" in str(p) for p in ws["appearance"].rglob("*.png")))
            rig = json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))
            self.assertEqual(rig["cut_parts_mapping"]["head_base"], "imported/aki-live2d-parts-cut-common/head_base.png")

    def test_import_folder_with_slot_filenames_and_no_match_error(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            png = _make_minimal_png(10, 10)
            src_dir = ws["root"] / "my_parts"
            (src_dir / "sub").mkdir(parents=True)
            (src_dir / "sub" / "eyes_open.png").write_bytes(png)
            (src_dir / "hair_front.png").write_bytes(png)
            (src_dir / "unknown_thing.png").write_bytes(png)
            res = import_parts_source("demo", str(src_dir), base_dir=ws["root"])
            self.assertEqual(sorted(res["slots_assigned"]), ["eyes_open", "hair_front"])
            self.assertEqual(res["unmapped_count"], 1)

            bad_dir = ws["root"] / "bad_parts"
            bad_dir.mkdir()
            (bad_dir / "aaa.png").write_bytes(png)
            with self.assertRaises(AutoPartsError) as ctx:
                import_parts_source("demo", str(bad_dir), base_dir=ws["root"])
            self.assertEqual(ctx.exception.code, "NO_SLOT_MATCH")

    def test_upload_validation_and_filename_sanitize(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            png_b64 = base64.b64encode(_make_minimal_png(10, 10)).decode("ascii")
            res = save_auto_parts_upload("../../evil name!!.PNG", png_b64, base_dir=root)
            self.assertEqual(res["kind"], "image")
            saved = Path(res["path"])
            self.assertTrue(saved.is_file())
            self.assertEqual(saved.parent.name, ".auto_parts_upload")
            self.assertNotIn("..", saved.name)

            with self.assertRaises(AutoPartsError) as c1:
                save_auto_parts_upload("script.exe", png_b64, base_dir=root)
            self.assertEqual(c1.exception.code, "UNSUPPORTED_FILE")
            with self.assertRaises(AutoPartsError) as c2:
                save_auto_parts_upload("broken.png", base64.b64encode(b"not a png").decode("ascii"), base_dir=root)
            self.assertEqual(c2.exception.code, "INVALID_IMAGE")
            with self.assertRaises(AutoPartsError) as c3:
                save_auto_parts_upload("broken.zip", base64.b64encode(b"not a zip").decode("ascii"), base_dir=root)
            self.assertEqual(c3.exception.code, "INVALID_ZIP")
            with self.assertRaises(AutoPartsError) as c4:
                save_auto_parts_upload("empty.png", "", base_dir=root)
            self.assertEqual(c4.exception.code, "EMPTY_UPLOAD")


class TestV240AiGenerate(unittest.TestCase):
    def _clear_key_env(self):
        return mock.patch.dict(
            os.environ,
            {"VTUBER_IMAGE_API_KEY": "", "GEMINI_API_KEY": "", "VTUBER_API_KEY": ""},
        )

    def test_no_api_key_reports_honestly_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            with self._clear_key_env():
                with self.assertRaises(AutoPartsError) as ctx:
                    generate_parts_with_ai("demo", "은발 단발 사파이어 블루 눈의 2D 버튜버", base_dir=ws["root"])
            self.assertEqual(ctx.exception.code, "NO_API_KEY")
            self.assertIn("VTUBER_IMAGE_API_KEY", ctx.exception.message)
            self.assertFalse((ws["appearance"].parent / ".auto_generation").exists())
            self.assertEqual(list(ws["appearance"].rglob("*.png")), [])
            self.assertEqual(json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))["cut_parts_mapping"], {})

    def test_quota_429_reports_out_of_quota_without_placeholders(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            env = {"VTUBER_IMAGE_API_KEY": "test-key-do-not-log", "GEMINI_API_KEY": "", "VTUBER_API_KEY": ""}
            fake_429 = _FakeResp(429, {"error": {"message": "Resource has been exhausted (quota) for test-key-do-not-log"}})
            with mock.patch.dict(os.environ, env), mock.patch("pipeline.auto_parts.httpx.post", return_value=fake_429) as post:
                with self.assertRaises(AutoPartsError) as ctx:
                    generate_parts_with_ai("demo", "은발 단발 사파이어 블루 눈의 2D 버튜버", sheet_types=["eyes", "mouth"], base_dir=ws["root"])
            self.assertEqual(ctx.exception.code, "OUT_OF_QUOTA")
            self.assertIn("429", ctx.exception.message)
            self.assertNotIn("test-key-do-not-log", ctx.exception.message)  # 키 비노출
            self.assertEqual(post.call_count, 1)  # 할당량 초과 후에는 남은 시트를 호출하지 않음
            self.assertEqual(list(ws["appearance"].rglob("*.png")), [])
            self.assertEqual(json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))["cut_parts_mapping"], {})

    def test_mock_success_response_splits_and_assigns_slots(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            env = {"VTUBER_IMAGE_API_KEY": "test-key-123", "GEMINI_API_KEY": "", "VTUBER_API_KEY": ""}
            sheet_b64 = base64.b64encode(_sheet_png_bytes("eyes")).decode("ascii")
            payload = {
                "candidates": [{
                    "content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": sheet_b64}}]},
                }]
            }
            with mock.patch.dict(os.environ, env), mock.patch(
                "pipeline.auto_parts.httpx.post", return_value=_FakeResp(200, payload)
            ) as post:
                res = generate_parts_with_ai(
                    "demo", "은발 단발 사파이어 블루 눈의 2D 버튜버", sheet_types=["eyes"], base_dir=ws["root"]
                )
            self.assertTrue(res["ok"])
            self.assertFalse(res["partial"])
            self.assertEqual(res["slots_assigned"], SHEET_TEMPLATES["eyes"]["slots"])
            self.assertTrue(res["results"][0]["ok"])
            self.assertTrue(Path(res["results"][0]["image_path"]).is_file())
            # 요청 내용 검증: 모델 URL, 환경변수 키 헤더, 설명·레이아웃 프롬프트 포함
            args, kwargs = post.call_args
            self.assertTrue(args[0].endswith(":generateContent"))
            self.assertEqual(kwargs["headers"]["x-goog-api-key"], "test-key-123")
            sent_text = kwargs["json"]["contents"][0]["parts"][0]["text"]
            self.assertIn("은발 단발 사파이어 블루 눈의 2D 버튜버", sent_text)
            self.assertIn("10 separate pieces", sent_text)
            rig = json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))
            self.assertEqual(rig["cut_parts_mapping"]["eyes_open"], "auto/eyes/eyes_open.png")

    def test_mock_image_with_wrong_layout_is_not_assigned(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            env = {"VTUBER_IMAGE_API_KEY": "test-key-123", "GEMINI_API_KEY": "", "VTUBER_API_KEY": ""}
            wrong_sheet_b64 = base64.b64encode(_sheet_png_bytes("hair")).decode("ascii")  # 6컷인데 eyes 요청
            payload = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": wrong_sheet_b64}}]}}]}
            with mock.patch.dict(os.environ, env), mock.patch(
                "pipeline.auto_parts.httpx.post", return_value=_FakeResp(200, payload)
            ):
                with self.assertRaises(AutoPartsError) as ctx:
                    generate_parts_with_ai("demo", "테스트 캐릭터 설명", sheet_types=["eyes"], base_dir=ws["root"])
            self.assertEqual(ctx.exception.code, "CELL_COUNT_MISMATCH")
            self.assertEqual(json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))["cut_parts_mapping"], {})
            self.assertFalse((ws["appearance"] / "parts" / "auto").exists())

    def test_no_image_in_response_reports_no_image(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            env = {"VTUBER_IMAGE_API_KEY": "test-key-123", "GEMINI_API_KEY": "", "VTUBER_API_KEY": ""}
            payload = {"candidates": [{"finishReason": "SAFETY", "content": {"parts": [{"text": "blocked"}]}}]}
            with mock.patch.dict(os.environ, env), mock.patch(
                "pipeline.auto_parts.httpx.post", return_value=_FakeResp(200, payload)
            ):
                with self.assertRaises(AutoPartsError) as ctx:
                    generate_parts_with_ai("demo", "테스트 캐릭터 설명", sheet_types=["face"], base_dir=ws["root"])
            self.assertEqual(ctx.exception.code, "NO_IMAGE")
            self.assertIn("SAFETY", ctx.exception.message)


class TestV240ApiEndpoints(unittest.TestCase):
    def test_api_info_upload_split_import_and_error_codes(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            client = TestClient(app)

            with mock.patch("runtime.server.resolve_app_dir", return_value=ws["root"]), mock.patch.dict(
                os.environ, {"VTUBER_IMAGE_API_KEY": "", "GEMINI_API_KEY": "", "VTUBER_API_KEY": ""}
            ):
                info = client.get("/api/parts/auto/info?pack=demo")
                self.assertEqual(info.status_code, 200)
                body = info.json()
                self.assertEqual(len(body["sheet_types"]), 5)
                self.assertFalse(body["image_api"]["configured"])
                self.assertIn("VTUBER_IMAGE_API_KEY", body["image_api"]["note"])

                # 업로드 → 분할 → 매핑 갱신
                sheet_b64 = base64.b64encode(_sheet_png_bytes("eyes")).decode("ascii")
                up = client.post("/api/parts/auto/upload", json={"filename": "eyes_sheet.png", "data_base64": sheet_b64})
                self.assertEqual(up.status_code, 200)
                uploaded_path = up.json()["path"]

                r = client.post(
                    "/api/parts/auto/split",
                    json={"pack_id": "demo", "source_path": uploaded_path, "sheet_type": "auto"},
                )
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["sheet_type"], "eyes")
                self.assertEqual(len(r.json()["slots_assigned"]), 10)
                self.assertTrue((ws["appearance"] / "parts" / "auto" / "eyes" / "eyes_open.png").is_file())

                # 컷 수 불일치 → 400 + 구조화된 코드, 파일 변화 없음
                r_bad = client.post(
                    "/api/parts/auto/split",
                    json={"pack_id": "demo", "source_path": uploaded_path, "sheet_type": "hair"},
                )
                self.assertEqual(r_bad.status_code, 400)
                self.assertEqual(r_bad.json()["code"], "CELL_COUNT_MISMATCH")
                self.assertTrue(r_bad.json()["detail"])

                # AI 생성 키 없음 → 400 NO_API_KEY (가짜 파츠 없음)
                r_ai = client.post(
                    "/api/parts/auto/generate",
                    json={"pack_id": "demo", "description": "테스트 캐릭터 설명", "sheet_types": ["face"]},
                )
                self.assertEqual(r_ai.status_code, 400)
                self.assertEqual(r_ai.json()["code"], "NO_API_KEY")
                self.assertFalse((ws["appearance"] / "parts" / "auto" / "face").exists())

                # 잘못된 ZIP 업로드는 400
                bad_zip = client.post(
                    "/api/parts/auto/upload",
                    json={"filename": "x.zip", "data_base64": base64.b64encode(b"not zip").decode("ascii")},
                )
                self.assertEqual(bad_zip.status_code, 400)
                self.assertEqual(bad_zip.json()["code"], "INVALID_ZIP")

                # ZIP 업로드 → import
                zbuf = io.BytesIO()
                with zipfile.ZipFile(zbuf, "w") as zf:
                    zf.writestr("mycut/eyes_open.png", _make_minimal_png(8, 8))
                    zf.writestr("mycut/hair_front.png", _make_minimal_png(8, 8))
                zup = client.post(
                    "/api/parts/auto/upload",
                    json={"filename": "my_parts.zip", "data_base64": base64.b64encode(zbuf.getvalue()).decode("ascii")},
                )
                self.assertEqual(zup.status_code, 200)
                self.assertEqual(zup.json()["kind"], "zip")
                imp = client.post("/api/parts/auto/import", json={"pack_id": "demo", "source_path": zup.json()["path"]})
                self.assertEqual(imp.status_code, 200, imp.text)
                self.assertEqual(sorted(imp.json()["slots_assigned"]), ["eyes_open", "hair_front"])

                # 경로 조작 차단
                r_esc = client.post(
                    "/api/parts/auto/split",
                    json={"pack_id": "demo", "source_path": "../secret.png", "sheet_type": "auto"},
                )
                self.assertEqual(r_esc.status_code, 400)
                self.assertEqual(r_esc.json()["code"], "INVALID_PATH")


class TestV240FrontendUxFixes(unittest.TestCase):
    def test_mic_error_codes_mapped_and_chat_buttons_nowrap_and_auto_parts_ui(self):
        app_js = (ROOT_DIR / "runtime" / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("e.error", app_js)
        for code in ("not-allowed", "service-not-allowed", "network", "no-speech", "audio-capture"):
            self.assertIn(f'"{code}"', app_js, f"마이크 오류 코드 안내 누락: {code}")
        self.assertIn("127.0.0.1:8765", app_js)

        css = (ROOT_DIR / "runtime" / "frontend" / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".chat-input-row button", css)
        rule_idx = css.index(".chat-input-row button")
        rule = css[rule_idx:rule_idx + 120]
        self.assertIn("white-space: nowrap", rule)
        self.assertIn("flex-shrink: 0", rule)

        html = (ROOT_DIR / "runtime" / "frontend" / "index.html").read_text(encoding="utf-8")
        for el_id in ("autoPartsCard", "autoPartsSheetFile", "autoPartsSplitBtn", "autoPartsGenerateBtn", "autoPartsImportBtn", "autoPartsApiStatus"):
            self.assertIn(f'id="{el_id}"', html)
        self.assertIn("v3.2.0", html)
        for fn in ("/api/parts/auto/split", "/api/parts/auto/import", "/api/parts/auto/generate", "/api/parts/auto/upload", "/api/parts/auto/info"):
            self.assertIn(fn, app_js)


if __name__ == "__main__":
    unittest.main()
