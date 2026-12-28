/* AI-Character-Studio v3.2.0 — 도킹형 제작툴 프론트엔드 (외형·리그·지능·설정·그리기 워크벤치 연동) */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const state = {
    session: null,
    presetId: "",
    bundle: null,
    renderer: null,
    selectedSlot: "",
    editors: {},
    psdStatus: null,
    ws: null,
    dirty: false,
    docsDraft: [],
    rigPolling: null,
    rigJobId: "",
    setupHardware: null,
    setupCatalog: null,
    setupJobId: "",
  };

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    if (!res.ok) {
      const msg = (data && (data.message || data.detail)) || `HTTP ${res.status}`;
      const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
      err.code = data && data.code;
      err.data = data;
      throw err;
    }
    return data;
  }
  const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  const put = (url, body) => api(url, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

  function flash(id, msg, ms = 5000, cls = "") {
    const el = typeof id === "string" ? $(id) : id;
    if (!el) return;
    el.textContent = msg;
    el.className = cls ? `${el.className.split(" ").filter((c) => c !== "dirty" && c !== "saved").join(" ")} ${cls}` : el.className;
    if (ms > 0) setTimeout(() => { if (el.textContent === msg) el.textContent = ""; }, ms);
  }
  function clog(line) {
    const box = $("studioConsole");
    if (!box) return;
    const stamp = new Date().toLocaleTimeString("ko-KR", { hour12: false });
    box.textContent += `\n[${stamp}] ${line}`;
    box.scrollTop = box.scrollHeight;
  }
  function fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => { const s = String(r.result || ""); const i = s.indexOf(","); resolve(i >= 0 ? s.slice(i + 1) : s); };
      r.onerror = () => reject(new Error("파일을 읽지 못했습니다."));
      r.readAsDataURL(file);
    });
  }
  function cacheBustPack(pack) {
    if (!pack) return pack;
    const copy = JSON.parse(JSON.stringify(pack));
    const files = copy.parts_status && copy.parts_status.files;
    if (files) {
      const t = Date.now();
      Object.keys(files).forEach((k) => { files[k] = `${files[k].split("?")[0]}?t=${t}`; });
    }
    return copy;
  }

  /* ------------------------------------------------------------------ */
  /* 메뉴·워크스페이스·도크                                             */
  /* ------------------------------------------------------------------ */
  function closeMenus() { document.querySelectorAll(".s-menu.open").forEach((m) => m.classList.remove("open")); }

  function setWorkspace(name) {
    document.querySelectorAll(".ws-tab").forEach((b) => b.classList.toggle("active", b.dataset.workspace === name));
    const map = { appearance: "parts", rig: "rig", intelligence: "intelligence", export: "config" };
    setBottomPane(map[name] || "parts");
  }
  function setBottomPane(pane) {
    document.querySelectorAll(".bt-tab").forEach((b) => b.classList.toggle("active", b.dataset.pane === pane));
    document.querySelectorAll("#bottomPanes .pane").forEach((p) => p.classList.toggle("active", p.id === `pane-${pane}`));
    const dock = $("bottomDock");
    if (dock && dock.classList.contains("collapsed")) { dock.classList.remove("collapsed"); $("dockToggleBtn").textContent = "▾ 접기"; }
  }

  /* ------------------------------------------------------------------ */
  /* 세션 · 프리셋 목록 · 열기                                          */
  /* ------------------------------------------------------------------ */
  async function loadSession() {
    state.session = await api("/api/studio/session");
    state.editors = state.session.editors || {};
    renderPresetList(state.session.presets || [], state.session.active_preset || "");
    const sel = $("presetSelect");
    const cards = (state.session.presets || []).filter((c) => c.status === "ok");
    sel.innerHTML = cards.map((c) => `<option value="${esc(c.id)}">${esc(c.name)} (${esc(c.id)})</option>`).join("");
    $("presetCountBadge").textContent = String(cards.length);
    $("statusFolder").textContent = `폴더: ${state.session.presets_dir} (${state.session.presets_dir_source})`;
    $("presetsDirInput").value = state.session.presets_dir || "";
    const cloneSel = $("i-cloneFrom");
    cloneSel.innerHTML = cards.map((c) => `<option value="${esc(c.id)}">${esc(c.name)} (${esc(c.id)})</option>`).join("") || `<option value="">(복제 원본 없음 — 기본 시드)</option>`;
    return state.session;
  }

  function renderPresetList(cards, activeId) {
    const box = $("presetList");
    const okCards = cards || [];
    box.innerHTML = okCards.map((c) => {
      // v3.0.1: 프리셋 목록 썸네일 그림(플레이스홀더 포함) 제거 — 이름·상태만 표시
      const sub = c.status === "ok"
        ? `${esc((c.engine || {}).renderer || "parts2d")}${c.dirty ? " · 미저장" : c.opened ? " · 열림" : ""}`
        : `손상됨: ${esc(c.error || c.error_code || "")}`;
      return `<div class="preset-item ${c.id === activeId ? "active" : ""} ${c.status !== "ok" ? "corrupt" : ""}" data-preset="${esc(c.id)}" title="${esc(c.description || c.name)}">
        <div style="min-width:0;flex:1;"><div class="ps-name">${esc(c.name)} ${c.status === "ok" ? "" : '<span class="badge err">손상</span>'}</div><div class="ps-sub">${sub}</div></div></div>`;
    }).join("") || `<div class="s-muted">프리셋이 없습니다. 파일 메뉴의 ‘새 프리셋 만들기’를 쓰세요.</div>`;
    box.querySelectorAll(".preset-item").forEach((el) => {
      el.onclick = () => { const id = el.dataset.preset; if (id && id !== state.presetId) openPreset(id).catch((e) => banner(`프리셋 열기 실패: ${e.message}`)); };
    });
  }

  function banner(msg, ms = 6000) {
    const el = $("sessionBanner");
    if (!el) return;
    el.textContent = msg || "";
    el.style.display = msg ? "block" : "none";
    if (ms > 0 && msg) setTimeout(() => { if (el.textContent === msg) el.style.display = "none"; }, ms);
  }

  async function openPreset(id, reload = false) {
    if (!id) return;
    if (!reload && state.dirty && state.presetId && id !== state.presetId) {
      if (!confirm(`'${state.presetId}'에 저장하지 않은 변경이 있습니다. 프리셋을 저장하지 않고 '${id}'를 여시겠습니까?`)) return;
    }
    const bundle = await post("/api/studio/presets/open", { preset_id: id, reload });
    applyBundle(bundle);
    clog(`프리셋 열기: ${id}${reload ? " (저장본에서 다시 열기)" : ""}`);
    try { history.replaceState(null, "", `/?preset=${encodeURIComponent(id)}`); } catch {}
  }

  function applyBundle(bundle) {
    state.presetId = bundle.preset_id;
    state.bundle = bundle;
    state.dirty = !!bundle.dirty;
    state.docsDraft = JSON.parse(JSON.stringify(bundle.knowledge_docs || []));
    state.selectedSlot = Object.keys((bundle.appearance || {}).cut_parts_mapping || {})[0] || "head_base";
    $("presetSelect").value = state.presetId;
    renderPresetList((state.session && state.session.presets) || [], state.presetId);
    // 뷰포트 렌더러
    const pack = cacheBustPack(bundle.pack || {});
    if (state.renderer) {
      state.renderer.cutImages = {};
      state.renderer.setPack(pack);
      state.renderer.setRigging(bundle.appearance || {});
    }
    // 파츠 트리·인스펙터·체크리스트·리깅 폼
    renderPartsTree();
    renderInspector();
    populateAppearanceForm();
    populateIntelForm();
    renderChecklist(bundle.checklist || {});
    renderPartsStatus(bundle.parts_status || {});
    applyForceBadge();
    updateStatusBar();
    // 비동기 패널들
    loadAutoPartsInfo().catch(() => {});
    loadPipelineStatus({ skipJobSync: true }).catch(() => {});
    loadPsdStatus().catch(() => {});
    loadAppConfig().catch(() => {});
    loadEnvCheck(true).catch(() => {});
    loadAutoSegmentInfo().catch(() => {});
  }

  function updateStatusBar() {
    const b = state.bundle || {};
    const manifest = b.preset || {};
    const parts = b.parts_status || {};
    $("statusPreset").textContent = `프리셋: ${state.presetId || "-"} · ${manifest.name || ""}`;
    $("statusParts").textContent = `파츠: ${parts.total_pngs ?? 0}장${parts.has_cut_pack ? " · 렌더 가능" : " · 일부 누락"}`;
    $("statusDirty").textContent = state.dirty ? "미저장 변경" : "저장됨";
    $("statusDirty").className = state.dirty ? "dirty" : "saved";
    $("dirtyBadge").textContent = state.dirty ? "미저장 변경" : "저장됨";
    $("dirtyBadge").className = `badge ${state.dirty ? "warn" : "ok"}`;
    $("statusSaved").textContent = `마지막 저장: ${manifest.updated_at ? new Date(manifest.updated_at).toLocaleString("ko-KR") : "-"}`;
    const engine = manifest.engine || {};
    $("statusCanvas").textContent = `캔버스: 540×720 · 엔진: ${engine.renderer || "parts2d"}`;
    $("viewportInfo").textContent = `540×720 · 파츠 ${parts.total_pngs ?? 0}장`;
  }

  function setDirty(flag) {
    state.dirty = !!flag;
    updateStatusBar();
  }

  /* ------------------------------------------------------------------ */
  /* 파츠 계층 · 인스펙터                                               */
  /* ------------------------------------------------------------------ */
  function renderPartsTree() {
    const box = $("partsTree");
    const b = state.bundle || {};
    const parts = b.parts_status || {};
    const files = parts.files || {};
    const mapping = (b.appearance || {}).cut_parts_mapping || {};
    const filter = ($("partSearch").value || "").trim().toLowerCase();
    const rows = [];
    Object.keys(mapping).sort().forEach((slot) => {
      const rel = mapping[slot];
      const url = files[rel] || "";
      const text = `${slot} ${rel}`.toLowerCase();
      if (filter && !text.includes(filter)) return;
      rows.push(`<div class="part-item ${slot === state.selectedSlot ? "selected" : ""}" data-slot="${esc(slot)}" title="${esc(rel)}">
        ${url ? `<img src="${esc(url)}" alt="" loading="lazy" />` : `<div class="pi-file">∅</div>`}
        <div class="pi-main"><span class="pi-name">${esc(slot)}</span><span class="pi-file">${esc(rel)}</span></div></div>`);
    });
    Object.keys(files).filter((rel) => !Object.values(mapping).includes(rel)).sort().forEach((rel) => {
      if (filter && !rel.toLowerCase().includes(filter)) return;
      rows.push(`<div class="part-item" data-file="${esc(rel)}" title="매핑되지 않은 파츠 파일">
        <img src="${esc(files[rel])}" alt="" loading="lazy" /><div class="pi-main"><span class="pi-name">(미매핑)</span><span class="pi-file">${esc(rel)}</span></div></div>`);
    });
    box.innerHTML = rows.join("") || `<div class="s-muted">표시할 파츠가 없습니다.</div>`;
    $("partsCount").textContent = String(parts.total_pngs ?? 0);
    box.querySelectorAll(".part-item[data-slot]").forEach((el) => {
      el.onclick = () => { state.selectedSlot = el.dataset.slot; renderPartsTree(); renderInspector(); };
      el.ondblclick = () => openPaint(el.dataset.slot);
    });
  }

  function renderInspector() {
    const box = $("inspectorSelection");
    const b = state.bundle || {};
    const slot = state.selectedSlot;
    const mapping = (b.appearance || {}).cut_parts_mapping || {};
    const l = layoutLayer(slot);
    const rel = (l && l.file) || mapping[slot] || "";
    const files = (b.parts_status || {}).files || {};
    const url = files[rel] || "";
    if (!slot) { box.textContent = "파츠를 선택하세요."; return; }
    const lay = layoutOf();
    const hasOriginal = layoutLayers().some((x) => x && x.group === "original");
    const layerHtml = lay && l ? `
      <div class="layout-edit" style="margin-top:10px;border-top:1px solid rgba(255,255,255,0.08);padding-top:8px;">
        <div class="sub-title" style="margin-bottom:4px;">🧩 레이어 편집 <span class="s-muted" style="font-weight:400;">(원본 캔버스 좌표 ${lay.canvas ? `${lay.canvas.w}×${lay.canvas.h}` : ""})</span></div>
        <div class="s-muted" id="lay-meta" style="font-size:11px;margin-bottom:4px;"></div>
        <div style="display:grid;grid-template-columns:repeat(2,1fr);gap:4px 6px;font-size:11.5px;">
          <label>X <input id="lay-x" type="number" step="1" style="width:72px;" /></label>
          <label>Y <input id="lay-y" type="number" step="1" style="width:72px;" /></label>
          <label>W <input id="lay-w" type="number" step="1" min="4" style="width:72px;" /></label>
          <label>H <input id="lay-h" type="number" step="1" min="4" style="width:72px;" /></label>
          <label>Z(순서) <input id="lay-z" type="number" step="1" style="width:72px;" /></label>
          <label>투명도 <input id="lay-opacity" type="range" min="0" max="1" step="0.05" style="width:72px;" /></label>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px;align-items:center;">
          <label style="font-size:12px;"><input id="lay-visible" type="checkbox" style="width:auto;" /> 표시</label>
          <button id="lay-zUp" class="btn small" type="button">▲ 위로</button>
          <button id="lay-zDown" class="btn small" type="button">▼ 아래로</button>
          <button id="lay-reset" class="btn small" type="button">↺ 원래 자리로</button>
        </div>
        <div style="margin-top:6px;font-size:11.5px;">
          <label>필수 슬롯 지정(참고 체크리스트): <select id="lay-checklistKey" style="width:auto;">${LAYOUT_CHECKLIST_KEYS.map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("")}</select></label>
        </div>
        <div style="margin-top:6px;"><button id="restoreOriginalBtn" class="btn small" type="button">${hasOriginal ? "🖼 원본 이미지 레이어 복원/되돌리기" : "🖼 원본 레이어 없음(자동 분할 시 생성)"}</button></div>
        <div id="layerEditStatus" class="s-muted" style="font-size:11px;margin-top:4px;">캔버스에서 레이어를 끌어 이동 · 선택 레이어 오른쪽 아래 모서리를 끌면 크기 조절 · 더블클릭은 그리기 창</div>
      </div>` : (lay ? "" : `<div class="s-muted" style="margin-top:8px;font-size:11.5px;">이 프리셋에는 layout 이 없어 v2.2.0 하드코딩 좌표 폴백으로 렌더 중입니다. 자동 분할이나 같은 캔버스 레이어 가져오기로 원본 좌표 레이아웃을 만들 수 있습니다.</div>`);
    box.innerHTML = `${url ? `<img class="sel-thumb" src="${esc(url)}" alt="" />` : ""}
      <div><b>${esc(slot)}</b></div>
      <div class="s-muted">파일: ${esc(rel || "미매핑")}</div>
      <div class="s-muted">상태: ${rel && url ? "연결됨" : "파츠 없음 — 그리기 창에서 새로 그리거나 자동 분할로 배치하세요"}</div>
      ${layerHtml}`;
    $("viewportOverlay").textContent = slot ? `선택 파츠: ${slot} · 캔버스에서 드래그로 이동 · 더블클릭하면 그리기 창` : "";
    if (lay && l) wireLayerInspector(l);
  }

  function wireLayerInspector(l) {
    updateLayoutFields(l);
    const rectNum = (id, key, min) => {
      const el = $(id); if (!el) return;
      el.onchange = () => {
        const v = Number(el.value);
        if (!Number.isFinite(v)) { updateLayoutFields(l); return; }
        l.rect = l.rect || {};
        l.rect[key] = (min !== undefined) ? Math.max(min, v) : v;
        updateLayoutFields(l);
        markLayerEdited("레이어 수정됨");
      };
    };
    rectNum("lay-x", "x"); rectNum("lay-y", "y"); rectNum("lay-w", "w", 4); rectNum("lay-h", "h", 4);
    if ($("lay-z")) $("lay-z").onchange = () => { const v = Number($("lay-z").value); if (Number.isFinite(v)) { l.z = v; markLayerEdited("순서(z) 수정됨"); renderPartsTree(); } };
    if ($("lay-opacity")) $("lay-opacity").oninput = () => { l.opacity = Math.max(0, Math.min(1, Number($("lay-opacity").value))); markLayerEdited(); };
    if ($("lay-visible")) $("lay-visible").onchange = () => { l.visible = !!$("lay-visible").checked; markLayerEdited(l.visible ? "표시" : "숨김"); refreshRendererLayout(); };
    if ($("lay-zUp")) $("lay-zUp").onclick = () => stepLayerZ(l, +1);
    if ($("lay-zDown")) $("lay-zDown").onclick = () => stepLayerZ(l, -1);
    if ($("lay-reset")) $("lay-reset").onclick = () => {
      const o = l.origin_rect || l.rect;
      l.rect = { x: o.x, y: o.y, w: o.w, h: o.h };
      updateLayoutFields(l); markLayerEdited("원래 자리로 되돌렸습니다");
    };
    if ($("lay-checklistKey")) $("lay-checklistKey").onchange = async () => {
      const k = $("lay-checklistKey").value;
      if (k) l.checklist_key = k; else delete l.checklist_key;
      refreshRendererLayout(); setDirty(true);
      try { const chk = await api(`/api/studio/checklist?pack=${encodeURIComponent(state.presetId)}`); renderChecklist(chk); } catch {}
      flash("layerEditStatus", k ? "이 레이어를 필수 슬롯에 지정했습니다(참고 체크리스트)." : "필수 슬롯 지정을 해제했습니다.", 3000);
    };
    if ($("restoreOriginalBtn")) $("restoreOriginalBtn").onclick = restoreOriginalLayer;
  }

  function stepLayerZ(l, dir) {
    const layers = layoutLayers().slice().sort((a, b) => (Number(a.z) || 0) - (Number(b.z) || 0));
    const idx = layers.indexOf(l);
    const other = layers[idx + dir];
    if (other) {
      const t = Number(l.z) || 0; l.z = Number(other.z) || 0; other.z = t;
      if (l.z === other.z) { l.z = t + dir * 0.5; }
    } else {
      l.z = (Number(l.z) || 0) + dir * 1;
    }
    refreshRendererLayout(); setDirty(true);
    updateLayoutFields(l); renderPartsTree();
    flash("layerEditStatus", "순서(z) 변경됨", 2000);
  }

  function populateAppearanceForm() {
    const rig = (state.bundle || {}).appearance || {};
    const set = (id, key, valId, def) => {
      const v = rig[key] ?? def;
      $(id).value = v;
      $(valId).textContent = Number(v).toFixed(key === "blinkRate" ? 1 : 2).replace(/\.00$/, ".0");
    };
    set("rig-eyeSize", "eyeSize", "val-eyeSize", 1.0);
    set("rig-mouthSize", "mouthSize", "val-mouthSize", 1.0);
    set("rig-headTilt", "headTilt", "val-headTilt", 0);
    set("rig-breathAmount", "breathAmount", "val-breathAmount", 1.0);
    set("rig-hairSway", "hairSway", "val-hairSway", 1.0);
    set("rig-blinkRate", "blinkRate", "val-blinkRate", 3.8);
  }

  function collectAppearanceEdit() {
    const out = {
      eyeSize: Number($("rig-eyeSize").value),
      mouthSize: Number($("rig-mouthSize").value),
      headTilt: Number($("rig-headTilt").value),
      breathAmount: Number($("rig-breathAmount").value),
      hairSway: Number($("rig-hairSway").value),
      blinkRate: Number($("rig-blinkRate").value),
    };
    // v3.2.0: 레이어 편집(rect·visible·z·opacity·checklist_key) 결과도 함께 저장한다.
    const lay = layoutOf();
    if (lay) out.layout = JSON.parse(JSON.stringify(lay));
    return out;
  }

  /* ------------------------------------------------------------------ */
  /* v3.2.0 레이어(layout) 편집 — 캔버스 드래그 이동·모서리 크기·숨김·순서·원본 복원 */
  /* ------------------------------------------------------------------ */
  const LAYOUT_CHECKLIST_KEYS = [
    ["", "지정 안 함"], ["face", "얼굴 베이스"], ["hair_front", "앞머리"], ["hair_back", "뒷머리"],
    ["eye_white", "눈 흰자"], ["iris", "눈동자/홍채"], ["eyelid", "눈꺼풀/속눈썹"],
    ["mouth_upper", "윗입술"], ["mouth_inner", "입 안쪽"], ["mouth_lower", "아랫입술"],
    ["body", "몸통/의상"], ["expressions", "표정 파츠"],
  ];
  function layoutOf() { return (state.bundle && state.bundle.appearance && state.bundle.appearance.layout) || null; }
  function layoutLayers() { const lay = layoutOf(); return lay && Array.isArray(lay.layers) ? lay.layers : []; }
  function layoutLayer(slot) {
    const list = layoutLayers();
    if (Array.isArray(slot)) return slot.find((l) => l && l.id === state.selectedSlot) || null;
    return list.find((l) => l && l.id === slot) || null;
  }
  function layoutTransform() {
    const lay = layoutOf(); if (!lay) return null;
    const cv = $("studioAvatarCanvas"); if (!cv) return null;
    const W = cv.width, H = cv.height;
    const cw = Number(lay.canvas && lay.canvas.w) || 1024, ch = Number(lay.canvas && lay.canvas.h) || 1024;
    const fit = lay.fit || {};
    const s = Math.min(W / cw, H / ch) * (Number(fit.scale) || 1);
    if (!(s > 0)) return null;
    return { W, H, cw, ch, s, ox: Number(fit.offset_x) || 0, oy: Number(fit.offset_y) || 0 };
  }
  function canvasToScreen(cx, cy, t) {
    return [t.W / 2 + (cx - (t.cw / 2 + t.ox)) * t.s, t.H * 0.56 + (cy - (t.ch / 2 + t.oy)) * t.s];
  }
  function screenToCanvas(px, py, t) {
    return [(px - t.W / 2) / t.s + t.cw / 2 + t.ox, (py - t.H * 0.56) / t.s + t.ch / 2 + t.oy];
  }
  function layerHitTest(cx, cy) {
    const layers = layoutLayers().slice().sort((a, b) => (Number(b && b.z) || 0) - (Number(a && a.z) || 0));
    for (const l of layers) {
      if (!l || l.visible === false) continue;
      const r = l.rect || {};
      if (cx >= r.x && cx <= r.x + r.w && cy >= r.y && cy <= r.y + r.h) return l;
    }
    return null;
  }
  function refreshRendererLayout() {
    if (!state.renderer) return;
    const lay = layoutOf();
    if (lay) state.renderer.rigging.layout = lay;
  }
  function updateLayoutFields(l) {
    if (!l || !$("lay-x")) return;
    const r = l.rect || {};
    const set = (id, v) => { if ($(id) && document.activeElement !== $(id)) $(id).value = Math.round(Number(v) * 100) / 100; };
    set("lay-x", r.x || 0); set("lay-y", r.y || 0); set("lay-w", r.w || 0); set("lay-h", r.h || 0); set("lay-z", l.z || 0);
    if ($("lay-opacity") && document.activeElement !== $("lay-opacity")) $("lay-opacity").value = l.opacity === undefined ? 1 : l.opacity;
    if ($("lay-visible")) $("lay-visible").checked = l.visible !== false;
    if ($("lay-checklistKey")) $("lay-checklistKey").value = l.checklist_key || "";
    if ($("lay-meta")) $("lay-meta").textContent = `${l.id} · 그룹 ${l.group || "static"} · 파일 ${l.file || "(매핑)"}`;
  }
  function markLayerEdited(msg) {
    refreshRendererLayout();
    setDirty(true);
    if (msg) flash("layerEditStatus", msg, 2500);
  }
  function bindCanvasLayerEditing() {
    const cv = $("studioAvatarCanvas");
    if (!cv) return;
    cv.style.touchAction = "none";
    cv.style.cursor = "crosshair";
    let drag = null;
    const clientToCanvasPx = (ev) => {
      const rect = cv.getBoundingClientRect();
      return [((ev.clientX - rect.left) / Math.max(rect.width, 1)) * cv.width, ((ev.clientY - rect.top) / Math.max(rect.height, 1)) * cv.height];
    };
    cv.addEventListener("pointerdown", (ev) => {
      const t = layoutTransform(); if (!t) return;
      const [px, py] = clientToCanvasPx(ev);
      const [cx, cy] = screenToCanvas(px, py, t);
      // 선택된 레이어의 오른쪽 아래 모서리(±12 화면px)면 크기 조절, 아니면 그 점의 최상위 레이어 선택 후 이동
      let l = layoutLayer(state.selectedSlot);
      if (l && l.visible !== false) {
        const r = l.rect || {};
        const [sx, sy] = canvasToScreen(r.x + r.w, r.y + r.h, t);
        if (Math.abs(px - sx) <= 12 && Math.abs(py - sy) <= 12) {
          drag = { mode: "resize", layer: l, startX: cx, startY: cy, rect: { ...r } };
          cv.setPointerCapture && cv.setPointerCapture(ev.pointerId);
          ev.preventDefault();
          return;
        }
      }
      const hit = layerHitTest(cx, cy);
      if (!hit) return;
      state.selectedSlot = hit.id;
      renderPartsTree(); renderInspector();
      drag = { mode: "move", layer: hit, startX: cx, startY: cy, rect: { ...(hit.rect || {}) } };
      cv.setPointerCapture && cv.setPointerCapture(ev.pointerId);
      ev.preventDefault();
    });
    cv.addEventListener("pointermove", (ev) => {
      if (!drag) {
        if (layoutOf()) {
          const t = layoutTransform();
          const [px, py] = clientToCanvasPx(ev);
          const [cx, cy] = screenToCanvas(px, py, t);
          cv.style.cursor = layerHitTest(cx, cy) ? "move" : "default";
        }
        return;
      }
      const t = layoutTransform(); if (!t) return;
      const [px, py] = clientToCanvasPx(ev);
      const [cx, cy] = screenToCanvas(px, py, t);
      const dx = cx - drag.startX, dy = cy - drag.startY;
      const l = drag.layer; l.rect = l.rect || {};
      if (drag.mode === "move") { l.rect.x = Math.round((drag.rect.x + dx) * 10) / 10; l.rect.y = Math.round((drag.rect.y + dy) * 10) / 10; }
      else { l.rect.w = Math.max(4, Math.round((drag.rect.w + dx) * 10) / 10); l.rect.h = Math.max(4, Math.round((drag.rect.h + dy) * 10) / 10); }
      updateLayoutFields(l);
      refreshRendererLayout();
    });
    const endDrag = () => { if (drag) { drag = null; setDirty(true); flash("layerEditStatus", "레이어 수정됨 — ‘외형 설정 저장’으로 저장하세요", 2500); } };
    cv.addEventListener("pointerup", endDrag);
    cv.addEventListener("pointercancel", endDrag);
  }
  function restoreOriginalLayer() {
    const lay = layoutOf(); if (!lay) return;
    const orig = layoutLayers().find((l) => l && l.group === "original");
    if (!orig) { flash("layerEditStatus", "이 프리셋에는 원본 레이어가 없습니다(시트 자동 분할로 만든 경우 원본 레이어가 저장됩니다).", 4000); return; }
    const restoring = orig.visible === false;
    orig.visible = restoring;
    layoutLayers().forEach((l) => { if (l && l !== orig) l.visible = !restoring; });
    refreshRendererLayout();
    setDirty(true);
    renderPartsTree(); renderInspector();
    flash("layerEditStatus", restoring ? "원본 이미지 레이어로 복원했습니다(분리 레이어는 숨김). 다시 누르면 분리 레이어로 돌아갑니다." : "분리 레이어로 되돌렸습니다.", 4000);
  }

  function renderPartsStatus(ps) {
    const box = $("partsStatusBox");
    if (!ps) { box.textContent = "파츠 상태 정보 없음"; return; }
    if (ps.has_cut_pack) {
      box.textContent = `✓ 실제 2D 컷팅 파츠 연결됨 — PNG ${ps.total_pngs}장 · 필수 슬롯 모두 매핑됨 (렌더 가능)`;
      box.style.borderColor = "rgba(52,211,153,0.5)";
    } else {
      box.textContent = `⚠ ${ps.warning || "일부 파츠가 누락되었습니다."} (PNG ${ps.total_pngs ?? 0}장)`;
      box.style.borderColor = "rgba(251,191,36,0.5)";
    }
  }

  /* ------------------------------------------------------------------ */
  /* 지능 폼                                                            */
  /* ------------------------------------------------------------------ */
  function populateIntelForm() {
    const b = state.bundle || {};
    const m = b.preset || {};
    $("i-presetName").value = m.name || "";
    $("i-presetDesc").value = m.description || "";
    $("i-wakePhrases").value = (m.wake_phrases || []).join(", ");
    $("i-presetTags").value = (m.tags || []).join(", ");
    const ch = b.character || {};
    $("char-name").value = ch.display_name || "";
    $("char-style").value = ch.speech_style || "";
    $("char-prompt").value = ch.persona_prompt || "";
    $("char-safety").value = ch.safety_rules || "";
    $("char-forbidden").value = Array.isArray(ch.forbidden) ? ch.forbidden.join(", ") : (ch.forbidden || "");
    const mem = b.memory || {};
    $("memory-summary").value = mem.summary || "";
    $("intel-clearMemoryBtn").checked = false;
    renderDocsList();
    const br = b.brain || {};
    $("brain-provider").value = br.provider || "ollama";
    $("brain-ollamaUrl").value = br.ollama_url || "http://127.0.0.1:11434";
    $("brain-model").value = br.model || "qwen2.5:7b";
    $("brain-apiBaseUrl").value = br.api_base_url || "https://generativelanguage.googleapis.com/v1beta/openai";
    $("brain-apiModel").value = br.api_model || "gemini-2.0-flash";
    $("brain-apiKeyEnv").value = br.api_key_env || "VTUBER_API_KEY";
    $("brain-callLimit").value = br.daily_call_limit ?? 50;
    $("brain-costLimit").value = br.daily_cost_limit_usd ?? 0.5;
    $("brain-minInterval").value = br.min_interval_sec ?? 2;
    const vo = b.voice || {};
    $("voice-provider").value = vo.provider || "edge_tts";
    $("voice-model").value = vo.model || "ko-KR-SunHiNeural";
    $("voice-rate").value = vo.rate ?? 1.05;
    $("val-voiceRate").textContent = Number($("voice-rate").value).toFixed(2);
    $("voice-endpoint").value = vo.local_endpoint || "http://127.0.0.1:9880";
    $("voiceTestText").value = $("voiceTestText").value || "안녕하세요! 아키예요. 목소리와 입 모양이 자연스럽게 맞나요?";
  }

  function renderDocsList() {
    const box = $("intel-docsList");
    box.innerHTML = state.docsDraft.map((d, i) => `<div class="doc-item"><span><b>${esc(d.title)}</b> — ${esc(String(d.content || "").slice(0, 90))}</span><button type="button" class="btn small danger" data-doc-del="${i}">삭제</button></div>`).join("") || `<div class="s-muted">참고 지식 문서가 없습니다.</div>`;
    box.querySelectorAll("[data-doc-del]").forEach((btn) => {
      btn.onclick = () => { state.docsDraft.splice(Number(btn.dataset.docDel), 1); renderDocsList(); setDirty(true); };
    });
  }

  function collectEdits() {
    const memSummary = $("memory-summary").value;
    return {
      name: $("i-presetName").value.trim(),
      description: $("i-presetDesc").value.trim(),
      wake_phrases: $("i-wakePhrases").value,
      tags: $("i-presetTags").value,
      knowledge_docs: state.docsDraft,
      appearance: collectAppearanceEdit(),
      character: {
        display_name: $("char-name").value.trim(),
        speech_style: $("char-style").value.trim(),
        persona_prompt: $("char-prompt").value.trim(),
        safety_rules: $("char-safety").value.trim(),
        forbidden: $("char-forbidden").value,
      },
      brain: {
        provider: $("brain-provider").value,
        ollama_url: $("brain-ollamaUrl").value.trim(),
        model: $("brain-model").value.trim(),
        api_base_url: $("brain-apiBaseUrl").value.trim(),
        api_model: $("brain-apiModel").value.trim(),
        api_key_env: $("brain-apiKeyEnv").value.trim(),
        daily_call_limit: Number($("brain-callLimit").value || 50),
        daily_cost_limit_usd: Number($("brain-costLimit").value || 0.5),
        min_interval_sec: Number($("brain-minInterval").value || 2),
      },
      voice: {
        provider: $("voice-provider").value,
        model: $("voice-model").value.trim(),
        rate: Number($("voice-rate").value),
        local_endpoint: $("voice-endpoint").value.trim(),
      },
      memory: { summary: memSummary, clear_history: $("intel-clearMemoryBtn").checked },
    };
  }

  async function savePreset(opts = {}) {
    if (!state.presetId) { banner("먼저 프리셋을 여세요."); return; }
    const btn = $("topSaveBtn");
    btn.disabled = true;
    try {
      const edits = opts.appearanceOnly ? { appearance: collectAppearanceEdit() } : collectEdits();
      const res = await post("/api/studio/presets/save", { preset_id: state.presetId, edits });
      state.dirty = false;
      if (res.presets && state.session) {
        state.session.presets = res.presets;
      }
      if (res.card) {
        state.bundle.preset = { ...(state.bundle.preset || {}), ...res.card };
      }
      await refreshBundleAfterChange();
      renderPresetList((state.session && state.session.presets) || [], state.presetId);
      clog(`프리셋 저장 완료: ${state.presetId} (파일 ${res.files_count}개, 스테이징→원자적 교체)`);
      banner(`✓ 프리셋 '${state.presetId}' 저장 완료 — 실행기(AI-Agent-Runtime) 목록에 바로 반영됩니다.`);
      flash("appearanceStatus", "저장 완료", 3000);
      flash("intelStatus", "저장 완료", 3000);
    } catch (e) {
      banner(`저장 실패: ${e.message}`, 9000);
      flash("appearanceStatus", `오류: ${e.message}`, 8000);
      flash("intelStatus", `오류: ${e.message}`, 8000);
    } finally {
      btn.disabled = false;
    }
  }

  async function refreshBundleAfterChange() {
    const bundle = await api(`/api/studio/presets/${encodeURIComponent(state.presetId)}/bundle`);
    const keepSlot = state.selectedSlot;
    const docs = state.docsDraft;
    state.bundle = bundle;
    state.dirty = !!bundle.dirty;
    if (!opts_noReselect()) state.selectedSlot = keepSlot;
    state.docsDraft = docs;
    const pack = cacheBustPack(bundle.pack || {});
    if (state.renderer) { state.renderer.cutImages = {}; state.renderer.setPack(pack); state.renderer.setRigging(bundle.appearance || {}); }
    renderPartsTree(); renderInspector(); populateAppearanceForm(); renderChecklist(bundle.checklist || {}); renderPartsStatus(bundle.parts_status || {});
    applyForceBadge(); updateStatusBar();
  }
  function opts_noReselect() { return true; }

  /* ------------------------------------------------------------------ */
  /* 그리기 워크벤치 별도 창                                            */
  /* ------------------------------------------------------------------ */
  async function openPaint(slot) {
    if (!state.presetId) { banner("먼저 프리셋을 여세요."); return; }
    const useSlot = slot || state.selectedSlot || "head_base";
    const url = `/paint?preset=${encodeURIComponent(state.presetId)}&slot=${encodeURIComponent(useSlot)}`;
    try {
      if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.open_paint_window === "function") {
        const res = await window.pywebview.api.open_paint_window(state.presetId, useSlot);
        if (res && res.ok) { clog(`그리기 워크벤치 별도 창 열림: ${useSlot}`); return; }
      }
    } catch (e) { clog(`pywebview 창 열기 실패 → 브라우저 팝업 폴백: ${e.message}`); }
    const w = window.open(url, "vtuber_paint", "width=1460,height=920");
    if (!w) banner("팝업이 차단되었습니다. 브라우저 주소창에서 팝업을 허용해 주세요.", 8000);
    else clog(`그리기 워크벤치 별도 창 열림: ${useSlot}`);
  }

  /* ------------------------------------------------------------------ */
  /* WebSocket — 그리기 반영/PSD 리로드 즉시 뷰포트 갱신               */
  /* ------------------------------------------------------------------ */
  function connectWS() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    state.ws = ws;
    ws.onopen = () => { $("statusWs").textContent = "실시간 연결됨"; };
    ws.onclose = () => { $("statusWs").textContent = "연결 끊김 — 재연결 중"; setTimeout(connectWS, 1500); };
    ws.onmessage = (evt) => {
      let msg;
      try { msg = JSON.parse(evt.data); } catch { return; }
      if (msg.type === "pack_updated" && msg.pack_id === state.presetId && msg.pack) {
        const pack = cacheBustPack(msg.pack);
        if (state.renderer) {
          state.renderer.cutImages = {};
          state.renderer.setPack(pack);
          state.renderer.setRigging(pack.appearance || {});
        }
        state.bundle.pack = pack;
        state.bundle.appearance = pack.appearance || state.bundle.appearance;
        state.bundle.parts_status = pack.parts_status || state.bundle.parts_status;
        renderPartsTree(); renderInspector(); renderPartsStatus(pack.parts_status || {});
        setDirty(true);
        if (msg.psd_reloaded) {
          const ev = msg.psd_event || {};
          banner(`✓ PSD 자동 반영: ${(ev.applied_slots || []).length}개 슬롯 갱신${(ev.unmapped_layers || []).length ? ` · 미인식 레이어 ${ev.unmapped_layers.length}개` : ""} — 저장(Ctrl+S)해야 실행기에 반영됩니다.`, 9000);
          clog(`PSD 자동 감시 반영: slots=${JSON.stringify(ev.applied_slots || [])} unmapped=${(ev.unmapped_layers || []).length}`);
        } else if (msg.appearance_changed) {
          banner("✓ 그리기 창에서 반영된 파츠가 뷰포트에 즉시 적용되었습니다. 저장(Ctrl+S)해야 실행기에 반영됩니다.", 7000);
        }
      }
    };
  }

  /* ------------------------------------------------------------------ */
  /* 자동 파츠 (v2.4.0 기능 유지)                                        */
  /* ------------------------------------------------------------------ */
  async function loadAutoPartsInfo() {
    const box = $("autoPartsApiStatus");
    if (!state.presetId) return;
    try {
      const info = await api(`/api/parts/auto/info?pack=${encodeURIComponent(state.presetId)}`);
      const a = info.image_api || {};
      box.textContent = `이미지 API: ${a.note || "정보 없음"}`;
      box.style.borderColor = a.configured ? "rgba(52,211,153,0.5)" : "rgba(251,191,36,0.5)";
    } catch (e) {
      box.textContent = `자동 파츠 정보 조회 오류: ${e.message}`;
    }
  }
  function showAutoPartsLog(lines) {
    const box = $("autoPartsResultLog");
    const arr = Array.isArray(lines) ? lines : [lines];
    box.textContent = arr.join("\n");
    box.style.display = arr.length ? "block" : "none";
  }
  async function uploadAutoPartsFile(file) {
    const b64 = await fileToBase64(file);
    return post("/api/parts/auto/upload", { filename: file.name, data_base64: b64 });
  }
  async function afterAutoPartsApplied() {
    await refreshBundleAfterChange();
    await loadAutoPartsInfo().catch(() => {});
    await loadPipelineStatus({ skipJobSync: true }).catch(() => {});
  }

  async function runSplit() {
    const btn = $("autoPartsSplitBtn");
    btn.disabled = true;
    try {
      // v3.0.1: 손상/미오픈 프리셋 상태에서도 반드시 이유를 상태줄·배너에 보여 준다.
      if (!state.presetId) throw new Error("열린 프리셋이 없습니다. 먼저 왼쪽 프리셋 목록에서 정상 프리셋을 열어 주세요.");
      let src = $("autoPartsSheetPath").value.trim();
      const file = $("autoPartsSheetFile").files && $("autoPartsSheetFile").files[0];
      if (file) {
        flash("autoPartsStatus", `'${file.name}' 업로드 중...`, 0);
        const up = await uploadAutoPartsFile(file);
        src = up.path;
      }
      if (!src) throw new Error("파츠 시트 이미지 파일을 선택하거나 경로를 입력해 주세요.");
      flash("autoPartsStatus", "파츠 시트 분할·배치 중...", 0);
      const res = await post("/api/parts/auto/split", { pack_id: state.presetId, source_path: src, sheet_type: $("autoPartsSheetType").value || "auto" });
      flash("autoPartsStatus", `자동 분할 완료 — ${res.sheet_label} ${res.detected_cells}컷 → 슬롯 ${res.slots_assigned.length}개 배치 (뷰포트 바로 반영)`, 9000);
      showAutoPartsLog([`sheet_type=${res.sheet_type}`, `slots=${(res.slots_assigned || []).join(", ")}`]);
      clog(`자동 분할: ${res.sheet_type} ${res.detected_cells}컷 → ${res.slots_assigned.length}슬롯`);
      await afterAutoPartsApplied();
    } catch (e) {
      flash("autoPartsStatus", `분할 실패: ${e.message}`, 15000);
      banner(`자동 분할 실패: ${e.message}`, 8000);
      clog(`자동 분할 실패: ${e.message}`);
    } finally { btn.disabled = false; }
  }
  async function runImport() {
    const btn = $("autoPartsImportBtn");
    btn.disabled = true;
    try {
      if (!state.presetId) throw new Error("열린 프리셋이 없습니다. 먼저 왼쪽 프리셋 목록에서 정상 프리셋을 열어 주세요.");
      const file = $("autoPartsZipFile").files && $("autoPartsZipFile").files[0];
      if (!file) throw new Error("파츠 ZIP 파일을 선택해 주세요.");
      flash("autoPartsStatus", `'${file.name}' 업로드 중...`, 0);
      const up = await uploadAutoPartsFile(file);
      flash("autoPartsStatus", "ZIP 파츠 자동 매핑·배치 중...", 0);
      const res = await post("/api/parts/auto/import", { pack_id: state.presetId, source_path: up.path });
      flash("autoPartsStatus", `ZIP 자동 배치 완료 — ${res.mapped_count}개 슬롯 매핑 (미배치 ${res.unmapped_count}개)`, 9000);
      showAutoPartsLog((res.slots_assigned || []).map((s) => `✓ ${s}`));
      clog(`ZIP 자동 배치: ${res.mapped_count}슬롯 매핑`);
      await afterAutoPartsApplied();
    } catch (e) {
      flash("autoPartsStatus", `ZIP 배치 실패: ${e.message}`, 12000);
    } finally { btn.disabled = false; }
  }
  async function runGenerate() {
    const btn = $("autoPartsGenerateBtn");
    btn.disabled = true;
    try {
      if (!state.presetId) throw new Error("열린 프리셋이 없습니다. 먼저 왼쪽 프리셋 목록에서 정상 프리셋을 열어 주세요.");
      const desc = $("autoPartsDescription").value.trim();
      if (!desc) throw new Error("캐릭터 설명을 입력해 주세요.");
      const types = Array.from(document.querySelectorAll(".auto-parts-ai-sheet:checked")).map((el) => el.value);
      if (!types.length) throw new Error("생성할 시트를 1개 이상 선택해 주세요.");
      flash("autoPartsStatus", `AI 파츠 시트 ${types.length}장 생성 중... (시트마다 시간이 걸릴 수 있습니다)`, 0);
      const res = await post("/api/parts/auto/generate", { pack_id: state.presetId, description: desc, sheet_types: types });
      flash("autoPartsStatus", res.partial ? "일부 시트만 성공했습니다 — 아래 결과를 확인해 주세요." : "AI 파츠 시트 생성·자동 배치 완료!", 10000);
      showAutoPartsLog((res.results || []).map((r) => `${r.ok ? "✓" : "✗"} ${r.sheet_type}: ${r.ok ? (r.slots_assigned || []).length + "슬롯 배치" : (r.error || r.code || "실패")}`));
      await afterAutoPartsApplied();
    } catch (e) {
      flash("autoPartsStatus", `AI 파츠 생성 실패: ${e.message}`, 15000);
    } finally { btn.disabled = false; }
  }

  function renderChecklist(chk) {
    const box = $("studioChecklistBox");
    const summary = $("checklistSummary");
    if (!box) return;
    if (chk.error) { summary.textContent = `체크리스트 조회 오류: ${chk.error}`; box.innerHTML = ""; return; }
    const seg = chk.external_segmenter && chk.external_segmenter.installed ? "외부 자동 분할 CLI 연결됨" : "외부 자동 분할 미설치";
    // v3.0.3: 체크리스트는 참고용 — 부족한 슬롯이 있어도 작업을 막지 않는다.
    summary.textContent = `참고 체크리스트(작업을 막지 않음) · ${chk.completed_count ?? 0}/${chk.total_required ?? 0} · ${seg}`;
    box.innerHTML = (chk.required_layers || []).map((it) => `<div class="check-item ${it.present ? "ok" : "missing"}" title="${esc((it.sources || []).join(", ") || "미등록 — 외형 스튜디오 레이어에서 직접 지정할 수 있습니다")}"><span>${esc(it.label || it.key)}</span><strong>${it.present ? "✓" : "참고"}</strong></div>`).join("");
  }
  async function loadAutoSegmentInfo() { try { await api(`/api/studio/checklist?pack=${encodeURIComponent(state.presetId)}`); } catch {} }

  /* ------------------------------------------------------------------ */
  /* 리깅 파이프라인 (v2.1.0 유지)                                      */
  /* ------------------------------------------------------------------ */
  function renderRigTools(tools) {
    const box = $("rigToolBadges");
    const conf = tools.config || {};
    if ($("rig-psd2liveCmd") && document.activeElement !== $("rig-psd2liveCmd")) $("rig-psd2liveCmd").value = conf.psd2live_cmd || "";
    if ($("rig-l2iDir") && document.activeElement !== $("rig-l2iDir")) $("rig-l2iDir").value = conf.live2d_from_image_dir || "";
    if ($("rig-outputDir") && document.activeElement !== $("rig-outputDir")) $("rig-outputDir").value = conf.output_dir || "";
    if ($("rig-timeoutSec") && document.activeElement !== $("rig-timeoutSec")) $("rig-timeoutSec").value = conf.timeout_sec || 600;
    const mk = (label, ok, detail) => `<span class="badge ${ok ? "ok" : "warn"}" title="${esc(detail || "")}">${esc(label)}: ${ok ? "준비됨" : "미설치"}</span>`;
    box.innerHTML = mk("psd2live", !!tools.psd2live, (tools.details || {}).psd2live) + mk("live2d-from-image", !!tools.live2d_from_image, (tools.details || {}).live2d_from_image);
  }
  function setRigStage(stage, status) {
    document.querySelectorAll("#rigStageBar .stage-pill").forEach((el) => {
      el.classList.remove("active", "done", "error");
      const order = ["validating", "running", "verifying", "deploying", "done"];
      const idx = order.indexOf(el.dataset.stage), cur = order.indexOf(stage);
      if (status === "error") { if (el.dataset.stage === stage) el.classList.add("error"); }
      else { if (cur > idx || stage === "done") el.classList.add("done"); else if (el.dataset.stage === stage) el.classList.add("active"); }
    });
  }
  function renderRigJob(job) {
    if (!job) return;
    $("rigJobMeta").textContent = `작업 ${job.job_id} · ${job.status} · ${job.progress ?? 0}%`;
    setRigStage(job.stage || "validating", job.status);
    if (job.message) $("rigLogBox").textContent = [job.message, ...(job.logs || [])].join("\n");
    else if (job.logs) $("rigLogBox").textContent = job.logs.join("\n");
    const alert = $("rigAlertBox");
    if (job.status === "error" || job.status === "canceled") {
      alert.style.display = "block";
      alert.textContent = `${job.status === "canceled" ? "취소됨" : "실패"}: ${job.error || job.message || ""}`;
    } else if (job.status === "done") {
      alert.style.display = "block";
      alert.style.background = "rgba(52,211,153,0.12)";
      alert.style.borderColor = "rgba(52,211,153,0.5)";
      alert.style.color = "#a7f3d0";
      alert.textContent = job.result_summary || "리깅 완료 — appearance/live2d 에 원자 배포됨(파츠는 보존)";
    } else { alert.style.display = "none"; }
    const running = job.status === "running" || job.status === "queued";
    $("cancelRigBtn").disabled = !running;
    $("startRigBtn").disabled = running;
  }
  async function loadPipelineStatus({ skipJobSync = false } = {}) {
    if (!state.presetId) return;
    const st = await api(`/api/pipeline/status?pack=${encodeURIComponent(state.presetId)}`);
    renderRigTools(st.tools || {});
    const box = $("pipelineStatusBox");
    box.textContent = `${st.summary || ""} (단계: ${st.stage || "-"})`;
    if (!skipJobSync && st.latest_job) renderRigJob(st.latest_job);
    else if (st.latest_job && !$("rigJobId")) renderRigJob(st.latest_job);
  }
  function startRigPolling(jobId) {
    state.rigJobId = jobId;
    clearInterval(state.rigPolling);
    state.rigPolling = setInterval(async () => {
      try {
        const res = await api(`/api/pipeline/rig/status/${encodeURIComponent(jobId)}`);
        renderRigJob(res.job);
        if (res.job.status !== "running" && res.job.status !== "queued") {
          clearInterval(state.rigPolling);
          state.rigPolling = null;
          await loadPipelineStatus({ skipJobSync: true }).catch(() => {});
          await refreshBundleAfterChange().catch(() => {});
        }
      } catch (e) { clearInterval(state.rigPolling); state.rigPolling = null; }
    }, 900);
  }

  /* ------------------------------------------------------------------ */
  /* PSD 자동 감시 · 외부 그림툴                                        */
  /* ------------------------------------------------------------------ */
  function renderPsdStatus(st) {
    state.psdStatus = st;
    const box = $("psdStatusBox");
    if (!st) { box.textContent = "PSD 감시 상태 없음"; return; }
    const ed = st.editors || state.editors || {};
    if (document.activeElement !== $("psdPathInput")) $("psdPathInput").value = st.path || st.default_path || "";
    const watching = st.watching ? "감시 중" : "중지됨";
    const lines = [`상태: ${watching}${st.exists ? "" : (st.path ? " · 파일 없음" : "")}`, `경로: ${st.path || st.default_path || "-"}`];
    if (st.last_event_at) lines.push(`마지막 반영: ${new Date(st.last_event_at).toLocaleString("ko-KR")} (${(st.last_result && st.last_result.applied_slots || []).length}슬롯)`);
    if (st.last_error) lines.push(`⚠ ${st.last_error}`);
    lines.push(`Krita: ${ed.krita && ed.krita.found ? "설치 감지됨" : "미감지"} · Clip Studio: ${ed.csp && ed.csp.found ? "설치 감지됨" : "미감지"}`);
    box.textContent = lines.join("\n");
    box.style.borderColor = st.watching ? "rgba(52,211,153,0.5)" : "var(--border)";
  }
  async function loadPsdStatus() {
    if (!state.presetId) return;
    const st = await api(`/api/studio/psd/status?preset=${encodeURIComponent(state.presetId)}`);
    state.editors = st.editors || state.editors;
    renderPsdStatus(st);
  }
  async function startPsdWatch() {
    try {
      const path = $("psdPathInput").value.trim();
      if (!path) throw new Error("PSD 파일 경로를 입력해 주세요.");
      const res = await post("/api/studio/psd/watch", { preset_id: state.presetId, path, auto: true });
      renderPsdStatus(res.status);
      clog(`PSD 감시 시작: ${path}`);
    } catch (e) { flash("psdStatusBox", `PSD 감시 실패: ${e.message}`, 8000); clog(`PSD 감시 실패: ${e.message}`); }
  }
  async function reloadPsd() {
    try {
      const res = await post("/api/studio/psd/reload", { preset_id: state.presetId, path: $("psdPathInput").value.trim() });
      renderPsdStatus(res.status);
      if (res.pack) {
        const pack = cacheBustPack(res.pack);
        state.renderer.cutImages = {};
        state.renderer.setPack(pack); state.renderer.setRigging(pack.appearance || {});
        state.bundle.pack = pack; state.bundle.appearance = pack.appearance; state.bundle.parts_status = pack.parts_status;
        renderPartsTree(); renderInspector(); renderPartsStatus(pack.parts_status || {});
        setDirty(true);
      }
      banner(`✓ PSD 다시 읽기 완료: ${(res.applied || res.applied_slots || []).length}개 슬롯 반영`, 7000);
      clog(`PSD 다시 읽기: ${JSON.stringify(res.applied_slots || [])}`);
    } catch (e) { flash("psdStatusBox", `PSD 재읽기 실패: ${e.message}`, 8000); }
  }
  async function openExternalEditor(app) {
    try {
      const res = await post("/api/studio/psd/open-external", { preset_id: state.presetId, app, path: $("psdPathInput").value.trim() });
      if (res.ok) banner(res.message || "외부 그림툴로 열었습니다.", 5000);
      else banner(res.message || "외부 그림툴을 찾지 못했습니다.", 9000);
      if (res.editors) { state.editors = res.editors; }
      loadPsdStatus().catch(() => {});
    } catch (e) { banner(`외부 툴 실행 실패: ${e.message}`, 8000); }
  }

  /* ------------------------------------------------------------------ */
  /* 설정 · 환경 점검 · 업데이트 · 설치 마법사                         */
  /* ------------------------------------------------------------------ */
  async function loadAppConfig() {
    try {
      const cfg = await api("/api/app-config");
      const upd = cfg.updater || {};
      $("upd-enabled").checked = upd.enabled !== false;
      if ($("upd-autoApply")) $("upd-autoApply").checked = upd.auto_apply !== false;
      if (document.activeElement !== $("upd-manifestUrl")) $("upd-manifestUrl").value = upd.manifest_url || "";
      state.appConfig = cfg;
    } catch (e) { clog(`앱 설정 조회 오류: ${e.message}`); }
  }
  async function loadEnvCheck(silent = false) {
    const box = $("envCheckBox");
    if (!box) return;
    if (!silent) box.textContent = "환경 점검 중...";
    try {
      const res = await api(`/api/check-env?pack=${encodeURIComponent(state.presetId || "aki")}&check_remote=false`);
      const rows = (res.checks || []).map((c) => `${c.status === "OK" ? "✓" : c.status === "WARN" ? "⚠" : "✗"} ${c.name}: ${c.detail || c.status}`);
      box.textContent = rows.join("\n") || "점검 결과 없음";
      box.style.whiteSpace = "pre-wrap";
    } catch (e) { box.textContent = `환경 점검 오류: ${e.message}`; }
  }
  async function checkUpdates() {
    flash("updaterStatus", "업데이트 확인 중...", 0);
    try {
      const res = await api("/api/updater/check");
      flash("updaterStatus", res.message || res.status, 9000);
      if (res.has_update && $("applyUpdateBtn")) $("applyUpdateBtn").style.display = "inline-block";
    } catch (e) { flash("updaterStatus", `업데이트 확인 실패: ${e.message}`, 9000); }
  }

  /* ---------------- v3.0.1: 시작 자동 업데이트 / 수동 업데이트 UI ---------------- */
  const UPDATER_TERMINAL = new Set(["up_to_date", "available", "applied", "error", "disabled"]);
  function renderUpdateBar(st) {
    const bar = $("studioUpdateBar");
    const txt = $("studioUpdateBarText");
    const applyBtn = $("studioUpdateApplyBtn");
    if (!bar || !txt || !applyBtn) return;
    if (!st) { bar.style.display = "none"; return; }
    const stt = st.state || "";
    const msg = st.message || "";
    if (!msg) { bar.style.display = "none"; return; }
    if (stt === "checking" || stt === "applying") {
      txt.textContent = msg; applyBtn.style.display = "none"; bar.style.display = "flex";
      if ($("updaterStatus")) flash("updaterStatus", msg, 0);
      return;
    }
    if (stt === "available") {
      txt.textContent = msg;
      const showBtn = !st.auto_apply || !!st.suppressed;
      applyBtn.style.display = showBtn ? "inline-block" : "none";
      if ($("applyUpdateBtn")) $("applyUpdateBtn").style.display = "inline-block";
      bar.style.display = "flex";
      if ($("updaterStatus")) flash("updaterStatus", msg, 0);
      return;
    }
    if (stt === "error") {
      txt.textContent = msg;
      applyBtn.style.display = st.has_update ? "inline-block" : "none";
      if ($("applyUpdateBtn")) $("applyUpdateBtn").style.display = st.has_update ? "inline-block" : "none";
      bar.style.display = "flex";
      if ($("updaterStatus")) flash("updaterStatus", msg, 0);
      return;
    }
    if (stt === "applied") {
      txt.textContent = msg; applyBtn.style.display = "none"; bar.style.display = "flex";
      if ($("updaterStatus")) flash("updaterStatus", msg, 0);
      return;
    }
    if (stt === "up_to_date" && msg.indexOf("자동 업데이트되었습니다") >= 0) {
      txt.textContent = msg; applyBtn.style.display = "none"; bar.style.display = "flex";
      if ($("updaterStatus")) flash("updaterStatus", msg, 0);
      return;
    }
    bar.style.display = "none";
    if (stt === "up_to_date" && $("updaterStatus")) flash("updaterStatus", msg, 4000);
  }
  async function refreshUpdaterStatus() {
    try {
      const st = await api("/api/updater/status");
      state.updateStatus = st;
      renderUpdateBar(st);
      return st;
    } catch { return null; }
  }
  async function watchUpdater() {
    // 시작 자동 확인은 서버(startup 훅)가 한다. 결과가 정해질 때까지 짧게 상태를 읽어 배너에 반영한다.
    for (let i = 0; i < 45; i++) {
      const st = await refreshUpdaterStatus();
      if (st && UPDATER_TERMINAL.has(st.state)) break;
      await new Promise((r) => setTimeout(r, 1000));
    }
  }
  async function applyUpdate() {
    const msg = "업데이트 다운로드·SHA-256 검증·적용 중...";
    flash("updaterStatus", msg, 0);
    if ($("studioUpdateBarText")) $("studioUpdateBarText").textContent = msg;
    if ($("studioUpdateBar")) $("studioUpdateBar").style.display = "flex";
    if ($("studioUpdateApplyBtn")) $("studioUpdateApplyBtn").disabled = true;
    if ($("applyUpdateBtn")) $("applyUpdateBtn").disabled = true;
    try {
      const res = await post("/api/updater/apply", { force_check: true });
      const done = res.message || "업데이트를 적용했습니다.";
      flash("updaterStatus", done, 0);
      if ($("studioUpdateBarText")) $("studioUpdateBarText").textContent = done;
      if ($("studioUpdateApplyBtn")) $("studioUpdateApplyBtn").style.display = "none";
      await refreshUpdaterStatus();
    } catch (e) {
      const fail = `업데이트 실패: ${e.message}`;
      flash("updaterStatus", fail, 0);
      if ($("studioUpdateBarText")) $("studioUpdateBarText").textContent = fail;
      if ($("studioUpdateBar")) $("studioUpdateBar").style.display = "flex";
    } finally {
      if ($("studioUpdateApplyBtn")) $("studioUpdateApplyBtn").disabled = false;
      if ($("applyUpdateBtn")) $("applyUpdateBtn").disabled = false;
    }
  }
  async function loadSetupWizard() {
    try {
      const hw = await api("/api/setup/hardware");
      state.setupHardware = hw;
      if (!state.setupCatalog) state.setupCatalog = await api("/api/setup/catalog");
      const gpu = hw.gpu || {};
      const rec = hw.recommendation || {};
      $("wizardSpecGrid").innerHTML = [
        `<div class="spec-card"><span>CPU</span><b>${esc((hw.cpu && (hw.cpu.cores || hw.cpu.name)) || "-")} 코어</b></div>`,
        `<div class="spec-card"><span>RAM</span><b>${esc(hw.ram_gb ?? "-")} GB</b></div>`,
        `<div class="spec-card"><span>GPU / VRAM</span><b>${esc(gpu.name || "미감지")}</b><span>${esc(gpu.vram_gb ?? 0)} GB</span></div>`,
        `<div class="spec-card"><span>남은 디스크</span><b>${esc(hw.disk_free_gb ?? "-")} GB</b></div>`,
      ].join("");
      $("wizardRecBox").innerHTML = `<strong>추천 등급: ${esc(rec.tier_label || rec.tier || "-")}</strong> <span class="badge ok">예상 용량: ${esc(rec.estimated_disk_label || "-")}</span>
        <div style="margin-top:5px;">${esc(rec.reason || "")}</div><div class="s-muted" style="margin-top:3px;">권장 구성: ${esc(rec.recommended_summary || "")}</div>
        ${rec.disk_warning ? `<div style="margin-top:4px;color:var(--warn);">⚠ ${esc(rec.disk_warning)}</div>` : ""}`;
      if (rec.recommended_model_tag) $("wizardModelTag").value = rec.recommended_model_tag;
      renderSetupCatalog(hw);
    } catch (e) { $("wizardRecBox").textContent = `사양 진단 오류: ${e.message}`; }
  }
  function renderSetupCatalog(hw) {
    const cat = state.setupCatalog || {};
    const recSet = new Set((hw.recommendation && hw.recommendation.recommended_items) || []);
    const list = $("wizardCatalogList");
    list.innerHTML = "";
    (cat.items || []).forEach((item) => {
      const installed = !!(item.status && item.status.installed);
      const row = document.createElement("label");
      row.className = "wizard-item";
      row.innerHTML = `<input type="checkbox" class="wizard-item-cb" value="${esc(item.id)}" ${recSet.has(item.id) && !installed ? "checked" : ""} />
        <div class="wi-main"><div><b>${esc(item.name)}</b> ${installed ? '<span class="badge ok">설치됨</span>' : '<span class="badge">미설치</span>'} ${item.requires_third_party_consent ? '<span class="badge warn">외부 오픈소스 · 동의 필요</span>' : ""} <span class="badge">${esc(item.estimated_size_label || "")}</span></div>
        <div class="s-muted">${esc(item.description || "")}</div>
        <div class="s-muted">출처: ${esc(item.source_url || "")} · ${esc((item.status && item.status.detail) || "")}</div></div>`;
      list.appendChild(row);
    });
  }
  async function startSetupInstall() {
    const items = Array.from(document.querySelectorAll(".wizard-item-cb:checked")).map((el) => el.value);
    if (!items.length) { flash("wizardJobStatus", "설치할 항목을 1개 이상 선택해 주세요.", 5000); return; }
    const tpSet = new Set((state.setupCatalog && state.setupCatalog.third_party_ids) || []);
    const needsConsent = items.some((id) => tpSet.has(id));
    if (needsConsent) {
      const ok = $("consentCheck1").checked && $("consentCheck2").checked;
      if (!ok) { flash("wizardJobStatus", "외부 오픈소스가 포함되어 있습니다. 아래 두 동의 체크를 먼저 해 주세요.", 7000); return; }
      if (!confirm("외부 오픈소스 도구 설치에 동의하셨습니다. 정말 설치를 시작할까요? (도구는 앱 폴더 tools/ 에 설치됩니다)")) return;
    } else if (!confirm(`선택한 ${items.length}개 항목을 설치할까요?`)) return;
    try {
      $("wizardStartInstallBtn").disabled = true;
      const res = await post("/api/setup/install", { items, model_tag: $("wizardModelTag").value, confirmed: true, third_party_consent: needsConsent });
      state.setupJobId = res.job.job_id;
      $("wizardCancelInstallBtn").disabled = false;
      renderSetupJob(res.job);
      pollSetupJob();
    } catch (e) { flash("wizardJobStatus", `설치 시작 실패: ${e.message}`, 8000); $("wizardStartInstallBtn").disabled = false; }
  }
  function renderSetupJob(job) {
    $("wizardJobStatus").textContent = `작업 ${job.job_id} · ${job.status} · ${job.progress ?? 0}%${job.current_item ? " · " + job.current_item : ""}`;
    $("wizardLogBox").textContent = (job.logs || []).join("\n") || job.status;
  }
  function pollSetupJob() {
    clearTimeout(pollSetupJob._t);
    if (!state.setupJobId) return;
    pollSetupJob._t = setTimeout(async () => {
      try {
        const res = await api(`/api/setup/jobs/${encodeURIComponent(state.setupJobId)}`);
        renderSetupJob(res.job);
        if (res.job.status === "running" || res.job.status === "queued") pollSetupJob();
        else { $("wizardStartInstallBtn").disabled = false; $("wizardCancelInstallBtn").disabled = true; }
      } catch (e) { $("wizardJobStatus").textContent = `설치 상태 조회 오류: ${e.message}`; $("wizardStartInstallBtn").disabled = false; }
    }, 900);
  }

  /* ------------------------------------------------------------------ */
  /* 이벤트 바인딩                                                      */
  /* ------------------------------------------------------------------ */
  function bindMenus() {
    document.querySelectorAll(".s-menu-btn").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const menu = btn.parentElement;
        const wasOpen = menu.classList.contains("open");
        closeMenus();
        if (!wasOpen) menu.classList.add("open");
      };
    });
    document.addEventListener("click", closeMenus);
    document.querySelectorAll("[data-action]").forEach((el) => {
      el.onclick = () => { closeMenus(); handleAction(el.dataset.action); };
    });
    document.querySelectorAll("[data-workspace-jump]").forEach((el) => {
      el.onclick = () => { closeMenus(); setWorkspace(el.dataset.workspaceJump); };
    });
  }
  function handleAction(action) {
    switch (action) {
      case "create-preset": setWorkspace("intelligence"); $("i-newPresetId").focus(); break;
      case "open-preset": loadSession().then(() => banner("프리셋 목록을 새로고침했습니다.", 3000)); break;
      case "save-preset": savePreset(); break;
      case "reload-preset": if (state.presetId) openPreset(state.presetId, true).catch((e) => banner(e.message)); break;
      case "discard-preset": discardPreset(); break;
      case "delete-preset": deletePreset(); break;
      case "open-presets-folder": copyText((state.session && state.session.presets_dir) || ""); break;
      case "toggle-bg-transparent": $("studioBgMode").value = "transparent"; $("studioBgMode").dispatchEvent(new Event("change")); break;
      case "reset-rig": if (state.bundle) { populateAppearanceForm(); applyRigSliders(); setDirty(true); } break;
      case "jump-parts": setWorkspace("appearance"); break;
      case "paint-selected": openPaint(state.selectedSlot); break;
      case "psd-reload": reloadPsd(); break;
      case "jump-rig": setWorkspace("rig"); break;
      case "refresh-pipeline": loadPipelineStatus({ skipJobSync: false }).then(() => flash("pipelineConfigStatus", "도구 상태를 다시 점검했습니다.", 3000)).catch((e) => flash("pipelineConfigStatus", e.message, 5000)); break;
      case "fill-parts-path": fillPartsPath(); break;
      case "jump-intel": setWorkspace("intelligence"); break;
      case "check-ollama": checkOllama(); break;
      case "test-voice": testVoice(); break;
      case "export-rig-pack": exportRigPack(); break;
      case "export-preset-zip": exportPresetZip(); break;
      case "open-paint": openPaint(); break;
      case "open-wizard": setBottomPane("setup"); loadSetupWizard(); break;
      case "open-config": setBottomPane("config"); break;
      case "open-console": setBottomPane("console"); break;
      case "show-about": showAbout(); break;
      case "recheck-env": setBottomPane("config"); loadEnvCheck(false); break;
      default: clog(`알 수 없는 동작: ${action}`);
    }
  }
  function copyText(text) {
    const t = String(text || "");
    if (!t) return;
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(t).then(() => banner(`복사됨: ${t}`, 3500)).catch(() => banner(`복사 실패 — 경로: ${t}`, 6000));
    else banner(t, 6000);
  }
  function showAbout() {
    const s = state.session || {};
    banner(`AI-Character-Studio v${s.version || "3.2.0"} · 프리셋 폴더: ${s.presets_dir || "-"} · 작업 사본: ${s.work_root || "-"}`, 10000);
  }
  function fillPartsPath() {
    const wr = (state.session && state.session.work_root) || "";
    if (!wr || !state.presetId) return;
    $("rig-sourcePath").value = `${wr}\\${state.presetId}\\appearance\\parts`;
    $("rig-sourceKind").value = "parts_dir";
  }
  async function discardPreset() {
    if (!state.presetId) return;
    if (!confirm(`'${state.presetId}' 작업 사본의 저장하지 않은 변경을 모두 버리고 저장본에서 다시 열까요?`)) return;
    try {
      await post("/api/studio/presets/discard", { preset_id: state.presetId });
      await openPreset(state.presetId, false);
      banner("변경 사항을 버리고 저장본에서 다시 열었습니다.", 4000);
    } catch (e) { banner(`되돌리기 실패: ${e.message}`, 7000); }
  }
  async function deletePreset() {
    if (!state.presetId) return;
    if (!confirm(`프리셋 '${state.presetId}'을(를) 삭제할까요? (Presets/.trash 로 이동되어 복구할 수 있습니다)`)) return;
    try {
      const res = await post("/api/studio/presets/delete", { preset_id: state.presetId });
      clog(`프리셋 삭제(휴지통 보관): ${state.presetId} → ${res.trash_path}`);
      await loadSession();
      const next = ((state.session.presets || []).filter((c) => c.status === "ok")[0] || {}).id;
      if (next) await openPreset(next);
      else { state.presetId = ""; banner("열 수 있는 프리셋이 없습니다. 기본 아키 프리셋을 시드해 보세요.", 8000); }
    } catch (e) { banner(`삭제 실패: ${e.message}`, 7000); }
  }
  async function createPreset() {
    const id = $("i-newPresetId").value.trim().toLowerCase();
    const name = $("i-newPresetName").value.trim() || id;
    const cloneFrom = $("i-cloneFrom").value || "aki";
    if (!id) { flash("intelStatus", "새 프리셋 ID를 입력해 주세요.", 5000); return; }
    if (!confirm(`프리셋 '${id}' (${name})을(를) '${cloneFrom}'을(를) 복제해 만들까요?`)) return;
    try {
      const bundle = await post("/api/studio/presets/create", { preset_id: id, name, clone_from: cloneFrom });
      state.session = await api("/api/studio/session");
      renderPresetList(state.session.presets, bundle.preset_id);
      $("presetSelect").innerHTML = state.session.presets.filter((c) => c.status === "ok").map((c) => `<option value="${esc(c.id)}">${esc(c.name)} (${esc(c.id)})</option>`).join("");
      applyBundle(bundle);
      clog(`새 프리셋 작업 사본 생성: ${id} (아직 저장 전 — 💾 프리셋 저장을 눌러 실행기에 반영하세요)`);
      banner(`새 프리셋 '${name}'이(가) 만들어졌습니다. 편집 후 💾 프리셋 저장을 누르세요.`, 7000);
    } catch (e) { flash("intelStatus", `프리셋 생성 실패: ${e.message}`, 9000); }
  }

  async function checkOllama() {
    $("ollamaStatus").textContent = "확인 중...";
    try {
      const res = await api(`/api/ollama-check?url=${encodeURIComponent($("brain-ollamaUrl").value.trim() || "http://127.0.0.1:11434")}`);
      $("ollamaStatus").textContent = res.connected ? `연결됨 · 모델: ${(res.models || []).join(", ") || "없음"}` : "Ollama 미연결 — 오프라인 응답으로 대체됩니다.";
    } catch (e) { $("ollamaStatus").textContent = `확인 오류: ${e.message}`; }
  }
  async function testVoice() {
    const text = $("voiceTestText").value.trim() || "안녕하세요! 목소리 테스트입니다.";
    flash("voiceStatus", "음성 합성 중...", 0);
    try {
      const pack = state.presetId || "aki";
      const res = await post("/api/speak-test", { pack_id: pack, text, emotion: "happy" });
      flash("voiceStatus", `${res.tts_provider || ""} ${res.notice || ""}`.trim() || "재생", 6000);
      const audio = $("studioAudio");
      if (res.audio_url) { audio.src = res.audio_url; audio.play().catch(() => {}); }
      else if (res.fallback_browser_tts && window.speechSynthesis) {
        const u = new SpeechSynthesisUtterance(text); u.lang = "ko-KR"; window.speechSynthesis.speak(u);
      }
    } catch (e) { flash("voiceStatus", `목소리 테스트 실패: ${e.message}`, 8000); }
  }

  async function exportRigPack() {
    try {
      flash("studioPrepStatus", "rig_manifest 표준 묶음 내보내는 중...", 0);
      const res = await post("/api/studio/export-rig-pack", { pack_id: state.presetId, allow_incomplete: true });
      flash("studioPrepStatus", `내보내기 완료 — 레이어 ${res.layer_count}개 → ${res.export_dir}`, 9000);
      clog(`rig_manifest 내보내기: ${res.export_dir}`);
    } catch (e) { flash("studioPrepStatus", `내보내기 실패: ${e.message}`, 9000); }
  }
  async function exportPresetZip() {
    try {
      const a = document.createElement("a");
      a.href = `/api/packs/${encodeURIComponent(state.presetId)}/export`;
      a.download = `${state.presetId}-pack.zip`;
      document.body.appendChild(a); a.click(); a.remove();
      clog(`현재 작업 사본 ZIP 내보내기 요청: ${state.presetId}`);
    } catch (e) { banner(`ZIP 내보내기 실패: ${e.message}`, 7000); }
  }

  function applyRigSliders() {
    if (!state.renderer) return;
    const rig = { ...collectAppearanceEdit() };
    state.renderer.setRigging(rig);
    $("val-eyeSize").textContent = Number(rig.eyeSize).toFixed(2).replace(/0$/, "");
    $("val-mouthSize").textContent = Number(rig.mouthSize).toFixed(2).replace(/0$/, "");
    $("val-headTilt").textContent = String(Math.round(rig.headTilt));
    $("val-breathAmount").textContent = Number(rig.breathAmount).toFixed(1);
    $("val-hairSway").textContent = Number(rig.hairSway).toFixed(1);
    $("val-blinkRate").textContent = Number(rig.blinkRate).toFixed(1);
  }

  function applyForceBadge() {
    const em = $("studioEmotionRow");
    if (em) em.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c.dataset.emotion === "neutral"));
  }

  function bindEvents() {
    // 상단/명령 바
    $("topSaveBtn").onclick = () => savePreset();
    $("savePresetBtn").onclick = () => savePreset();
    $("saveAppearanceBtn").onclick = () => savePreset({ appearanceOnly: false });
    $("presetSelect").onchange = () => { if (state.dirty && !confirm("저장하지 않은 변경이 있습니다. 다른 프리셋으로 바꿀까요?")) { $("presetSelect").value = state.presetId; return; } openPreset($("presetSelect").value).catch((e) => banner(e.message)); };
    $("reloadPresetBtn").onclick = () => openPreset(state.presetId, true).catch((e) => banner(e.message));
    $("openPaintBtn").onclick = () => openPaint(state.selectedSlot);
    $("inspectorPaintBtn").onclick = () => openPaint(state.selectedSlot);

    document.querySelectorAll(".ws-tab").forEach((b) => { b.onclick = () => setWorkspace(b.dataset.workspace); });
    document.querySelectorAll(".bt-tab").forEach((b) => { b.onclick = () => setBottomPane(b.dataset.pane); });
    $("dockToggleBtn").onclick = () => {
      const dock = $("bottomDock");
      dock.classList.toggle("collapsed");
      $("dockToggleBtn").textContent = dock.classList.contains("collapsed") ? "▴ 펼치기" : "▾ 접기";
    };
    $("partSearch").oninput = () => renderPartsTree();

    // 뷰포트
    document.querySelectorAll("#studioEmotionRow .chip").forEach((chip) => {
      chip.onclick = () => {
        document.querySelectorAll("#studioEmotionRow .chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        if (state.renderer) state.renderer.setEmotion(chip.dataset.emotion);
      };
    });
    $("studioBgMode").onchange = () => {
      const mode = $("studioBgMode").value;
      const wrap = $("viewportWrap");
      wrap.classList.remove("bg-transparent", "bg-chroma-green", "bg-chroma-blue");
      if (mode === "transparent") wrap.classList.add("bg-transparent");
      else if (mode === "chroma_green") wrap.classList.add("bg-chroma-green");
      else if (mode === "chroma_blue") wrap.classList.add("bg-chroma-blue");
      if (state.renderer) state.renderer.setBackgroundMode(mode);
    };
    $("studioCopyObsBtn").onclick = () => {
      const url = `${location.origin}/obs?pack=${encodeURIComponent(state.presetId || "aki")}`;
      copyText(url);
      clog(`Studio 미리보기 OBS 주소: ${url} (상시 방송은 AI-Agent-Runtime의 워커 OBS 주소를 쓰세요)`);
    };
    $("test-eyeOpen").oninput = () => {
      const v = Number($("test-eyeOpen").value);
      $("val-testEye").textContent = v < 0 ? "자동" : v.toFixed(2);
      state.renderer && state.renderer.setTestOverrides({ eyeOpen: v < 0 ? null : v });
    };
    $("test-mouthOpen").oninput = () => {
      const v = Number($("test-mouthOpen").value);
      $("val-testMouth").textContent = v < 0 ? "자동" : v.toFixed(2);
      state.renderer && state.renderer.setTestOverrides({ mouthOpen: v < 0 ? null : v });
    };
    $("test-headTilt").oninput = () => {
      const v = Number($("test-headTilt").value);
      $("val-testHead").textContent = v > 0 ? `+${v}` : String(v);
      state.renderer && state.renderer.setTestOverrides({ headTurn: v === 0 ? null : v });
    };
    $("resetTestOverridesBtn").onclick = () => {
      $("test-eyeOpen").value = "-0.05"; $("test-mouthOpen").value = "-0.05"; $("test-headTilt").value = "0";
      $("val-testEye").textContent = "자동"; $("val-testMouth").textContent = "자동"; $("val-testHead").textContent = "0";
      state.renderer && state.renderer.clearTestOverrides();
    };
    document.addEventListener("keydown", (e) => {
      if (e.target && ["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); savePreset(); }
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); savePreset(); return; }
      const map = { "1": "neutral", "2": "happy", "3": "shy", "4": "surprised", "5": "sad", "6": "angry", "7": "singing" };
      if (map[e.key]) {
        state.renderer && state.renderer.setEmotion(map[e.key]);
        document.querySelectorAll("#studioEmotionRow .chip").forEach((c) => c.classList.toggle("active", c.dataset.emotion === map[e.key]));
      }
    });

    // 외형 리깅 슬라이더
    ["rig-eyeSize", "rig-mouthSize", "rig-headTilt", "rig-breathAmount", "rig-hairSway", "rig-blinkRate"].forEach((id) => {
      $(id).oninput = () => { applyRigSliders(); setDirty(true); };
    });

    // 자동 파츠
    $("autoPartsSplitBtn").onclick = runSplit;
    $("autoPartsImportBtn").onclick = runImport;
    $("autoPartsGenerateBtn").onclick = runGenerate;
    $("autoPartsSheetFile").onchange = () => { if ($("autoPartsSheetFile").files[0]) $("autoPartsSheetPath").value = ""; };
    $("autoPartsSheetPath").oninput = () => { if ($("autoPartsSheetPath").value.trim()) $("autoPartsSheetFile").value = ""; };

    // 체크리스트·준비 내보내기
    $("autoSegmentBtn").onclick = async () => {
      const src = $("autoSegmentSource").value.trim();
      if (!src) { flash("studioPrepStatus", "원본 이미지/PSD 경로를 입력해 주세요.", 5000); return; }
      flash("studioPrepStatus", "외부 AI 자동 분할 요청 중...", 0);
      try {
        const res = await post("/api/studio/auto-segment", { pack_id: state.presetId, source_path: src });
        flash("studioPrepStatus", `자동 분할 응답: ${JSON.stringify(res).slice(0, 200)}`, 8000);
      } catch (e) { flash("studioPrepStatus", `자동 분할 실패: ${e.message}`, 9000); }
    };
    $("exportRigPackBtn").onclick = exportRigPack;

    // 리깅 파이프라인
    $("savePipelineConfigBtn").onclick = async () => {
      try {
        const payload = { psd2live_cmd: $("rig-psd2liveCmd").value.trim(), live2d_from_image_dir: $("rig-l2iDir").value.trim(), output_dir: $("rig-outputDir").value.trim(), timeout_sec: Number($("rig-timeoutSec").value || 600) };
        const res = await post("/api/pipeline/config", payload);
        renderRigTools(res.tools || {});
        flash("pipelineConfigStatus", "도구 설정 저장 완료", 4000);
      } catch (e) { flash("pipelineConfigStatus", `설정 저장 실패: ${e.message}`, 8000); }
    };
    $("refreshPipelineBtn").onclick = () => loadPipelineStatus({ skipJobSync: false }).then(() => flash("pipelineConfigStatus", "다시 점검 완료", 3000)).catch((e) => flash("pipelineConfigStatus", e.message, 6000));
    $("fillPackPartsPathBtn").onclick = fillPartsPath;
    $("startRigBtn").onclick = async () => {
      try {
        const res = await post("/api/pipeline/rig/start", { pack_id: state.presetId, source_path: $("rig-sourcePath").value.trim(), mode: $("rig-mode").value });
        renderRigJob(res.job);
        startRigPolling(res.job.job_id);
        clog(`리깅 시작: ${res.job.job_id}`);
      } catch (e) { $("rigAlertBox").style.display = "block"; $("rigAlertBox").textContent = `리깅 시작 실패: ${e.message}`; }
    };
    $("cancelRigBtn").onclick = async () => {
      if (!state.rigJobId) return;
      try { const res = await post(`/api/pipeline/rig/cancel/${encodeURIComponent(state.rigJobId)}`); renderRigJob(res.job); } catch (e) { clog(`취소 실패: ${e.message}`); }
    };

    // 지능
    $("i-createBtn").onclick = createPreset;
    $("discardPresetBtn").onclick = discardPreset;
    $("deletePresetBtn").onclick = deletePreset;
    $("intel-addDocBtn").onclick = () => {
      const title = $("intel-docTitle").value.trim();
      const content = $("intel-docContent").value.trim();
      if (!title && !content) return;
      state.docsDraft.push({ id: `doc_${Date.now()}`, title: title || "문서", content });
      $("intel-docTitle").value = ""; $("intel-docContent").value = "";
      renderDocsList(); setDirty(true);
    };
    $("checkOllamaBtn").onclick = checkOllama;
    $("voice-rate").oninput = () => { $("val-voiceRate").textContent = Number($("voice-rate").value).toFixed(2); };
    $("testVoiceBtn").onclick = testVoice;
    ["i-presetName", "i-wakePhrases", "i-presetTags", "i-presetDesc", "char-name", "char-style", "char-prompt", "char-safety", "char-forbidden", "memory-summary", "brain-provider", "brain-ollamaUrl", "brain-model", "brain-apiBaseUrl", "brain-apiModel", "brain-apiKeyEnv", "brain-callLimit", "brain-costLimit", "brain-minInterval", "voice-provider", "voice-model", "voice-endpoint"].forEach((id) => {
      $(id).addEventListener("input", () => setDirty(true));
      $(id).addEventListener("change", () => setDirty(true));
    });

    // PSD
    $("psdWatchBtn").onclick = startPsdWatch;
    $("psdReloadBtn").onclick = reloadPsd;
    $("psdStopBtn").onclick = async () => { try { const res = await post("/api/studio/psd/stop", { preset_id: state.presetId }); renderPsdStatus(res.status); } catch (e) { clog(e.message); } };
    $("psdKritaBtn").onclick = () => openExternalEditor("krita");
    $("psdCspBtn").onclick = () => openExternalEditor("csp");

    // 설치 마법사
    $("wizardRefreshBtn").onclick = () => { state.setupCatalog = null; loadSetupWizard(); };
    $("wizardSelectRecBtn").onclick = () => {
      if (!state.setupHardware) return;
      const rec = state.setupHardware.recommendation || {};
      const set = new Set(rec.recommended_items || []);
      document.querySelectorAll(".wizard-item-cb").forEach((cb) => { cb.checked = set.has(cb.value); });
      if (rec.recommended_model_tag) $("wizardModelTag").value = rec.recommended_model_tag;
    };
    $("wizardStartInstallBtn").onclick = startSetupInstall;
    $("wizardCancelInstallBtn").onclick = async () => {
      if (!state.setupJobId) return;
      try { await post(`/api/setup/jobs/${encodeURIComponent(state.setupJobId)}/cancel`); } catch (e) { clog(`설치 취소 실패: ${e.message}`); }
    };

    // 설정·로그·업데이트
    $("savePresetsDirBtn").onclick = async () => {
      const path = $("presetsDirInput").value.trim();
      if (!path) return;
      if (!confirm(`프리셋 폴더를 '${path}'(으)로 변경할까요? 실행기(AI-Agent-Runtime)도 같은 설정을 읽습니다.`)) return;
      try {
        const res = await post("/api/studio/settings/presets-dir", { path });
        flash("presetsDirStatus", `프리셋 폴더 변경 완료 (${res.presets_dir_source})${res.note ? " · " + res.note : ""}`, 7000);
        await loadSession();
      } catch (e) { flash("presetsDirStatus", `변경 실패: ${e.message}`, 8000); }
    };
    $("copyPresetsDirBtn").onclick = () => copyText($("presetsDirInput").value.trim());
    $("seedAkiBtn").onclick = async () => {
      try { const res = await post("/api/studio/presets/seed", {}); await loadSession(); flash("presetsDirStatus", res.seeded ? "기본 아키 프리셋을 시드했습니다." : "아키 프리셋이 이미 있습니다(덮어쓰지 않음).", 5000); }
      catch (e) { flash("presetsDirStatus", `시드 실패: ${e.message}`, 8000); }
    };
    $("recheckEnvBtn").onclick = () => loadEnvCheck(false);
    $("viewLogsBtn").onclick = async () => {
      try {
        const res = await api("/api/logs/recent?lines=80");
        const box = $("recentLogBox");
        box.style.display = "block";
        box.textContent = `[${res.log_file || "로그 없음"}]\n` + (res.lines || []).join("\n");
      } catch (e) { clog(`로그 조회 오류: ${e.message}`); }
    };
    $("saveUpdaterBtn").onclick = async () => {
      try {
        await put("/api/app-config", { updater: {
          enabled: $("upd-enabled").checked,
          auto_apply: $("upd-autoApply") ? $("upd-autoApply").checked : true,
          manifest_url: $("upd-manifestUrl").value.trim(),
        } });
        flash("updaterStatus", $("upd-autoApply") && $("upd-autoApply").checked
          ? "업데이트 설정 저장 완료 — 시작 시 새 버전을 자동으로 확인·적용합니다."
          : "업데이트 설정 저장 완료 — 새 버전이 있으면 배너·버튼으로 알려 드립니다(수동 적용).", 7000);
        await refreshUpdaterStatus();
      } catch (e) { flash("updaterStatus", `설정 저장 실패: ${e.message}`, 7000); }
    };
    $("checkUpdateBtn").onclick = checkUpdates;
    if ($("applyUpdateBtn")) $("applyUpdateBtn").onclick = applyUpdate;
    if ($("studioUpdateApplyBtn")) $("studioUpdateApplyBtn").onclick = applyUpdate;
    if ($("studioUpdateCloseBtn")) $("studioUpdateCloseBtn").onclick = () => { $("studioUpdateBar").style.display = "none"; };
    $("exportPackBtn").onclick = exportPresetZip;
    $("clearConsoleBtn").onclick = () => { $("studioConsole").textContent = "Studio 콘솔이 비워졌습니다."; };
    window.addEventListener("beforeunload", (e) => { if (state.dirty) { e.preventDefault(); e.returnValue = ""; } });
  }

  async function init() {
    state.renderer = new window.AvatarRenderer($("studioAvatarCanvas"), {});
    bindMenus();
    bindEvents();
    bindCanvasLayerEditing();
    try {
      await loadSession();
      await loadAppConfig();
      const params = new URLSearchParams(location.search);
      const want = params.get("preset") || (state.session && state.session.active_preset) || ((state.session.presets || []).filter((c) => c.status === "ok")[0] || {}).id;
      if (want) {
        try {
          await openPreset(want);
          if (params.get("paint")) openPaint(params.get("paint"));
        } catch (openErr) {
          const bad = ((state.session.presets || []).find((c) => c.id === want) || {});
          if (bad.status && bad.status !== "ok") {
            banner(`프리셋을 열 수 없습니다 — ${bad.error || openErr.message}`, 0);
          } else {
            banner(`프리셋 열기 실패: ${openErr.message}`, 0);
          }
          clog(`프리셋 열기 실패(${want}): ${openErr.message}`);
        }
      } else {
        const corrupt = (state.session.presets || []).filter((c) => c.status !== "ok");
        banner(corrupt.length
          ? `프리셋이 손상되었습니다 — ${corrupt[0].name}: ${corrupt[0].error || corrupt[0].error_code || ""}`
          : "프리셋이 없습니다. ‘기본 아키 프리셋 시드’ 또는 ‘새 프리셋 만들기’를 사용하세요.", 0);
        setWorkspace("intelligence");
      }
      connectWS();
      refreshUpdaterStatus();
      watchUpdater();
      setInterval(async () => {
        if (!state.presetId) return;
        try {
          await loadPsdStatus();
        } catch {}
      }, 4000);
    } catch (e) {
      banner(`Studio 초기화 오류: ${e.message}`, 0);
      clog(`초기화 오류: ${e.stack || e.message}`);
    }
  }

  window.addEventListener("DOMContentLoaded", init);
})();
