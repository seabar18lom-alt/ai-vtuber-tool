/* AI-Character-Studio v3.2.0 — 그리기 워크벤치 (별도 최상위 창)
   브러시/에어브러시/지우개/채우기/스포이트/손 · 컬러 휠·팔레트 · 레이어(추가/삭제/순서/가시성/α잠금/클리핑/불투명/블렌드)
   · 대칭자(세로/가로) · 필압(pointerType/pressure) · Undo/Redo · PNG/레이어 저장 → Studio 즉시 반영 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(location.search);
  const PRESET = (params.get("preset") || "aki").toLowerCase();
  const INITIAL_SLOT = params.get("slot") || "head_base";

  const BLEND_MAP = {
    normal: "source-over", multiply: "multiply", screen: "screen", overlay: "overlay",
    add: "lighter", darken: "darken", lighten: "lighten", soft_light: "soft-light",
  };
  const DEFAULT_PALETTE = [
    "#000000", "#3f3f46", "#71717a", "#a1a1aa", "#d4d4d8", "#ffffff",
    "#7f1d1d", "#dc2626", "#f87171", "#fb923c", "#f59e0b", "#fde68a",
    "#14532d", "#16a34a", "#34d399", "#0e7490", "#22d3ee", "#93c5fd",
    "#1e3a8a", "#2563eb", "#4f6df5", "#6366f1", "#a855f7", "#ec4899",
    "#f9a8d4", "#ffeae0", "#f5d0c5", "#dfe4ee", "#b8c2d6", "#8b5e3c",
  ];

  const canvas = $("paintCanvas");
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  const accum = document.createElement("canvas");
  const accumCtx = accum.getContext("2d", { willReadFrequently: true });
  const clipTmp = document.createElement("canvas");
  const clipTmpCtx = clipTmp.getContext("2d");

  const state = {
    W: 1024, H: 1024,
    layers: [],
    activeId: "",
    tool: "brush",
    color: { h: 220, s: 85, v: 100 }, // HSV 0..360, 0..100, 0..100
    bgColor: "#ffffff",
    size: 18, opacity: 1, hardness: 0.85, spacing: 0.08, smoothing: 0.15, usePressure: true,
    symmetry: { v: false, h: false },
    view: { scale: 1, panX: 0, panY: 0, flip: false },
    dirty: false,
    docSavedAt: "",
    slots: [],
    history: [],
    histIndex: -1,
    layerSeq: 1,
    drawing: null,
    airTimer: null,
    spaceDown: false,
    altDown: false,
    recent: [],
  };
  let layerIdCounter = 1;

  /* ---------------- 유틸 ---------------- */
  function toast(msg, ms = 3500) {
    const el = $("paintToast");
    el.textContent = msg; el.style.display = "block";
    clearTimeout(toast._t);
    if (ms > 0) toast._t = setTimeout(() => { el.style.display = "none"; }, ms);
  }
  function setStatus(msg) { $("stStatus").textContent = msg; }
  function setDirty(flag) {
    state.dirty = !!flag;
    const b = $("dirtyBadge");
    b.textContent = state.dirty ? "미반영 변경" : "반영됨";
    b.className = `badge ${state.dirty ? "warn" : "ok"}`;
  }
  function b64ToDataUrl(b64) { return b64.startsWith("data:") ? b64 : `data:image/png;base64,${b64}`; }
  function loadImage(url) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error(`이미지를 불러오지 못했습니다: ${url}`));
      img.src = url + (url.includes("?") ? "&" : "?") + "t=" + Date.now();
    });
  }
  function makeLayerCanvas() {
    const c = document.createElement("canvas");
    c.width = state.W; c.height = state.H;
    return c;
  }
  function getActiveLayer() { return state.layers.find((l) => l.id === state.activeId) || state.layers[state.layers.length - 1]; }
  function newLayerId() { return `l${Date.now().toString(36)}${(layerIdCounter++).toString(36)}`; }

  /* ---------------- 색 (HSV/RGB) ---------------- */
  function hsvToRgb(h, s, v) {
    h = ((h % 360) + 360) % 360; s = Math.max(0, Math.min(100, s)) / 100; v = Math.max(0, Math.min(100, v)) / 100;
    const c = v * s, x = c * (1 - Math.abs(((h / 60) % 2) - 1)), m = v - c;
    let r = 0, g = 0, b = 0;
    if (h < 60) [r, g, b] = [c, x, 0]; else if (h < 120) [r, g, b] = [x, c, 0]; else if (h < 180) [r, g, b] = [0, c, x];
    else if (h < 240) [r, g, b] = [0, x, c]; else if (h < 300) [r, g, b] = [x, 0, c]; else [r, g, b] = [c, 0, x];
    return [Math.round((r + m) * 255), Math.round((g + m) * 255), Math.round((b + m) * 255)];
  }
  function rgbToHsv(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
    let h = 0;
    if (d !== 0) {
      if (max === r) h = 60 * (((g - b) / d) % 6); else if (max === g) h = 60 * ((b - r) / d + 2); else h = 60 * ((r - g) / d + 4);
    }
    if (h < 0) h += 360;
    return [Math.round(h), Math.round(max === 0 ? 0 : (d / max) * 100), Math.round(max * 100)];
  }
  function rgbToHex(r, g, b) { return "#" + [r, g, b].map((x) => Math.max(0, Math.min(255, x)).toString(16).padStart(2, "0")).join(""); }
  function hexToRgb(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return null;
    const n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  function currentRgb() { return hsvToRgb(state.color.h, state.color.s, state.color.v); }
  function currentHex() { const [r, g, b] = currentRgb(); return rgbToHex(r, g, b); }
  function rgbaStr(rgb, alpha) { return `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${Math.max(0, Math.min(1, alpha)).toFixed(4)})`; }

  function drawColorWheel() {
    const cw = $("colorWheel");
    const c2 = cw.getContext("2d");
    const R = cw.width / 2;
    const img = c2.createImageData(cw.width, cw.height);
    const data = img.data;
    for (let y = 0; y < cw.height; y++) {
      for (let x = 0; x < cw.width; x++) {
        const dx = x - R + 0.5, dy = y - R + 0.5;
        const dist = Math.sqrt(dx * dx + dy * dy);
        const i = (y * cw.width + x) * 4;
        if (dist <= R) {
          const h = (Math.atan2(dy, dx) * 180 / Math.PI + 360) % 360;
          const s = Math.min(1, dist / R) * 100;
          const [r, g, b] = hsvToRgb(h, s, state.color.v);
          data[i] = r; data[i + 1] = g; data[i + 2] = b; data[i + 3] = 255;
        } else { data[i + 3] = 0; }
      }
    }
    c2.putImageData(img, 0, 0);
    // 현재 선택점 표시
    const ang = state.color.h * Math.PI / 180;
    const rr = (state.color.s / 100) * (R - 3);
    c2.beginPath(); c2.arc(R + Math.cos(ang) * rr, R + Math.sin(ang) * rr, 5, 0, Math.PI * 2);
    c2.strokeStyle = "#ffffff"; c2.lineWidth = 2; c2.stroke();
    c2.beginPath(); c2.arc(R + Math.cos(ang) * rr, R + Math.sin(ang) * rr, 6, 0, Math.PI * 2);
    c2.strokeStyle = "#000000"; c2.lineWidth = 1; c2.stroke();
  }
  function syncColorUi() {
    const [r, g, b] = currentRgb();
    const hex = rgbToHex(r, g, b);
    $("fgSwatch").style.background = hex;
    $("bgSwatch").style.background = state.bgColor;
    $("hexInput").value = hex;
    $("hueNum").value = Math.round(state.color.h);
    $("satNum").value = Math.round(state.color.s);
    $("valNum").value = Math.round(state.color.v);
    $("valueSlider").value = Math.round(state.color.v);
    drawColorWheel();
  }
  function setColorFromRgb(r, g, b, addRecent = false) {
    const [h, s, v] = rgbToHsv(r, g, b);
    state.color = { h, s, v };
    syncColorUi();
    if (addRecent) pushRecent(rgbToHex(r, g, b));
  }
  function pushRecent(hex) {
    state.recent = [hex, ...state.recent.filter((c) => c !== hex)].slice(0, 14);
    try { localStorage.setItem("vtuber_paint_recent", JSON.stringify(state.recent)); } catch {}
    renderRecent();
  }
  function renderPalette() {
    $("paletteSwatches").innerHTML = DEFAULT_PALETTE.map((c) => `<span class="sw" data-color="${c}" style="background:${c}" title="${c}"></span>`).join("");
    $("paletteSwatches").querySelectorAll("[data-color]").forEach((el) => {
      el.onclick = () => { const rgb = hexToRgb(el.dataset.color); if (rgb) setColorFromRgb(rgb[0], rgb[1], rgb[2], false); };
      el.oncontextmenu = (e) => { e.preventDefault(); state.bgColor = el.dataset.color; syncColorUi(); };
      el.title = `${el.dataset.color} (좌클릭 전경 · 우클릭 배경)`;
    });
  }
  function renderRecent() {
    const box = $("recentSwatches");
    box.innerHTML = state.recent.map((c) => `<span class="sw" data-color="${c}" style="background:${c}" title="${c}"></span>`).join("") || `<span style="font-size:10.5px;color:var(--muted)">아직 없음</span>`;
    box.querySelectorAll("[data-color]").forEach((el) => {
      el.onclick = () => { const rgb = hexToRgb(el.dataset.color); if (rgb) setColorFromRgb(rgb[0], rgb[1], rgb[2], false); };
    });
  }

  /* ---------------- 합성 렌더 ---------------- */
  function compositeToAccum() {
    accumCtx.setTransform(1, 0, 0, 1, 0, 0);
    accumCtx.globalAlpha = 1;
    accumCtx.globalCompositeOperation = "source-over";
    accumCtx.clearRect(0, 0, state.W, state.H);
    for (const layer of state.layers) {
      if (!layer.visible || layer.opacity <= 0) continue;
      const op = BLEND_MAP[layer.blend] || "source-over";
      if (layer.clipping) {
        clipTmpCtx.setTransform(1, 0, 0, 1, 0, 0);
        clipTmpCtx.globalAlpha = 1;
        clipTmpCtx.globalCompositeOperation = "source-over";
        clipTmpCtx.clearRect(0, 0, state.W, state.H);
        clipTmpCtx.drawImage(layer.canvas, 0, 0);
        clipTmpCtx.globalCompositeOperation = "destination-in";
        clipTmpCtx.drawImage(accum, 0, 0);
        accumCtx.save();
        accumCtx.globalCompositeOperation = op;
        accumCtx.globalAlpha = layer.opacity;
        accumCtx.drawImage(clipTmp, 0, 0);
        accumCtx.restore();
      } else {
        accumCtx.save();
        accumCtx.globalCompositeOperation = op;
        accumCtx.globalAlpha = layer.opacity;
        accumCtx.drawImage(layer.canvas, 0, 0);
        accumCtx.restore();
      }
    }
  }
  function renderDisplay() {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
    ctx.clearRect(0, 0, state.W, state.H);
    if (state.view.flip) { ctx.translate(state.W, 0); ctx.scale(-1, 1); }
    ctx.drawImage(accum, 0, 0);
    // 대칭축 표시 (보기용)
    const hint = $("symHint");
    if (state.symmetry.v || state.symmetry.h) {
      let html = "";
      if (state.symmetry.v) html += `<svg style="position:absolute;inset:0;width:100%;height:100%"><line x1="50%" y1="0" x2="50%" y2="100%" stroke="rgba(236,72,153,0.85)" stroke-width="1.5" stroke-dasharray="6 5"/></svg>`;
      if (state.symmetry.h) html += `<svg style="position:absolute;inset:0;width:100%;height:100%"><line x1="0" y1="50%" x2="100%" y2="50%" stroke="rgba(34,211,238,0.85)" stroke-width="1.5" stroke-dasharray="6 5"/></svg>`;
      hint.innerHTML = html;
    } else hint.innerHTML = "";
  }
  function renderAll() { compositeToAccum(); renderDisplay(); }

  /* ---------------- 뷰(줌/팬) ---------------- */
  function applyView() {
    const stage = $("canvasStage");
    stage.style.transform = `translate(${state.view.panX}px, ${state.view.panY}px) scale(${state.view.scale})`;
    const pct = Math.round(state.view.scale * 100);
    $("zoomLabel").textContent = `${pct}%`;
    $("stZoom").textContent = `${pct}%`;
  }
  function fitView() {
    const area = $("canvasArea");
    const aw = Math.max(100, area.clientWidth - 48), ah = Math.max(100, area.clientHeight - 48);
    const scale = Math.min(aw / state.W, ah / state.H, 4);
    state.view.scale = Math.max(0.05, scale);
    centerView();
    applyView();
  }
  function centerView() {
    const area = $("canvasArea");
    const w = state.W * state.view.scale, h = state.H * state.view.scale;
    state.view.panX = Math.round((area.clientWidth - w) / 2);
    state.view.panY = Math.round((area.clientHeight - h) / 2);
  }
  function zoomAt(factor, clientX, clientY) {
    const area = $("canvasArea").getBoundingClientRect();
    const old = state.view.scale;
    const next = Math.max(0.05, Math.min(12, old * factor));
    const px = clientX - area.left, py = clientY - area.top;
    state.view.panX = px - (px - state.view.panX) * (next / old);
    state.view.panY = py - (py - state.view.panY) * (next / old);
    state.view.scale = next;
    applyView();
  }
  function docCoords(e) {
    const rect = canvas.getBoundingClientRect();
    let x = (e.clientX - rect.left) / rect.width * state.W;
    let y = (e.clientY - rect.top) / rect.height * state.H;
    if (state.view.flip) x = state.W - x;
    return { x, y };
  }

  /* ---------------- 히스토리 (명령 패턴) ---------------- */
  function pushHistory(label, cmd) {
    state.history = state.history.slice(0, state.histIndex + 1);
    state.history.push({ label, ...cmd });
    if (state.history.length > 40) state.history.shift();
    state.histIndex = state.history.length - 1;
    renderHistory();
    setDirty(true);
  }
  function undo() {
    if (state.histIndex < 0) return;
    const cmd = state.history[state.histIndex];
    try { cmd.undo(); } catch (e) { toast(`실행 취소 실패: ${e.message}`); }
    state.histIndex--;
    renderHistory();
    renderLayerList(); renderAll(); setDirty(true);
  }
  function redo() {
    if (state.histIndex >= state.history.length - 1) return;
    const cmd = state.history[state.histIndex + 1];
    try { cmd.redo(); } catch (e) { toast(`다시 실행 실패: ${e.message}`); }
    state.histIndex++;
    renderHistory();
    renderLayerList(); renderAll(); setDirty(true);
  }
  function renderHistory() {
    const box = $("historyList");
    const items = state.history.map((h, i) => `<div class="h-item ${i === state.histIndex ? "current" : ""}">${i + 1}. ${h.label}</div>`);
    box.innerHTML = items.reverse().join("") || `<div class="h-item">아직 작업 없음</div>`;
  }

  /* ---------------- 레이어 패널 ---------------- */
  function renderLayerList() {
    const box = $("layerList");
    $("layerCountBadge").textContent = String(state.layers.length);
    $("stLayers").textContent = `레이어 ${state.layers.length}`;
    const rows = state.layers.slice().reverse().map((l) => `
      <div class="layer-row ${l.id === state.activeId ? "selected" : ""}" data-layer="${l.id}">
        <button type="button" data-act="vis" class="${l.visible ? "" : "vis-off"}" title="표시/숨김">👁</button>
        <button type="button" data-act="lock" class="${l.alphaLock ? "lock-on" : ""}" title="α잠금 (투명 픽셀 보호)">α</button>
        <button type="button" data-act="clip" class="${l.clipping ? "clip-on" : ""}" title="클리핑 마스크 (아래 레이어 영역에만 표시)">⧉</button>
        <span class="l-name">${escapeHtml(l.name)}</span>
        <span style="color:var(--muted)">${Math.round(l.opacity * 100)}%</span>
      </div>`).join("");
    box.innerHTML = rows;
    box.querySelectorAll(".layer-row").forEach((row) => {
      const id = row.dataset.layer;
      row.onclick = (e) => {
        const actBtn = e.target.closest("button");
        const layer = state.layers.find((l) => l.id === id);
        if (!layer) return;
        if (actBtn) {
          const act = actBtn.dataset.act;
          const oldVal = { vis: layer.visible, lock: layer.alphaLock, clip: layer.clipping }[act];
          const apply = (v) => {
            if (act === "vis") layer.visible = v; else if (act === "lock") layer.alphaLock = v; else layer.clipping = v;
            renderLayerList(); renderAll();
          };
          apply(!oldVal);
          pushHistory(`${layer.name} ${act === "vis" ? "표시" : act === "lock" ? "α잠금" : "클리핑"} 변경`, { undo: () => apply(oldVal), redo: () => apply(!oldVal) });
          return;
        }
        state.activeId = id;
        syncLayerProps(); renderLayerList();
      };
    });
    syncLayerProps();
  }
  function syncLayerProps() {
    const l = getActiveLayer();
    if (!l) return;
    $("layerBlend").value = l.blend;
    $("layerOpacity").value = Math.round(l.opacity * 100);
    $("stLayers").textContent = `레이어 ${state.layers.length}`;
  }
  function escapeHtml(s) { return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }

  function addLayer(name = "", copyFrom = null) {
    const src = copyFrom || getActiveLayer();
    const idx = state.layers.findIndex((l) => l.id === src.id);
    const layer = { id: newLayerId(), name: name || `레이어 ${++layerIdCounter}`, visible: true, opacity: 1, blend: "normal", alphaLock: false, clipping: false, canvas: makeLayerCanvas() };
    layer.ctx = layer.canvas.getContext("2d", { willReadFrequently: true });
    if (copyFrom) layer.ctx.drawImage(copyFrom.canvas, 0, 0);
    state.layers.splice(idx + 1, 0, layer);
    state.activeId = layer.id;
    return layer;
  }
  function addLayerCmd() {
    const layer = addLayer();
    const doAdd = () => { const i = state.layers.findIndex((l) => l.id === layer.id); if (i < 0) state.layers.push(layer); state.activeId = layer.id; };
    const doRemove = () => { state.layers = state.layers.filter((l) => l.id !== layer.id); if (state.activeId === layer.id) state.activeId = (getActiveLayer() || {}).id || ""; };
    // addLayer already inserted; undo removes
    renderLayerList(); renderAll();
    pushHistory(`레이어 추가: ${layer.name}`, { undo: doRemove, redo: doAdd });
  }
  function dupLayerCmd() {
    const src = getActiveLayer();
    if (!src) return;
    const layer = addLayer(`${src.name} 복사`, src);
    const doAdd = () => { if (!state.layers.includes(layer)) state.layers.splice(state.layers.indexOf(src) + 1, 0, layer); state.activeId = layer.id; };
    const doRemove = () => { state.layers = state.layers.filter((l) => l.id !== layer.id); if (state.activeId === layer.id) state.activeId = src.id; };
    renderLayerList(); renderAll();
    pushHistory(`레이어 복제: ${src.name}`, { undo: doRemove, redo: doAdd });
  }
  function delLayerCmd() {
    if (state.layers.length <= 1) { toast("마지막 레이어는 삭제할 수 없습니다."); return; }
    const layer = getActiveLayer();
    const idx = state.layers.indexOf(layer);
    const doRemove = () => { state.layers = state.layers.filter((l) => l.id !== layer.id); state.activeId = (state.layers[Math.max(0, idx - 1)] || state.layers[0]).id; };
    const doAdd = () => { state.layers.splice(Math.min(idx, state.layers.length), 0, layer); state.activeId = layer.id; };
    doRemove();
    renderLayerList(); renderAll();
    pushHistory(`레이어 삭제: ${layer.name}`, { undo: doAdd, redo: doRemove });
  }
  function moveLayerCmd(delta) {
    const layer = getActiveLayer();
    const idx = state.layers.indexOf(layer);
    const ni = idx + delta;
    if (ni < 0 || ni >= state.layers.length) return;
    const doMove = (from, to) => {
      const arr = state.layers; const [item] = arr.splice(from, 1); arr.splice(to, 0, item);
      state.activeId = layer.id; renderLayerList(); renderAll();
    };
    doMove(idx, ni);
    pushHistory(`레이어 이동: ${layer.name}`, { undo: () => doMove(ni, idx), redo: () => doMove(idx, ni) });
  }
  function mergeDownCmd() {
    const layer = getActiveLayer();
    const idx = state.layers.indexOf(layer);
    if (idx <= 0) { toast("아래에 병합할 레이어가 없습니다."); return; }
    const below = state.layers[idx - 1];
    const snap = below.ctx.getImageData(0, 0, state.W, state.H);
    const belowName = below.name; const belowOpacity = below.opacity; const belowBlend = below.blend;
    const doMerge = () => {
      below.ctx.save(); below.ctx.globalAlpha = 1; below.ctx.globalCompositeOperation = "source-over";
      below.ctx.drawImage(layer.canvas, 0, 0); below.ctx.restore();
      below.opacity = 1; below.blend = "normal";
      state.layers = state.layers.filter((l) => l.id !== layer.id);
      state.activeId = below.id; renderLayerList(); renderAll();
    };
    const doUnmerge = () => {
      below.ctx.putImageData(snap, 0, 0);
      below.opacity = belowOpacity; below.blend = belowBlend;
      state.layers.splice(idx, 0, layer);
      state.activeId = layer.id; renderLayerList(); renderAll();
    };
    doMerge();
    pushHistory(`아래와 병합: ${layer.name} → ${belowName}`, { undo: doUnmerge, redo: doMerge });
  }
  function clearLayerCmd() {
    const layer = getActiveLayer();
    const before = layer.ctx.getImageData(0, 0, state.W, state.H);
    layer.ctx.clearRect(0, 0, state.W, state.H);
    renderAll();
    pushHistory(`레이어 지우기: ${layer.name}`, { undo: () => { layer.ctx.putImageData(before, 0, 0); renderAll(); }, redo: () => { layer.ctx.clearRect(0, 0, state.W, state.H); renderAll(); } });
  }

  /* ---------------- 브러시 스탬프 ---------------- */
  function stampAt(target, x, y, radius, rgb, alpha, hardness, erase) {
    if (radius <= 0.05 || alpha <= 0) return;
    const [r, g, b] = rgb;
    target.save();
    target.globalCompositeOperation = erase ? "destination-out" : "source-over";
    if (erase) {
      if (hardness >= 0.99) { target.fillStyle = `rgba(0,0,0,${alpha})`; target.beginPath(); target.arc(x, y, radius, 0, Math.PI * 2); target.fill(); }
      else {
        const gr = target.createRadialGradient(x, y, radius * hardness, x, y, radius);
        gr.addColorStop(0, `rgba(0,0,0,${alpha})`); gr.addColorStop(1, "rgba(0,0,0,0)");
        target.fillStyle = gr; target.beginPath(); target.arc(x, y, radius, 0, Math.PI * 2); target.fill();
      }
    } else if (hardness >= 0.99) {
      target.fillStyle = rgbaStr([r, g, b], alpha); target.beginPath(); target.arc(x, y, radius, 0, Math.PI * 2); target.fill();
    } else {
      const gr = target.createRadialGradient(x, y, radius * hardness, x, y, radius);
      gr.addColorStop(0, rgbaStr([r, g, b], alpha)); gr.addColorStop(1, rgbaStr([r, g, b], 0));
      target.fillStyle = gr; target.beginPath(); target.arc(x, y, radius, 0, Math.PI * 2); target.fill();
    }
    target.restore();
  }
  function stampSym(target, x, y, radius, rgb, alpha, erase) {
    const pts = [[x, y]];
    if (state.symmetry.v) pts.push([state.W - x, y]);
    if (state.symmetry.h) pts.push([x, state.H - y]);
    if (state.symmetry.v && state.symmetry.h) pts.push([state.W - x, state.H - y]);
    pts.forEach(([px, py]) => stampAt(target, px, py, radius, rgb, alpha, state.hardness, erase));
  }

  /* ---------------- 그리기 이벤트 ---------------- */
  function activeTool(e) {
    if (state.altDown) return "eyedropper";
    if (state.spaceDown) return "pan";
    return state.tool;
  }
  function pointerPressure(e) {
    if (e.pointerType === "pen") return Math.max(0.05, Math.min(1, e.pressure || 0.5));
    return 1;
  }
  function beginStroke(e) {
    const layer = getActiveLayer();
    if (!layer || !layer.visible) { toast("보이지 않는 레이어에는 그릴 수 없습니다. 레이어를 표시해 주세요."); return; }
    if (layer.opacity <= 0) { toast("불투명도 0% 레이어에는 그릴 수 없습니다."); return; }
    const tool = activeTool(e);
    const { x, y } = docCoords(e);
    if (tool === "eyedropper") { pickColorAt(x, y); state.drawing = null; return; }
    if (tool === "fill") { fillAt(layer, x, y); state.drawing = null; return; }
    if (tool === "pan") { state.drawing = { mode: "pan", startX: e.clientX, startY: e.clientY, panX: state.view.panX, panY: state.view.panY }; return; }
    const erase = tool === "eraser";
    const before = layer.ctx.getImageData(0, 0, state.W, state.H);
    layer.ctx.save();
    layer.ctx.globalAlpha = 1;
    layer.ctx.globalCompositeOperation = erase ? "destination-out" : (layer.alphaLock ? "source-atop" : "source-over");
    const pressure = state.usePressure ? pointerPressure(e) : 1;
    const baseSize = state.size * (state.usePressure && e.pointerType === "pen" ? (0.18 + 0.82 * pressure) : 1);
    const alpha = state.opacity * (state.usePressure && e.pointerType === "pen" ? (0.35 + 0.65 * pressure) : 1);
    state.drawing = {
      mode: "stroke", tool, layer, erase, before,
      lastX: x, lastY: y, smoothX: x, smoothY: y,
      pressure, baseSize, alpha, air: tool === "airbrush",
    };
    rendererStamp(state.drawing, x, y);
    if (state.drawing.air) {
      clearInterval(state.airTimer);
      state.airTimer = setInterval(() => {
        const d = state.drawing;
        if (!d || d.mode !== "stroke") return;
        d.layer.ctx.save(); d.layer.ctx.globalCompositeOperation = d.erase ? "destination-out" : (d.layer.alphaLock ? "source-atop" : "source-over"); d.layer.ctx.globalAlpha = 1;
        stampSym(d.layer.ctx, d.smoothX, d.smoothY, Math.max(0.5, d.baseSize / 2), currentRgb(), Math.min(0.6, d.alpha * 0.09), d.erase);
        d.layer.ctx.restore();
        compositeToAccum(); renderDisplay();
      }, 45);
    }
    compositeToAccum(); renderDisplay();
  }
  function rendererStamp(d, x, y) {
    d.layer.ctx.save();
    d.layer.ctx.globalCompositeOperation = d.erase ? "destination-out" : (d.layer.alphaLock ? "source-atop" : "source-over");
    d.layer.ctx.globalAlpha = 1;
    stampSym(d.layer.ctx, x, y, Math.max(0.4, d.baseSize / 2), currentRgb(), d.alpha, d.erase);
    d.layer.ctx.restore();
  }
  function continueStroke(e) {
    const d = state.drawing;
    if (!d) return;
    if (d.mode === "pan") {
      state.view.panX = d.panX + (e.clientX - d.startX);
      state.view.panY = d.panY + (e.clientY - d.startY);
      applyView();
      return;
    }
    if (d.mode !== "stroke") return;
    const { x, y } = docCoords(e);
    const events = typeof e.getCoalescedEvents === "function" ? e.getCoalescedEvents() : [e];
    const points = events && events.length ? events.map(docCoords) : [{ x, y }];
    const stab = 1 - Math.min(0.95, state.smoothing) * 0.92;
    const spacingPx = Math.max(0.8, d.baseSize * state.spacing);
    for (const p of points) {
      // 스무딩(보정): 목표점 쪽으로 점진 이동
      d.smoothX += (p.x - d.smoothX) * stab;
      d.smoothY += (p.y - d.smoothY) * stab;
      let dx = d.smoothX - d.lastX, dy = d.smoothY - d.lastY;
      let dist = Math.sqrt(dx * dx + dy * dy);
      if (dist < spacingPx) continue;
      const steps = Math.floor(dist / spacingPx);
      const ux = dx / dist, uy = dy / dist;
      for (let i = 1; i <= steps; i++) {
        rendererStamp(d, d.lastX + ux * spacingPx * i, d.lastY + uy * spacingPx * i);
      }
      d.lastX += ux * spacingPx * steps;
      d.lastY += uy * spacingPx * steps;
    }
    compositeToAccum(); renderDisplay();
  }
  function endStroke() {
    const d = state.drawing;
    if (!d) return;
    if (d.mode !== "stroke") { state.drawing = null; return; }
    clearInterval(state.airTimer); state.airTimer = null;
    d.layer.ctx.restore();
    state.drawing = null;
    const layer = d.layer;
    const after = layer.ctx.getImageData(0, 0, state.W, state.H);
    const label = `${d.tool === "eraser" ? "지우개" : d.tool === "airbrush" ? "에어브러시" : "브러시"} · ${layer.name}`;
    pushHistory(label, {
      undo: () => { layer.ctx.putImageData(d.before, 0, 0); renderAll(); },
      redo: () => { layer.ctx.putImageData(after, 0, 0); renderAll(); },
    });
    pushRecent(currentHex());
    compositeToAccum(); renderDisplay();
    setStatus(`${label} 완료 · ${state.W}×${state.H}`);
  }

  function pickColorAt(x, y) {
    const px = Math.max(0, Math.min(state.W - 1, Math.floor(x)));
    const py = Math.max(0, Math.min(state.H - 1, Math.floor(y)));
    const d = accumCtx.getImageData(px, py, 1, 1).data;
    if (d[3] < 8) { toast("그 지점은 투명합니다(색 없음)."); return; }
    setColorFromRgb(d[0], d[1], d[2], true);
    toast(`스포이트: ${currentHex()}`);
  }

  function fillAt(layer, x, y) {
    const px = Math.floor(x), py = Math.floor(y);
    if (px < 0 || py < 0 || px >= state.W || py >= state.H) return;
    const before = layer.ctx.getImageData(0, 0, state.W, state.H);
    const img = layer.ctx.getImageData(0, 0, state.W, state.H);
    const data = img.data;
    const W = state.W, H = state.H;
    const start = (py * W + px) * 4;
    const tr = data[start], tg = data[start + 1], tb = data[start + 2], ta = data[start + 3];
    if (layer.alphaLock && ta === 0) { toast("α잠금 레이어의 투명 영역은 채울 수 없습니다."); return; }
    const [fr, fg, fb] = currentRgb();
    const fa = Math.round(state.opacity * 255);
    const tol = 42;
    const match = (i) => Math.abs(data[i] - tr) <= tol && Math.abs(data[i + 1] - tg) <= tol && Math.abs(data[i + 2] - tb) <= tol && Math.abs(data[i + 3] - ta) <= tol;
    if (match(start) && Math.abs(tr - fr) < 2 && Math.abs(tg - fg) < 2 && Math.abs(tb - fb) < 2 && Math.abs(ta - fa) < 2) return;
    const stack = new Int32Array(W * H);
    let sp = 0;
    stack[sp++] = py * W + px;
    const seen = new Uint8Array(W * H);
    seen[py * W + px] = 1;
    while (sp > 0) {
      const idx = stack[--sp];
      const i = idx * 4;
      if (!match(i)) continue;
      data[i] = fr; data[i + 1] = fg; data[i + 2] = fb; data[i + 3] = Math.max(ta === 0 ? 0 : ta, fa);
      const cx = idx % W, cy = (idx / W) | 0;
      const push = (ni) => { if (!seen[ni]) { seen[ni] = 1; stack[sp++] = ni; } };
      if (cx > 0) push(idx - 1);
      if (cx < W - 1) push(idx + 1);
      if (cy > 0) push(idx - W);
      if (cy < H - 1) push(idx + W);
    }
    layer.ctx.putImageData(img, 0, 0);
    renderAll();
    pushHistory(`채우기 · ${layer.name}`, {
      undo: () => { layer.ctx.putImageData(before, 0, 0); renderAll(); },
      redo: () => { layer.ctx.putImageData(img, 0, 0); renderAll(); },
    });
    setStatus(`채우기 완료 · ${currentHex()}`);
  }

  /* ---------------- 저장 · 반영 ---------------- */
  function serializeLayers() {
    return state.layers.map((l) => ({
      id: l.id, name: l.name, visible: l.visible, opacity: l.opacity, blend: l.blend,
      alphaLock: l.alphaLock, clipping: l.clipping,
      png_base64: l.canvas.toDataURL("image/png").split(",")[1],
    }));
  }
  function layerDataUrl(layer) { return layer.canvas.toDataURL("image/png"); }

  async function saveToStudio(apply) {
    if (state.drawing) endStroke();
    compositeToAccum();
    const body = {
      preset: PRESET, slot: state.slot,
      layers: serializeLayers(),
      composite_png_base64: accum.toDataURL("image/png").split(",")[1],
      apply: !!apply,
    };
    setStatus(apply ? "Studio로 반영 중..." : "레이어 문서 저장 중...");
    try {
      const res = await fetch("/api/studio/paint/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || data.detail || `HTTP ${res.status}`);
      state.docSavedAt = data.saved_at || "";
      setDirty(false);
      const msg = apply
        ? `✓ Studio로 반영 완료 — '${state.slot}' 파츠가 즉시 Studio 뷰포트에 적용되었습니다. (Studio에서 💾 프리셋 저장을 눌러 실행기에도 반영하세요)`
        : `레이어 문서 저장 완료 (파츠에는 아직 반영하지 않음)`;
      toast(msg, 5000); setStatus(msg);
    } catch (e) {
      toast(`저장 실패: ${e.message}`, 8000); setStatus(`저장 실패: ${e.message}`);
    }
  }
  function exportPng() {
    compositeToAccum();
    const a = document.createElement("a");
    a.href = accum.toDataURL("image/png");
    a.download = `${PRESET}_${state.slot}_${Date.now()}.png`;
    document.body.appendChild(a); a.click(); a.remove();
    toast("합성 PNG를 내보냈습니다.");
  }

  /* ---------------- 문서 불러오기 ---------------- */
  async function loadSlotsList(doc) {
    const sel = $("slotSelect");
    const slots = doc.slots || [];
    if (!slots.some((s) => s.slot === doc.slot)) slots.unshift({ slot: doc.slot, has_part: !!doc.part_url });
    state.slots = slots;
    sel.innerHTML = slots.map((s) => `<option value="${s.slot}">${s.slot}${s.has_part ? "" : " (파츠 없음)"}</option>`).join("");
    sel.value = doc.slot;
  }
  async function loadDoc(slot, keepDirtyGuard = true) {
    if (keepDirtyGuard && state.dirty) {
      if (!confirm("저장하지 않은 변경이 있습니다. 버리고 다른 슬롯을 불러올까요?")) return;
    }
    setStatus(`'${slot}' 불러오는 중...`);
    try {
      const res = await fetch(`/api/studio/paint/doc?preset=${encodeURIComponent(PRESET)}&slot=${encodeURIComponent(slot)}`);
      const doc = await res.json();
      if (!res.ok) throw new Error(doc.message || doc.detail || `HTTP ${res.status}`);
      state.slot = doc.slot;
      state.W = doc.canvas.width; state.H = doc.canvas.height;
      for (const c of [canvas, accum, clipTmp]) { c.width = state.W; c.height = state.H; }
      canvas.style.width = `${state.W}px`; canvas.style.height = `${state.H}px`;
      state.layers = [];
      let w = 1200, h = 1200;
      for (const ly of doc.layers) {
        const c = makeLayerCanvas();
        const cctx = c.getContext("2d", { willReadFrequently: true });
        if (ly.url) {
          try {
            const img = await loadImage(ly.url);
            if (state.layers.length === 0) { w = img.naturalWidth; h = img.naturalHeight; }
            cctx.drawImage(img, 0, 0, state.W, state.H);
          } catch (e) { toast(`레이어 이미지 로드 실패: ${ly.name}`); }
        }
        state.layers.push({
          id: ly.id || newLayerId(), name: ly.name || "레이어", visible: ly.visible !== false, opacity: ly.opacity ?? 1,
          blend: ly.blend || "normal", alphaLock: !!ly.alphaLock, clipping: !!ly.clipping, canvas: c, ctx: cctx,
        });
      }
      if (!state.layers.length) {
        const c = makeLayerCanvas(); c.getContext("2d");
        state.layers.push({ id: newLayerId(), name: "레이어 1", visible: true, opacity: 1, blend: "normal", alphaLock: false, clipping: false, canvas: c, ctx: c.getContext("2d", { willReadFrequently: true }) });
      }
      state.activeId = state.layers[state.layers.length - 1].id;
      state.history = []; state.histIndex = -1;
      state.docSavedAt = doc.saved_at || "";
      await loadSlotsList(doc);
      document.title = `그리기 워크벤치 — ${PRESET} · ${state.slot}`;
      $("paintTitle").textContent = `· ${PRESET} / ${state.slot} (${state.W}×${state.H})`;
      $("stSize").textContent = `${state.W}×${state.H} RGBA`;
      fitView();
      renderLayerList(); renderHistory(); renderAll(); setDirty(false);
      setStatus(doc.doc_saved ? `저장된 레이어 문서를 불러왔습니다 (${state.layers.length}레이어)` : `원본 파츠를 불러왔습니다 (${state.layers.length}레이어)`);
    } catch (e) {
      toast(`불러오기 실패: ${e.message}`, 9000); setStatus(`불러오기 실패: ${e.message}`);
    }
  }

  /* ---------------- 도구·옵션 UI ---------------- */
  function setTool(tool) {
    state.tool = tool;
    document.querySelectorAll(".tool-btn").forEach((b) => b.classList.toggle("active", b.dataset.tool === tool));
    canvas.className = `tool-${tool}`;
  }
  function bindOptions() {
    const bindRange = (id, valId, key, transform = (v) => v) => {
      $(id).oninput = () => {
        const raw = Number($(id).value);
        state[key] = transform(raw);
        $(valId).textContent = raw;
      };
    };
    bindRange("brushSize", "val-size", "size");
    bindRange("brushOpacity", "val-opacity", "opacity", (v) => v / 100);
    bindRange("brushHardness", "val-hardness", "hardness", (v) => v / 100);
    bindRange("brushSpacing", "val-spacing", "spacing", (v) => v / 100);
    bindRange("brushSmoothing", "val-smoothing", "smoothing", (v) => v / 100);
    $("usePressure").onchange = () => { state.usePressure = $("usePressure").checked; };
    document.querySelectorAll(".tool-btn").forEach((b) => { b.onclick = () => setTool(b.dataset.tool); });
    $("symVBtn").onclick = () => { state.symmetry.v = !state.symmetry.v; syncSymButtons(); renderDisplay(); };
    $("symHBtn").onclick = () => { state.symmetry.h = !state.symmetry.h; syncSymButtons(); renderDisplay(); };
    $("zoomInBtn").onclick = () => { const r = $("canvasArea").getBoundingClientRect(); zoomAt(1.2, r.left + r.width / 2, r.top + r.height / 2); };
    $("zoomOutBtn").onclick = () => { const r = $("canvasArea").getBoundingClientRect(); zoomAt(1 / 1.2, r.left + r.width / 2, r.top + r.height / 2); };
    $("zoomFitBtn").onclick = () => fitView();
    $("flipViewBtn").onclick = () => { state.view.flip = !state.view.flip; renderDisplay(); $("flipViewBtn").classList.toggle("primary", state.view.flip); };
    $("undoBtn").onclick = undo;
    $("redoBtn").onclick = redo;
    $("addLayerBtn").onclick = addLayerCmd;
    $("dupLayerBtn").onclick = dupLayerCmd;
    $("delLayerBtn").onclick = delLayerCmd;
    $("layerUpBtn").onclick = () => moveLayerCmd(1);
    $("layerDownBtn").onclick = () => moveLayerCmd(-1);
    $("mergeDownBtn").onclick = mergeDownCmd;
    $("layerBlend").onchange = () => {
      const l = getActiveLayer(); if (!l) return;
      const oldVal = l.blend, newVal = $("layerBlend").value;
      const apply = (v) => { l.blend = v; renderAll(); };
      apply(newVal);
      pushHistory(`블렌드: ${l.name} → ${newVal}`, { undo: () => apply(oldVal), redo: () => apply(newVal) });
    };
    $("layerOpacity").onchange = () => {
      const l = getActiveLayer(); if (!l) return;
      const oldVal = l.opacity, newVal = Math.max(0, Math.min(1, Number($("layerOpacity").value) / 100));
      l.opacity = newVal; renderLayerList(); renderAll();
      pushHistory(`불투명: ${l.name} ${Math.round(oldVal * 100)}%→${Math.round(newVal * 100)}%`, { undo: () => { l.opacity = oldVal; renderLayerList(); renderAll(); }, redo: () => { l.opacity = newVal; renderLayerList(); renderAll(); } });
    };
    // 색 UI
    let wheelDrag = false;
    const pickWheel = (e) => {
      const r = $("colorWheel").getBoundingClientRect();
      const dx = e.clientX - r.left - r.width / 2, dy = e.clientY - r.top - r.height / 2;
      const dist = Math.sqrt(dx * dx + dy * dy), R = r.width / 2;
      state.color.h = (Math.atan2(dy, dx) * 180 / Math.PI + 360) % 360;
      state.color.s = Math.max(0, Math.min(100, (Math.min(dist, R) / R) * 100));
      syncColorUi();
    };
    $("colorWheel").onpointerdown = (e) => { wheelDrag = true; $("colorWheel").setPointerCapture(e.pointerId); pickWheel(e); };
    $("colorWheel").onpointermove = (e) => { if (wheelDrag) pickWheel(e); };
    $("colorWheel").onpointerup = (e) => { if (wheelDrag) { wheelDrag = false; pushRecent(currentHex()); } };
    $("valueSlider").oninput = () => { state.color.v = Number($("valueSlider").value); syncColorUi(); };
    $("hueNum").oninput = () => { state.color.h = Number($("hueNum").value) || 0; syncColorUi(); };
    $("satNum").oninput = () => { state.color.s = Math.max(0, Math.min(100, Number($("satNum").value) || 0)); syncColorUi(); };
    $("valNum").oninput = () => { state.color.v = Math.max(0, Math.min(100, Number($("valNum").value) || 0)); syncColorUi(); };
    $("hexInput").onchange = () => {
      const rgb = hexToRgb($("hexInput").value);
      if (!rgb) { toast("HEX 색상 형식이 올바르지 않습니다(#rrggbb)."); $("hexInput").value = currentHex(); return; }
      setColorFromRgb(rgb[0], rgb[1], rgb[2], true);
    };
    $("swapColorsBtn").onclick = () => { const cur = currentHex(); const rgb = hexToRgb(state.bgColor) || [255, 255, 255]; state.bgColor = cur; setColorFromRgb(rgb[0], rgb[1], rgb[2]); };
    $("fgSwatch").onclick = () => { $("hexInput").focus(); };
    $("bgSwatch").onclick = () => toast("배경색은 팔레트에서 우클릭으로 지정합니다.");
    $("slotSelect").onchange = () => { loadDoc($("slotSelect").value); };
    $("applyStudioBtn").onclick = () => saveToStudio(true);
    $("reloadDocBtn") && ($("reloadDocBtn").onclick = () => loadDoc(state.slot, true));
  }
  function syncSymButtons() {
    $("symVBtn").classList.toggle("primary", state.symmetry.v);
    $("symHBtn").classList.toggle("primary", state.symmetry.h);
  }

  function bindCanvasEvents() {
    canvas.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      try { canvas.setPointerCapture(e.pointerId); } catch {}
      beginStroke(e);
    });
    canvas.addEventListener("pointermove", (e) => {
      const { x, y } = docCoords(e);
      if (!state.drawing) {
        $("stPos").textContent = `x: ${Math.round(x)} , y: ${Math.round(y)}`;
        $("stPressure").textContent = `필압: ${e.pointerType === "pen" ? (e.pressure || 0).toFixed(2) : "마우스"}`;
        return;
      }
      e.preventDefault();
      continueStroke(e);
    });
    const finish = () => { endStroke(); };
    canvas.addEventListener("pointerup", finish);
    canvas.addEventListener("pointercancel", finish);
    canvas.addEventListener("pointerleave", () => { if (state.drawing && state.drawing.mode === "stroke") endStroke(); });
    canvas.addEventListener("contextmenu", (e) => { e.preventDefault(); const { x, y } = docCoords(e); pickColorAt(x, y); });
    $("canvasArea").addEventListener("wheel", (e) => { e.preventDefault(); zoomAt(e.deltaY < 0 ? 1.12 : 1 / 1.12, e.clientX, e.clientY); }, { passive: false });
  }

  function bindMenusAndKeys() {
    document.querySelectorAll(".p-menu-btn").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const menu = btn.parentElement; const was = menu.classList.contains("open");
        document.querySelectorAll(".p-menu.open").forEach((m) => m.classList.remove("open"));
        if (!was) menu.classList.add("open");
      };
    });
    document.addEventListener("click", () => document.querySelectorAll(".p-menu.open").forEach((m) => m.classList.remove("open")));
    document.querySelectorAll("[data-paction]").forEach((el) => {
      el.onclick = () => { document.querySelectorAll(".p-menu.open").forEach((m) => m.classList.remove("open")); paintAction(el.dataset.paction); };
    });
    document.addEventListener("keydown", (e) => {
      const tag = (e.target && e.target.tagName) || "";
      if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
      if (e.code === "Space") { e.preventDefault(); state.spaceDown = true; canvas.classList.add("tool-pan"); return; }
      if (e.key === "Alt") { state.altDown = true; return; }
      if (e.ctrlKey || e.metaKey) {
        const k = e.key.toLowerCase();
        if (k === "z") { e.preventDefault(); if (e.shiftKey) redo(); else undo(); }
        else if (k === "y") { e.preventDefault(); redo(); }
        else if (k === "s") { e.preventDefault(); saveToStudio(true); }
        return;
      }
      const k = e.key.toLowerCase();
      if (k === "b") setTool("brush");
      else if (k === "a") setTool("airbrush");
      else if (k === "e") setTool("eraser");
      else if (k === "g") setTool("fill");
      else if (k === "i") setTool("eyedropper");
      else if (k === "h") setTool("pan");
      else if (e.key === "[") { state.size = Math.max(1, state.size - Math.max(1, Math.round(state.size * 0.15))); $("brushSize").value = state.size; $("val-size").textContent = state.size; }
      else if (e.key === "]") { state.size = Math.min(240, state.size + Math.max(1, Math.round(state.size * 0.15))); $("brushSize").value = state.size; $("val-size").textContent = state.size; }
      else if (e.key === "Tab") { e.preventDefault(); document.body.classList.toggle("ui-hidden"); setTimeout(() => { fitView(); }, 30); }
      else if ((e.ctrlKey || e.metaKey) && k === "s") { e.preventDefault(); saveToStudio(true); }
    });
    document.addEventListener("keyup", (e) => {
      if (e.code === "Space") { state.spaceDown = false; canvas.classList.remove("tool-pan"); }
      if (e.key === "Alt") state.altDown = false;
    });
    window.addEventListener("resize", () => { if (state.W && state.H) { centerView(); applyView(); } });
    window.addEventListener("beforeunload", (e) => { if (state.dirty) { e.preventDefault(); e.returnValue = ""; } });
  }

  function paintAction(action) {
    switch (action) {
      case "apply-studio": saveToStudio(true); break;
      case "save-layers": saveToStudio(false); break;
      case "export-png": exportPng(); break;
      case "reload-doc": loadDoc(state.slot, true); break;
      case "undo": undo(); break;
      case "redo": redo(); break;
      case "clear-layer": clearLayerCmd(); break;
      case "add-layer": addLayerCmd(); break;
      case "dup-layer": dupLayerCmd(); break;
      case "del-layer": delLayerCmd(); break;
      case "layer-up": moveLayerCmd(1); break;
      case "layer-down": moveLayerCmd(-1); break;
      case "merge-down": mergeDownCmd(); break;
      case "zoom-in": { const r = $("canvasArea").getBoundingClientRect(); zoomAt(1.2, r.left + r.width / 2, r.top + r.height / 2); break; }
      case "zoom-out": { const r = $("canvasArea").getBoundingClientRect(); zoomAt(1 / 1.2, r.left + r.width / 2, r.top + r.height / 2); break; }
      case "zoom-fit": fitView(); break;
      case "zoom-100": state.view.scale = 1; centerView(); applyView(); break;
      case "toggle-sym-v": state.symmetry.v = !state.symmetry.v; syncSymButtons(); renderDisplay(); break;
      case "toggle-sym-h": state.symmetry.h = !state.symmetry.h; syncSymButtons(); renderDisplay(); break;
      case "toggle-flip": state.view.flip = !state.view.flip; renderDisplay(); break;
      case "shortcuts": toast("B 브러시 · A 에어브러시 · E 지우개 · G 채우기 · I 스포이트 · H 손 · [ ] 크기 · Space+드래그 팬 · 휠 확대 · Ctrl+Z/Y · Ctrl+S Studio 반영 · Tab UI 숨김 · Alt/우클릭 스포이트", 9000); break;
      default: break;
    }
  }

  async function init() {
    try { state.recent = JSON.parse(localStorage.getItem("vtuber_paint_recent") || "[]"); } catch { state.recent = []; }
    renderPalette(); renderRecent();
    syncColorUi();
    bindOptions();
    bindCanvasEvents();
    bindMenusAndKeys();
    syncSymButtons();
    setTool("brush");
    await loadDoc(INITIAL_SLOT, false);
    window.addEventListener("resize", () => fitView());
    setInterval(async () => {
      try {
        const r = await fetch(`/api/studio/paint/doc?preset=${encodeURIComponent(PRESET)}&slot=${encodeURIComponent(state.slot)}`);
        if (!r.ok) return;
        const doc = await r.json();
        if (doc.saved_at && state.docSavedAt && doc.saved_at !== state.docSavedAt && !state.dirty) {
          // 다른 창/Studio 저장으로 갱신됨 → 조용히 알림
          setStatus("Studio에서 프리셋이 저장되었습니다 — 필요하면 파일 > 디스크에서 다시 불러오기를 사용하세요.");
        }
      } catch {}
    }, 6000);
  }
  window.addEventListener("DOMContentLoaded", init);
})();
