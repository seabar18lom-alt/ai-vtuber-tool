"""v3.2.0 — 아키 머리카락 붙임 재보정 + 고개 돌리기(yaw 패럴랙스) 테스트.

- (정상 1) 아키 hair 레이어 재보정: 좌우 옆머리·뒷머리는 턱선 높이에서 끝나고(기준 일러스트 실루엣),
  바깥 가장자리·정수리 중심이 기준 좌표 안에 들어오며 origin_rect == rect, headTurn 기본값 추가
- (정상 2) 고개 돌리기(yaw) 오프셋 계산: 코>눈썹>눈>입>앞머리>정수리>뒷머리 순 패럴랙스, 머리통 0,
  먼 쪽 눈 반쪽 축소(split), ±대칭, 렌더 시 회전(rot) 없음(몸통·어깨 고정)
- (예외 1) yaw 극값(±20, 범위 초과 999)에서도 어떤 파츠도 캔버스(1024) 밖으로 이탈하지 않고 범위로 클램프
- (예외 2) layout 없는 구 프리셋은 예전 하드코딩 좌표 + 기존 고개 기울기(rotate) 동작 유지, headTurn 무시
- (예외 3) 슬라이더 0(headTurn 0 / null)에서 기준 rect·스케일·단일 draw 그대로 보존, UI 가 test-headTilt 를 headTurn 으로 연결
- (마이그레이션) 사용자가 편집하지 않은 v3.0.3~v3.1.0 순정 layout 은 v3.2.0 보정값으로 자동 승격, 편집본은 보존
- 버전·문서 계약(v3.2.0)
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
from shared import preset_store  # noqa: E402

PARTS_ROOT = ROOT_DIR / "character-pack" / "aki" / "appearance" / "parts"
NESTED = PARTS_ROOT / "aki-live2d-parts-cut-common"
AKI_RIG = ROOT_DIR / "character-pack" / "aki" / "appearance" / "rigging.json"
AVATAR_JS = ROOT_DIR / "runtime" / "frontend" / "avatar.js"
STUDIO_HTML = ROOT_DIR / "runtime" / "frontend" / "studio.html"
INDEX_HTML = ROOT_DIR / "runtime" / "frontend" / "index.html"
STUDIO_JS = ROOT_DIR / "runtime" / "frontend" / "studio.js"
APP_JS = ROOT_DIR / "runtime" / "frontend" / "app.js"

try:  # 선택: 로컬 검증용 JS 엔진(CI 필수 아님)
    import quickjs  # type: ignore  # noqa: F401
    HAS_QUICKJS = True
except Exception:  # pragma: no cover
    HAS_QUICKJS = False

# v3.1.0 까지의 아키 순정 hair rect (머리카락이 길게 떠 있던 값)
LEGACY_HAIR_RECTS = {
    "hair_back": {"x": 277.9, "y": 118.0, "w": 467.12, "h": 443.29},
    "hair_side_L": {"x": 288.0, "y": 136.0, "w": 230.84, "h": 437.1},
    "hair_side_R": {"x": 522.0, "y": 136.0, "w": 210.6, "h": 440.2},
    "hair_front": {"x": 328.2, "y": 141.6, "w": 372.68, "h": 264.55},
    "hair_top": {"x": 306.8, "y": 44.7, "w": 409.5, "h": 338.94},
}


def _aki_rig():
    return json.loads(AKI_RIG.read_text(encoding="utf-8"))


def _layer(layout, slot):
    for item in layout.get("layers") or []:
        if item.get("id") == slot:
            return item
    raise AssertionError(f"layout 에 {slot} 레이어가 없습니다")


def _content_box(layer):
    """PNG 알파 content bbox(여백 16px 제외)를 캔버스 좌표로 환산."""
    im = Image.open(NESTED / layer["file"]).convert("RGBA")
    w, h = im.size
    alpha = im.getchannel("A")
    ys = [y for y in range(h) if alpha.crop((0, y, w, y + 1)).getextrema()[1] > 20]
    row = alpha.crop((0, ys[0], w, ys[-1] + 1))
    # 열 단위 스캔은 가로로 긴 부분만 확인하면 충분하므로 전체 알파에서 경계 열을 찾는다
    px = alpha.load()
    xs = []
    for x in range(w):
        col_max = max(px[x, y] for y in range(0, h, 5))
        if col_max > 20:
            xs.append(x)
    r = layer["rect"]
    sx, sy = r["w"] / w, r["h"] / h
    return {
        "left": r["x"] + xs[0] * sx, "right": r["x"] + xs[-1] * sx,
        "top": r["y"] + ys[0] * sy, "bottom": r["y"] + ys[-1] * sy,
        "sx": sx, "sy": sy, "dx": r["x"], "dy": r["y"],
    }


def _frame(rig, state):
    ctx = quickjs.Context()
    ctx.eval("var window = globalThis; window.addEventListener=function(){}; function requestAnimationFrame(){}; var performance={now:function(){return 0;}};")
    ctx.eval(AVATAR_JS.read_text(encoding="utf-8"))
    ctx.set("__rig", json.dumps(rig))
    ctx.set("__state", json.dumps(state))
    out = ctx.eval("JSON.stringify(window.AvatarRenderer.resolveLayoutFrame(JSON.parse(__rig), JSON.parse(__state)))")
    return json.loads(out)


def _run_ops(rig, state=None, overrides=None, view=(540, 720)):
    """avatar.js 를 quickjs 로 실행해 _renderCutParts 의 drawImage 호출을 기록(9인자 반쪽 draw 지원)."""
    state = state or {}
    overrides = overrides or {}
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
        drawImage: function(img, x, y, w, h, dx, dy, dw, dh){
          if (arguments.length === 9) { x = dx; y = dy; w = dw; h = dh; } else { dx = null; }
          var m = st.m;
          var pts = [[x,y],[x+w,y],[x,y+h],[x+w,y+h]].map(function(p){ return [m.a*p[0]+m.c*p[1]+m.e, m.b*p[0]+m.d*p[1]+m.f]; });
          var xs = pts.map(function(p){return p[0];}), ys = pts.map(function(p){return p[1];});
          __ops.push({ slot: img.__slot, x: Math.min.apply(null,xs), y: Math.min.apply(null,ys),
                       w: Math.max.apply(null,xs)-Math.min.apply(null,xs), h: Math.max.apply(null,ys)-Math.min.apply(null,ys),
                       rot: Math.atan2(m.b, m.a), alpha: ctx.globalAlpha,
                       src: arguments.length === 9 ? [arguments[1], arguments[2], arguments[3], arguments[4]] : null });
        },
        clearRect: function(){}, fillRect: function(){}, fill: function(){}, beginPath: function(){}, arc: function(){},
        moveTo: function(){}, lineTo: function(){}, quadraticCurveTo: function(){}, ellipse: function(){}, stroke: function(){}, closePath: function(){}
      };
      return ctx;
    }
    function runRender(rig, state, overrides, W, H){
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
      for (var ok in overrides) { r.testOverrides[ok] = overrides[ok]; }
      r._renderCutParts(__recCtx, W, H);
      return JSON.stringify(__ops);
    }
    """
    ctx = quickjs.Context()
    ctx.eval(harness)
    ctx.eval(js_src)
    ctx.set("__rig", json.dumps(rig))
    ctx.set("__state", json.dumps(state))
    ctx.set("__ov", json.dumps(overrides))
    ctx.set("__W", view[0])
    ctx.set("__H", view[1])
    return json.loads(ctx.eval("runRender(JSON.parse(__rig), JSON.parse(__state), JSON.parse(__ov), __W, __H)"))


