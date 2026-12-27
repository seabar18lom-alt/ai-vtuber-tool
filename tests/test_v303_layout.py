"""v3.0.3 — 원본 캔버스 좌표 보존 레이아웃(layout) 스키마 · AvatarRenderer 데이터 주도 렌더 · 아키 캘리브레이션 · layout 자동 병합 테스트.

- (정상 1) 아키 rigging.json layout 스키마: canvas·layers·rect 수치·z 순서·파일 존재·아호게 제거 파일
- (정상 2) AvatarRenderer 가 layout 의 rect 를 그대로 그린다(quickjs 로 avatar.js 실제 실행 교차검증 · 없으면 skip)
- (정상 3) layout 이 없는 옛 팩은 하드코딩 좌표 폴백을 그대로 사용(호환)
- (예외 1) 구버전 aki rigging.json(layout 없음·아호게 포함 hair_top 매핑) → repair 가 layout 병합 + 사용자 키 보존 + 멱등
- (예외 2) Runtime 읽기 전용(allow_write=False)에서는 layout 병합도 하지 않음
- (예외 3) 체크리스트는 참고용(advisory) — 부족해도 내보내기/작업을 막지 않음
- 시드 빌드에 layout·아호게 제거 파츠 포함, 버전·문서 계약
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
from shared import preset_store  # noqa: E402

PARTS_ROOT = ROOT_DIR / "character-pack" / "aki" / "appearance" / "parts"
NESTED = PARTS_ROOT / "aki-live2d-parts-cut-common"
AKI_RIG = ROOT_DIR / "character-pack" / "aki" / "appearance" / "rigging.json"
AVATAR_JS = ROOT_DIR / "runtime" / "frontend" / "avatar.js"

try:  # 선택: 로컬 검증용 JS 엔진(CI 필수 아님)
    import quickjs  # type: ignore  # noqa: F401
    HAS_QUICKJS = True
except Exception:  # pragma: no cover
    HAS_QUICKJS = False


def _aki_layout():
    rig = json.loads(AKI_RIG.read_text(encoding="utf-8"))
    return rig, rig.get("layout") or {}


def _layer(layout, slot):
    for item in layout.get("layers") or []:
        if item.get("id") == slot:
            return item
    raise AssertionError(f"layout 에 {slot} 레이어가 없습니다")


def _run_avatar_js(rigging: dict, state: dict | None = None, view=(540, 720)):
    """avatar.js 를 quickjs 로 실제 실행해 _renderCutParts 의 drawImage 호출을 기록한다."""
    import quickjs

    state = state or {}
    js_src = AVATAR_JS.read_text(encoding="utf-8")
    harness = r"""
    var __ops = [];
    var window = globalThis;
    window.innerWidth = 1280; window.innerHeight = 720;
    window.addEventListener = function(){};
    function requestAnimationFrame(){}
    function Image(){ this.complete = true; this.naturalWidth = 100; this.naturalHeight = 100; this.src=''; }
    var performance = { now: function(){ return 0; } };
    function Mat(){ return { a:1, b:0, c:0, d:1, e:0, f:0 }; }
    function mul(m, n){ return { a: m.a*n.a + m.c*n.b, b: m.b*n.a + m.d*n.b, c: m.a*n.c + m.c*n.d, d: m.b*n.c + m.d*n.d, e: m.a*n.e + m.c*n.f + m.e, f: m.b*n.e + m.d*n.f + m.f }; }
    function makeCtx(){
      var st = { m: Mat() }; var stack = [];
      var ctx = {
        globalAlpha: 1,
        save: function(){ stack.push({ m: {a:st.m.a,b:st.m.b,c:st.m.c,d:st.m.d,e:st.m.e,f:st.m.f}, alpha: ctx.globalAlpha }); },
        restore: function(){ var s = stack.pop(); st = { m: s.m }; ctx.globalAlpha = s.alpha; },
        translate: function(x,y){ st.m = mul(st.m, {a:1,b:0,c:0,d:1,e:x,f:y}); },
        scale: function(a,b){ st.m = mul(st.m, {a:a,b:0,c:0,d:b,e:0,f:0}); },
        rotate: function(r){ var c=Math.cos(r), s=Math.sin(r); st.m = mul(st.m, {a:c,b:s,c:-s,d:c,e:0,f:0}); },
        drawImage: function(img, x, y, w, h){
          var m = st.m;
          var pts = [[x,y],[x+w,y],[x,y+h],[x+w,y+h]].map(function(p){ return [m.a*p[0]+m.c*p[1]+m.e, m.b*p[0]+m.d*p[1]+m.f]; });
          var xs = pts.map(function(p){return p[0];}), ys = pts.map(function(p){return p[1];});
          __ops.push({ slot: img.__slot, x: Math.min.apply(null,xs), y: Math.min.apply(null,ys),
                       w: Math.max.apply(null,xs)-Math.min.apply(null,xs), h: Math.max.apply(null,ys)-Math.min.apply(null,ys),
                       rot: Math.atan2(m.b, m.a), alpha: ctx.globalAlpha });
        },
        clearRect: function(){}, fillRect: function(){}, fill: function(){}, beginPath: function(){}, arc: function(){},
        moveTo: function(){}, lineTo: function(){}, quadraticCurveTo: function(){}, ellipse: function(){}, stroke: function(){}, closePath: function(){}
      };
      return ctx;
    }
    function runRender(rig, state, W, H){
      __ops = [];
      var __recCtx = makeCtx();
      var canvas = { width: W, height: H, getContext: function(){ return __recCtx; } };
      var r = new window.AvatarRenderer(canvas, {});
      r.rigging = Object.assign({}, r.rigging, rig);
      r.partsStatus = { has_cut_pack: true, files: {} };
      r.cutImages = {};
      var slots = {};
      if (rig.cut_parts_mapping) for (var k in rig.cut_parts_mapping) slots[k] = 1;
      if (rig.layout && rig.layout.layers) rig.layout.layers.forEach(function(l){ slots[l.id] = 1; });
      slots.sparkle = 1; slots.tear = 1; slots.anger_mark = 1; slots.blush = 1; slots.blush_shy = 1;
      for (var s in slots) { var im = new Image(); im.__slot = s; r.cutImages[s] = im; }
      r.elapsed = 0; r.pointerX = 0; r.pointerY = 0;
      r.emotion = state.emotion || 'neutral'; r.emotionBlend = 1.0;
      r.eyeFrameState = state.eyeFrameState || 'open'; r.eyeOpenValue = state.eyeOpenValue === undefined ? 1 : state.eyeOpenValue;
      r.mouthFrameState = state.mouthFrameState || 'closed'; r.mouthOpenValue = state.mouthOpenValue || 0;
      r.viseme = state.viseme || 'X'; r.squashTimer = 0;
      r._renderCutParts(__recCtx, W, H);
      return JSON.stringify(__ops);
    }
    """
    ctx = quickjs.Context()
    ctx.eval(harness)
    ctx.eval(js_src)
    ctx.set("__rig", json.dumps(rigging))
    ctx.set("__state", json.dumps(state))
    ctx.set("__W", view[0]); ctx.set("__H", view[1])
    return json.loads(ctx.eval("runRender(JSON.parse(__rig), JSON.parse(__state), __W, __H)"))


def _seed_aki(tmp: Path) -> Path:
    presets = tmp / "Presets"
    res = preset_store.seed_default_preset(presets)
    assert res.get("seeded"), res
    return presets


class TestV303AkiLayoutSchema(unittest.TestCase):
    # (정상 1) 아키 layout 스키마·좌표·파일
    def test_aki_rigging_layout_schema_and_calibration(self):
        rig, lay = _aki_layout()
        self.assertEqual(lay.get("version"), 1)
        self.assertEqual(lay.get("coordinate_space"), "canvas")
        self.assertEqual(lay["canvas"], {"w": 1024, "h": 1024})
        self.assertIn("fit", lay)
        self.assertGreater(lay["fit"]["scale"], 1.0)
        self.assertIn("pivot", lay)
        layers = lay["layers"]
        self.assertGreaterEqual(len(layers), 33)
        ids = [l["id"] for l in layers]
        self.assertEqual(len(ids), len(set(ids)), "layer id 중복")
        zs = [l["z"] for l in layers]
        self.assertEqual(zs, sorted(zs), "layers 는 z 오름차순이어야 한다")
        mapping = rig["cut_parts_mapping"]
        for l in layers:
            rect = l["rect"]
            for k in ("x", "y", "w", "h"):
                self.assertIsInstance(rect[k], (int, float), f"{l['id']}.{k}")
            self.assertGreater(rect["w"], 0)
            self.assertGreater(rect["h"], 0)
            self.assertIsInstance(l["z"], (int, float))
            self.assertIn("visible", l)
            self.assertIn("group", l)
            rel = l.get("file") or mapping.get(l["id"])
            self.assertTrue(rel, f"{l['id']} 파일 미지정")
            self.assertTrue((NESTED / rel).is_file(), f"파츠 파일 없음: {rel}")
            if l.get("file") and l["id"] in mapping:
                self.assertEqual(l["file"], mapping[l["id"]], f"{l['id']} layout.file 과 cut_parts_mapping 불일치")
        # 핵심 슬롯 존재
        for slot in ("head_base", "eyes_open", "iris", "brow_neutral", "nose", "mouth_X", "blush",
                     "hair_back", "hair_side_L", "hair_side_R", "hair_front", "hair_top", "hair_ornament",
                     "eyes_closed", "eyes_half", "eyes_smile", "eyes_wide",
                     "brow_angry", "brow_sad", "brow_calm",
                     "mouth_A", "mouth_I", "mouth_U", "mouth_E", "mouth_O",
                     "mouth_happy", "mouth_surprised", "mouth_sad", "mouth_angry",
                     "blush_shy", "sparkle", "tear", "anger_mark"):
            _layer(lay, slot)
        # 아호게 제거: hair_top 은 01_04_noahoge.png 이고 정수리 위 아호게 영역(y<90)에 불투명 픽셀이 없다
        self.assertEqual(mapping["hair_top"], "common-hair/01_04_noahoge.png")
        self.assertEqual(_layer(lay, "hair_top")["file"], "common-hair/01_04_noahoge.png")
        from PIL import Image
        import numpy as np
        arr = np.array(Image.open(NESTED / "common-hair" / "01_04_noahoge.png").convert("RGBA"))
        alpha = arr[:, :, 3]
        self.assertGreater(alpha.max(), 200)
        ys, _xs = np.where(alpha > 40)
        self.assertGreaterEqual(int(ys.min()), 95, "아호게 영역(y<95)에 픽셀이 남아 있다")
        # 원본 01_04.png 는 아호게 포함 그대로 남아 있다(비파괴)
        orig = np.array(Image.open(NESTED / "common-hair" / "01_04.png").convert("RGBA"))[:, :, 3]
        self.assertLess(int(np.where(orig > 40)[0].min()), 40)

    # 기준 일러스트 대비 정렬 불변식(눈·홍채·입·얼굴 중심)
    def test_aki_layout_face_anchors_aligned(self):
        _rig, lay = _aki_layout()
        mid_x = 512.0
        for slot in ("eyes_open", "eyes_half", "eyes_closed", "eyes_wide", "eyes_smile", "iris"):
            r = _layer(lay, slot)["rect"]
            self.assertAlmostEqual(r["x"] + r["w"] / 2, 511.5, delta=6.0, msg=f"{slot} 가로 중심")
        iris = _layer(lay, "iris")["rect"]
        self.assertAlmostEqual(iris["y"] + iris["h"] / 2, 376.3, delta=4.0, msg="iris 세로 중심")
        mouth = _layer(lay, "mouth_X")["rect"]
        self.assertAlmostEqual(mouth["x"] + mouth["w"] / 2, 511.0, delta=4.0)
        self.assertAlmostEqual(mouth["y"] + mouth["h"] / 2, 458.0, delta=6.0)
        head = _layer(lay, "head_base")["rect"]
        self.assertAlmostEqual(head["x"] + head["w"] / 2, 510.5, delta=5.0)
        # 입 variant 들은 모두 같은 윗선(451)에서 시작한다
        for slot in ("mouth_X", "mouth_A", "mouth_I", "mouth_U", "mouth_E", "mouth_O", "mouth_happy"):
            r = _layer(lay, slot)["rect"]
            # content padding 16px 는 rect 안에 포함되므로 동일한 y
            self.assertAlmostEqual(r["y"], mouth["y"], delta=0.6, msg=slot)
        # 머리장식은 오른쪽(관자놀이)에, hair_top 은 정수리 위·아호게 제외 영역
        orn = _layer(lay, "hair_ornament")["rect"]
        self.assertGreater(orn["x"], 600)
        top = _layer(lay, "hair_top")["rect"]
        self.assertAlmostEqual(top["x"] + top["w"] / 2, 511.5, delta=6.0)

    # (정상 2) JS 렌더러가 layout rect 를 그대로 쓴다 — quickjs 교차검증
    @unittest.skipUnless(HAS_QUICKJS, "quickjs 없음(CI 환경) — Python 불변식 테스트로 대체")
    def test_avatar_js_draws_layout_rects(self):
        rig, lay = _aki_layout()
        ops = _run_avatar_js(rig, {"emotion": "neutral"})
        slots = [o["slot"] for o in ops]
        self.assertEqual(
            slots,
            ["hair_back", "head_base", "blush", "eyes_open", "iris", "brow_neutral", "nose", "mouth_X",
             "hair_side_L", "hair_side_R", "hair_front", "hair_top", "hair_ornament"],
        )
        # 좌표 검증: 화면 변환 = translate(270, 720*0.56) + scale(min(540,720)/1024 * fit.scale)
        scale = (540 / 1024.0) * lay["fit"]["scale"]
        for op in ops:
            l = _layer(lay, op["slot"])
            r = l["rect"]
            self.assertAlmostEqual(op["x"], 270 + (r["x"] - 512 - lay["fit"]["offset_x"]) * scale, delta=0.05)
            self.assertAlmostEqual(op["y"], 720 * 0.56 + (r["y"] - 512 - lay["fit"]["offset_y"]) * scale, delta=0.05)
            self.assertAlmostEqual(op["w"], r["w"] * scale, delta=0.05)
            self.assertAlmostEqual(op["h"], r["h"] * scale, delta=0.05)
        # blush 는 authored opacity(0.2) 로 그린다
        blush = next(o for o in ops if o["slot"] == "blush")
        self.assertAlmostEqual(blush["alpha"], _layer(lay, "blush")["opacity"], places=3)
        # 표정 전환: happy → mouth_happy·brow_neutral·eyes_open + sparkle, iris 없음 아님
        ops_h = _run_avatar_js(rig, {"emotion": "happy"})
        s_h = [o["slot"] for o in ops_h]
        self.assertIn("mouth_happy", s_h)
        self.assertIn("sparkle", s_h)
        self.assertNotIn("mouth_X", s_h)
        self.assertNotIn("tear", s_h)
        # 깜빡임 closed → eyes_closed, iris 숨김, brow_calm for shy
        ops_c = _run_avatar_js(rig, {"emotion": "neutral", "eyeFrameState": "closed"})
        s_c = [o["slot"] for o in ops_c]
        self.assertIn("eyes_closed", s_c)
        self.assertNotIn("eyes_open", s_c)
        self.assertNotIn("iris", s_c)
        ops_s = _run_avatar_js(rig, {"emotion": "shy"})
        s_s = [o["slot"] for o in ops_s]
        self.assertIn("blush_shy", s_s)
        self.assertNotIn("blush", [s for s in s_s if s == "blush"])
        self.assertIn("brow_calm", s_s)
        # 입 열림 viseme A → mouth_A, wide surprised → eyes_wide + iris
        ops_m = _run_avatar_js(rig, {"emotion": "surprised", "mouthFrameState": "open", "viseme": "A"})
        s_m = [o["slot"] for o in ops_m]
        self.assertIn("mouth_A", s_m)
        self.assertIn("eyes_wide", s_m)
        self.assertNotIn("eyes_open", s_m)
        # layout 레이어 visible=false → 그리지 않는다
        rig2 = json.loads(json.dumps(rig))
        for l in rig2["layout"]["layers"]:
            if l["id"] == "hair_ornament":
                l["visible"] = False
        ops_v = _run_avatar_js(rig2, {"emotion": "neutral"})
        self.assertNotIn("hair_ornament", [o["slot"] for o in ops_v])

    # (정상 3) layout 없는 옛 팩은 하드코딩 폴백 그대로
    @unittest.skipUnless(HAS_QUICKJS, "quickjs 없음(CI 환경)")
    def test_avatar_js_falls_back_to_legacy_coords_without_layout(self):
        rig, _lay = _aki_layout()
        legacy = {k: v for k, v in rig.items() if k not in ("layout", "layout_version")}
        legacy["cut_parts_mapping"] = dict(legacy["cut_parts_mapping"])
        legacy["cut_parts_mapping"]["hair_top"] = "common-hair/01_04.png"
        ops = _run_avatar_js(legacy, {"emotion": "neutral"})
        by_slot = {o["slot"]: o for o in ops}
        self.assertIn("hair_top", by_slot)
        # 옛 하드코딩: hair_top 은 폭 235(540px 뷰 기준) 로 그려진다(아호게 포함 구 좌표 폴백)
        self.assertAlmostEqual(by_slot["hair_top"]["w"], 235.0, delta=0.5)
        self.assertAlmostEqual(by_slot["head_base"]["w"], 365.0, delta=0.5)

    def test_resolve_layout_frame_pure_function_contract(self):
        js = AVATAR_JS.read_text(encoding="utf-8")
        self.assertIn("static resolveLayoutFrame(rigging, state = {})", js)
        self.assertIn("_renderLayoutParts(ctx, W, H, lay)", js)
        self.assertIn("r.layout && Array.isArray(r.layout.layers)", js)
        self.assertIn("if (lay && Array.isArray(lay.layers))", js)  # preload layout file
        # 하드코딩 좌표 폴백은 남아 있다(다른 팩 호환)
        self.assertIn("this._drawCentered(this.cutImages.hair_top, sway * 0.1, -172, 235);", js)


class TestV303LayoutUpgradeRepair(unittest.TestCase):
    def _make_legacy_rig(self, aki: Path):
        """v3.0.2 까지의 rigging.json 상태로 되돌린다(layout 없음, 아호게 포함 hair_top 매핑, noahoge 파일 없음)."""
        rig_path = aki / "appearance" / "rigging.json"
        rig = json.loads(rig_path.read_text(encoding="utf-8"))
        rig.pop("layout", None)
        rig.pop("layout_version", None)
        rig["cut_parts_mapping"]["hair_top"] = "common-hair/01_04.png"
        rig["eyeSize"] = 1.21  # 사용자 커스텀 값
        rig["user_note"] = "mine"
        rig_path.write_text(json.dumps(rig, ensure_ascii=False, indent=2), encoding="utf-8")
        noahoge = aki / "appearance" / "parts" / "aki-live2d-parts-cut-common" / "common-hair" / "01_04_noahoge.png"
        if noahoge.exists():
            noahoge.unlink()
        return rig_path

    # (예외 1) 구버전 aki → repair 가 layout 병합 + 아호게 제거 파츠 보충 + 사용자 키 보존 + 멱등
    def test_repair_merges_layout_preserving_user_keys_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = presets / "aki"
            rig_path = self._make_legacy_rig(aki)
            rep = preset_store.repair_preset_folder("aki", presets)
            self.assertTrue(rep["ok"])
            self.assertIn("appearance:1", rep["repaired"])          # 01_04_noahoge.png
            self.assertIn("appearance-layout", rep["repaired"])     # layout 병합
            self.assertTrue((aki / "appearance" / "parts" / "aki-live2d-parts-cut-common" / "common-hair" / "01_04_noahoge.png").is_file())
            merged = json.loads(rig_path.read_text(encoding="utf-8"))
            self.assertEqual(merged["layout"]["version"], 1)
            self.assertEqual(len(merged["layout"]["layers"]), 33)
            self.assertEqual(merged["eyeSize"], 1.21)               # 사용자 설정 보존
            self.assertEqual(merged.get("user_note"), "mine")
            self.assertEqual(merged["cut_parts_mapping"]["hair_top"], "common-hair/01_04_noahoge.png")
            # 원본 01_04.png(아호게 포함)는 그대로 남아 있다
            self.assertTrue((aki / "appearance" / "parts" / "aki-live2d-parts-cut-common" / "common-hair" / "01_04.png").is_file())
            preset_store.load_preset("aki", presets, verify_files=True)  # 매니페스트 해시 갱신 확인
            # 2회차 멱등
            rep2 = preset_store.repair_preset_folder("aki", presets)
            self.assertEqual(rep2["repaired"], [])
            self.assertFalse(rep2["changed"])
            merged2 = json.loads(rig_path.read_text(encoding="utf-8"))
            self.assertEqual(merged, merged2)

    def test_repair_does_not_downgrade_or_override_user_layout(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = presets / "aki"
            rig_path = aki / "appearance" / "rigging.json"
            rig = json.loads(rig_path.read_text(encoding="utf-8"))
            rig["layout"]["layers"][0]["rect"]["x"] = 123.0  # 사용자가 Studio 에서 옮긴 값
            rig_path.write_text(json.dumps(rig, ensure_ascii=False, indent=2), encoding="utf-8")
            rep = preset_store.repair_preset_folder("aki", presets)
            self.assertNotIn("appearance-layout", rep["repaired"])
            after = json.loads(rig_path.read_text(encoding="utf-8"))
            self.assertEqual(after["layout"]["layers"][0]["rect"]["x"], 123.0)

    # (예외 2) Runtime 읽기 전용에서는 layout 병합도 하지 않는다
    def test_read_only_repair_does_not_merge_layout(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = presets / "aki"
            rig_path = self._make_legacy_rig(aki)
            before = rig_path.read_bytes()
            snapshot = {p.relative_to(presets).as_posix(): p.read_bytes() for p in presets.rglob("*") if p.is_file()}
            rep = preset_store.repair_preset_folder("aki", presets, allow_write=False)
            self.assertTrue(rep["ok"])
            self.assertNotIn("appearance-layout", rep["repaired"])
            self.assertEqual(rig_path.read_bytes(), before)
            after = {p.relative_to(presets).as_posix(): p.read_bytes() for p in presets.rglob("*") if p.is_file()}
            self.assertEqual(snapshot, after)
            # 읽기 전용이어도 프리셋은 정상 로드(옛 하드코딩 폴백으로 렌더)
            loaded = preset_store.load_preset("aki", presets)
            self.assertNotIn("layout", loaded["appearance"])
            self.assertEqual(loaded["appearance"]["eyeSize"], 1.21)

    def test_studio_bundle_merges_layout_into_work_copy(self):
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "data"
            presets = Path(td) / "Presets"
            res = preset_store.seed_default_preset(presets)
            self.assertTrue(res.get("seeded"))
            # v3.0.2 작업 사본(layout 없음) 시뮬레이션
            preset_store.open_work_copy("aki", presets)
            work_rig = presets / ".studio-work" / "aki" / "appearance" / "rigging.json"
            self.assertTrue(work_rig.is_file())
            rig = json.loads(work_rig.read_text(encoding="utf-8"))
            rig.pop("layout", None)
            rig.pop("layout_version", None)
            work_rig.write_text(json.dumps(rig, ensure_ascii=False, indent=2), encoding="utf-8")
            env = {
                "AI_VTUBER_DATA_DIR": str(data_root),
                "AI_VTUBER_PRESETS_DIR": str(presets),
                "AI_VTUBER_PACKS_ROOT": "",
                "AI_VTUBER_SEED_DIR": "",
                "VTUBER_UI": "studio",
                "AI_VTUBER_PRODUCT": "studio",
            }
            with mock.patch.dict(os.environ, env):
                from fastapi.testclient import TestClient
                from runtime import server
                from studio import studio_api as _studio_api
                with mock.patch.dict(_studio_api._ACTIVE_PRESET, {"id": ""}):
                    client = TestClient(server.app)
                    r = client.post("/api/studio/presets/open", json={"preset_id": "aki"})
                    self.assertEqual(r.status_code, 200, r.text)
                    body = r.json()
                    self.assertIn("layout", body["appearance"])
                    self.assertEqual(body["appearance"]["layout"]["version"], 1)
                    self.assertEqual(body["appearance"]["cut_parts_mapping"]["hair_top"], "common-hair/01_04_noahoge.png")
                    work_after = json.loads(work_rig.read_text(encoding="utf-8"))
                    self.assertIn("layout", work_after)


class TestV303ChecklistAdvisoryAndSeed(unittest.TestCase):
    # (예외 3) 체크리스트는 참고용 — 부족한 슬롯이 있어도 막지 않는다
    def test_layer_checklist_is_advisory_and_never_blocks_export(self):
        from pipeline import psd_prep
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            packs = tmp / "character-pack"
            (packs / "demo" / "appearance" / "parts" / "auto" / "face").mkdir(parents=True)
            (packs / "demo" / "character.json").write_text(json.dumps({"id": "demo", "display_name": "Demo"}), encoding="utf-8")
            (packs / "demo" / "appearance" / "rigging.json").write_text(json.dumps({
                "cut_parts_mapping": {"head_base": "auto/face/head_base.png"},
                "layout": {"version": 1, "canvas": {"w": 512, "h": 512}, "layers": [
                    {"id": "head_base", "file": "auto/face/head_base.png", "rect": {"x": 0, "y": 0, "w": 512, "h": 512},
                     "z": 1, "visible": True, "group": "body"}
                ]},
            }), encoding="utf-8")
            from PIL import Image
            Image.new("RGBA", (64, 64), (255, 255, 255, 255)).save(packs / "demo" / "appearance" / "parts" / "auto" / "face" / "head_base.png")
            with mock.patch.dict(os.environ, {"AI_VTUBER_PACKS_ROOT": str(packs)}):
                chk = psd_prep.get_layer_checklist("demo", base_dir=tmp)
            self.assertTrue(chk["advisory"])
            self.assertFalse(chk["blocking"])
            self.assertGreater(len(chk["missing_keys"]), 0)  # 눈·입 등은 없다
            self.assertIn("참고", chk["note"])
            # layout 레이어 id/파일이 sources 로 잡힌다(face)
            face_item = next(i for i in chk["required_layers"] if i["key"] == "face")
            self.assertTrue(any(str(s).startswith("layout:") for s in face_item["sources"]))
            # 내보내기는 부족해도 성공해야 한다(allow_incomplete=False 여도 막지 않음)
            with mock.patch.dict(os.environ, {"AI_VTUBER_PACKS_ROOT": str(packs)}):
                out = psd_prep.export_rig_pack("demo", base_dir=tmp, allow_incomplete=False)
            self.assertTrue(out["ok"])
            self.assertGreaterEqual(out["layer_count"], 1)

    def test_studio_ui_marks_checklist_as_reference_only(self):
        js = (ROOT_DIR / "runtime" / "frontend" / "studio.js").read_text(encoding="utf-8")
        self.assertIn("참고 체크리스트(작업을 막지 않음)", js)
        appjs = (ROOT_DIR / "runtime" / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("참고 체크리스트(작업을 막지 않음)", appjs)

    def test_seed_preset_build_includes_layout_and_noahoge_part(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "seed"
            manifest = preset_store.build_preset_from_pack(ROOT_DIR / "character-pack" / "aki", "aki", out_dir=out_dir / "aki")
            self.assertTrue(manifest.get("files"))
            rig = json.loads((out_dir / "aki" / "appearance" / "rigging.json").read_text(encoding="utf-8"))
            self.assertIn("layout", rig)
            self.assertEqual(rig["cut_parts_mapping"]["hair_top"], "common-hair/01_04_noahoge.png")
            pngs = list((out_dir / "aki" / "appearance" / "parts").rglob("*.png"))
            self.assertGreaterEqual(len(pngs), 42)
            self.assertTrue(any(p.name == "01_04_noahoge.png" for p in pngs))

    def test_version_and_docs_for_v303(self):
        from runtime.paths import APP_VERSION
        self.assertEqual(APP_VERSION, "3.1.0")
        self.assertTrue((ROOT_DIR / "CHANGELOG_v3.0.3.md").is_file())
        self.assertTrue((ROOT_DIR / "docs" / "release-notes-v3.0.3.md").is_file())
        readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("v3.0.3", readme)
        self.assertIn("layout", readme)


if __name__ == "__main__":
    unittest.main()
