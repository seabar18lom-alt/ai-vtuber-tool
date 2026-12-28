"""v3.1.0 — 원본 좌표 보존 자동 파츠 분리(layout·원본 레이어 비파괴) + Studio 레이어 수동 편집 테스트.

- (정상 1) 시트 자동 분할 → 원본 좌표 rect 레이어 + 숨겨진 원본 레이어(픽셀 그대로) + layout 기록, rect 대로 겹치면 원본 재현
- (정상 2) 같은 캔버스 크기의 레이어 PNG 가져오기 → 투명 여백만 잘라 rect 로 원본 좌표 보존 · 크기가 제각각이면 좌표를 지어내지 않음
- (정상 3) Studio 레이어 편집 저장: rect·visible·z·opacity·checklist_key 가 rigging.json 에 저장, 위험 값은 400 차단
- (정상 4) 원본 레이어 복원(숨김 해제 + 분리 레이어 숨김) 상태를 렌더러(layout)가 그대로 따름
- (예외 1) 캘리브레이션된 canvas layout(아키)은 자동 분할이 덮지 않음
- (예외 2) 잘못된 layout 편집 요청(파일 경로 이탈·없는 파일·비수치)은 저장 거부
- (예외 3) 분할 실패(컷 수 불일치) 시 아무 파일도 바뀌지 않음(원본 레이어 포함)
"""
from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parent.parent
from pipeline.auto_parts import (  # noqa: E402
    AutoPartsError,
    ORIGINAL_LAYER_ID,
    import_parts_source,
    split_sheet_to_pack,
    write_layout,
)
from shared import preset_store  # noqa: E402

try:
    import quickjs  # type: ignore  # noqa: F401
    HAS_QUICKJS = True
except Exception:  # pragma: no cover
    HAS_QUICKJS = False


def _setup_pack(root: Path, pack_id: str = "demo", rigging: dict | None = None) -> dict:
    pack_dir = root / "character-pack" / pack_id
    (pack_dir / "appearance" / "parts").mkdir(parents=True, exist_ok=True)
    (pack_dir / "character.json").write_text(json.dumps({"id": pack_id, "display_name": "데모"}, ensure_ascii=False), encoding="utf-8")
    rig = {"renderer_mode": "auto", "eyeSize": 1.0, "cut_parts_mapping": {}} if rigging is None else rigging
    (pack_dir / "appearance" / "rigging.json").write_text(json.dumps(rig, ensure_ascii=False), encoding="utf-8")
    return {"root": root, "pack_dir": pack_dir, "appearance": pack_dir / "appearance"}


def _eyes_sheet(path: Path, size=(1000, 280)) -> Path:
    img = Image.new("RGB", size, (255, 255, 255))
    d = ImageDraw.Draw(img)
    cell_w, cell_h = size[0] // 5, size[1] // 2
    for r in range(2):
        for c in range(5):
            cx, cy = c * cell_w + cell_w // 2, r * cell_h + cell_h // 2
            for dx in (-28, 28):
                d.ellipse([cx + dx - 22, cy - 8, cx + dx + 22, cy + 8], fill=(30, 60, 200), outline=(20, 20, 30), width=2)
    img.save(path, format="PNG")
    return path


def _compose_layers(layers, parts_root: Path, canvas, bg=(255, 255, 255, 255)):
    base = Image.new("RGBA", tuple(canvas), bg)
    for l in sorted(layers, key=lambda x: x.get("z", 0)):
        if not l.get("visible", True):
            continue
        f = l.get("file") or ""
        p = parts_root / f
        if not p.is_file():
            continue
        im = Image.open(p).convert("RGBA")
        r = l["rect"]
        im = im.resize((max(1, int(round(r["w"]))), max(1, int(round(r["h"])))), Image.NEAREST)
        base.alpha_composite(im, (int(round(r["x"])), int(round(r["y"]))))
    return base.convert("RGB")


