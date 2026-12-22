/* 공용 2D 파츠 렌더러 v1.1 — 오디오 currentTime/duration 동기화 립싱크(Bug #6) + 아키 컷팅 파츠 자동 조립 */
window.AvatarRenderer = class AvatarRenderer {
  constructor(canvas, options = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.transparent = !!options.transparent;
    this.rigging = {
      eyeSize: 1.0, eyeMoveX: 0.0, eyeMoveY: 0.0, blinkRate: 3.8,
      mouthSize: 1.0, headTilt: 0.0, breathAmount: 1.0, hairSway: 1.0,
      hairColor: "#dfe4ee", hairHighlight: "#ffffff", eyeColor: "#2563eb",
      skinColor: "#ffeae0", outfitColor: "#f8fafc", accentColor: "#dc2626",
      cut_parts_mapping: {},
    };
    this.partsStatus = { has_cut_pack: false, files: {} };
    this.cutImages = {};
    this.emotion = "neutral";
    this.viseme = "X";
    // Audio-synced or duration-scaled viseme timeline
    this.activeVisemes = [];
    this.audioEl = null;
    this.timelineStart = 0;
    this.timelineDurationMs = 0;

    this.lastTime = performance.now();
    this.blinkPhase = 0;
    this.nextBlink = 2.6;
    this.elapsed = 0;
    this.pointerX = 0;
    this.pointerY = 0;

    window.addEventListener("mousemove", (e) => {
      this.pointerX = ((e.clientX / Math.max(window.innerWidth, 1)) - 0.5) * 2;
      this.pointerY = ((e.clientY / Math.max(window.innerHeight, 1)) - 0.5) * 2;
    });

    this._loop = this._loop.bind(this);
    requestAnimationFrame(this._loop);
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
    Object.entries(mapping).forEach(([slot, rel]) => {
      const url = files[rel];
      if (!url) return;
      if (!this.cutImages[slot] || !this.cutImages[slot].src.endsWith(url)) {
        const img = new Image();
        img.src = url;
        this.cutImages[slot] = img;
      }
    });
  }

  setEmotion(emotion) { this.emotion = emotion || "neutral"; }

  /** 오디오 요소 없이(또는 OBS에서 durationMs로) 재생 */
  playVisemes(visemes, durationMs = 0) {
    this.audioEl = null;
    this.activeVisemes = Array.isArray(visemes) ? visemes : [];
    const sumMs = this.activeVisemes.reduce((acc, v) => acc + (v.duration_ms || 150), 0);
    this.timelineDurationMs = durationMs > 0 ? durationMs : Math.max(200, sumMs);
    this.timelineStart = performance.now();
  }

  /** 실제 <audio> 요소의 currentTime / duration에 정확히 맞춰 입 싱크 */
  playVisemesWithAudio(visemes, audioEl) {
    this.activeVisemes = Array.isArray(visemes) ? visemes : [];
    this.audioEl = audioEl;
    this.timelineStart = performance.now();
    this.timelineDurationMs = 0;
  }

  _imgReady(img) { return !!(img && img.complete && img.naturalWidth > 0); }

  _drawCentered(img, cx, cy, targetW, scaleY = 1.0) {
    if (!this._imgReady(img)) return false;
    const ratio = img.naturalHeight / img.naturalWidth;
    const w = targetW;
    const h = targetW * ratio * scaleY;
    this.ctx.drawImage(img, cx - w / 2, cy - h / 2, w, h);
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

  _update(dt, now) {
    this.elapsed += dt;
    this.nextBlink -= dt;
    if (this.nextBlink <= 0) {
      this.blinkPhase = 0.18;
      const base = Math.max(1.5, Number(this.rigging.blinkRate || 3.8));
      this.nextBlink = base * (0.7 + Math.random() * 0.6);
    }
    if (this.blinkPhase > 0) this.blinkPhase = Math.max(0, this.blinkPhase - dt);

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
  }

  _loop(now) {
    const dt = Math.min(0.05, (now - this.lastTime) / 1000);
    this.lastTime = now;
    this._update(dt, now);
    this._render();
    requestAnimationFrame(this._loop);
  }

  _render() {
    const ctx = this.ctx;
    const W = this.canvas.width;
    const H = this.canvas.height;
    ctx.clearRect(0, 0, W, H);
    if (this.partsStatus.has_cut_pack && this._imgReady(this.cutImages.head_base)) {
      this._renderCutParts(ctx, W, H);
    } else {
      this._renderVectorFallback(ctx, W, H);
    }
  }

  _renderCutParts(ctx, W, H) {
    const r = this.rigging;
    const breath = Math.sin(this.elapsed * 2.1) * 5 * (r.breathAmount ?? 1);
    const sway = Math.sin(this.elapsed * 1.4) * 4 * (r.hairSway ?? 1);
    const tilt = ((r.headTilt ?? 0) * Math.PI) / 180 + Math.sin(this.elapsed * 0.9) * 0.015;
    const blinking = this.blinkPhase > 0.04;
    const lookX = ((r.eyeMoveX ?? 0) * 8) + this.pointerX * 3.5;
    const lookY = ((r.eyeMoveY ?? 0) * 5) + this.pointerY * 2.0;

    ctx.save();
    ctx.translate(W / 2, H * 0.56 + breath);
    ctx.rotate(tilt * 0.5);

    this._drawCentered(this.cutImages.hair_back, sway * 0.5, -18, 345);
    this._drawCentered(this.cutImages.head_base, 0, 26, 365);

    if (this.emotion === "shy") this._drawCentered(this.cutImages.blush_shy, 0, -28, 178);
    else if (this.emotion === "happy" || this.emotion === "singing") this._drawCentered(this.cutImages.blush, 0, -28, 170);

    const eyeY = -58;
    const eyeW = 195 * (r.eyeSize ?? 1);
    if (this.emotion === "singing" || (this.emotion === "happy" && blinking)) {
      this._drawCentered(this.cutImages.eyes_smile, 0, eyeY, eyeW * 0.92);
    } else if (blinking) {
      this._drawCentered(this.cutImages.eyes_closed, 0, eyeY + 4, eyeW * 0.95);
    } else if (this.emotion === "surprised") {
      this._drawCentered(this.cutImages.eyes_wide, 0, eyeY, eyeW);
      this._drawCentered(this.cutImages.iris, lookX, eyeY + 2 + lookY, eyeW * 0.72);
    } else {
      this._drawCentered(this.cutImages.eyes_open, 0, eyeY, eyeW);
      this._drawCentered(this.cutImages.iris, lookX, eyeY + 2 + lookY, eyeW * 0.73);
    }

    let browImg = this.cutImages.brow_neutral;
    if (this.emotion === "angry") browImg = this.cutImages.brow_angry;
    else if (this.emotion === "sad") browImg = this.cutImages.brow_sad;
    else if (this.emotion === "shy") browImg = this.cutImages.brow_calm;
    this._drawCentered(browImg, 0, -104, 155);

    this._drawCentered(this.cutImages.nose, 0, -28, 22);

    const mouthW = 54 * (r.mouthSize ?? 1);
    let mouthSlot = "mouth_X";
    if (this.viseme !== "X") mouthSlot = `mouth_${this.viseme}`;
    else if (this.emotion === "happy") mouthSlot = "mouth_happy";
    else if (this.emotion === "surprised") mouthSlot = "mouth_surprised";
    else if (this.emotion === "sad") mouthSlot = "mouth_sad";
    else if (this.emotion === "angry") mouthSlot = "mouth_angry";
    else if (this.emotion === "singing") mouthSlot = "mouth_O";
    this._drawCentered(this.cutImages[mouthSlot] || this.cutImages.mouth_X, 0, 12, mouthW);

    this._drawCentered(this.cutImages.hair_side_L, -112 + sway * 0.3, -18, 128);
    this._drawCentered(this.cutImages.hair_side_R, 112 + sway * 0.3, -18, 128);
    this._drawCentered(this.cutImages.hair_front, sway * 0.15, -104, 210);
    this._drawCentered(this.cutImages.hair_top, sway * 0.1, -172, 235);
    this._drawCentered(this.cutImages.hair_ornament, 108 + sway * 0.35, -106, 72);

    if (this.emotion === "happy" || this.emotion === "singing") this._drawCentered(this.cutImages.sparkle, 126, -150, 44);
    else if (this.emotion === "sad") this._drawCentered(this.cutImages.tear, 72, -26, 26);
    else if (this.emotion === "angry") this._drawCentered(this.cutImages.anger_mark, 112, -145, 48);

    ctx.restore();
  }

  _renderVectorFallback(ctx, W, H) {
    const r = this.rigging;
    const breath = Math.sin(this.elapsed * 2.1) * 6 * (r.breathAmount ?? 1);
    const sway = Math.sin(this.elapsed * 1.4) * 5 * (r.hairSway ?? 1);
    const tilt = ((r.headTilt ?? 0) * Math.PI) / 180 + Math.sin(this.elapsed * 0.9) * 0.018;
    const blinkAmount = this.blinkPhase > 0 ? Math.sin((this.blinkPhase / 0.18) * Math.PI) : 0;
    const eyeScaleY = Math.max(0.08, (r.eyeSize ?? 1) * (1 - blinkAmount * 0.92));
    const lookX = ((r.eyeMoveX ?? 0) * 10) + this.pointerX * 4;
    const lookY = ((r.eyeMoveY ?? 0) * 6) + this.pointerY * 2.5;

    ctx.save();
    ctx.translate(W / 2, H * 0.56 + breath);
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

    const blushA = this.emotion === "shy" ? 0.55 : (this.emotion === "happy" ? 0.3 : 0.16);
    ctx.fillStyle = `rgba(244, 114, 182, ${blushA})`;
    ctx.beginPath(); ctx.ellipse(-58, -6, 20, 10, 0, 0, Math.PI * 2); ctx.ellipse(58, -6, 20, 10, 0, 0, Math.PI * 2); ctx.fill();

    [-44, 44].forEach((ex) => {
      ctx.save(); ctx.translate(ex, -40); ctx.scale(1, eyeScaleY);
      ctx.fillStyle = "#ffffff"; ctx.beginPath(); ctx.ellipse(0, 0, 23, 25, 0, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = r.eyeColor; ctx.beginPath(); ctx.ellipse(lookX * 0.45, lookY * 0.45 + 1, 14, 18, 0, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#16192b"; ctx.beginPath(); ctx.ellipse(lookX * 0.55, lookY * 0.55 + 2, 7, 9, 0, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#ffffff"; ctx.beginPath(); ctx.arc(lookX * 0.3 - 5, lookY * 0.3 - 6, 4.2, 0, Math.PI * 2); ctx.fill();
      ctx.restore();
    });

    ctx.save(); ctx.translate(0, 18); ctx.scale(r.mouthSize ?? 1, r.mouthSize ?? 1);
    const v = this.viseme;
    if (v === "X") {
      ctx.strokeStyle = "#b85d6f"; ctx.lineWidth = 3; ctx.lineCap = "round"; ctx.beginPath();
      if (this.emotion === "happy") ctx.arc(0, -6, 14, 0.2, Math.PI - 0.2);
      else if (this.emotion === "sad" || this.emotion === "angry") ctx.arc(0, 10, 11, Math.PI + 0.3, -0.3);
      else { ctx.moveTo(-11, 0); ctx.quadraticCurveTo(0, 5, 11, 0); }
      ctx.stroke();
    } else {
      const dims = { A: [14, 16], I: [18, 6], U: [7, 9], E: [16, 10], O: [10, 14] }[v] || [12, 10];
      ctx.fillStyle = "#8f2d47"; ctx.beginPath(); ctx.ellipse(0, 2, dims[0], dims[1], 0, 0, Math.PI * 2); ctx.fill();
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
