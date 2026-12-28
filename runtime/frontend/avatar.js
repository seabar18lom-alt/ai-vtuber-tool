/* 공용 2D 파츠 렌더러 v3.2.0 — layout(원본 캔버스 좌표 레이어) 데이터 주도 렌더링 + 고개 돌리기(yaw 패럴랙스) + 부드러운 중간 프레임·보간 애니메이션 엔진
   - rigging.layout 이 있으면 각 레이어를 layout.layers[i].rect {x,y,w,h} (원본 캔버스 좌표) 그대로 그린다.
   - layout 이 없는 옛 팩(사용자 커스텀 팩 등)은 v2.2.0 하드코딩 좌표 폴백을 그대로 사용한다. */
window.AvatarRenderer = class AvatarRenderer {
  constructor(canvas, options = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.transparent = !!options.transparent;
    this.backgroundMode = options.transparent ? "transparent" : "dark";
    this.rigging = {
      eyeSize: 1.0, eyeMoveX: 0.0, eyeMoveY: 0.0, blinkRate: 3.8,
      mouthSize: 1.0, headTilt: 0.0, headTurn: 0.0, headTurnRange: 20.0, breathAmount: 1.0, hairSway: 1.0,
      hairColor: "#dfe4ee", hairHighlight: "#ffffff", eyeColor: "#2563eb",
      skinColor: "#ffeae0", outfitColor: "#f8fafc", accentColor: "#dc2626",
      cut_parts_mapping: {},
    };
    this.partsStatus = { has_cut_pack: false, files: {} };
    this.cutImages = {};
    this.emotion = "neutral";
    this.prevEmotion = "neutral";
    this.emotionBlend = 1.0;
    this.squashTimer = 0;

    this.viseme = "X";
    this.activeVisemes = [];
    this.audioEl = null;
    this.timelineStart = 0;
    this.timelineDurationMs = 0;

    // 부드러운 보간 상태 (중간 프레임 open/half/closed + 모음 a/i/u/e/o)
    this.blinkTimer = 0;
    this.blinkDuration = 0.22;
    this.nextBlink = 2.6;
    this.eyeOpenValue = 1.0; // 1.0=open, 0.5=half, 0.0=closed
    this.eyeFrameState = "open";

    this.mouthOpenValue = 0.0; // 0.0=closed, 0.5=half, 1.0=open
    this.mouthWidthValue = 1.0;
    this.mouthRoundValue = 0.0;
    this.mouthFrameState = "closed";

    // 외형 스튜디오 실시간 테스트 오버라이드 (null이면 자동 애니메이션)
    this.testOverrides = {
      eyeOpen: null,
      mouthOpen: null,
      headTilt: null,
      headTurn: null,
    };

    this.lastTime = performance.now();
    this.elapsed = 0;
    this.pointerX = 0;
    this.pointerY = 0;

    this._onMouseMove = (e) => {
      this.pointerX = ((e.clientX / Math.max(window.innerWidth, 1)) - 0.5) * 2;
      this.pointerY = ((e.clientY / Math.max(window.innerHeight, 1)) - 0.5) * 2;
    };
    window.addEventListener("mousemove", this._onMouseMove);

    this._loop = this._loop.bind(this);
    requestAnimationFrame(this._loop);
  }

  static easeInOutCubic(t) {
    const x = Math.max(0, Math.min(1, t));
    return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
  }

  static easeOutCubic(t) {
    const x = Math.max(0, Math.min(1, t));
    return 1 - Math.pow(1 - x, 3);
  }

  setBackgroundMode(mode) {
    const valid = new Set(["dark", "chroma_green", "chroma_blue", "transparent"]);
    this.backgroundMode = valid.has(mode) ? mode : "dark";
    this.transparent = this.backgroundMode === "transparent";
  }

  setTestOverrides(overrides = {}) {
    this.testOverrides = { ...this.testOverrides, ...overrides };
  }

  clearTestOverrides() {
    this.testOverrides = { eyeOpen: null, mouthOpen: null, headTilt: null, headTurn: null };
  }

  setPack(pack) {
    if (!pack) return;
    this.setRigging(pack.appearance || {});
    this.partsStatus = pack.parts_status || { has_cut_pack: false, files: {} };
    this._preloadCutImages();
  }

  setRigging(rig) {
    if (!rig) return;
    this.rigging = { ...this.rigging, ...rig };
  }

  _preloadCutImages() {
    const files = this.partsStatus.files || {};
    const mapping = this.rigging.cut_parts_mapping || {};
    // v3.0.3: layout 레이어가 파일을 지정하면 그 파일을 우선(예: 아호게 제거된 hair_top 파일).
    const sources = { ...mapping };
    const lay = this.rigging.layout;
    if (lay && Array.isArray(lay.layers)) {
      lay.layers.forEach((l) => { if (l && l.id && l.file) sources[l.id] = l.file; });
    }
    Object.entries(sources).forEach(([slot, rel]) => {
      const url = files[rel];
      if (!url) return;
      if (!this.cutImages[slot] || !this.cutImages[slot].src.endsWith(url)) {
        const img = new Image();
        img.src = url;
        this.cutImages[slot] = img;
      }
    });
  }

  /* v3.2.0: 고개 돌리기(yaw) 레이어별 이동 가중치 — 깊이 패럴랙스.
     코(가장 앞) > 눈썹·홍조·눈·입 > 앞머리 > 옆·정수리 머리카락 > 머리통(0, 목·한복과 묶여 있어 고정).
     레이어에 `yaw` 숫자가 있으면 그 값을 우선 사용한다. headTurn>0 = 화면 오른쪽으로 고개를 돌림(이목구비 +x 이동). */
  static headTurnWeight(layer, headTurn = 0) {
    const l = layer || {};
    if (l.yaw !== undefined && l.yaw !== null && l.yaw !== "" && Number.isFinite(Number(l.yaw))) return Number(l.yaw);
    const id = String(l.id || "");
    const group = String(l.group || "static");
    if (id === "nose") return 0.95;
    if (id === "iris") return 0.72;
    if (group === "eyes") return 0.62;
    if (group === "brow") return 0.66;
    if (group === "mouth") return 0.55;
    if (group === "blush") return 0.60;
    if (group === "fx") return 0.66;
    if (id === "hair_front") return 0.30;
    if (id === "hair_side_L") return headTurn > 0 ? 0.16 : 0.05;
    if (id === "hair_side_R") return headTurn > 0 ? 0.05 : 0.16;
    if (id === "hair_top") return 0.06;
    if (id === "hair_back") return 0.03;
    if (id === "hair_ornament") return 0.10;
    if (group === "hair") return 0.06;
    if (group === "face") return 0.45;
    return 0.0;
  }

  /* v3.0.3: layout(원본 좌표 보존 레이어) 해석 — 캔버스 없이 순수 계산만 하는 정적 함수(테스트·교차검증용).
     각 레이어: { id, file, rect:{x,y,w,h}(원본 캔버스 좌표), z, visible, group, opacity, sway }
     group: body|hair|face|static(항상) / eyes|iris|brow|mouth|blush|fx(상태에 따라 한 variant만) */
  static resolveLayoutFrame(rigging, state = {}) {
    const layout = rigging && rigging.layout;
    if (!layout || !Array.isArray(layout.layers) || layout.layers.length === 0) return null;
    const cv = layout.canvas || {};
    const cw = Number(cv.w) > 0 ? Number(cv.w) : 1024;
    const ch = Number(cv.h) > 0 ? Number(cv.h) : 1024;
    const r = rigging || {};
    const em = state.emotion || "neutral";
    const eyeState = state.eyeFrameState || "open";
    const mouthState = state.mouthFrameState || "closed";
    const viseme = state.viseme || "X";
    const fade = state.fade === undefined ? 1 : Number(state.fade);
    const eyeOpen = state.eyeOpenValue === undefined ? 1 : Number(state.eyeOpenValue);
    const sway = Number(state.sway) || 0;
    const lookX = Number(state.lookX) || 0;
    const lookY = Number(state.lookY) || 0;
    // v3.2.0: 고개 돌리기(좌↔우 yaw). 20°에서 코가 1024 캔버스 기준 약 28.5px 이동하는 선형 스케일.
    const maxTurn = Number(r.headTurnRange) > 0 ? Number(r.headTurnRange) : 20;
    const turnRaw = Number(state.headTurn);
    const headTurn = Number.isFinite(turnRaw) ? Math.max(-maxTurn, Math.min(maxTurn, turnRaw)) : 0;
    const turnT = maxTurn > 0 ? Math.min(1, Math.abs(headTurn) / maxTurn) : 0;
    const turnK = 30 * (cw / 1024) * (headTurn / 20);
    const turnCos = Math.cos((headTurn * Math.PI) / 180);

    const active = {};
    if (em === "singing" || (em === "happy" && eyeState === "closed")) active.eyes = "eyes_smile";
    else if (eyeState === "closed") active.eyes = "eyes_closed";
    else if (em === "surprised") active.eyes = "eyes_wide";
    else if (eyeState === "half") active.eyes = "eyes_half";
    else active.eyes = "eyes_open";
    active.iris = (active.eyes === "eyes_open" || active.eyes === "eyes_half" || active.eyes === "eyes_wide") ? "iris" : "";
    active.brow = em === "angry" ? "brow_angry" : (em === "sad" ? "brow_sad" : (em === "shy" ? "brow_calm" : "brow_neutral"));
    let mouthSlot = "mouth_X";
    if (mouthState !== "closed") {
      mouthSlot = viseme !== "X" ? `mouth_${viseme}` : (mouthState === "open" ? "mouth_A" : "mouth_E");
    } else if (em === "happy") mouthSlot = "mouth_happy";
    else if (em === "surprised") mouthSlot = "mouth_surprised";
    else if (em === "sad") mouthSlot = "mouth_sad";
    else if (em === "angry") mouthSlot = "mouth_angry";
    else if (em === "singing") mouthSlot = "mouth_O";
    active.mouth = mouthSlot;
    active.blush = em === "shy" ? "blush_shy" : "blush";
    active.fx = (em === "happy" || em === "singing") ? "sparkle" : (em === "sad" ? "tear" : (em === "angry" ? "anger_mark" : ""));

    const layers = layout.layers.slice().sort((a, b) => (Number(a && a.z) || 0) - (Number(b && b.z) || 0));
    const ids = new Set(layers.map((l) => l && l.id));
    const draw = [];
    for (const layer of layers) {
      if (!layer || !layer.id) continue;
      if (layer.visible === false) continue;
      const rect = layer.rect || {};
      const x = Number(rect.x), y = Number(rect.y), w = Number(rect.w), h = Number(rect.h);
      if (![x, y, w, h].every(Number.isFinite) || w <= 0 || h <= 0) continue;
      const group = String(layer.group || "static");
      let alpha = 1.0;
      let opacity = layer.opacity === undefined ? 1.0 : Number(layer.opacity);
      if (!Number.isFinite(opacity)) opacity = 1.0;
      let dx = 0, dy = 0, sy = 1;
      if (group === "eyes" || group === "iris" || group === "brow" || group === "mouth" || group === "blush" || group === "fx") {
        let want = active[group] || "";
        if (group === "mouth" && want && !ids.has(want)) want = ids.has("mouth_X") ? "mouth_X" : "";
        if (!want || layer.id !== want) continue;
        if (group === "blush") {
          if (em === "shy" || em === "happy" || em === "singing") { alpha = fade; opacity = Math.max(opacity, 0.9); }
        }
        if (group === "fx") alpha = fade;
        if ((layer.id === "eyes_open" || layer.id === "eyes_wide") && eyeOpen < 1) sy = Math.max(0.25, eyeOpen);
      }
      if (group === "iris") { dx += lookX; dy += lookY; }
      const swayFactor = Number.isFinite(Number(layer.sway)) ? Number(layer.sway) : (group === "hair" ? 0.25 : 0);
      if (swayFactor) dx += sway * swayFactor;
      // v3.2.0 고개 돌리기: 레이어를 기울이지 않고(회전 없음) 깊이 순서대로 좌우 평행 이동 + 원근 축소.
      let sx = 1.0;
      let split = null;
      if (headTurn !== 0) {
        dx += turnK * AvatarRenderer.headTurnWeight(layer, headTurn);
        if (group === "eyes" || group === "iris" || group === "brow" || group === "blush") sx = turnCos;
        else if (group === "mouth") sx = 0.5 + 0.5 * turnCos;
        else if (layer.id === "hair_side_L" || layer.id === "hair_side_R") sx = 1 - 0.05 * turnT;
        if (group === "eyes" || group === "iris") {
          // 눈 한 쌍은 반쪽씩 따로 그려서 먼 쪽(돌리는 방향 반대쪽) 눈을 살짝 축소한다.
          const far = 1 - 0.22 * turnT;
          const near = 1 + 0.05 * turnT;
          split = headTurn > 0
            ? { left: { sx: far }, right: { sx: near } }
            : { left: { sx: near }, right: { sx: far } };
        }
      }
      draw.push({
        slot: layer.id,
        file: layer.file || (r.cut_parts_mapping || {})[layer.id] || "",
        x, y, w, h, z: Number(layer.z) || 0,
        dx, dy, sx, sy, split,
        alpha: Math.max(0, Math.min(1, alpha)),
        opacity: Math.max(0, Math.min(1, opacity)),
      });
    }
    const fit = layout.fit || {};
    const pivot = layout.pivot || {};
    return {
      canvas: { w: cw, h: ch },
      fit: {
        scale: Number.isFinite(Number(fit.scale)) ? Number(fit.scale) : 1,
        offset_x: Number.isFinite(Number(fit.offset_x)) ? Number(fit.offset_x) : 0,
        offset_y: Number.isFinite(Number(fit.offset_y)) ? Number(fit.offset_y) : 0,
      },
      pivot: {
        x: Number.isFinite(Number(pivot.x)) ? Number(pivot.x) : cw / 2,
        y: Number.isFinite(Number(pivot.y)) ? Number(pivot.y) : ch * 0.62,
      },
      draw,
    };
  }

  setEmotion(emotion) {
    const next = emotion || "neutral";
    if (next !== this.emotion) {
      this.prevEmotion = this.emotion;
      this.emotion = next;
      this.emotionBlend = 0.0;
      this.squashTimer = 0.24; // 표정 전환 시 부드러운 스쿼시-스트레치 탄성
    }
  }

  playVisemes(visemes, durationMs = 0) {
    this.audioEl = null;
    this.activeVisemes = Array.isArray(visemes) ? visemes : [];
    const sumMs = this.activeVisemes.reduce((acc, v) => acc + (v.duration_ms || 150), 0);
    this.timelineDurationMs = durationMs > 0 ? durationMs : Math.max(200, sumMs);
    this.timelineStart = performance.now();
  }

  playVisemesWithAudio(visemes, audioEl) {
    this.activeVisemes = Array.isArray(visemes) ? visemes : [];
    this.audioEl = audioEl;
    this.timelineStart = performance.now();
    this.timelineDurationMs = 0;
  }

  _imgReady(img) { return !!(img && img.complete && img.naturalWidth > 0); }

  _drawCentered(img, cx, cy, targetW, scaleY = 1.0, alpha = 1.0) {
    if (!this._imgReady(img)) return false;
    const ratio = img.naturalHeight / img.naturalWidth;
    const w = targetW;
    const h = targetW * ratio * scaleY;
    if (alpha < 0.999) {
      this.ctx.save();
      this.ctx.globalAlpha *= Math.max(0, Math.min(1, alpha));
      this.ctx.drawImage(img, cx - w / 2, cy - h / 2, w, h);
      this.ctx.restore();
    } else {
      this.ctx.drawImage(img, cx - w / 2, cy - h / 2, w, h);
    }
    return true;
  }

  _pickVisemeAtProgress(progress) {
    if (progress < 0 || progress >= 1 || this.activeVisemes.length === 0) return "X";
    for (let i = 0; i < this.activeVisemes.length; i++) {
      const v = this.activeVisemes[i];
      if (v.start_ratio !== undefined && v.end_ratio !== undefined) {
        if (progress >= v.start_ratio && progress <= v.end_ratio) return v.viseme || "X";
      }
    }
    const idx = Math.min(this.activeVisemes.length - 1, Math.floor(progress * this.activeVisemes.length));
    return this.activeVisemes[idx]?.viseme || "X";
  }

  _visemeTargets(viseme) {
    // 모음 a/i/u/e/o 및 closed(X) 목표 파라미터 (open, width, round)
    const table = {
      X: { open: 0.0, width: 0.95, round: 0.0 },
      A: { open: 1.0, width: 1.05, round: 0.25 },
      I: { open: 0.42, width: 1.32, round: 0.0 },
      U: { open: 0.56, width: 0.62, round: 0.95 },
      E: { open: 0.68, width: 1.22, round: 0.15 },
      O: { open: 0.88, width: 0.78, round: 0.85 },
    };
    return table[String(viseme || "X").toUpperCase()] || table.X;
  }

  _update(dt, now) {
    this.elapsed += dt;

    // 1) 눈 깜빡임 easing 곡선 (open -> half -> closed -> half -> open)
    this.nextBlink -= dt;
    if (this.nextBlink <= 0) {
      this.blinkTimer = this.blinkDuration;
      const base = Math.max(1.5, Number(this.rigging.blinkRate || 3.8));
      this.nextBlink = base * (0.7 + Math.random() * 0.6);
    }
    let autoEyeOpen = 1.0;
    if (this.blinkTimer > 0) {
      this.blinkTimer = Math.max(0, this.blinkTimer - dt);
      const u = 1.0 - (this.blinkTimer / this.blinkDuration); // 0 -> 1
      const tri = u < 0.5 ? (u * 2.0) : ((1.0 - u) * 2.0);   // 0 -> 1 -> 0
      const easedClose = AvatarRenderer.easeInOutCubic(tri);
      autoEyeOpen = 1.0 - easedClose;
    }
    const targetEye = this.testOverrides.eyeOpen !== null
      ? Math.max(0, Math.min(1, Number(this.testOverrides.eyeOpen)))
      : autoEyeOpen;
    const eyeLerp = 1 - Math.exp(-26 * dt);
    this.eyeOpenValue += (targetEye - this.eyeOpenValue) * eyeLerp;
    this.eyeFrameState = this.eyeOpenValue < 0.26 ? "closed" : (this.eyeOpenValue < 0.72 ? "half" : "open");

    // 2) 표정 크로스페이드 + 스쿼시 탄성
    if (this.emotionBlend < 1.0) {
      this.emotionBlend = Math.min(1.0, this.emotionBlend + dt * 4.6);
    }
    if (this.squashTimer > 0) {
      this.squashTimer = Math.max(0, this.squashTimer - dt);
    }

    // 3) 오디오/타임라인 립싱크 타깃 계산
    if (this.audioEl) {
      if (!this.audioEl.paused && !this.audioEl.ended && isFinite(this.audioEl.duration) && this.audioEl.duration > 0) {
        const progress = this.audioEl.currentTime / this.audioEl.duration;
        this.viseme = this._pickVisemeAtProgress(progress);
      } else if (this.audioEl.ended) {
        this.viseme = "X";
        this.audioEl = null;
        this.activeVisemes = [];
      } else {
        this.viseme = "X";
      }
    } else if (this.activeVisemes.length > 0 && this.timelineDurationMs > 0) {
      const progress = (now - this.timelineStart) / this.timelineDurationMs;
      if (progress >= 1) {
        this.viseme = "X";
        this.activeVisemes = [];
      } else {
        this.viseme = this._pickVisemeAtProgress(progress);
      }
    } else {
      this.viseme = "X";
    }

    // 4) 모음 a/i/u/e/o + closed/half/open 지수 보간
    const vt = this._visemeTargets(this.viseme);
    const targetOpen = this.testOverrides.mouthOpen !== null
      ? Math.max(0, Math.min(1, Number(this.testOverrides.mouthOpen)))
      : vt.open;
    const mouthLerp = 1 - Math.exp(-22 * dt);
    this.mouthOpenValue += (targetOpen - this.mouthOpenValue) * mouthLerp;
    this.mouthWidthValue += (vt.width - this.mouthWidthValue) * mouthLerp;
    this.mouthRoundValue += (vt.round - this.mouthRoundValue) * mouthLerp;
    this.mouthFrameState = this.mouthOpenValue < 0.18 ? "closed" : (this.mouthOpenValue < 0.62 ? "half" : "open");
  }

  _loop(now) {
    const dt = Math.min(0.05, (now - this.lastTime) / 1000);
    this.lastTime = now;
    this._update(dt, now);
    this._render();
    requestAnimationFrame(this._loop);
  }

  _drawBackground(ctx, W, H) {
    ctx.clearRect(0, 0, W, H);
    if (this.backgroundMode === "chroma_green") {
      ctx.fillStyle = "#00ff00";
      ctx.fillRect(0, 0, W, H);
    } else if (this.backgroundMode === "chroma_blue") {
      ctx.fillStyle = "#0047ff";
      ctx.fillRect(0, 0, W, H);
    }
  }

  _computeSquash() {
    if (this.squashTimer <= 0) return { sx: 1.0, sy: 1.0 };
    const p = 1.0 - (this.squashTimer / 0.24);
    const wave = Math.sin(p * Math.PI * 2) * (1 - p) * 0.032;
    return { sx: 1.0 - wave, sy: 1.0 + wave };
  }

  _render() {
    const ctx = this.ctx;
    const W = this.canvas.width;
    const H = this.canvas.height;
    this._drawBackground(ctx, W, H);
    if (this.partsStatus.has_cut_pack && this._imgReady(this.cutImages.head_base)) {
      this._renderCutParts(ctx, W, H);
    } else {
      this._renderVectorFallback(ctx, W, H);
    }
  }

  _renderLayoutParts(ctx, W, H, lay) {
    const r = this.rigging;
    const headDeg = this.testOverrides.headTilt !== null ? Number(this.testOverrides.headTilt) : (r.headTilt ?? 0);
    const yawDeg = (this.testOverrides.headTurn !== null && this.testOverrides.headTurn !== undefined)
      ? Number(this.testOverrides.headTurn) : Number(r.headTurn ?? 0);
    const breath = Math.sin(this.elapsed * 2.1) * 5 * (r.breathAmount ?? 1);
    const cv = lay.canvas || {};
    const unit = (Number(cv.w) > 0 ? Number(cv.w) : 1024) / 540; // 옛 540px 뷰 기준 수치를 캔버스 좌표로 환산
    const sway = Math.sin(this.elapsed * 1.4) * 4 * (r.hairSway ?? 1) * unit;
    const tilt = (headDeg * Math.PI) / 180 + Math.sin(this.elapsed * 0.9) * 0.015;
    const lookX = ((r.eyeMoveX ?? 0) * 8 + this.pointerX * 3.5) * unit;
    const lookY = ((r.eyeMoveY ?? 0) * 5 + this.pointerY * 2.0) * unit;
    const { sx, sy } = this._computeSquash();
    const fade = AvatarRenderer.easeOutCubic(this.emotionBlend);
    const frame = AvatarRenderer.resolveLayoutFrame(r, {
      emotion: this.emotion, eyeFrameState: this.eyeFrameState, eyeOpenValue: this.eyeOpenValue,
      mouthFrameState: this.mouthFrameState, mouthOpenValue: this.mouthOpenValue, viseme: this.viseme,
      fade, sway, lookX, lookY, headTurn: yawDeg,
    });
    if (!frame) return;
    const cw = frame.canvas.w, ch = frame.canvas.h;
    const baseScale = Math.min(W / cw, H / ch) * frame.fit.scale;
    ctx.save();
    ctx.translate(W / 2, H * 0.56 + breath);
    ctx.scale(sx, sy);
    ctx.scale(baseScale, baseScale);
    ctx.translate(-(cw / 2 + frame.fit.offset_x), -(ch / 2 + frame.fit.offset_y));
    ctx.translate(frame.pivot.x, frame.pivot.y);
    ctx.rotate(tilt * 0.5);
    ctx.translate(-frame.pivot.x, -frame.pivot.y);
    const eyeMul = r.eyeSize ?? 1;
    const mouthMul = r.mouthSize ?? 1;
    for (const d of frame.draw) {
      const img = this.cutImages[d.slot];
      if (!this._imgReady(img)) continue;
      let mul = 1;
      if (d.slot === "iris" || d.slot.startsWith("eyes_")) mul = eyeMul;
      else if (d.slot.startsWith("mouth_")) mul = mouthMul;
      const drawSx = Number.isFinite(Number(d.sx)) ? Number(d.sx) : 1.0;
      const w = d.w * mul * drawSx;
      const h = d.h * d.sy * mul;
      const cx = d.x + d.w / 2 + d.dx;
      const cy = d.y + d.h / 2 + d.dy;
      const alpha = d.alpha * d.opacity;
      if (d.split) {
        // v3.2.0: 눈 한 쌍을 반쪽씩 따로 그린다(먼 쪽 눈 축소). 반쪽 경계는 PNG 가로 정중앙.
        const sw = img.naturalWidth / 2;
        const sh = img.naturalHeight;
        const halfW = w / 2;
        const parts = [["left", 0, -1], ["right", 1, 1]];
        for (const [side, idx, sign] of parts) {
          const sp = d.split[side] || {};
          const s = Number.isFinite(Number(sp.sx)) ? Number(sp.sx) : 1.0;
          const tw = halfW * s;
          const hcx = cx + sign * (halfW / 2);
          ctx.save();
          if (alpha < 0.999) ctx.globalAlpha *= alpha;
          ctx.drawImage(img, idx * sw, 0, sw, sh, hcx - tw / 2, cy - h / 2, tw, h);
          ctx.restore();
        }
        continue;
      }
      if (alpha < 0.999) {
        ctx.save();
        ctx.globalAlpha *= alpha;
        ctx.drawImage(img, cx - w / 2, cy - h / 2, w, h);
        ctx.restore();
      } else {
        ctx.drawImage(img, cx - w / 2, cy - h / 2, w, h);
      }
    }
    ctx.restore();
  }

  _renderCutParts(ctx, W, H) {
    const r = this.rigging;
    if (r.layout && Array.isArray(r.layout.layers) && r.layout.layers.length > 0) {
      this._renderLayoutParts(ctx, W, H, r.layout);
      return;
    }
    const headDeg = this.testOverrides.headTilt !== null ? Number(this.testOverrides.headTilt) : (r.headTilt ?? 0);
    const breath = Math.sin(this.elapsed * 2.1) * 5 * (r.breathAmount ?? 1);
    const sway = Math.sin(this.elapsed * 1.4) * 4 * (r.hairSway ?? 1);
    const tilt = (headDeg * Math.PI) / 180 + Math.sin(this.elapsed * 0.9) * 0.015;
    const lookX = ((r.eyeMoveX ?? 0) * 8) + this.pointerX * 3.5;
    const lookY = ((r.eyeMoveY ?? 0) * 5) + this.pointerY * 2.0;
    const { sx, sy } = this._computeSquash();
    const fade = AvatarRenderer.easeOutCubic(this.emotionBlend);

    ctx.save();
    ctx.translate(W / 2, H * 0.56 + breath);
    ctx.scale(sx, sy);
    ctx.rotate(tilt * 0.5);

    this._drawCentered(this.cutImages.hair_back, sway * 0.5, -18, 345);
    this._drawCentered(this.cutImages.head_base, 0, 26, 365);

    if (this.emotion === "shy") this._drawCentered(this.cutImages.blush_shy, 0, -28, 178, 1.0, fade);
    else if (this.emotion === "happy" || this.emotion === "singing") this._drawCentered(this.cutImages.blush, 0, -28, 170, 1.0, fade);

    // 눈: open / half / closed 부드러운 보간 스케일 및 프레임 전환
    const eyeY = -58;
    const eyeW = 195 * (r.eyeSize ?? 1);
    const openScale = Math.max(0.14, this.eyeOpenValue);
    if (this.emotion === "singing" || (this.emotion === "happy" && this.eyeFrameState === "closed")) {
      this._drawCentered(this.cutImages.eyes_smile, 0, eyeY, eyeW * 0.92);
    } else if (this.eyeFrameState === "closed") {
      this._drawCentered(this.cutImages.eyes_closed, 0, eyeY + 4, eyeW * 0.95);
    } else if (this.emotion === "surprised") {
      this._drawCentered(this.cutImages.eyes_wide, 0, eyeY, eyeW, openScale);
      this._drawCentered(this.cutImages.iris, lookX, eyeY + 2 + lookY, eyeW * 0.72, openScale);
    } else {
      this._drawCentered(this.cutImages.eyes_open, 0, eyeY, eyeW, openScale);
      this._drawCentered(this.cutImages.iris, lookX, eyeY + 2 + lookY, eyeW * 0.73, openScale);
    }

    let browImg = this.cutImages.brow_neutral;
    if (this.emotion === "angry") browImg = this.cutImages.brow_angry;
    else if (this.emotion === "sad") browImg = this.cutImages.brow_sad;
    else if (this.emotion === "shy") browImg = this.cutImages.brow_calm;
    this._drawCentered(browImg, 0, -104, 155);

    this._drawCentered(this.cutImages.nose, 0, -28, 22);

    // 입: closed / half / open + 모음 보간 스케일
    const mouthW = 54 * (r.mouthSize ?? 1) * (0.85 + 0.15 * this.mouthWidthValue);
    const mouthScaleY = 0.72 + 0.35 * this.mouthOpenValue;
    let mouthSlot = "mouth_X";
    if (this.mouthFrameState !== "closed") {
      mouthSlot = this.viseme !== "X" ? `mouth_${this.viseme}` : (this.mouthFrameState === "open" ? "mouth_A" : "mouth_E");
    } else if (this.emotion === "happy") mouthSlot = "mouth_happy";
    else if (this.emotion === "surprised") mouthSlot = "mouth_surprised";
    else if (this.emotion === "sad") mouthSlot = "mouth_sad";
    else if (this.emotion === "angry") mouthSlot = "mouth_angry";
    else if (this.emotion === "singing") mouthSlot = "mouth_O";
    this._drawCentered(this.cutImages[mouthSlot] || this.cutImages.mouth_X, 0, 12, mouthW, mouthScaleY);

    this._drawCentered(this.cutImages.hair_side_L, -112 + sway * 0.3, -18, 128);
    this._drawCentered(this.cutImages.hair_side_R, 112 + sway * 0.3, -18, 128);
    this._drawCentered(this.cutImages.hair_front, sway * 0.15, -104, 210);
    this._drawCentered(this.cutImages.hair_top, sway * 0.1, -172, 235);
    this._drawCentered(this.cutImages.hair_ornament, 108 + sway * 0.35, -106, 72);

    if (this.emotion === "happy" || this.emotion === "singing") this._drawCentered(this.cutImages.sparkle, 126, -150, 44, 1.0, fade);
    else if (this.emotion === "sad") this._drawCentered(this.cutImages.tear, 72, -26, 26, 1.0, fade);
    else if (this.emotion === "angry") this._drawCentered(this.cutImages.anger_mark, 112, -145, 48, 1.0, fade);

    ctx.restore();
  }

  _blushAlphaForEmotion(em) {
    if (em === "shy") return 0.56;
    if (em === "happy" || em === "singing") return 0.32;
    return 0.16;
  }

  _renderVectorFallback(ctx, W, H) {
    const r = this.rigging;
    const headDeg = this.testOverrides.headTilt !== null ? Number(this.testOverrides.headTilt) : (r.headTilt ?? 0);
    const breath = Math.sin(this.elapsed * 2.1) * 6 * (r.breathAmount ?? 1);
    const sway = Math.sin(this.elapsed * 1.4) * 5 * (r.hairSway ?? 1);
    const tilt = (headDeg * Math.PI) / 180 + Math.sin(this.elapsed * 0.9) * 0.018;
    const eyeScaleY = Math.max(0.06, (r.eyeSize ?? 1) * this.eyeOpenValue);
    const lookX = ((r.eyeMoveX ?? 0) * 10) + this.pointerX * 4;
    const lookY = ((r.eyeMoveY ?? 0) * 6) + this.pointerY * 2.5;
    const { sx, sy } = this._computeSquash();
    const fade = AvatarRenderer.easeOutCubic(this.emotionBlend);

    ctx.save();
    ctx.translate(W / 2, H * 0.56 + breath);
    ctx.scale(sx, sy);
    ctx.rotate(tilt * 0.35);

    ctx.fillStyle = r.hairColor;
    ctx.beginPath();
    ctx.moveTo(-132, -175); ctx.quadraticCurveTo(-170, 0, -138 + sway, 130);
    ctx.quadraticCurveTo(0, 175, 138 + sway, 130); ctx.quadraticCurveTo(170, 0, 132, -175);
    ctx.quadraticCurveTo(0, -280, -132, -175); ctx.fill();

    ctx.fillStyle = r.skinColor; ctx.fillRect(-24, 20, 48, 66);
    ctx.fillStyle = r.outfitColor;
    ctx.beginPath(); ctx.moveTo(-125, 250); ctx.quadraticCurveTo(-120, 95, -40, 72);
    ctx.lineTo(40, 72); ctx.quadraticCurveTo(120, 95, 125, 250); ctx.closePath(); ctx.fill();
    ctx.strokeStyle = "#cbd5e1"; ctx.lineWidth = 6;
    ctx.beginPath(); ctx.moveTo(-42, 72); ctx.lineTo(0, 135); ctx.lineTo(42, 72); ctx.stroke();
    ctx.fillStyle = r.accentColor; ctx.beginPath(); ctx.arc(22, 130, 12, 0, Math.PI * 2); ctx.fill();
    ctx.fillRect(16, 136, 12, 56);

    ctx.save(); ctx.rotate(tilt * 0.65);
    ctx.fillStyle = r.skinColor;
    ctx.beginPath(); ctx.moveTo(-102, -132); ctx.quadraticCurveTo(-110, -20, -80, 32);
    ctx.quadraticCurveTo(0, 84, 80, 32); ctx.quadraticCurveTo(110, -20, 102, -132);
    ctx.quadraticCurveTo(0, -205, -102, -132); ctx.fill();

    // 표정 전환 크로스페이드 볼터치
    const prevA = this._blushAlphaForEmotion(this.prevEmotion);
    const curA = this._blushAlphaForEmotion(this.emotion);
    const blushA = prevA + (curA - prevA) * fade;
    ctx.fillStyle = `rgba(244, 114, 182, ${blushA.toFixed(3)})`;
    ctx.beginPath(); ctx.ellipse(-58, -6, 20, 10, 0, 0, Math.PI * 2); ctx.ellipse(58, -6, 20, 10, 0, 0, Math.PI * 2); ctx.fill();

    // 눈: open / half / closed 부드러운 보간
    [-44, 44].forEach((ex) => {
      ctx.save(); ctx.translate(ex, -40);
      if (this.eyeFrameState === "closed") {
        ctx.strokeStyle = "#334155"; ctx.lineWidth = 3.5; ctx.lineCap = "round";
        ctx.beginPath(); ctx.moveTo(-20, 2); ctx.quadraticCurveTo(0, 9, 20, 2); ctx.stroke();
      } else {
        ctx.scale(1, eyeScaleY);
        ctx.fillStyle = "#ffffff"; ctx.beginPath(); ctx.ellipse(0, 0, 23, 25, 0, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = r.eyeColor; ctx.beginPath(); ctx.ellipse(lookX * 0.45, lookY * 0.45 + 1, 14, 18, 0, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = "#16192b"; ctx.beginPath(); ctx.ellipse(lookX * 0.55, lookY * 0.55 + 2, 7, 9, 0, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = "#ffffff"; ctx.beginPath(); ctx.arc(lookX * 0.3 - 5, lookY * 0.3 - 6, 4.2, 0, Math.PI * 2); ctx.fill();
      }
      ctx.restore();
    });

    // 눈썹 표정 보간
    ctx.strokeStyle = "#64748b"; ctx.lineWidth = 3.2; ctx.lineCap = "round";
    const browSlope = this.emotion === "angry" ? 8 : (this.emotion === "sad" ? -7 : 0);
    [-44, 44].forEach((ex, idx) => {
      const dir = idx === 0 ? 1 : -1;
      ctx.beginPath();
      ctx.moveTo(ex - 16, -72 - browSlope * dir * 0.5);
      ctx.quadraticCurveTo(ex, -77, ex + 16, -72 + browSlope * dir * 0.5);
      ctx.stroke();
    });

    // 입: closed / half / open + 모음 a/i/u/e/o 연속 보간
    ctx.save(); ctx.translate(0, 18); ctx.scale(r.mouthSize ?? 1, r.mouthSize ?? 1);
    if (this.mouthOpenValue < 0.12) {
      ctx.strokeStyle = "#b85d6f"; ctx.lineWidth = 3; ctx.lineCap = "round"; ctx.beginPath();
      if (this.emotion === "happy" || this.emotion === "singing") ctx.arc(0, -6, 14, 0.2, Math.PI - 0.2);
      else if (this.emotion === "sad" || this.emotion === "angry") ctx.arc(0, 10, 11, Math.PI + 0.3, -0.3);
      else { ctx.moveTo(-11, 0); ctx.quadraticCurveTo(0, 5, 11, 0); }
      ctx.stroke();
    } else {
      const rx = 8 + 10 * this.mouthWidthValue * (1 - 0.35 * this.mouthRoundValue);
      const ry = 3 + 14 * this.mouthOpenValue;
      ctx.fillStyle = "#8f2d47";
      ctx.beginPath(); ctx.ellipse(0, 2, rx, ry, 0, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#f472b6";
      ctx.beginPath(); ctx.ellipse(0, 2 + ry * 0.35, rx * 0.62, ry * 0.35, 0, 0, Math.PI * 2); ctx.fill();
    }
    ctx.restore();

    ctx.fillStyle = r.hairColor;
    ctx.beginPath(); ctx.moveTo(-120, -88); ctx.quadraticCurveTo(-128, -210, 0, -225);
    ctx.quadraticCurveTo(128, -210, 120, -88); ctx.quadraticCurveTo(92, -120, 74, -68);
    ctx.quadraticCurveTo(44, -110, 22, -72); ctx.quadraticCurveTo(0, -122, -22, -72);
    ctx.quadraticCurveTo(-48, -115, -74, -68); ctx.quadraticCurveTo(-92, -120, -120, -88); ctx.fill();

    ctx.restore();
    ctx.restore();
  }
};