class TestV310AutoSplitLayout(unittest.TestCase):
    # (정상 1)
    def test_split_sheet_writes_original_coords_layout_and_original_layer(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td))
            sheet = _eyes_sheet(Path(td) / "eyes_sheet.png")
            res = split_sheet_to_pack("demo", str(sheet), sheet_type="eyes", base_dir=ws["root"])
            self.assertTrue(res["ok"])
            self.assertTrue(res["layout_written"])
            self.assertEqual(len(res["slots_assigned"]), 10)
            rig = json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))
            lay = rig["layout"]
            self.assertEqual(lay["coordinate_space"], "source")
            self.assertEqual(lay["canvas"], {"w": 1000, "h": 280})
            self.assertEqual(lay["source"], "eyes_sheet.png")
            layers = lay["layers"]
            self.assertEqual(layers[0]["id"], ORIGINAL_LAYER_ID)
            self.assertEqual(layers[0]["group"], "original")
            self.assertFalse(layers[0]["visible"])
            self.assertTrue(layers[0].get("locked"))
            self.assertEqual(layers[0]["rect"], {"x": 0.0, "y": 0.0, "w": 1000.0, "h": 280.0})
            orig_path = ws["appearance"] / "parts" / layers[0]["file"]
            self.assertTrue(orig_path.is_file())
            # 원본 레이어 픽셀은 원본 시트 그대로(비파괴)
            orig_px = Image.open(orig_path).convert("RGB").tobytes()
            self.assertEqual(orig_px, Image.open(sheet).convert("RGB").tobytes())
            split_layers = layers[1:]
            self.assertEqual([l["id"] for l in split_layers], res["slots_assigned"])
            for l in split_layers:
                self.assertIn("origin_rect", l)
                self.assertEqual(l["origin_rect"], l["rect"])
                p = ws["appearance"] / "parts" / l["file"]
                self.assertTrue(p.is_file())
                w, h = Image.open(p).size
                self.assertAlmostEqual(l["rect"]["w"], w, places=2)
                self.assertAlmostEqual(l["rect"]["h"], h, places=2)
                self.assertIn(l["group"], ("eyes", "iris", "brow", "mouth", "blush", "fx", "hair", "body", "static"))
                # 셀 원본 좌표(그리드)와 일치: 첫 눈은 왼쪽 위 셀 근처
            e0 = split_layers[0]
            self.assertLess(e0["rect"]["x"], 220)
            self.assertLess(e0["rect"]["y"], 160)
            # rect 대로 겹치면(흰 배경 합성) 원본 시트와 거의 같다 — 픽셀을 잘라 버리지 않았다
            comp = _compose_layers(split_layers, ws["appearance"] / "parts", (1000, 280))
            src = Image.open(sheet).convert("RGB")
            import numpy as np
            diff = np.abs(np.array(comp).astype(int) - np.array(src).astype(int)).max(axis=2)
            self.assertGreater(float((diff <= 12).mean()), 0.999, f"reconstruction mismatch {(diff > 12).mean():.4f}")
            # 원본 레이어만 보이게(복원) 하면 원본과 100% 동일
            restore = [dict(layers[0], visible=True)] + [dict(l, visible=False) for l in split_layers]
            comp2 = _compose_layers(restore, ws["appearance"] / "parts", (1000, 280))
            self.assertEqual(np.array(comp2).tobytes(), np.array(src).tobytes())

    # (예외 1) 캘리브레이션된 canvas layout 은 덮지 않음
    def test_split_does_not_overwrite_calibrated_canvas_layout(self):
        with tempfile.TemporaryDirectory() as td:
            calibrated = {"version": 1, "coordinate_space": "canvas", "canvas": {"w": 1024, "h": 1024},
                          "layers": [{"id": "head_base", "file": "common/head.png", "rect": {"x": 1, "y": 2, "w": 3, "h": 4},
                                      "z": 1, "visible": True, "group": "body"}]}
            ws = _setup_pack(Path(td), rigging={"cut_parts_mapping": {}, "layout": calibrated})
            sheet = _eyes_sheet(Path(td) / "eyes_sheet.png")
            res = split_sheet_to_pack("demo", str(sheet), sheet_type="eyes", base_dir=ws["root"])
            self.assertTrue(res["ok"])
            self.assertFalse(res["layout_written"])
            self.assertEqual(res["layout"]["reason"], "calibrated_layout_present")
            self.assertIn("캘리브레이션", res["layout_note"])
            rig = json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))
            self.assertEqual(rig["layout"], calibrated)  # 원본 layout 그대로
            self.assertTrue((ws["appearance"] / "parts" / "auto" / "eyes" / "_original" / "source.png").is_file())
            self.assertEqual(rig["cut_parts_mapping"]["eyes_open"], "auto/eyes/eyes_open.png")

    # (예외 3) 실패 시 아무것도 바뀌지 않음
    def test_failed_split_changes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td))
            sheet = _eyes_sheet(Path(td) / "eyes_sheet.png")
            before = {p.relative_to(ws["appearance"]).as_posix(): p.read_bytes() for p in ws["appearance"].rglob("*") if p.is_file()}
            with self.assertRaises(AutoPartsError) as ctx:
                split_sheet_to_pack("demo", str(sheet), sheet_type="hair", base_dir=ws["root"])
            self.assertEqual(ctx.exception.code, "CELL_COUNT_MISMATCH")
            after = {p.relative_to(ws["appearance"]).as_posix(): p.read_bytes() for p in ws["appearance"].rglob("*") if p.is_file()}
            self.assertEqual(before, after)

    # (정상 2) 같은 캔버스 크기의 레이어 PNG 가져오기
    def test_import_same_canvas_layers_preserves_coordinates(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td))
            src = Path(td) / "layers"
            src.mkdir()
            canvas = (300, 220)
            # 세 레이어 모두 같은 300×220 캔버스: head_base(사각형), eyes_open(점), hair_front(선)
            specs = {
                "head_base": ((40, 30, 160, 150), (250, 220, 205, 255)),
                "eyes_open": ((90, 80, 140, 100), (30, 60, 200, 255)),
                "hair_front": ((50, 20, 250, 70), (220, 220, 235, 255)),
            }
            for slot, (box, color) in specs.items():
                im = Image.new("RGBA", canvas, (0, 0, 0, 0))
                ImageDraw.Draw(im).rectangle(box, fill=color)
                im.save(src / f"{slot}.png")
            res = import_parts_source("demo", str(src), base_dir=ws["root"])
            self.assertTrue(res["ok"])
            self.assertTrue(res["layout_written"], res)
            rig = json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))
            lay = rig["layout"]
            self.assertEqual(lay["canvas"], {"w": 300.0, "h": 220.0})
            self.assertEqual(lay["coordinate_space"], "source")
            by_slot = {l["id"]: l for l in lay["layers"]}
            for slot, (box, _color) in specs.items():
                r = by_slot[slot]["rect"]
                # PIL rectangle 는 끝점 포함 → 알파 bbox 그대로 rect 가 된다
                bx0, by0, bx1, by1 = box
                self.assertEqual((r["x"], r["y"], r["w"], r["h"]), (float(bx0), float(by0), float(bx1 - bx0 + 1), float(by1 - by0 + 1)), slot)
                self.assertEqual(by_slot[slot]["group"], {"head_base": "body", "eyes_open": "eyes", "hair_front": "hair"}[slot])
                w, h = Image.open(ws["appearance"] / "parts" / by_slot[slot]["file"]).size
                self.assertEqual((w, h), (box[2] - box[0] + 1, box[3] - box[1] + 1))
            # rect 대로 겹치면 원본 레이어 합성과 동일
            comp = _compose_layers(lay["layers"], ws["appearance"] / "parts", canvas, bg=(255, 255, 255, 255))
            expected = Image.new("RGB", canvas, (255, 255, 255))
            for l in sorted(lay["layers"], key=lambda x: x["z"]):
                box, color = specs[l["id"]]
                ImageDraw.Draw(expected).rectangle(box, fill=tuple(color[:3]))
            self.assertEqual(comp.tobytes(), expected.tobytes())

    def test_import_different_size_parts_does_not_fabricate_layout(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td))
            src = Path(td) / "tight"
            src.mkdir()
            Image.new("RGBA", (40, 40), (100, 100, 200, 255)).save(src / "eyes_open.png")
            Image.new("RGBA", (60, 30), (200, 100, 100, 255)).save(src / "mouth_X.png")
            res = import_parts_source("demo", str(src), base_dir=ws["root"])
            self.assertTrue(res["ok"])
            self.assertFalse(res["layout_written"])
            self.assertEqual(res["layout"]["reason"], "layers_not_same_canvas")
            self.assertIn("원본 위치를 알 수 없어", res["layout_note"])
            rig = json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))
            self.assertNotIn("layout", rig)
            self.assertEqual(rig["cut_parts_mapping"]["eyes_open"], "imported/tight/eyes_open.png")

    def test_write_layout_preserves_other_keys(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), rigging={"cut_parts_mapping": {"head_base": "x.png"}, "eyeSize": 1.3, "custom": "keep"})
            r = write_layout(ws["appearance"], canvas=(64, 64), layers=[{"id": "head_base", "file": "x.png", "rect": {"x": 1, "y": 2, "w": 10, "h": 20}}], coordinate_space="source")
            self.assertTrue(r["written"])
            rig = json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))
            self.assertEqual(rig["eyeSize"], 1.3)
            self.assertEqual(rig["custom"], "keep")
            self.assertEqual(rig["cut_parts_mapping"], {"head_base": "x.png"})


