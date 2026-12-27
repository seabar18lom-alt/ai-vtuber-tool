"""v3.0.1 — 구버전 프리셋 자동 복구 · Studio 자동 파츠 무반응 수정 · 프리셋 카드 썸네일 제거 테스트.

quickjs 가 설치된 환경(로컬 개발)에서는 실제 studio.js/runtime.js 를 DOM 스텁에서 실행해
렌더 결과(HTML)까지 검증한다. quickjs 가 없는 CI 에서는 정적 소스 계약 검사가 항상 실행되고,
실행 렌더 검사는 skip 된다.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
FE = ROOT_DIR / "runtime" / "frontend"
sys_path_root = str(ROOT_DIR)

try:  # 선택 의존성(requirements 에 없음). 있으면 실제 렌더까지 검증
    import quickjs  # type: ignore
except Exception:  # pragma: no cover
    quickjs = None

from shared import preset_store  # noqa: E402

PNG_1X1_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def _seed_aki(tmp: Path) -> Path:
    presets = tmp / "Presets"
    res = preset_store.seed_default_preset(presets)
    assert res.get("seeded"), res
    return presets


class TestV301PresetRepair(unittest.TestCase):
    def test_legacy_aki_missing_voice_is_not_corrupt_and_scan_is_read_only(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = presets / "aki"
            (aki / "voice" / "voice.json").unlink()
            (aki / "brain" / "character.json").unlink()

            cards = preset_store.scan_presets(presets)
            self.assertEqual(cards[0]["status"], "ok", "voice 누락은 손상이 아니다")
            self.assertIn("voice", cards[0]["missing_files"])
            self.assertTrue(cards[0]["needs_repair"])

            # 읽기 전용 폴백: Runtime 은 쓰지 않고도 정상 로드·재생 준비 완료
            loaded = preset_store.load_preset("aki", presets, verify_files=True)
            self.assertEqual(loaded["voice"].get("provider"), "edge_tts")
            self.assertEqual(loaded["character"].get("display_name"), "아키 (Aki)")
            self.assertEqual(loaded["name"], "아키 (Aki)")
            pack = preset_store.build_runtime_pack("aki", presets)
            self.assertTrue(pack["voice"])
            self.assertGreaterEqual(pack["parts_status"]["total_pngs"], 41)
            self.assertFalse((aki / "voice" / "voice.json").exists(), "스캔·로드는 Presets 에 쓰지 않는다(읽기 전용)")

    def test_repair_fills_only_missing_files_and_preserves_user_parts_and_settings(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = presets / "aki"
            # 사용자가 이름·호흡 설정을 바꿔 둔 상태 + 빠진 파일 2개
            mf_path = aki / "preset.json"
            mf = json.loads(mf_path.read_text(encoding="utf-8"))
            mf["name"] = "내 아키"
            mf_path.write_text(json.dumps(mf, ensure_ascii=False), encoding="utf-8")
            rig = aki / "appearance" / "rigging.json"
            rig_before = rig.read_bytes()
            parts_before = sorted(p.name for p in (aki / "appearance" / "parts").rglob("*.png"))
            (aki / "voice" / "voice.json").unlink()
            (aki / "brain" / "character.json").unlink()

            rep = preset_store.repair_preset_folder("aki", presets)
            self.assertTrue(rep["ok"])
            self.assertIn("voice", rep["repaired"])
            self.assertIn("character", rep["repaired"])
            self.assertTrue(rep["changed"])
            self.assertTrue(rep["ok"] and (aki / "voice" / "voice.json").is_file())
            self.assertTrue((aki / "brain" / "character.json").is_file())
            self.assertEqual(json.loads((aki / "voice" / "voice.json").read_text(encoding="utf-8")).get("provider"), "edge_tts")
            self.assertEqual(json.loads((aki / "brain" / "character.json").read_text(encoding="utf-8")).get("id"), "aki")
            # 사용자 파일·설정은 그대로
            mf_after = json.loads(mf_path.read_text(encoding="utf-8"))
            self.assertEqual(mf_after["name"], "내 아키")
            self.assertEqual(rig.read_bytes(), rig_before)
            self.assertEqual(sorted(p.name for p in (aki / "appearance" / "parts").rglob("*.png")), parts_before)
            # 원본 매니페스트 백업 + files 목록 갱신 + 검증 통과
            self.assertTrue((presets / ".backup" / "repair-aki" / "preset.json").is_file())
            cards = preset_store.scan_presets(presets)
            self.assertEqual(cards[0]["status"], "ok")
            self.assertEqual(cards[0]["missing_files"], [])
            preset_store.load_preset("aki", presets, verify_files=True)
            # 두 번째 실행은 아무것도 바꾸지 않는다(멱등)
            rep2 = preset_store.repair_preset_folder("aki", presets)
            self.assertEqual(rep2["repaired"], [])
            self.assertFalse(rep2["changed"])

    def test_repair_never_overwrites_existing_user_voice_or_thumbnail(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = presets / "aki"
            voice = aki / "voice" / "voice.json"
            custom = {"provider": "browser", "model": "사용자 목소리", "rate": 1.2}
            voice.write_text(json.dumps(custom, ensure_ascii=False), encoding="utf-8")
            (aki / "brain" / "character.json").unlink()
            rep = preset_store.repair_preset_folder("aki", presets)
            self.assertEqual(rep["repaired"], ["character"])
            self.assertEqual(json.loads(voice.read_text(encoding="utf-8")), custom)

    def test_generic_preset_missing_refs_falls_back_and_repairs_without_thumbnail_file(self):
        with tempfile.TemporaryDirectory() as td:
            presets = Path(td) / "Presets"
            pdir = presets / "mint"
            pdir.mkdir(parents=True)
            (pdir / "preset.json").write_text(json.dumps({
                "schema_version": 1, "id": "mint", "name": "민트",
                "engine": {"renderer": "parts2d", "params": "appearance/appearance.json"},
                "voice": "voice/voice.json", "brain": "brain/brain.json", "memory": "memory/memory.json",
                "thumbnail": "thumbnail.png",
            }, ensure_ascii=False), encoding="utf-8")
            cards = preset_store.scan_presets(presets)
            self.assertEqual(cards[0]["status"], "ok")
            self.assertEqual(sorted(cards[0]["missing_files"]), ["brain", "memory", "thumbnail", "voice"])
            loaded = preset_store.load_preset("mint", presets)
            self.assertEqual(loaded["voice"].get("model"), "ko-KR-SunHiNeural")
            self.assertEqual(loaded["brain"].get("provider"), "ollama")
            self.assertEqual(loaded["memory"].get("history"), [])
            self.assertEqual(loaded["character"], {})

            rep = preset_store.repair_preset_folder("mint", presets)
            self.assertEqual(sorted(rep["repaired"]), ["brain", "memory", "voice"])
            self.assertIn("thumbnail", rep["ignored"])
            self.assertTrue((pdir / "voice" / "voice.json").is_file())
            self.assertTrue((pdir / "brain" / "brain.json").is_file())
            self.assertTrue((pdir / "memory" / "memory.json").is_file())
            self.assertFalse((pdir / "thumbnail.png").exists(), "썸네일은 자동 생성하지 않고 참조만 무시")
            mf = json.loads((pdir / "preset.json").read_text(encoding="utf-8"))
            self.assertNotIn("thumbnail", mf)
            self.assertEqual(mf["voice"], "voice/voice.json")
            cards2 = preset_store.scan_presets(presets)
            self.assertEqual(cards2[0]["missing_files"], [])

    def test_seed_default_preset_existing_aki_gets_missing_files_repaired(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            (presets / "aki" / "voice" / "voice.json").unlink()
            res = preset_store.seed_default_preset(presets)
            self.assertFalse(res["seeded"])
            self.assertEqual(res["reason"], "exists")
            self.assertIn("voice", res.get("repaired", []))
            self.assertTrue((presets / "aki" / "voice" / "voice.json").is_file())

    def test_studio_session_and_open_auto_repair_legacy_aki(self):
        from runtime import server

        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            (presets / "aki" / "voice" / "voice.json").unlink()
            (presets / "aki" / "brain" / "character.json").unlink()
            env = {
                "AI_VTUBER_PRESETS_DIR": str(presets),
                "AI_VTUBER_DATA_DIR": str(Path(td) / "data"),
                "AI_VTUBER_PACKS_ROOT": "",
                "VTUBER_UI": "studio",
                "AI_VTUBER_PRODUCT": "studio",
            }
            with mock.patch.dict(os.environ, env):
                client = TestClient(server.app)
                sess = client.get("/api/studio/session").json()
                card = {c["id"]: c for c in sess["presets"]}["aki"]
                self.assertEqual(card["status"], "ok")
                self.assertEqual(card["missing_files"], [])
                self.assertTrue((presets / "aki" / "voice" / "voice.json").is_file(), "Studio 세션 조회가 빠진 파일을 복구")
                # 다시 지워도 열기 전에 복구되어 정상 오픈
                (presets / "aki" / "voice" / "voice.json").unlink()
                r = client.post("/api/studio/presets/open", json={"preset_id": "aki"})
                self.assertEqual(r.status_code, 200, r.text)
                body = r.json()
                self.assertTrue(body["ok"])
                self.assertEqual(body["voice"].get("provider"), "edge_tts")
                self.assertTrue((presets / "aki" / "voice" / "voice.json").is_file())

    def test_installer_ships_missing_aki_file_repairs_without_overwrite(self):
        for name in ("setup_suite.iss", "setup_runtime.iss"):
            text = (ROOT_DIR / "installer" / name).read_text(encoding="utf-8-sig")
            for rel in ("voice\\voice.json", "brain\\brain.json", "brain\\character.json", "memory\\memory.json"):
                line = next((ln for ln in text.splitlines() if f"seed\\aki\\{rel}" in ln and "Source:" in ln), "")
                self.assertTrue(line, f"{name}: {rel} 보충 항목 없음")
                self.assertIn("onlyifdoesntexist", line, f"{name}: {rel} 는 기존 사용자 파일을 덮으면 안 됨")
                self.assertIn("uninsneveruninstall", line)
            self.assertIn('Source: "{#RuntimeStageDir}\\seed\\aki\\*"', text)
            self.assertIn("Check: IsAkiPresetMissing", text)


# ---------------------------------------------------------------------------
# 프론트엔드 정적 계약 (quickjs 없는 CI 에서도 항상 실행)
# ---------------------------------------------------------------------------


class TestV301FrontendStaticContracts(unittest.TestCase):
    def test_runtime_card_has_no_thumbnail_image_or_placeholder(self):
        rt_js = (FE / "runtime.js").read_text(encoding="utf-8")
        rt_css = (FE / "runtime.css").read_text(encoding="utf-8")
        rt_html = (FE / "runtime.html").read_text(encoding="utf-8")
        self.assertNotIn("rt-thumb", rt_js)
        self.assertNotIn("🎭", rt_js)
        self.assertNotIn("thumbnail_url", rt_js)
        self.assertNotIn(".rt-thumb", rt_css)
        # 렌더 구역(renderCards)에 img 태그가 없다
        start = rt_js.index("function renderCards")
        end = rt_js.index("function updateSelectedUi", start)
        chunk = rt_js[start:end]
        self.assertNotIn("<img", chunk)
        self.assertIn("rt-card-title", chunk)
        # v3.0.1 UI 계약(업데이트 바·설정 토글·수동 버튼·스타트업 상태)
        for token in ("updateBar", "updateBarApplyBtn", "updEnabled", "updAutoApply", "saveUpdaterBtn", "/api/updater/status", "/api/updater/apply", "/api/app-config", "watchUpdater"):
            self.assertIn(token, rt_html + rt_js, token)

    def test_studio_preset_list_has_no_thumbnail_image_or_placeholder(self):
        st_js = (FE / "studio.js").read_text(encoding="utf-8")
        st_css = (FE / "studio.css").read_text(encoding="utf-8")
        st_html = (FE / "studio.html").read_text(encoding="utf-8")
        start = st_js.index("function renderPresetList")
        end = st_js.index("function banner", start)
        chunk = st_js[start:end]
        self.assertNotIn("<img", chunk)
        self.assertNotIn("pi-ph", chunk)
        self.assertNotIn("🎭", chunk)
        self.assertNotIn("thumbnail_url", chunk)
        self.assertIn("ps-name", chunk)
        self.assertNotIn(".preset-item img", st_css)
        self.assertNotIn(".pi-ph", st_css)
        # v3.0.1 UI 계약
        for token in ("studioUpdateBar", "studioUpdateApplyBtn", "upd-autoApply", "applyUpdateBtn", "/api/updater/status", "watchUpdater"):
            self.assertIn(token, st_html + st_js, token)
        # 자동 파츠 상태줄은 분할 버튼 바로 아래(같은 카드 안)에 있다
        split_idx = st_html.index('id="autoPartsSplitBtn"')
        status_idx = st_html.index('id="autoPartsStatus"')
        card2_idx = st_html.index("② 캐릭터 설명")
        self.assertGreater(status_idx, split_idx)
        self.assertLess(status_idx, card2_idx)
        self.assertIn('role="status"', st_html[status_idx - 80:status_idx + 60])

    def test_studio_auto_parts_handlers_report_errors_and_guard_closed_preset(self):
        st_js = (FE / "studio.js").read_text(encoding="utf-8")
        split_start = st_js.index("async function runSplit")
        split_end = st_js.index("async function runImport", split_start)
        chunk = st_js[split_start:split_end]
        self.assertIn('$("autoPartsSplitBtn").onclick = runSplit', st_js)
        self.assertIn("열린 프리셋이 없습니다", chunk)
        self.assertIn('flash("autoPartsStatus", `분할 실패: ${e.message}`', chunk)
        self.assertIn('banner(`자동 분할 실패: ${e.message}`', chunk)
        self.assertIn('flash("autoPartsStatus", `\'${file.name}\' 업로드 중...`, 0)', chunk)

    def test_thumbnail_api_fields_and_files_remain_untouched(self):
        # UI 에서만 안 그리고, API 의 thumbnail_url·thumbnail.png 파일 자체는 보존한다.
        from runtime import server

        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            self.assertTrue((presets / "aki" / "thumbnail.png").is_file())
            env = {"AI_VTUBER_PRESETS_DIR": str(presets), "AI_VTUBER_DATA_DIR": str(Path(td) / "data"), "AI_VTUBER_PACKS_ROOT": "", "VTUBER_UI": "studio", "AI_VTUBER_PRODUCT": "studio"}
            with mock.patch.dict(os.environ, env):
                client = TestClient(server.app)
                sess = client.get("/api/studio/session").json()
                self.assertIn("/preset-assets/aki/thumbnail.png", sess["presets"][0]["thumbnail_url"])
                self.assertEqual(client.get("/preset-assets/aki/thumbnail.png").status_code, 200)


# ---------------------------------------------------------------------------
# quickjs 실행 렌더 검사 (설치된 환경에서만 실행)
# ---------------------------------------------------------------------------

_JS_STUB = r"""
var __errors = [];
var __handlers = {};
globalThis.addEventListener = function(type, fn){ (__handlers[type] = __handlers[type] || []).push(fn); };
globalThis.removeEventListener = function(){};
globalThis.requestAnimationFrame = function(){ return 1; };
globalThis.cancelAnimationFrame = function(){};
globalThis.setTimeout = function(fn, ms){ return 1; };
globalThis.clearTimeout = function(){};
globalThis.setInterval = function(){ return 1; };
globalThis.clearInterval = function(){};
globalThis.alert = function(){}; globalThis.confirm = function(){ return true; }; globalThis.prompt = function(){ return ""; };
globalThis.navigator = { clipboard: { writeText: function(){ return Promise.resolve(); } }, userAgent: "quickjs", platform: "test" };
globalThis.localStorage = { _s: {}, getItem: function(k){ return this._s[k] || null; }, setItem: function(k,v){ this._s[k]=String(v); }, removeItem: function(k){ delete this._s[k]; } };
globalThis.location = { search: __SEARCH, origin: __BASE, href: __BASE + "/", protocol: "http:", pathname: "/" };
globalThis.history = { replaceState: function(){}, pushState: function(){} };
globalThis.speechSynthesis = { speak: function(){}, cancel: function(){} };
globalThis.SpeechSynthesisUtterance = function(){};
globalThis.window = globalThis;
globalThis.screen = { width: 1600, height: 900 };
globalThis.performance = { now: function(){ return Date.now(); } };
globalThis.open = function(){ return { focus: function(){}, closed: false }; };
globalThis.Audio = function(){ this.play = function(){ return Promise.resolve(); }; this.pause = function(){}; };
globalThis.WebSocket = function(url){ this.url = url; this.readyState = 1; this.send = function(){}; this.close = function(){}; };
WebSocket.OPEN = 1;
globalThis.FileReader = function(){
  var self = this; this.result = "";
  this.readAsDataURL = function(file){
    self.result = "data:image/png;base64," + ((file && file._b64) || "");
    Promise.resolve().then(function(){ if (self.onload) self.onload({}); });
  };
};
if (typeof URLSearchParams === "undefined") {
  globalThis.URLSearchParams = function(s){ this._q = {}; String(s || "").replace(/^\?/, "").split("&").forEach(function(kv){ if (!kv) return; var i = kv.indexOf("="); var k = i < 0 ? kv : kv.slice(0, i); var v = i < 0 ? "" : kv.slice(i + 1); this._q[decodeURIComponent(k)] = decodeURIComponent(v); }, this); };
  URLSearchParams.prototype.get = function(k){ return this._q[k] !== undefined ? this._q[k] : null; };
  URLSearchParams.prototype.has = function(k){ return this._q[k] !== undefined; };
}
function __ctx(canvasEl){
  return new Proxy({ canvas: canvasEl }, {
    get: function(t, k){
      if (typeof k !== "string") return t[k];
      if (k in t) return t[k];
      if (k === "getImageData" || k === "createImageData") return function(x, y, w, h){
        if (x && typeof x === "object") { w = x.width; h = x.height; }
        else if (arguments.length <= 2) { w = x; h = y; }
        w = Math.max(1, (w | 0)); h = Math.max(1, (h | 0));
        var data = new Uint8ClampedArray(w * h * 4);
        for (var i = 3; i < data.length; i += 4) data[i] = 255;
        return { data: data, width: w, height: h };
      };
      if (k === "createRadialGradient" || k === "createLinearGradient" || k === "createConicGradient" || k === "createPattern") return function(){ return { addColorStop: function(){} }; };
      if (k === "measureText") return function(txt){ return { width: String(txt).length * 8 }; };
      if (k === "getTransform") return function(){ return { a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }; };
      if (k === "isPointInPath" || k === "isPointInStroke") return function(){ return false; };
      return function(){};
    },
    set: function(t, k, v){ t[k] = v; return true; }
  });
}
function __El(id){
  this.id = id || "";
  this.style = {}; this.dataset = {}; this.children = []; this.value = ""; this.checked = false; this.disabled = false;
  this.textContent = ""; this.innerHTML = ""; this.className = ""; this.title = ""; this.src = ""; this.href = ""; this.download = "";
  this.width = 300; this.height = 300; this.clientWidth = 800; this.clientHeight = 600; this.files = []; this.accept = "";
  this.classList = { _s:{}, add: function(c){ this._s[c]=1; }, remove: function(c){ delete this._s[c]; }, toggle: function(c, v){ if (v === undefined ? !this._s[c] : v) this._s[c]=1; else delete this._s[c]; }, contains: function(c){ return !!this._s[c]; } };
  this.appendChild = function(c){ this.children.push(c); return c; };
  this.insertBefore = function(c){ this.children.push(c); return c; };
  this.removeChild = function(){}; this.remove = function(){};
  this.focus = function(){}; this.blur = function(){}; this.click = function(){}; this.select = function(){}; this.scrollIntoView = function(){};
  this.addEventListener = function(t, fn){ (this._ls = this._ls || {}); (this._ls[t] = this._ls[t] || []).push(fn); };
  this.removeEventListener = function(){}; this.setPointerCapture = function(){}; this.releasePointerCapture = function(){};
  this.setAttribute = function(k, v){ this["attr_" + k] = v; }; this.getAttribute = function(k){ return this["attr_" + k] || null; };
  this.hasAttribute = function(){ return false; };
  this.querySelector = function(){ return new __El("q"); };
  this.querySelectorAll = function(){ return []; };
  this.closest = function(){ return null; };
  this.dispatchEvent = function(){};
  this.getBoundingClientRect = function(){ return { left: 0, top: 0, width: 300, height: 300, right: 300, bottom: 300 }; };
  this.getContext = function(){ return __ctx(this); };
  this.toDataURL = function(){ return "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="; };
  this.toBlob = function(cb){ if (cb) cb(null); };
  this.play = function(){ return Promise.resolve(); }; this.pause = function(){};
  this.contentWindow = null; this.parentElement = null; this.tagName = "DIV";
}
var __knownIds = null;  // null 이면 모든 id 허용(runtime), 배열이면 그 id 만 존재(studio.html 파싱)
var __els = {};
function __byId(id){
  if (__knownIds && __knownIds.indexOf(id) < 0) return null;
  if (!__els[id]) { __els[id] = new __El(id); __els[id].parentElement = new __El("parent"); }
  return __els[id];
}
globalThis.document = {
  body: new __El("body"), documentElement: new __El("html"), activeElement: null,
  getElementById: function(id){ return __byId(id); },
  createElement: function(tag){ return new __El(tag); },
  createElementNS: function(ns, tag){ return new __El(tag); },
  querySelector: function(sel){ if (sel && sel[0] === "#" && sel.indexOf(" ") < 0) return __byId(sel.slice(1)); return new __El(sel); },
  querySelectorAll: function(sel){ return []; },
  addEventListener: function(type, fn){ (__handlers[type] = __handlers[type] || []).push(fn); },
  removeEventListener: function(){}, title: ""
};
function Image(){ this.naturalWidth = 100; this.naturalHeight = 100; this.width = 100; this.height = 100; this.complete = true; }
globalThis.Image = Image;
globalThis.fetch = function(url, opts){
  var u = String(url);
  if (u.indexOf("http") !== 0) u = __BASE + u;
  var r = JSON.parse(__http(u, JSON.stringify(opts || {})));
  return Promise.resolve({
    ok: r.ok, status: r.status,
    json: function(){ return Promise.resolve(r.json !== undefined && r.json !== null ? r.json : {}); },
    text: function(){ return Promise.resolve(r.body || ""); },
    blob: function(){ return Promise.resolve({}); }
  });
};
globalThis.__dispatch = function(type){
  var hs = __handlers[type] || [];
  var ps = [];
  for (var i = 0; i < hs.length; i++) {
    try { var p = hs[i]({ type: type }); if (p && p.then) ps.push(p); } catch (e) { __errors.push(type + " handler: " + (e && e.stack || e)); }
  }
  return Promise.all(ps).catch(function(e){ __errors.push("dispatch async: " + (e && e.stack || e)); });
};
"""


def _make_http_from_client(client: TestClient, base: str):
    def _http(url, opts_json):
        opts = json.loads(opts_json or "{}") or {}
        path = url[len(base):] if url.startswith(base) else url
        method = opts.get("method", "GET" if opts.get("body") is None else "POST")
        body = opts.get("body")
        content = body.encode("utf-8") if isinstance(body, str) else (json.dumps(body).encode("utf-8") if body is not None else None)
        headers = dict(opts.get("headers") or {})
        resp = client.request(method, path, content=content, headers=headers)
        txt = resp.text
        try:
            parsed = resp.json()
        except Exception:
            parsed = None
        return json.dumps({"ok": 200 <= resp.status_code < 300, "status": resp.status_code, "body": txt[:200000], "json": parsed})
    return _http


@unittest.skipIf(quickjs is None, "quickjs 미 설치(선택) — 정적 계약 검사는 TestV301FrontendStaticContracts 가 수행")
class TestV301FrontendRenderQuickJS(unittest.TestCase):
    def _ctx(self, base: str, known_ids: list[str] | None, http_fn):
        ctx = quickjs.Context()
        ctx.add_callable("__http", http_fn)
        ctx.eval(f"var __BASE = {json.dumps(base)}; var __SEARCH = '';")
        ctx.eval(_JS_STUB)
        if known_ids is not None:
            ctx.eval(f"__knownIds = {json.dumps(known_ids)};")
        return ctx

    @staticmethod
    def _drain(ctx, rounds: int = 6000):
        for _ in range(rounds):
            try:
                more = ctx.execute_pending_job()
            except Exception as exc:  # noqa: BLE001
                print("[JOB ERROR]", exc)
                break
            if not more:
                break
            time.sleep(0.001)

    def test_runtime_cards_render_without_thumbnail_img_or_emoji(self):
        rt_html = (FE / "runtime.html").read_text(encoding="utf-8")
        payloads = {
            "/api/cards?probe_shared=true": {
                "version": "3.0.1", "presets_dir": "/tmp/Presets", "resources": {}, "evaluation": {"level": "ok", "warnings": []},
                "running": [], "shared_servers": {"ollama_url": "x", "gpt_sovits_url": "y"}, "wake_active": "",
                "presets": [
                    {"id": "aki", "name": "아키 (Aki)", "status": "ok", "engine": {"renderer": "parts2d"}, "tags": ["기본"],
                     "thumbnail_url": "/api/preset-assets/aki/thumbnail.png", "has_thumbnail": True, "estimated_ram_mb": 380,
                     "wake_phrases": ["아키야"], "version": "2026.12.27", "description": "설명"},
                    {"id": "mint", "name": "민트", "status": "ok", "engine": {"renderer": "parts2d"}, "tags": [],
                     "thumbnail_url": "", "has_thumbnail": False, "estimated_ram_mb": 300, "wake_phrases": [], "version": "1"},
                ],
            },
            "/api/updater/status": {"ok": True, "state": "available", "auto_apply": False, "has_update": True, "suppressed": False, "message": "새 버전 v3.0.2을(를) 사용할 수 있습니다 (현재 v3.0.1)."},
        }

        def http_fn(url, opts_json):
            path = "/" + url.split("/", 3)[3]
            if path in payloads:
                return json.dumps({"ok": True, "status": 200, "body": "", "json": payloads[path]})
            return json.dumps({"ok": True, "status": 200, "body": "", "json": {}})

        ctx = self._ctx("http://127.0.0.1:9", None, http_fn)
        ctx.eval((FE / "runtime.js").read_text(encoding="utf-8"))
        ctx.eval("globalThis.__dispatch('DOMContentLoaded');")
        self._drain(ctx)
        errors = json.loads(ctx.eval("JSON.stringify(__errors)"))
        self.assertEqual(errors, [])
        grid = ctx.eval("(__els.cardsGrid||{}).innerHTML || ''")
        self.assertIn("아키 (Aki)", grid)
        self.assertIn("민트", grid)
        self.assertNotIn("<img", grid)
        self.assertNotIn("rt-thumb", grid)
        self.assertNotIn("🎭", grid)
        self.assertNotIn("thumbnail.png", grid)
        # 수동 모드(auto_apply=false)에서는 업데이트 바 + 적용 버튼이 뜬다
        self.assertEqual(ctx.eval("__els.updateBar.style.display"), "flex")
        self.assertEqual(ctx.eval("__els.updateBarApplyBtn.style.display"), "inline-block")
        self.assertIn("v3.0.2", ctx.eval("__els.updateBarText.textContent"))

    def test_studio_shell_repairs_legacy_aki_and_renders_list_without_thumbnail(self):
        from runtime import server

        studio_ids = sorted(set(re.findall(r'id="([^"]+)"', (FE / "studio.html").read_text(encoding="utf-8"))))
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            (presets / "aki" / "voice" / "voice.json").unlink()
            (presets / "aki" / "brain" / "character.json").unlink()
            env = {"AI_VTUBER_PRESETS_DIR": str(presets), "AI_VTUBER_DATA_DIR": str(Path(td) / "data"), "AI_VTUBER_PACKS_ROOT": "", "VTUBER_UI": "studio", "AI_VTUBER_PRODUCT": "studio"}
            from studio import studio_api as _studio_api
            with mock.patch.dict(os.environ, env), mock.patch.dict(_studio_api._ACTIVE_PRESET, {"id": ""}):
                client = TestClient(server.app)
                base = "http://127.0.0.1:9"
                http_fn = _make_http_from_client(client, base)
                ctx = self._ctx(base, studio_ids, http_fn)
                ctx.eval((FE / "avatar.js").read_text(encoding="utf-8"))
                ctx.eval((FE / "studio.js").read_text(encoding="utf-8"))
                ctx.eval("globalThis.__dispatch('DOMContentLoaded');")
                self._drain(ctx)
                errors = json.loads(ctx.eval("JSON.stringify(__errors)"))
                self.assertEqual(errors, [])
                banner = ctx.eval("(__els.sessionBanner||{}).textContent || ''")
                self.assertNotIn("프리셋 열기 실패", banner)
                self.assertNotIn("초기화 오류", banner)
                # 구버전 프리셋이 자동 복구되어 정상 목록으로 열린다
                self.assertTrue((presets / "aki" / "voice" / "voice.json").is_file())
                self.assertTrue((presets / "aki" / "brain" / "character.json").is_file())
                plist = ctx.eval("(__els.presetList||{}).innerHTML || ''")
                self.assertIn("아키", plist)
                self.assertNotIn("<img", plist)
                self.assertNotIn("pi-ph", plist)
                self.assertNotIn("🎭", plist)
                self.assertNotIn("thumbnail", plist)
                self.assertNotIn("손상", plist)
                # 자동 파츠 버튼 핸들러가 실제로 붙어 있다
                self.assertEqual(ctx.eval("typeof __els.autoPartsSplitBtn.onclick"), "function")
                # 실제 서버로 '파일 선택 → 자동 분할' 클릭: 단일 전신 이미지 → 예상된 분할 실패 메시지가 상태줄에 표시
                ctx.eval("__els.autoPartsSheetFile.files = [{name:'aki_full.png', _b64:" + json.dumps(PNG_1X1_B64) + "}];")
                ctx.eval("__els.autoPartsSplitBtn.disabled = false; __els.autoPartsSplitBtn.onclick();")
                self._drain(ctx)
                status = ctx.eval("(__els.autoPartsStatus||{}).textContent || ''")
                self.assertTrue(status.startswith("분할 실패:"), status)
                self.assertTrue(len(status) > len("분할 실패:"), f"실패 이유가 있어야 함: {status}")
                errors2 = json.loads(ctx.eval("JSON.stringify(__errors)"))
                self.assertEqual(errors2, [])

    def test_studio_corrupt_preset_state_split_click_shows_error_not_silent(self):
        from runtime import server

        studio_ids = sorted(set(re.findall(r'id="([^"]+)"', (FE / "studio.html").read_text(encoding="utf-8"))))
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = tmp / "Presets"
            broken = presets / "broken"
            broken.mkdir(parents=True)
            (broken / "preset.json").write_text("{not json", encoding="utf-8")
            env = {"AI_VTUBER_PRESETS_DIR": str(presets), "AI_VTUBER_DATA_DIR": str(tmp / "data"), "AI_VTUBER_PACKS_ROOT": "", "VTUBER_UI": "studio", "AI_VTUBER_PRODUCT": "studio"}
            from studio import studio_api as _studio_api
            with mock.patch.dict(os.environ, env), mock.patch.dict(_studio_api._ACTIVE_PRESET, {"id": ""}):
                client = TestClient(server.app)
                base = "http://127.0.0.1:9"
                ctx = self._ctx(base, studio_ids, _make_http_from_client(client, base))
                ctx.eval((FE / "avatar.js").read_text(encoding="utf-8"))
                ctx.eval((FE / "studio.js").read_text(encoding="utf-8"))
                ctx.eval("globalThis.__dispatch('DOMContentLoaded');")
                self._drain(ctx)
                self.assertEqual(json.loads(ctx.eval("JSON.stringify(__errors)")), [])
                banner = ctx.eval("(__els.sessionBanner||{}).textContent || ''")
                self.assertIn("손상", banner)
                plist = ctx.eval("(__els.presetList||{}).innerHTML || ''")
                self.assertIn("손상", plist)
                self.assertNotIn("<img", plist)
                self.assertEqual(ctx.eval("typeof __els.autoPartsSplitBtn.onclick"), "function")
                # 파일을 골라 버튼을 눌러도 예전처럼 조용히 아무것도 안 하지 않고 이유를 표시한다
                ctx.eval("__els.autoPartsSheetFile.files = [{name:'aki_full.png', _b64:" + json.dumps(PNG_1X1_B64) + "}];")
                ctx.eval("__els.autoPartsSplitBtn.onclick();")
                self._drain(ctx)
                status = ctx.eval("(__els.autoPartsStatus||{}).textContent || ''")
                self.assertIn("분할 실패:", status)
                self.assertIn("열린 프리셋이 없습니다", status)
                self.assertIn("자동 분할 실패", ctx.eval("(__els.sessionBanner||{}).textContent || ''"))
                self.assertEqual(json.loads(ctx.eval("JSON.stringify(__errors)")), [])

    def test_studio_updater_banner_uses_server_startup_status(self):
        from runtime import server

        studio_ids = sorted(set(re.findall(r'id="([^"]+)"', (FE / "studio.html").read_text(encoding="utf-8"))))
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = _seed_aki(tmp)
            env = {"AI_VTUBER_PRESETS_DIR": str(presets), "AI_VTUBER_DATA_DIR": str(tmp / "data"), "AI_VTUBER_PACKS_ROOT": "", "VTUBER_UI": "studio", "AI_VTUBER_PRODUCT": "studio"}
            from studio import studio_api as _studio_api
            with mock.patch.dict(os.environ, env), mock.patch.dict(_studio_api._ACTIVE_PRESET, {"id": ""}):
                client = TestClient(server.app)
                from runtime.auto_update import AutoUpdateManager

                fresh = AutoUpdateManager()
                fresh._set(state="available", ok=True, has_update=True, auto_apply=False, suppressed=False, latest_version="v3.0.2",
                           message="새 버전 v3.0.2을(를) 사용할 수 있습니다 (현재 v3.0.1).")
                base = "http://127.0.0.1:9"
                with mock.patch.object(server, "auto_update", fresh):
                    ctx = self._ctx(base, studio_ids, _make_http_from_client(client, base))
                    ctx.eval((FE / "avatar.js").read_text(encoding="utf-8"))
                    ctx.eval((FE / "studio.js").read_text(encoding="utf-8"))
                    ctx.eval("globalThis.__dispatch('DOMContentLoaded');")
                    self._drain(ctx)
                self.assertEqual(json.loads(ctx.eval("JSON.stringify(__errors)")), [])
                self.assertEqual(ctx.eval("__els.studioUpdateBar.style.display"), "flex")
                self.assertEqual(ctx.eval("__els.studioUpdateApplyBtn.style.display"), "inline-block")
                self.assertIn("v3.0.2", ctx.eval("__els.studioUpdateBarText.textContent"))


if __name__ == "__main__":
    unittest.main()