def _make_legacy_v310_rig(rig):
    """현재 시드 rigging 에서 v3.1.0 순정 상태(layout_version 1, 옛 hair rect, headTurn 없음)를 재구성."""
    old = copy.deepcopy(rig)
    old["layout_version"] = 1
    old.pop("headTurn", None)
    old.pop("headTurnRange", None)
    old.pop("layout_user_edited", None)
    old["layout"].pop("calibration", None)
    for slot, rect in LEGACY_HAIR_RECTS.items():
        l = _layer(old["layout"], slot)
        l["rect"] = dict(rect)
        l["origin_rect"] = dict(rect)
    return old


class TestV320HairLayout(unittest.TestCase):
    # (정상 1) 머리카락 레이어가 기준 일러스트 실루엣에 붙어 있음
    def test_hair_layers_fitted_to_reference_silhouette(self):
        rig = _aki_rig()
        lay = rig["layout"]
        self.assertEqual(rig.get("headTurn"), 0.0)
        self.assertEqual(rig.get("headTurnRange"), 20.0)
        self.assertEqual(rig.get("layout_version"), 2)
        boxes = {s: _content_box(_layer(lay, s)) for s in ("hair_back", "hair_side_L", "hair_side_R", "hair_front", "hair_top")}
        # 옆머리는 턱선 높이(기준 일러스트 hair 끝 ~515)에서 끝난다 — 이전 562~565 처럼 길게 떠 있지 않음
        self.assertTrue(505 <= boxes["hair_side_L"]["bottom"] <= 528, boxes["hair_side_L"]["bottom"])
        self.assertTrue(505 <= boxes["hair_side_R"]["bottom"] <= 530, boxes["hair_side_R"]["bottom"])
        self.assertTrue(510 <= boxes["hair_back"]["bottom"] <= 535, boxes["hair_back"]["bottom"])
        # 바깥 실루엣: 왼쪽 가장자리 ~288, 오른쪽 가장자리 ~734 (기준 일러스트 287/733)
        self.assertTrue(282 <= boxes["hair_side_L"]["left"] <= 294, boxes["hair_side_L"]["left"])
        self.assertTrue(729 <= boxes["hair_side_R"]["right"] <= 738, boxes["hair_side_R"]["right"])
        # 옆머리·뒷머리는 거의 균일 스케일(가로세로 찌그러짐 ≤ 6~8%)
        for s in ("hair_side_L", "hair_side_R"):
            self.assertAlmostEqual(boxes[s]["sx"], boxes[s]["sy"], delta=0.02, msg=s)
        self.assertAlmostEqual(boxes["hair_back"]["sx"] / boxes["hair_back"]["sy"], 1.0, delta=0.08)
        # 정수리: 아호게 없는 파일, 위쪽 여백 113 근처, 가로 중심 511.5 유지
        top = _layer(lay, "hair_top")
        self.assertEqual(top["file"], "common-hair/01_04_noahoge.png")
        self.assertTrue(108 <= boxes["hair_top"]["top"] <= 118, boxes["hair_top"]["top"])
        self.assertAlmostEqual(top["rect"]["x"] + top["rect"]["w"] / 2, 511.5, delta=3.0)
        # 앞머리 끝은 눈썹·눈 위쪽(~378)에서 끝난다
        self.assertTrue(365 <= boxes["hair_front"]["bottom"] <= 385, boxes["hair_front"]["bottom"])
        self.assertAlmostEqual(boxes["hair_front"]["left"] + boxes["hair_front"]["right"], 2 * 512.0, delta=6.0)
        # 모든 hair 레이어 origin_rect == rect (원래 자리로 = v3.2.0 보정값)
        for s in ("hair_back", "hair_side_L", "hair_side_R", "hair_front", "hair_top", "hair_ornament"):
            l = _layer(lay, s)
            self.assertEqual(l.get("origin_rect"), l["rect"], s)