class TestV310StudioLayerEditing(unittest.TestCase):
    def _open_aki(self, td: Path):
        data_root = td / "data"; presets = td / "Presets"
        res = preset_store.seed_default_preset(presets)
        assert res.get("seeded"), res
        env = {
            "AI_VTUBER_DATA_DIR": str(data_root),
            "AI_VTUBER_PRESETS_DIR": str(presets),
            "AI_VTUBER_PACKS_ROOT": "",
            "AI_VTUBER_SEED_DIR": "",
            "VTUBER_UI": "studio",
            "AI_VTUBER_PRODUCT": "studio",
        }
        from fastapi.testclient import TestClient
        from runtime import server
        from studio import studio_api as _studio_api
        cm = mock.patch.dict(os.environ, env)
        cm.start()
        self.addCleanup(cm.stop)
        cm2 = mock.patch.dict(_studio_api._ACTIVE_PRESET, {"id": ""})
        cm2.start()
        self.addCleanup(cm2.stop)
        client = TestClient(server.app)
        r = client.post("/api/studio/presets/open", json={"preset_id": "aki"})
        self.assertEqual(r.status_code, 200, r.text)
        return client, presets, presets / ".studio-work" / "aki"

    # (정상 3) 레이어 편집 저장 → rigging.json 반영
    def test_studio_save_persists_layer_rect_visible_z_checklist_key(self):
        with tempfile.TemporaryDirectory() as td:
            client, presets, work = self._open_aki(Path(td))
            bundle = client.get("/api/studio/presets/aki/bundle").json()
            lay = json.loads(json.dumps(bundle["appearance"]["layout"]))
            head = next(l for l in lay["layers"] if l["id"] == "head_base")
            head["rect"] = {"x": 200.0, "y": 150.0, "w": 560.0, "h": 580.0}
            head["z"] = 25
            head["checklist_key"] = "face"
            orn = next(l for l in lay["layers"] if l["id"] == "hair_ornament")
            orn["visible"] = False
            orn["opacity"] = 0.5
            orn["z"] = 5
            r = client.post("/api/studio/presets/save", json={"preset_id": "aki", "edits": {"appearance": {"eyeSize": 1.0, "layout": lay}}})
            self.assertEqual(r.status_code, 200, r.text)
            saved = json.loads((work / "appearance" / "rigging.json").read_text(encoding="utf-8"))
            h2 = next(l for l in saved["layout"]["layers"] if l["id"] == "head_base")
            self.assertEqual(h2["rect"], {"x": 200.0, "y": 150.0, "w": 560.0, "h": 580.0})
            self.assertEqual(h2["z"], 25)
            self.assertEqual(h2["checklist_key"], "face")
            o2 = next(l for l in saved["layout"]["layers"] if l["id"] == "hair_ornament")
            self.assertFalse(o2["visible"])
            self.assertAlmostEqual(o2["opacity"], 0.5)
            # 다른 키(cut_parts_mapping) 보존
            self.assertIn("hair_top", saved["cut_parts_mapping"])
            # 다시 열어도 편집값 유지 + 체크리스트에 사용자 지정 레이어 반영
            again = client.get("/api/studio/presets/aki/bundle").json()
            h3 = next(l for l in again["appearance"]["layout"]["layers"] if l["id"] == "head_base")
            self.assertEqual(h3["rect"]["x"], 200.0)
            face_item = next(i for i in again["checklist"]["required_layers"] if i["key"] == "face")
            self.assertTrue(any("지정" in s and "head_base" in s for s in face_item["sources"]))

    # (예외 2) 위험/잘못된 편집은 거부
    def test_studio_rejects_invalid_layout_edits(self):
        with tempfile.TemporaryDirectory() as td:
            client, presets, work = self._open_aki(Path(td))
            bundle = client.get("/api/studio/presets/aki/bundle").json()
            base = json.loads(json.dumps(bundle["appearance"]["layout"]))
            # 1) 경로 이탈 파일
            bad = json.loads(json.dumps(base))
            bad["layers"][1]["file"] = "../../evil.png"
            r = client.post("/api/studio/presets/save", json={"preset_id": "aki", "edits": {"appearance": {"layout": bad}}})
            self.assertEqual(r.status_code, 400)
            # 2) 없는 파일
            bad2 = json.loads(json.dumps(base))
            bad2["layers"][1]["file"] = "common-hair/does_not_exist.png"
            r2 = client.post("/api/studio/presets/save", json={"preset_id": "aki", "edits": {"appearance": {"layout": bad2}}})
            self.assertEqual(r2.status_code, 400)
            # 3) id 중복
            bad3 = json.loads(json.dumps(base))
            bad3["layers"].append(dict(bad3["layers"][1]))
            r3 = client.post("/api/studio/presets/save", json={"preset_id": "aki", "edits": {"appearance": {"layout": bad3}}})
            self.assertEqual(r3.status_code, 400)
            # 저장본은 변하지 않았다
            saved = json.loads((work / "appearance" / "rigging.json").read_text(encoding="utf-8"))
            self.assertEqual(len(saved["layout"]["layers"]), len(base["layers"]))

    # (정상 4) 원본 레이어 복원 상태를 렌더러가 따른다 (quickjs 가 있으면 실제 실행)
    @unittest.skipUnless(HAS_QUICKJS, "quickjs 없음(CI 환경)")
    def test_avatar_js_respects_original_layer_restore_and_layout_edits(self):
        try:
            from tests.test_v303_layout import _run_avatar_js
        except Exception:
            from test_v303_layout import _run_avatar_js
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td))
            sheet = _eyes_sheet(Path(td) / "eyes_sheet.png")
            res = split_sheet_to_pack("demo", str(sheet), sheet_type="eyes", base_dir=ws["root"])
            rig = json.loads((ws["appearance"] / "rigging.json").read_text(encoding="utf-8"))
            # 분할 직후: 원본 레이어 숨김 → 분리 레이어만 그려진다
            ops = _run_avatar_js(rig, {"emotion": "neutral"}, view=(500, 280))
            slots = [o["slot"] for o in ops]
            self.assertNotIn(ORIGINAL_LAYER_ID, slots)
            # neutral 상태에서는 그룹별 활성 variant(eyes_open·iris·brow_neutral)만 그린다
            self.assertEqual(slots, ["eyes_open", "iris", "brow_neutral"])
            self.assertTrue(set(slots).issubset(set(res["slots_assigned"])))
            # 원본 복원: original 만 보이게
            rig2 = json.loads(json.dumps(rig))
            for l in rig2["layout"]["layers"]:
                l["visible"] = (l["id"] == ORIGINAL_LAYER_ID)
            ops2 = _run_avatar_js(rig2, {"emotion": "neutral"}, view=(500, 280))
            self.assertEqual([o["slot"] for o in ops2], [ORIGINAL_LAYER_ID])
            self.assertAlmostEqual(ops2[0]["w"], 500.0, delta=0.5)  # 캔버스 전체 크기

    def test_studio_ui_layer_editing_contract(self):
        js = (ROOT_DIR / "runtime" / "frontend" / "studio.js").read_text(encoding="utf-8")
        for token in ("bindCanvasLayerEditing", "layoutTransform", "screenToCanvas", "layerHitTest",
                      "restoreOriginalLayer", "stepLayerZ", "lay-x", "lay-visible", "lay-reset",
                      "lay-checklistKey", "원본 이미지 레이어 복원/되돌리기", "레이어 편집",
                      "out.layout = JSON.parse(JSON.stringify(lay))", "pointerdown", "pointermove"):
            self.assertIn(token, js, token)
        # 에디터 캔버스는 cls-edit 로 드래그 가능(스튜디오 뷰포트 + 같은 AvatarRenderer)
        self.assertIn('$("studioAvatarCanvas")', js)

    def test_version_and_docs_for_v310(self):
        from runtime.paths import APP_VERSION
        self.assertEqual(APP_VERSION, "3.2.0")
        self.assertTrue((ROOT_DIR / "CHANGELOG_v3.1.0.md").is_file())
        self.assertTrue((ROOT_DIR / "docs" / "release-notes-v3.1.0.md").is_file())


if __name__ == "__main__":
    unittest.main()
