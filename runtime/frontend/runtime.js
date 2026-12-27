/* AI-Agent-Runtime v3.0.2 — 실행기 매니저 UI (프리셋 카드 · 전환/동시 실행 · 자원 확인 · 대화 테스트 · OBS 미리보기 · 시작 자동 업데이트) */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const state = {
    status: null,
    selected: new Set(),
    chatPreset: "",
    previewPreset: "",
    pending: null,
    busy: false,
    autostart: null,
    updateStatus: null,
  };

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    if (!res.ok) {
      const msg = (data && (data.message || data.detail)) || `HTTP ${res.status}`;
      const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
      err.status = res.status; err.code = data && data.code; err.data = data;
      throw err;
    }
    return data;
  }
  const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  const put = (url, body) => api(url, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

  function showBanner(msg, ms = 6000) {
    const el = $("banner");
    el.textContent = msg || "";
    el.style.display = msg ? "block" : "none";
    if (ms > 0 && msg) setTimeout(() => { if (el.textContent === msg) el.style.display = "none"; }, ms);
  }
  function copyText(t) {
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(t).then(() => showBanner(`복사됨: ${t}`, 3000)).catch(() => showBanner(t, 5000));
    else showBanner(t, 5000);
  }
  function fmtGb(mb) { return mb == null ? "-" : `${(mb / 1024).toFixed(1)} GB`; }

  /* ---------------- v3.0.1: 시작 자동 업데이트 / 수동 업데이트 ---------------- */
  const UPDATER_TERMINAL = new Set(["up_to_date", "available", "applied", "error", "disabled"]);
  function renderUpdateBar(st) {
    const bar = $("updateBar");
    const txt = $("updateBarText");
    const applyBtn = $("updateBarApplyBtn");
    if (!bar || !txt || !applyBtn) return;
    if (!st) { bar.style.display = "none"; return; }
    const state = st.state || "";
    const msg = st.message || "";
    if (!msg) { bar.style.display = "none"; return; }
    if (state === "checking" || state === "applying") {
      txt.textContent = msg; applyBtn.style.display = "none"; bar.style.display = "flex"; return;
    }
    if (state === "available") {
      txt.textContent = msg;
      // auto_apply=false(수동 모드) 또는 이전 자동 실패로 건너뛴 경우에만 수동 버튼을 노출한다.
      const showBtn = !st.auto_apply || !!st.suppressed;
      applyBtn.style.display = showBtn ? "inline-block" : "none";
      bar.style.display = "flex"; return;
    }
    if (state === "error") {
      txt.textContent = msg;
      applyBtn.style.display = st.has_update ? "inline-block" : "none";
      bar.style.display = "flex"; return;
    }
    if (state === "applied") {
      txt.textContent = msg;
      applyBtn.style.display = "none";
      bar.style.display = "flex"; return;
    }
    if (state === "up_to_date" && msg.indexOf("자동 업데이트되었습니다") >= 0) {
      txt.textContent = msg; applyBtn.style.display = "none"; bar.style.display = "flex"; return;
    }
    bar.style.display = "none";
  }
  async function refreshUpdaterStatus() {
    try {
      const st = await api("/api/updater/status");
      state.updateStatus = st;
      renderUpdateBar(st);
      if ($("applyUpdateBtn")) $("applyUpdateBtn").style.display = (st && st.has_update && (st.state === "available" || st.state === "error")) ? "inline-block" : "none";
      return st;
    } catch { return null; }
  }
  async function watchUpdater() {
    // 시작 자동 확인은 서버(startup 훅)가 수행한다. 결과가 정해질 때까지 짧게 상태를 읽어 배너에 반영한다.
    for (let i = 0; i < 45; i++) {
      const st = await refreshUpdaterStatus();
      if (st && UPDATER_TERMINAL.has(st.state)) break;
      await new Promise((r) => setTimeout(r, 1000));
    }
  }
  async function applyUpdate() {
    const msg = "업데이트 다운로드·SHA-256 검증·적용 중...";
    if ($("updateBarText")) $("updateBarText").textContent = msg;
    if ($("updateBar")) $("updateBar").style.display = "flex";
    if ($("updateNote")) $("updateNote").textContent = msg;
    if ($("updateBarApplyBtn")) $("updateBarApplyBtn").disabled = true;
    if ($("applyUpdateBtn")) $("applyUpdateBtn").disabled = true;
    try {
      const res = await post("/api/updater/apply", {});
      const done = res.message || "업데이트를 적용했습니다.";
      if ($("updateNote")) $("updateNote").textContent = done;
      if ($("updateBarText")) $("updateBarText").textContent = done;
      if ($("updateBarApplyBtn")) $("updateBarApplyBtn").style.display = "none";
      await refreshUpdaterStatus();
    } catch (e) {
      const fail = `업데이트 실패: ${e.message}`;
      if ($("updateNote")) $("updateNote").textContent = fail;
      if ($("updateBarText")) $("updateBarText").textContent = fail;
      if ($("updateBar")) $("updateBar").style.display = "flex";
    } finally {
      if ($("updateBarApplyBtn")) $("updateBarApplyBtn").disabled = false;
      if ($("applyUpdateBtn")) $("applyUpdateBtn").disabled = false;
    }
  }

  /* ---------------- 렌더 ---------------- */
  function renderResourceBar(st) {
    const res = st.resources || {};
    const ev = st.evaluation || {};
    $("presetsDirLabel").textContent = st.presets_dir || "-";
    const ram = $("statRam");
    ram.querySelector("b").textContent = res.available_ram_mb != null ? `여유 ${fmtGb(res.available_ram_mb)}` : "확인 불가";
    ram.querySelector("small").textContent = res.total_ram_mb ? `전체 ${fmtGb(res.total_ram_mb)} · 실행 중 예상 ${ev.estimated_total_ram_mb ?? 0}MB` : "RAM 측정 불가";
    const vr = $("statVram");
    if (res.vram_detected) {
      vr.querySelector("b").textContent = `여유 ${res.vram_free_mb != null ? fmtGb(res.vram_free_mb) : "-"}`;
      vr.querySelector("small").textContent = `전체 ${fmtGb(res.vram_total_mb)}`;
    } else {
      vr.querySelector("b").textContent = "감지 안 됨";
      vr.querySelector("small").textContent = "NVIDIA GPU 없음/드라이버 없음";
    }
    const run = $("statRunning");
    run.querySelector("b").textContent = `${(st.running || []).length}개`;
    run.querySelector("small").textContent = (st.running || []).map((r) => r.preset_id).join(", ") || "대기 중";
    const sh = st.shared_servers || {};
    const shared = $("statShared");
    shared.querySelector("b").textContent = `${sh.ollama_reachable ? "Ollama ●" : "Ollama ○"} · ${sh.gpt_sovits_reachable ? "SoVITS ●" : "SoVITS ○"}`;
    shared.querySelector("small").textContent = `공유 1개 (${sh.ollama_url || ""} / ${sh.gpt_sovits_url || ""})`;
    const wakeId = st.wake_active || "";
    $("statWake").querySelector("b").textContent = wakeId || "없음";
    $("statWake").querySelector("small").textContent = "동시 실행 중 호출어는 기본 1개만 활성";
    const lv = $("levelDot");
    const level = ev.level || "ok";
    lv.className = `rt-level ${level}`;
    lv.textContent = level === "danger" ? "자원 위험" : level === "caution" ? "자원 주의" : "여유 충분";
    lv.title = (ev.warnings || []).join(" / ") || "현재 자원 여유가 충분합니다.";
    $("stopAllBtn").disabled = !(st.running || []).length;
  }

  function renderCards(st) {
    const grid = $("cardsGrid");
    const cards = st.presets || [];
    const okIds = new Set(cards.filter((c) => c.status === "ok").map((c) => c.id));
    Array.from(state.selected).forEach((id) => { if (!okIds.has(id)) state.selected.delete(id); });
    $("emptyHint").style.display = cards.length ? "none" : "block";
    grid.innerHTML = cards.map((c) => {
      const running = !!c.running;
      const corrupt = c.status !== "ok";
      const engine = (c.engine || {}).renderer || (corrupt ? "-" : "parts2d");
      const tags = (c.tags || []).map((t) => `<span class="badge">${esc(t)}</span>`).join("");
      const wakeBadge = c.wake_active ? `<span class="badge ok">🔑 호출어 활성</span>` : "";
      const runBadge = running ? `<span class="badge ok">● 실행 중 :${esc(c.port)}</span>` : "";
      let actions = "";
      if (corrupt) {
        actions = `<div class="rt-card-meta" style="color:var(--danger)">손상됨(${esc(c.error_code || "")}): ${esc(c.error || "")}</div>`;
      } else if (running) {
        actions = `
          <button type="button" class="btn small danger" data-act="stop" data-id="${esc(c.id)}">⏹ 중지</button>
          <button type="button" class="btn small primary" data-act="chat" data-id="${esc(c.id)}">🎤 대화</button>
          <button type="button" class="btn small" data-act="preview" data-id="${esc(c.id)}">👁 OBS</button>
          <button type="button" class="btn small" data-act="copyobs" data-id="${esc(c.id)}">OBS 주소 복사</button>
          ${c.wake_active
            ? `<button type="button" class="btn small" data-act="wake-off" data-id="${esc(c.id)}">호출어 해제</button>`
            : `<button type="button" class="btn small" data-act="wake" data-id="${esc(c.id)}">🔑 호출어로 지정</button>`}`;
      } else {
        const anyRunning = (st.running || []).length > 0;
        actions = anyRunning
          ? `<button type="button" class="btn small primary" data-act="switch" data-id="${esc(c.id)}">⇄ 이 프리셋으로 전환</button>
             <button type="button" class="btn small" data-act="start" data-id="${esc(c.id)}">＋ 동시 실행</button>`
          : `<button type="button" class="btn small primary" data-act="start" data-id="${esc(c.id)}">▶ 실행</button>`;
      }
      const meta = running
        ? `OBS: ${esc(c.obs_url)} · pid ${esc(c.pid)} · 예상 RAM ${c.estimated_ram_mb}MB`
        : corrupt ? "" : `예상 RAM ${c.estimated_ram_mb}MB · 호출어: ${esc((c.wake_phrases || []).join(", ") || "-")}${c.last_used_at ? " · 최근 실행 " + new Date(c.last_used_at).toLocaleString("ko-KR") : ""}`;
      return `<article class="rt-card ${running ? "running" : ""} ${corrupt ? "corrupt" : ""}" data-id="${esc(c.id)}">
        <div class="rt-card-head">
          <input type="checkbox" data-sel="${esc(c.id)}" ${state.selected.has(c.id) ? "checked" : ""} ${corrupt ? "disabled" : ""} title="동시 실행 선택" />
          <div style="min-width:0;flex:1;">
            <div class="rt-card-title">${esc(c.name)} <small class="rt-muted">(${esc(c.id)})</small></div>
            <div class="rt-card-sub">엔진 ${esc(engine)} · v${esc(c.version || "-")}</div>
            <div class="rt-tags">${runBadge}${wakeBadge}${tags}</div>
          </div>
        </div>
        <div class="rt-tags">${c.description ? `<span class="rt-muted">${esc(c.description)}</span>` : ""}</div>
        <div class="rt-card-actions">${actions}</div>
        <div class="rt-card-meta">${meta}</div>
      </article>`;
    }).join("");

    grid.querySelectorAll("[data-sel]").forEach((cb) => {
      cb.onchange = () => {
        const id = cb.dataset.sel;
        if (cb.checked) state.selected.add(id); else state.selected.delete(id);
        updateSelectedUi();
      };
    });
    grid.querySelectorAll("[data-act]").forEach((btn) => {
      btn.onclick = () => onCardAction(btn.dataset.act, btn.dataset.id);
    });
    updateSelectedUi();
  }
  function updateSelectedUi() {
    $("selectedCount").textContent = `선택 ${state.selected.size}개`;
    $("startSelectedBtn").disabled = state.selected.size < 1 || state.busy;
  }

  function renderRunning(st) {
    const list = $("runningList");
    const running = st.running || [];
    if (!running.length) { list.innerHTML = `<div class="rt-muted">실행 중인 워커가 없습니다.</div>`; return; }
    list.innerHTML = running.map((r) => `<div class="rt-worker-row">
      <span class="dot"></span><b>${esc(r.name || r.preset_id)}</b>
      <span class="badge">포트 ${esc(r.port)}</span>
      ${r.wake_active ? `<span class="badge ok">🔑 호출어 활성</span>` : ""}
      <code>${esc(r.obs_url)}</code>
      <span class="rt-muted">pid ${esc(r.pid)} · 시작 ${r.started_at ? new Date(r.started_at).toLocaleTimeString("ko-KR") : "-"}</span>
      <span style="margin-left:auto;display:flex;gap:4px;flex-wrap:wrap;">
        <button type="button" class="btn small primary" data-wact="chat" data-id="${esc(r.preset_id)}">🎤 대화</button>
        <button type="button" class="btn small" data-wact="preview" data-id="${esc(r.preset_id)}">👁 OBS</button>
        <button type="button" class="btn small" data-wact="copyobs" data-id="${esc(r.preset_id)}">OBS 주소 복사</button>
        <button type="button" class="btn small danger" data-wact="stop" data-id="${esc(r.preset_id)}">⏹ 중지</button>
      </span></div>`).join("");
    list.querySelectorAll("[data-wact]").forEach((btn) => {
      btn.onclick = () => onCardAction(btn.dataset.wact, btn.dataset.id);
    });
  }

  async function refresh() {
    try {
      const st = await api("/api/cards?probe_shared=true");
      state.status = st;
      $("healthBadge").textContent = `v${st.version} 연결됨`;
      $("healthBadge").className = "badge ok";
      renderResourceBar(st); renderCards(st); renderRunning(st);
      if (state.chatPreset && !(st.running || []).some((r) => r.preset_id === state.chatPreset)) closeChat();
    } catch (e) {
      $("healthBadge").textContent = "연결 끊김";
      $("healthBadge").className = "badge err";
    }
  }

  /* ---------------- 동작 ---------------- */
  async function onCardAction(act, id) {
    if (state.busy) return;
    try {
      if (act === "start") return await startOne(id, null, false);
      if (act === "switch") return await switchTo(id, false);
      if (act === "stop") { await post("/api/workers/stop", { preset_id: id }); showBanner(`'${id}' 워커를 중지했습니다.`, 3000); await refresh(); return; }
      if (act === "wake") { await post("/api/workers/wake", { preset_id: id }); showBanner(`호출어 활성: '${id}' (다른 워커의 호출어는 자동 해제)`, 3500); await refresh(); return; }
      if (act === "wake-off") { await post("/api/workers/wake", { preset_id: "" }); showBanner("호출어 활성을 해제했습니다.", 3000); await refresh(); return; }
      if (act === "copyobs") {
        const r = ((state.status || {}).running || []).find((w) => w.preset_id === id);
        if (r) copyText(r.obs_url);
        return;
      }
      if (act === "preview") return openPreview(id);
      if (act === "chat") return openChat(id);
    } catch (e) {
      showBanner(`오류: ${e.message}`, 7000);
    }
  }

  function handleResourceError(e, action, ids) {
    if (e && e.code === "RESOURCE_WARNING" && e.data && e.data.details) {
      state.pending = { action, ids };
      showResourceModal(e.data.details, e.data.message);
      return true;
    }
    return false;
  }

  async function startOne(id, wakeActive, confirm) {
    state.busy = true; updateSelectedUi();
    try {
      const res = await post("/api/workers/start", { preset_id: id, wake_active: wakeActive, confirm });
      const w = res.worker || {};
      showBanner(`✓ '${w.name || id}' 실행 중 — 포트 ${w.port} · OBS ${w.obs_url}${(res.warnings || []).length ? "\n" + res.warnings.join("\n") : ""}`, 5000);
      await refresh();
    } catch (e) {
      if (!handleResourceError(e, "single", [id])) showBanner(`실행 실패: ${e.message}`, 8000);
    } finally { state.busy = false; updateSelectedUi(); }
  }
  async function switchTo(id, confirm) {
    state.busy = true; updateSelectedUi();
    try {
      const res = await post("/api/workers/switch", { preset_id: id, confirm });
      const w = res.worker || {};
      showBanner(`⇄ '${w.name || id}'(으)로 전환 실행했습니다 (포트 ${w.port}).`, 4500);
      await refresh();
    } catch (e) {
      if (!handleResourceError(e, "switch", [id])) showBanner(`전환 실행 실패: ${e.message}`, 8000);
    } finally { state.busy = false; updateSelectedUi(); }
  }
  async function startMany(ids, confirm) {
    state.busy = true; updateSelectedUi();
    try {
      const res = await post("/api/workers/start-many", { preset_ids: ids, confirm });
      const started = (res.started || []).map((s) => s.preset_id).join(", ");
      showBanner(res.ok ? `✓ 동시 실행 시작: ${started}${(res.warnings || []).length ? "\n" + res.warnings.join("\n") : ""}` : `일부 실패 — 시작: ${started} · 실패: ${(res.errors || []).map((x) => `${x.preset_id}(${x.message})`).join("; ")}`, 7000);
      state.selected.clear();
      await refresh();
    } catch (e) {
      if (!handleResourceError(e, "many", ids)) showBanner(`동시 실행 실패: ${e.message}`, 8000);
    } finally { state.busy = false; updateSelectedUi(); }
  }

  function showResourceModal(d, message) {
    $("resModalBody").innerHTML = `
      <p style="margin-top:0;">${esc(message || "자원 여유를 확인해 주세요.")}</p>
      <div class="rt-kv">
        <span>신호등</span><span>${d.level === "danger" ? "🔴 위험" : d.level === "caution" ? "🟡 주의" : "🟢 여유"}</span>
        <span>가용 RAM</span><span>${d.available_ram_mb != null ? fmtGb(d.available_ram_mb) : "확인 불가"}${d.total_ram_mb ? ` / 전체 ${fmtGb(d.total_ram_mb)}` : ""}</span>
        <span>추가 예상 RAM</span><span>${d.estimated_add_ram_mb ?? 0} MB</span>
        <span>실행 후 남는 RAM</span><span>${d.projected_free_ram_mb != null ? `약 ${d.projected_free_ram_mb} MB` : "-"}</span>
        <span>VRAM</span><span>${d.vram_detected ? `무료 ${d.vram_free_mb ?? "-"} MB / 추가 ${d.estimated_add_vram_mb ?? 0} MB → 남는 ${d.projected_free_vram_mb ?? "-"} MB` : "GPU 감지 안 됨"}</span>
        <span>워커 수</span><span>실행 중 ${d.running_count} → 시작 후 ${d.total_after}</span>
      </div>
      <ul class="rt-warn-list">${(d.warnings || []).map((w) => `<li>${esc(w)}</li>`).join("")}</ul>`;
    $("resourceModal").style.display = "flex";
  }
  function closeResourceModal() { $("resourceModal").style.display = "none"; state.pending = null; }

  /* ---------------- OBS 미리보기 · 대화 ---------------- */
  function openPreview(id) {
    const r = ((state.status || {}).running || []).find((w) => w.preset_id === id);
    if (!r) { showBanner("실행 중인 워커만 미리볼 수 있습니다.", 4000); return; }
    state.previewPreset = id;
    $("previewTitle").textContent = `OBS 미리보기 — ${r.name || id} (포트 ${r.port})`;
    $("previewUrl").textContent = r.obs_url;
    $("previewFrame").src = `${r.obs_url}?preset=${encodeURIComponent(id)}`;
    $("previewWrap").style.display = "block";
    $("previewWrap").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  function openChat(id) {
    state.chatPreset = id;
    const r = ((state.status || {}).running || []).find((w) => w.preset_id === id);
    $("chatTitle").textContent = `🎤 대화 테스트 — ${(r && r.name) || id}`;
    $("chatPanel").style.display = "flex";
    $("chatNotice").textContent = r ? `워커 포트 ${r.port} · 호출어 ${r.wake_active ? "활성" : "비활성"}` : "";
    $("chatInput").focus();
  }
  function closeChat() { state.chatPreset = ""; $("chatPanel").style.display = "none"; }
  function appendChat(role, text, meta = "") {
    const box = $("chatLog");
    const div = document.createElement("div");
    div.className = `rt-msg ${role}`;
    div.textContent = text;
    if (meta) { const m = document.createElement("span"); m.className = "meta"; m.textContent = meta; div.appendChild(m); }
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
  }
  async function sendChat() {
    const text = $("chatInput").value.trim();
    if (!text || !state.chatPreset) return;
    $("chatInput").value = "";
    appendChat("user", text);
    $("chatNotice").textContent = "응답 생성 중...";
    try {
      const res = await post(`/api/workers/${encodeURIComponent(state.chatPreset)}/chat`, { text });
      appendChat("bot", res.reply || res.text || "", `감정 ${res.emotion || "-"} · ${res.engine || "-"} · ${res.tts_provider || "-"} · ${res.latency_ms ?? "-"}ms${res.notice ? " · " + res.notice : ""}`);
      $("chatNotice").textContent = res.notice || "";
      const audio = $("chatAudio");
      if (res.audio_url_full) { audio.src = res.audio_url_full; audio.play().catch(() => {}); }
      else if (res.fallback_browser_tts && window.speechSynthesis) {
        const u = new SpeechSynthesisUtterance(res.reply || res.text || ""); u.lang = "ko-KR"; window.speechSynthesis.speak(u);
      }
    } catch (e) {
      appendChat("bot", `오류: ${e.message}`);
      $("chatNotice").textContent = "";
    }
  }

  /* ---------------- 설정 ---------------- */
  async function openSettings() {
    try {
      const [s, a, acfg] = await Promise.all([api("/api/settings"), api("/api/autostart"), api("/api/app-config")]);
      state.autostart = a;
      const upd = (acfg && acfg.updater) || {};
      if ($("updEnabled")) $("updEnabled").checked = upd.enabled !== false;
      if ($("updAutoApply")) $("updAutoApply").checked = upd.auto_apply !== false;
      if ($("updManifestUrl")) $("updManifestUrl").value = upd.manifest_url || "";
      state.updaterConfig = upd;
      $("settingsPresetsDir").value = s.presets_dir || "";
      $("settingsDirNote").textContent = `우선순위: ${s.presets_dir_source === "env" ? "환경변수 AI_VTUBER_PRESETS_DIR" : s.presets_dir_source === "settings" ? "설정 파일(settings.json)" : "기본값"}${a.supported ? "" : " · 현재 비-Windows 환경이라 자동 실행 레지스트리 등록은 건너뜁니다."}`;
      $("settingsOllama").value = (s.shared_servers || {}).ollama_url || "";
      $("settingsSovits").value = (s.shared_servers || {}).gpt_sovits_url || "";
      $("autoEnabled").checked = !!a.enabled;
      $("autoMinimized").checked = !!a.minimized;
      const sel = $("autoPresetId");
      const cards = ((state.status || {}).presets || []).filter((c) => c.status === "ok");
      sel.innerHTML = `<option value="">(선택 안 함 — 목록만 열기)</option>` + cards.map((c) => `<option value="${esc(c.id)}">${esc(c.name)} (${esc(c.id)})</option>`).join("");
      sel.value = a.preset_id || "";
      $("autostartNote").textContent = a.message || "";
      $("settingsModal").style.display = "flex";
    } catch (e) { showBanner(`설정을 불러오지 못했습니다: ${e.message}`, 6000); }
  }
  function closeSettings() { $("settingsModal").style.display = "none"; }

  function bindEvents() {
    $("refreshBtn").onclick = () => refresh();
    $("copyDirBtn").onclick = () => copyText((state.status || {}).presets_dir || "");
    $("settingsBtn").onclick = openSettings;
    $("settingsCloseBtn").onclick = closeSettings;
    $("startSelectedBtn").onclick = () => {
      const ids = Array.from(state.selected);
      if (ids.length === 1) startOne(ids[0], null, false);
      else if (ids.length > 1) startMany(ids, false);
    };
    $("stopAllBtn").onclick = async () => {
      if (!confirm("실행 중인 모든 워커를 중지할까요?")) return;
      try { const res = await post("/api/workers/stop-all"); showBanner(`모두 중지: ${(res.stopped || []).join(", ") || "실행 중 없음"}`, 3500); await refresh(); }
      catch (e) { showBanner(`중지 실패: ${e.message}`, 6000); }
    };
    $("seedBtn").onclick = async () => {
      try { const res = await post("/api/presets/seed"); showBanner(res.seeded ? `기본 아키 프리셋을 시드했습니다 (파츠 ${res.parts_pngs}장).` : "아키 프리셋이 이미 있습니다(덮어쓰지 않음).", 4000); await refresh(); }
      catch (e) { showBanner(`시드 실패: ${e.message}`, 7000); }
    };
    $("resModalCancel").onclick = closeResourceModal;
    $("resModalConfirm").onclick = () => {
      const p = state.pending; closeResourceModal();
      if (!p) return;
      if (p.action === "single") startOne(p.ids[0], null, true);
      else if (p.action === "switch") switchTo(p.ids[0], true);
      else if (p.action === "many") startMany(p.ids, true);
    };
    $("closePreviewBtn").onclick = () => { $("previewWrap").style.display = "none"; $("previewFrame").src = "about:blank"; state.previewPreset = ""; };
    $("closeChatBtn").onclick = closeChat;
    $("chatSendBtn").onclick = sendChat;
    $("chatInput").onkeydown = (e) => { if (e.key === "Enter") sendChat(); };

    $("savePresetsDirBtn").onclick = async () => {
      const path = $("settingsPresetsDir").value.trim();
      if (!path) return;
      try {
        const res = await put("/api/settings", { presets_dir: path });
        $("settingsDirNote").textContent = `변경됨: ${res.presets_dir} (${res.presets_dir_source})${res.note ? " · " + res.note : ""}`;
        showBanner("프리셋 폴더를 변경했습니다.", 3000);
        await refresh();
      } catch (e) { showBanner(`폴더 변경 실패: ${e.message}`, 7000); }
    };
    $("saveSharedBtn").onclick = async () => {
      try {
        await put("/api/settings", { shared_servers: { ollama_url: $("settingsOllama").value.trim(), gpt_sovits_url: $("settingsSovits").value.trim() } });
        showBanner("공유 서버 주소를 저장했습니다.", 3000);
        await refresh();
      } catch (e) { showBanner(`저장 실패: ${e.message}`, 7000); }
    };
    $("saveAutostartBtn").onclick = async () => {
      try {
        const res = await post("/api/autostart", { enabled: $("autoEnabled").checked, preset_id: $("autoPresetId").value, minimized: $("autoMinimized").checked });
        $("autostartNote").textContent = res.message || "저장됨";
        showBanner(res.message || "자동 실행 설정을 저장했습니다.", 4000);
      } catch (e) { showBanner(`자동 실행 저장 실패: ${e.message}`, 7000); }
    };
    $("checkUpdateBtn").onclick = async () => {
      $("updateNote").textContent = "확인 중...";
      try {
        const res = await api("/api/updater/check");
        $("updateNote").textContent = res.message || res.status;
        if (res.has_update && $("applyUpdateBtn")) $("applyUpdateBtn").style.display = "inline-block";
      }
      catch (e) { $("updateNote").textContent = `확인 실패: ${e.message}`; }
    };
    $("applyUpdateBtn").onclick = applyUpdate;
    $("updateBarApplyBtn").onclick = applyUpdate;
    $("updateBarCloseBtn").onclick = () => { $("updateBar").style.display = "none"; };
    $("saveUpdaterBtn").onclick = async () => {
      try {
        const res = await put("/api/app-config", { updater: {
          enabled: $("updEnabled").checked,
          auto_apply: $("updAutoApply").checked,
          manifest_url: $("updManifestUrl").value.trim(),
        } });
        const upd = (res && res.updater) || {};
        if ($("updEnabled")) $("updEnabled").checked = upd.enabled !== false;
        if ($("updAutoApply")) $("updAutoApply").checked = upd.auto_apply !== false;
        $("updateNote").textContent = upd.auto_apply === false
          ? "저장됨 — 새 버전이 있으면 배너·버튼으로 알려 드립니다(수동 적용)."
          : "저장됨 — 시작 시 새 버전을 자동으로 확인·적용합니다.";
        await refreshUpdaterStatus();
      } catch (e) { $("updateNote").textContent = `저장 실패: ${e.message}`; }
    };
    document.querySelectorAll(".rt-modal").forEach((m) => { m.onclick = (e) => { if (e.target === m) { if (m.id === "resourceModal") closeResourceModal(); else closeSettings(); } }; });
  }

  async function init() {
    bindEvents();
    await refresh();
    refreshUpdaterStatus();
    watchUpdater();
    setInterval(() => { if ($("resourceModal").style.display !== "flex") refresh(); }, 3000);
  }
  window.addEventListener("DOMContentLoaded", init);
})();