@unittest.skipUnless(HAS_QUICKJS, "quickjs 없음(CI 환경)")
class TestV320HeadTurn(unittest.TestCase):
    def _rig(self):
        return _aki_rig()

    # (정상 2) yaw 패럴랙스 계산 + 실제 렌더에서 회전 없음
    def test_yaw_parallax_offsets_and_no_rotation(self):
        rig = self._rig()
        st = {"emotion": "neutral", "eyeFrameState": "open", "mouthFrameState": "closed", "viseme": "X"}
        f_pos = _frame(rig, dict(st, headTurn=20))
        f_neg = _frame(rig, dict(st, headTurn=-20))
        dpos = {d["slot"]: d for d in f_pos["draw"]}
        dneg = {d["slot"]: d for d in f_neg["draw"]}
        # 깊이 순서: 코 > 눈썹 > 눈 > 입 > 앞머리 > 옆/정수리 > 뒷머리, 머리통(head_base)은 0
        order = ["nose", "brow_neutral", "eyes_open", "mouth_X", "hair_front", "hair_side_L", "hair_top", "hair_back"]
        dxs = [dpos[s]["dx"] for s in order]
        self.assertEqual(dxs, sorted(dxs, reverse=True), dxs)
        self.assertGreater(dpos["nose"]["dx"], 25.0)
        self.assertAlmostEqual(dpos["head_base"]["dx"], 0.0)
        self.assertAlmostEqual(dpos["iris"]["dx"], 21.6, delta=0.5)
        # 눈 한 쌍: 먼 쪽(+20 에서는 화면 왼쪽) 반쪽만 축소, 나머지는 약간 확대
        e = dpos["eyes_open"]
        self.assertIsNotNone(e["split"])
        self.assertLess(e["split"]["left"]["sx"], 0.85)
        self.assertGreater(e["split"]["right"]["sx"], 1.0)
        self.assertLess(dpos["iris"]["split"]["left"]["sx"], 0.85)
        # 눈·눈썹·홍조는 원근으로 가로가 cos(20°) 만큼 좁아진다
        self.assertAlmostEqual(e["sx"], 0.9397, delta=0.01)
        self.assertAlmostEqual(dpos["brow_neutral"]["sx"], 0.9397, delta=0.01)
        self.assertAlmostEqual(dpos["hair_side_L"]["sx"], 0.95, delta=0.01)
        # -20 은 거울 대칭(옆머리 좌우 가중치는 먼 쪽이 더 크게 이동하도록 의도적으로 비대칭)
        for s in dpos:
            if s in ("hair_side_L", "hair_side_R"):
                continue
            self.assertAlmostEqual(dneg[s]["dx"], -dpos[s]["dx"], delta=0.01, msg=s)
        self.assertAlmostEqual(dneg["hair_side_L"]["dx"], -dpos["hair_side_R"]["dx"], delta=0.01)
        self.assertAlmostEqual(dneg["hair_side_R"]["dx"], -dpos["hair_side_L"]["dx"], delta=0.01)
        self.assertGreater(dneg["eyes_open"]["split"]["left"]["sx"], 1.0)
        self.assertLess(dneg["eyes_open"]["split"]["right"]["sx"], 0.85)
        # 범위 밖(999)은 +20 으로 클램프
        f_clamp = _frame(rig, dict(st, headTurn=999))
        dclamp = {d["slot"]: d for d in f_clamp["draw"]}
        self.assertAlmostEqual(dclamp["nose"]["dx"], dpos["nose"]["dx"], delta=1e-6)
        # 실제 렌더: yaw 로는 회전이 생기지 않는다(고개 기울기 0) + 눈은 반쪽 2번 그린다
        ops = _run_ops(rig, st, {"headTurn": 20})
        self.assertTrue(all(abs(o["rot"]) < 1e-9 for o in ops), [(o["slot"], o["rot"]) for o in ops if abs(o["rot"]) > 1e-9])
        self.assertEqual([o["slot"] for o in ops].count("eyes_open"), 2)
        eye_l, eye_r = [o for o in ops if o["slot"] == "eyes_open"]
        self.assertIsNotNone(eye_l["src"])
        self.assertLess(eye_l["w"], eye_r["w"])
        base_op = next(o for o in ops if o["slot"] == "head_base")
        self.assertAlmostEqual(base_op["rot"], 0.0)

    # (예외 1) yaw 극값에서도 파츠가 캔버스 밖으로 이탈하지 않음
    def test_yaw_extremes_keep_all_parts_inside_canvas(self):
        rig = self._rig()
        st = {"emotion": "neutral", "eyeFrameState": "open", "mouthFrameState": "closed", "viseme": "X"}
        for yaw in (-20, 20, -999, 999):
            f = _frame(rig, dict(st, headTurn=yaw))
            cw, ch = f["canvas"]["w"], f["canvas"]["h"]
            self.assertTrue(f["draw"])
            for d in f["draw"]:
                sx = d["sx"]
                w = d["w"] * sx
                cx = d["x"] + d["w"] / 2 + d["dx"]
                x0, x1 = cx - w / 2, cx + w / 2
                y0, y1 = d["y"] + d["dy"], d["y"] + d["dy"] + d["h"] * d["sy"]
                self.assertGreaterEqual(x0, 0, f"{d['slot']} yaw={yaw}")
                self.assertLessEqual(x1, cw, f"{d['slot']} yaw={yaw}")
                self.assertGreaterEqual(y0, 0, f"{d['slot']} yaw={yaw}")
                self.assertLessEqual(y1, ch, f"{d['slot']} yaw={yaw}")
                if d.get("split"):
                    half = w / 2
                    for side, sign in (("left", -1), ("right", 1)):
                        hw = half * d["split"][side]["sx"]
                        hcx = cx + sign * half / 2
                        self.assertGreaterEqual(hcx - hw / 2, 0)
                        self.assertLessEqual(hcx + hw / 2, cw)

    # (예외 2) layout 없는 구 프리셋: 옛 하드코딩 좌표 + 기존 고개 기울기(rotate) 유지
    def test_legacy_preset_without_layout_keeps_tilt_behavior(self):
        rig = self._rig()
        legacy = {k: v for k, v in rig.items() if k not in ("layout", "layout_version", "headTurn", "headTurnRange")}
        legacy["cut_parts_mapping"] = dict(legacy["cut_parts_mapping"])
        legacy["cut_parts_mapping"]["hair_top"] = "common-hair/01_04.png"
        ops0 = _run_ops(legacy, {"emotion": "neutral"}, {"headTilt": 0, "headTurn": 0})
        ops20 = _run_ops(legacy, {"emotion": "neutral"}, {"headTilt": 0, "headTurn": 20})
        by = {o["slot"]: o for o in ops0}
        self.assertAlmostEqual(by["hair_top"]["w"], 235.0, delta=0.5)
        self.assertAlmostEqual(by["head_base"]["w"], 365.0, delta=0.5)
        # 기존 기울기 동작: rotate(tilt*0.5) 가 살아 있다
        ops_tilt = _run_ops(legacy, {"emotion": "neutral"}, {"headTilt": 12, "headTurn": 0})
        by_tilt = {o["slot"]: o for o in ops_tilt}
        self.assertAlmostEqual(by_tilt["head_base"]["rot"], (12 * 3.141592653589793 / 180) * 0.5, delta=0.005)
        # layout 이 없으면 headTurn 은 아무 영향도 주지 않는다
        self.assertEqual(ops0, ops20)

    # (예외 3) 슬라이더 0에서 기준값 보존 + UI 계약
    def test_zero_turn_preserves_reference_values_and_ui_contract(self):
        rig = self._rig()
        lay = rig["layout"]
        scale = (540 / 1024.0) * lay["fit"]["scale"]
        ops0 = _run_ops(rig, {"emotion": "neutral"}, {})
        ops_null = _run_ops(rig, {"emotion": "neutral"}, {"headTurn": 0})
        self.assertEqual(ops0, ops_null)
        for op in ops0:
            r = _layer(lay, op["slot"])["rect"]
            self.assertAlmostEqual(op["x"], 270 + (r["x"] - 512 - lay["fit"]["offset_x"]) * scale, delta=0.05, msg=op["slot"])
            self.assertAlmostEqual(op["y"], 720 * 0.56 + (r["y"] - 512 - lay["fit"]["offset_y"]) * scale, delta=0.05, msg=op["slot"])
            self.assertAlmostEqual(op["w"], r["w"] * scale, delta=0.05, msg=op["slot"])
            self.assertAlmostEqual(op["h"], r["h"] * scale, delta=0.05, msg=op["slot"])
            self.assertAlmostEqual(op["rot"], 0.0, delta=1e-9)
            self.assertIsNone(op["src"])
        self.assertEqual([o["slot"] for o in ops0].count("eyes_open"), 1)
        # 슬라이더 값을 줬다가 0/해제하면 다시 기준값 그대로
        f0 = _frame(rig, {"emotion": "neutral", "headTurn": 0})
        for d in f0["draw"]:
            self.assertEqual(d["dx"], 0.0)
            self.assertEqual(d["sx"], 1.0)
            self.assertIsNone(d["split"])
        f_unset = _frame(rig, {"emotion": "neutral"})
        self.assertEqual(f0["draw"], f_unset["draw"])
        # UI 계약: test-headTilt(고개 테스트) 는 이제 headTurn(좌↔우 돌리기), rig-headTilt(고개 기울기) 는 그대로
        for html in (STUDIO_HTML.read_text(encoding="utf-8"), INDEX_HTML.read_text(encoding="utf-8")):
            self.assertIn('id="test-headTilt"', html)
            self.assertIn("고개 돌리기", html)
            self.assertNotIn("고개 테스트", html)
            self.assertIn('id="rig-headTilt"', html)
            self.assertIn("고개 기울기", html)
        sjs = STUDIO_JS.read_text(encoding="utf-8")
        ajs = APP_JS.read_text(encoding="utf-8")
        self.assertIn("setTestOverrides({ headTurn:", sjs)
        self.assertIn("setTestOverrides({ headTurn:", ajs)
        src = AVATAR_JS.read_text(encoding="utf-8")
        self.assertIn("static headTurnWeight(layer, headTurn = 0)", src)
        self.assertIn("headTurnRange", src)

    # (마이그레이션) 순정 v3.1.0 layout 은 새 보정값으로 승격, 사용자 편집본은 보존
    def test_repair_upgrades_pristine_v310_layout_but_not_user_edited(self):
        rig_now = self._rig()
        legacy = _make_legacy_v310_rig(rig_now)
        self.assertEqual(preset_store.aki_layout_fingerprint(legacy["layout"]), preset_store.AKI_LAYOUT_LEGACY_V1_SHA256)
        with tempfile.TemporaryDirectory() as td:
            presets = Path(td) / "Presets"
            res = preset_store.seed_default_preset(presets)
            self.assertTrue(res.get("seeded"))
            aki = presets / "aki"
            rig_path = aki / "appearance" / "rigging.json"
            rig = json.loads(rig_path.read_text(encoding="utf-8"))
            legacy_saved = _make_legacy_v310_rig(rig)
            legacy_saved["eyeSize"] = 1.21
            rig_path.write_text(json.dumps(legacy_saved, ensure_ascii=False, indent=2), encoding="utf-8")
            rep = preset_store.repair_preset_folder("aki", presets)
            self.assertIn("appearance-layout", rep["repaired"])
            merged = json.loads(rig_path.read_text(encoding="utf-8"))
            self.assertEqual(merged["layout_version"], 2)
            self.assertEqual(_layer(merged["layout"], "hair_side_L")["rect"], _layer(rig_now["layout"], "hair_side_L")["rect"])
            self.assertEqual(merged.get("headTurn"), 0.0)
            self.assertEqual(merged["eyeSize"], 1.21)  # 사용자 설정 보존
            rep2 = preset_store.repair_preset_folder("aki", presets)
            self.assertEqual(rep2["repaired"], [])    # 멱등
        with tempfile.TemporaryDirectory() as td:
            presets = Path(td) / "Presets"
            res = preset_store.seed_default_preset(presets)
            self.assertTrue(res.get("seeded"))
            aki = presets / "aki"
            rig_path = aki / "appearance" / "rigging.json"
            rig = json.loads(rig_path.read_text(encoding="utf-8"))
            edited = _make_legacy_v310_rig(rig)
            _layer(edited["layout"], "hair_side_L")["rect"]["x"] = 250.0  # 사용자가 Studio 에서 옮긴 값
            rig_path.write_text(json.dumps(edited, ensure_ascii=False, indent=2), encoding="utf-8")
            rep = preset_store.repair_preset_folder("aki", presets)
            self.assertNotIn("appearance-layout", rep["repaired"])
            after = json.loads(rig_path.read_text(encoding="utf-8"))
            self.assertEqual(_layer(after["layout"], "hair_side_L")["rect"]["x"], 250.0)
            self.assertEqual(after["layout_version"], 1)

    def test_studio_save_marks_user_edited_and_keeps_layer_yaw(self):
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "data"
            presets = Path(td) / "Presets"
            res = preset_store.seed_default_preset(presets)
            self.assertTrue(res.get("seeded"))
            env = {
                "AI_VTUBER_DATA_DIR": str(data_root), "AI_VTUBER_PRESETS_DIR": str(presets),
                "AI_VTUBER_PACKS_ROOT": "", "AI_VTUBER_SEED_DIR": "",
                "VTUBER_UI": "studio", "AI_VTUBER_PRODUCT": "studio",
            }
            cm = mock.patch.dict(os.environ, env); cm.start(); self.addCleanup(cm.stop)
            from fastapi.testclient import TestClient
            from runtime import server
            from studio import studio_api as _studio_api
            cm2 = mock.patch.dict(_studio_api._ACTIVE_PRESET, {"id": ""}); cm2.start(); self.addCleanup(cm2.stop)
            client = TestClient(server.app)
            r = client.post("/api/studio/presets/open", json={"preset_id": "aki"})
            self.assertEqual(r.status_code, 200, r.text)
            bundle = client.get("/api/studio/presets/aki/bundle").json()
            lay = copy.deepcopy(bundle["appearance"]["layout"])
            _layer(lay, "nose")["yaw"] = 0.8
            r2 = client.post("/api/studio/presets/save", json={"preset_id": "aki", "edits": {"appearance": {"layout": lay}}})
            self.assertEqual(r2.status_code, 200, r2.text)
            work = presets / ".studio-work" / "aki" / "appearance" / "rigging.json"
            saved = json.loads(work.read_text(encoding="utf-8"))
            self.assertTrue(saved.get("layout_user_edited"))
            self.assertEqual(saved.get("layout_version"), 2)
            self.assertAlmostEqual(_layer(saved["layout"], "nose")["yaw"], 0.8)

    def test_version_and_docs_for_v320(self):
        from runtime.paths import APP_VERSION
        self.assertEqual(APP_VERSION, "3.2.0")
        self.assertTrue((ROOT_DIR / "CHANGELOG_v3.2.0.md").is_file())
        self.assertTrue((ROOT_DIR / "docs" / "release-notes-v3.2.0.md").is_file())


if __name__ == "__main__":
    unittest.main()
