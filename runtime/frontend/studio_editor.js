/* 외형 스튜디오 내장 HTML5 Canvas 수동 드로잉 · 레이어 · 중간 프레임 어니언 스킨 에디터 (v2.2.0) */
window.StudioCanvasEditor = class StudioCanvasEditor {
  constructor(opts) {
    this.displayCanvas = opts.displayCanvas;
    this.displayCtx = this.displayCanvas.getContext("2d");
    this.getPackId = opts.getPackId;
    this.api = opts.api;
    this.escapeHtml = opts.escapeHtml;
    this.onSaved = opts.onSaved || (() => {});
    this.onStatus = opts.onStatus || (() => {});

    this.width = 540;
    this.height = 720;
    this.layers = [];
    this.activeLayerId = "";
    this.frameSlot = "base";
    this.onionSkin = true;

    this.tool = "brush"; // brush | eraser | eyedropper | pan
    this.color = "#6366f1";
    this.brushSize = 10;
    this.brushOpacity = 1.0;

    this.zoom = 1.0;
    this.panX = 0;
    this.panY = 0;
    this.isDrawing = false;
    this.isPanning = false;
    this.lastPt = null;

    // layerId -> frameSlot -> HTMLCanvasElement
    this.buffers = new Map();
    // undo/redo per (layerId::frameSlot)
    this.undoStacks = new Map();
    this.redoStacks = new Map();
    this.maxHistory = 25;

    this.frameOrder = [
      "base", "eye_open", "eye_half", "eye_closed",
      "mouth_closed", "mouth_half", "mouth_open",
      "mouth_a", "mouth_i", "mouth_u", "mouth_e", "mouth_o",
    ];
    this.partTagOptions = [
      ["face", "얼굴 베이스 (face)"],
      ["hair_front", "앞머리 (hair_front)"],
      ["hair_back", "뒷머리 (hair_back)"],
      ["eye_white", "눈 흰자 (eye_white)"],
      ["iris", "눈동자 (iris)"],
      ["eyelid", "눈꺼풀 (eyelid)"],
      ["mouth_upper", "윗입술 (mouth_upper)"],
      ["mouth_inner", "입 안쪽 (mouth_inner)"],
      ["mouth_lower", "아랫입술 (mouth_lower)"],
      ["body", "몸통/의상 (body)"],
      ["expressions", "표정 (expressions)"],
      ["custom", "사용자 정의 (custom)"],
    ];

    this._bindCanvasEvents();
  }

  _bufKey(layerId, slot) { return `${layerId}::${slot}`; }

  _ensureBuffer(layerId, slot) {
    const key = this._bufKey(layerId, slot);
    let c = this.buffers.get(key);
    if (!c) {
      c = document.createElement("canvas");
      c.width = this.width;
      c.height = this.height;
      this.buffers.set(key, c);
    }
    return c;
  }

  _getActiveLayer() {
    return this.layers.find((l) => l.id === this.activeLayerId) || this.layers[0] || null;
  }

  _pushHistory(layerId, slot) {
    const key = this._bufKey(layerId, slot);
    const buf = this._ensureBuffer(layerId, slot);
    const snap = document.createElement("canvas");
    snap.width = buf.width;
    snap.height = buf.height;
    snap.getContext("2d").drawImage(buf, 0, 0);
    const stack = this.undoStacks.get(key) || [];
    stack.push(snap);
    if (stack.length > this.maxHistory) stack.shift();
    this.undoStacks.set(key, stack);
    this.redoStacks.set(key, []);
  }

  undo() {
    const layer = this._getActiveLayer();
    if (!layer) return;
    const key = this._bufKey(layer.id, this.frameSlot);
    const stack = this.undoStacks.get(key) || [];
    if (!stack.length) return this.onStatus("되돌릴 작업이 없습니다.");
    const buf = this._ensureBuffer(layer.id, this.frameSlot);
    const curSnap = document.createElement("canvas");
    curSnap.width = buf.width;
    curSnap.height = buf.height;
    curSnap.getContext("2d").drawImage(buf, 0, 0);
    const redo = this.redoStacks.get(key) || [];
    redo.push(curSnap);
    this.redoStacks.set(key, redo);

    const prev = stack.pop();
    const ctx = buf.getContext("2d");
    ctx.clearRect(0, 0, buf.width, buf.height);
    ctx.drawImage(prev, 0, 0);
    this.render();
  }

  redo() {
    const layer = this._getActiveLayer();
    if (!layer) return;
    const key = this._bufKey(layer.id, this.frameSlot);
    const redo = this.redoStacks.get(key) || [];
    if (!redo.length) return this.onStatus("다시 실행할 작업이 없습니다.");
    const buf = this._ensureBuffer(layer.id, this.frameSlot);
    const curSnap = document.createElement("canvas");
    curSnap.width = buf.width;
    curSnap.height = buf.height;
    curSnap.getContext("2d").drawImage(buf, 0, 0);
    const stack = this.undoStacks.get(key) || [];
    stack.push(curSnap);
    this.undoStacks.set(key, stack);

    const next = redo.pop();
    const ctx = buf.getContext("2d");
    ctx.clearRect(0, 0, buf.width, buf.height);
    ctx.drawImage(next, 0, 0);
    this.render();
  }

  _canvasCoords(evt) {
    const rect = this.displayCanvas.getBoundingClientRect();
    const sx = (evt.clientX - rect.left) * (this.displayCanvas.width / Math.max(rect.width, 1));
    const sy = (evt.clientY - rect.top) * (this.displayCanvas.height / Math.max(rect.height, 1));
    return {
      x: (sx - this.panX) / this.zoom,
      y: (sy - this.panY) / this.zoom,
      rawX: sx,
      rawY: sy,
    };
  }

  _bindCanvasEvents() {
    const c = this.displayCanvas;
    c.addEventListener("pointerdown", (e) => {
      c.setPointerCapture(e.pointerId);
      const pt = this._canvasCoords(e);
      if (this.tool === "pan" || e.button === 1) {
        this.isPanning = true;
        this.lastPt = pt;
        return;
      }
      const layer = this._getActiveLayer();
      if (!layer) return;
      if (this.tool === "eyedropper") {
        const px = this.displayCtx.getImageData(Math.round(pt.rawX), Math.round(pt.rawY), 1, 1).data;
        if (px[3] > 0) {
          const hex = "#" + [px[0], px[1], px[2]].map((v) => v.toString(16).padStart(2, "0")).join("");
          this.color = hex;
          const colorInput = document.getElementById("ed-color");
          if (colorInput) colorInput.value = hex;
          this.onStatus(`스포이트 색상 추출: ${hex}`);
        }
        return;
      }
      if (layer.locked) {
        this.onStatus("잠긴 레이어는 그릴 수 없습니다. 잠금을 해제해 주세요.");
        return;
      }
      this._pushHistory(layer.id, this.frameSlot);
      this.isDrawing = true;
      this.lastPt = pt;
      this._strokePoint(layer, pt, pt);
    });

    c.addEventListener("pointermove", (e) => {
      const pt = this._canvasCoords(e);
      if (this.isPanning && this.lastPt) {
        this.panX += pt.rawX - this.lastPt.rawX;
        this.panY += pt.rawY - this.lastPt.rawY;
        this.lastPt = pt;
        this.render();
        return;
      }
      if (!this.isDrawing || !this.lastPt) return;
      const layer = this._getActiveLayer();
      if (!layer || layer.locked) return;
      this._strokePoint(layer, this.lastPt, pt);
      this.lastPt = pt;
    });

    const stop = () => { this.isDrawing = false; this.isPanning = false; this.lastPt = null; };
    c.addEventListener("pointerup", stop);
    c.addEventListener("pointercancel", stop);
  }

  _strokePoint(layer, p0, p1) {
    const buf = this._ensureBuffer(layer.id, this.frameSlot);
    const ctx = buf.getContext("2d");
    ctx.save();
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.lineWidth = this.brushSize;
    if (this.tool === "eraser") {
      ctx.globalCompositeOperation = "destination-out";
      ctx.strokeStyle = "rgba(0,0,0,1)";
      ctx.globalAlpha = 1.0;
    } else {
      ctx.globalCompositeOperation = "source-over";
      ctx.strokeStyle = this.color;
      ctx.globalAlpha = this.brushOpacity;
    }
    ctx.beginPath();
    ctx.moveTo(p0.x, p0.y);
    ctx.lineTo(p1.x, p1.y);
    ctx.stroke();
    ctx.restore();
    this.render();
  }

  _previousFrameSlot() {
    const idx = this.frameOrder.indexOf(this.frameSlot);
    if (idx <= 0) return "";
    return this.frameOrder[idx - 1];
  }

  render() {
    const ctx = this.displayCtx;
    const W = this.displayCanvas.width;
    const H = this.displayCanvas.height;
    ctx.clearRect(0, 0, W, H);

    // 체커보드 배경
    const tile = 16;
    for (let y = 0; y < H; y += tile) {
      for (let x = 0; x < W; x += tile) {
        ctx.fillStyle = ((x / tile + y / tile) % 2 === 0) ? "#1b2030" : "#141824";
        ctx.fillRect(x, y, tile, tile);
      }
    }

    ctx.save();
    ctx.translate(this.panX, this.panY);
    ctx.scale(this.zoom, this.zoom);

    // 어니언 스킨: 이전 중간 프레임을 반투명하게 겹쳐 표시
    const active = this._getActiveLayer();
    const prevSlot = this._previousFrameSlot();
    if (this.onionSkin && active && prevSlot) {
      const prevBuf = this.buffers.get(this._bufKey(active.id, prevSlot));
      if (prevBuf) {
        ctx.save();
        ctx.globalAlpha = 0.34;
        ctx.filter = "hue-rotate(120deg) saturate(1.4)";
        ctx.drawImage(prevBuf, 0, 0);
        ctx.restore();
      }
    }

    // 모든 보이는 레이어 합성 (현재 프레임 슬롯 우선, 없으면 base 폴백)
    this.layers.forEach((layer) => {
      if (!layer.visible) return;
      const curBuf = this.buffers.get(this._bufKey(layer.id, this.frameSlot));
      const baseBuf = this.buffers.get(this._bufKey(layer.id, "base"));
      const src = curBuf || (this.frameSlot !== "base" ? baseBuf : null);
      if (!src) return;
      ctx.save();
      ctx.globalAlpha = Number(layer.opacity ?? 1.0);
      ctx.drawImage(src, 0, 0);
      ctx.restore();
    });

    ctx.strokeStyle = "rgba(99, 102, 241, 0.45)";
    ctx.lineWidth = 1.5 / this.zoom;
    ctx.strokeRect(0, 0, this.width, this.height);
    ctx.restore();
  }

  async loadFromServer() {
    const packId = this.getPackId();
    const doc = await this.api(`/api/studio/layers?pack=${encodeURIComponent(packId)}`);
    this.width = doc.canvas?.width || 540;
    this.height = doc.canvas?.height || 720;
    this.displayCanvas.width = this.width;
    this.displayCanvas.height = this.height;
    this.layers = Array.isArray(doc.layers) ? doc.layers : [];
    if (!this.layers.find((l) => l.id === this.activeLayerId)) {
      this.activeLayerId = this.layers[0]?.id || "";
    }
    this.buffers.clear();

    const loads = [];
    this.layers.forEach((layer) => {
      const urls = layer.frame_urls || {};
      Object.entries(urls).forEach(([slot, url]) => {
        loads.push(new Promise((resolve) => {
          const img = new Image();
          img.onload = () => {
            const buf = this._ensureBuffer(layer.id, slot);
            const bctx = buf.getContext("2d");
            bctx.clearRect(0, 0, buf.width, buf.height);
            bctx.drawImage(img, 0, 0);
            resolve();
          };
          img.onerror = () => resolve();
          img.src = `${url}?t=${Date.now()}`;
        }));
      });
    });
    await Promise.all(loads);
    this.renderLayerList();
    this.render();
  }

  async saveActiveFrame() {
    const layer = this._getActiveLayer();
    if (!layer) return this.onStatus("저장할 레이어가 없습니다.");
    const buf = this._ensureBuffer(layer.id, this.frameSlot);
    const dataUrl = buf.toDataURL("image/png");
    const res = await this.api("/api/studio/frame/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        pack_id: this.getPackId(),
        layer_id: layer.id,
        frame_slot: this.frameSlot,
        png_base64: dataUrl,
        layer_name: layer.name,
        part_tag: layer.part_tag,
      }),
    });
    if (res.studio?.layers) {
      this.layers = res.studio.layers;
      this.renderLayerList();
    }
    this.onStatus(`프레임 저장 완료 (${layer.name} / ${this.frameSlot}, ${res.size_bytes} bytes)`);
    this.onSaved();
  }

  async saveLayerMetadata() {
    const doc = await this.api("/api/studio/layers", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        pack_id: this.getPackId(),
        layers: this.layers,
        canvas: { width: this.width, height: this.height },
      }),
    });
    this.layers = doc.layers || this.layers;
    this.renderLayerList();
    this.onStatus("레이어 구성 메타데이터 저장 완료!");
    this.onSaved();
  }

  addLayer() {
    const num = this.layers.length + 1;
    const id = `layer_${Date.now().toString(36).slice(-5)}_${num}`;
    this.layers.push({
      id,
      name: `새 레이어 ${num}`,
      part_tag: "custom",
      visible: true,
      locked: false,
      opacity: 1.0,
      order: this.layers.length,
      frames: {},
      frame_urls: {},
    });
    this.activeLayerId = id;
    this._ensureBuffer(id, this.frameSlot);
    this.renderLayerList();
    this.render();
  }

  duplicateActiveLayer() {
    const cur = this._getActiveLayer();
    if (!cur) return;
    const id = `${cur.id}_copy_${Date.now().toString(36).slice(-4)}`.slice(0, 60);
    const copy = {
      ...cur,
      id,
      name: `${cur.name} (복사)`,
      frames: {},
      frame_urls: {},
      order: this.layers.length,
    };
    const srcBuf = this.buffers.get(this._bufKey(cur.id, this.frameSlot));
    if (srcBuf) {
      const dst = this._ensureBuffer(id, this.frameSlot);
      dst.getContext("2d").drawImage(srcBuf, 0, 0);
    }
    this.layers.push(copy);
    this.activeLayerId = id;
    this.renderLayerList();
    this.render();
  }

  deleteActiveLayer() {
    if (this.layers.length <= 1) return this.onStatus("최소 1개의 레이어는 유지해야 합니다.");
    this.layers = this.layers.filter((l) => l.id !== this.activeLayerId);
    this.activeLayerId = this.layers[0]?.id || "";
    this.renderLayerList();
    this.render();
  }

  moveActiveLayer(delta) {
    const idx = this.layers.findIndex((l) => l.id === this.activeLayerId);
    const next = idx + delta;
    if (idx < 0 || next < 0 || next >= this.layers.length) return;
    const [item] = this.layers.splice(idx, 1);
    this.layers.splice(next, 0, item);
    this.layers.forEach((l, i) => { l.order = i; });
    this.renderLayerList();
    this.render();
  }

  renderLayerList() {
    const listEl = document.getElementById("ed-layerList");
    if (!listEl) return;
    listEl.innerHTML = "";
    this.layers.forEach((layer) => {
      const row = document.createElement("div");
      row.className = `ed-layer-item ${layer.id === this.activeLayerId ? "active" : ""}`;
      row.onclick = () => {
        this.activeLayerId = layer.id;
        this.renderLayerList();
        this.render();
      };

      const top = document.createElement("div");
      top.className = "ed-layer-top";
      const nameInput = document.createElement("input");
      nameInput.type = "text";
      nameInput.value = layer.name;
      nameInput.className = "ed-layer-name";
      nameInput.onclick = (e) => e.stopPropagation();
      nameInput.onchange = (e) => { layer.name = e.target.value.trim() || layer.id; };

      const visBtn = document.createElement("button");
      visBtn.type = "button";
      visBtn.className = "btn small";
      visBtn.textContent = layer.visible ? "👁" : "🚫";
      visBtn.title = "보이기/숨기기";
      visBtn.onclick = (e) => { e.stopPropagation(); layer.visible = !layer.visible; this.renderLayerList(); this.render(); };

      const lockBtn = document.createElement("button");
      lockBtn.type = "button";
      lockBtn.className = "btn small";
      lockBtn.textContent = layer.locked ? "🔒" : "🔓";
      lockBtn.title = "잠금/해제";
      lockBtn.onclick = (e) => { e.stopPropagation(); layer.locked = !layer.locked; this.renderLayerList(); };

      top.appendChild(nameInput);
      top.appendChild(visBtn);
      top.appendChild(lockBtn);

      const bottom = document.createElement("div");
      bottom.className = "ed-layer-bottom";
      const tagSel = document.createElement("select");
      this.partTagOptions.forEach(([val, lbl]) => {
        const opt = document.createElement("option");
        opt.value = val;
        opt.textContent = lbl;
        tagSel.appendChild(opt);
      });
      tagSel.value = layer.part_tag || "custom";
      tagSel.onclick = (e) => e.stopPropagation();
      tagSel.onchange = (e) => { layer.part_tag = e.target.value; };

      const opRange = document.createElement("input");
      opRange.type = "range";
      opRange.min = "0";
      opRange.max = "1";
      opRange.step = "0.05";
      opRange.value = String(layer.opacity ?? 1);
      opRange.title = "레이어 투명도";
      opRange.onclick = (e) => e.stopPropagation();
      opRange.oninput = (e) => { layer.opacity = Number(e.target.value); this.render(); };

      bottom.appendChild(tagSel);
      bottom.appendChild(opRange);
      row.appendChild(top);
      row.appendChild(bottom);
      listEl.appendChild(row);
    });
  }
};
