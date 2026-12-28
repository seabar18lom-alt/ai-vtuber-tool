/* AI 버튜버 제작 툴 v2.2.0 — 홈 런처 · 생성 공간 팝업(외형/지능 스튜디오) · 실행 공간(헤드리스/버튜버) · 자동 실행 UI */
const state = {
  packId: "aki",
  pack: null,
  packs: [],
  presets: [],
  activePreset: null,
  editingPresetId: "",
  editingKnowledgeDocs: [],
  ws: null,
  runRenderer: null,
  studioRenderer: null,
  canvasEditor: null,
  textOnly: false,
  appConfig: null,
  pendingUpdate: null,
  pipelineStatus: null,
  rigJobId: "",
  rigPollTimer: null,
  isStudioPopup: false,
  currentView: "home",
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function flash(id, msg, durationMs = 4500) {
  const el = $(id);
  if (!el) return;
  el.textContent = msg;
  if (durationMs > 0) {
    setTimeout(() => { if (el.textContent === msg) el.textContent = ""; }, durationMs);
  }
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    let detail = res.statusText || `HTTP ${res.status}`;
    try {
      const j = await res.json();
      detail = j.detail || j.message || detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

function activeRenderers() {
  return [state.runRenderer, state.studioRenderer].filter(Boolean);
}

/* --- 뷰 전환 & 생성 공간 별도 팝업 창 오픈 --- */
function showView(viewName) {
  const allowed = new Set(["home", "run", "studio", "wizard", "settings"]);
  const target = allowed.has(viewName) ? viewName : "home";
  state.currentView = target;
  document.querySelectorAll(".view-shell").forEach((el) => {
    el.classList.toggle("active", el.id === `view-${target}`);
  });
  document.querySelectorAll("#mainTopNav .nav-pill").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === target);
  });
  if (target === "studio" && state.canvasEditor) {
    state.canvasEditor.loadFromServer().catch(() => {});
    loadStudioChecklist().catch(() => {});
  }
  if (target === "run") {
    loadPresets().catch(() => {});
  }
  if (target === "wizard" && state.setupWizard) {
    state.setupWizard.refresh().catch(() => {});
  }
  if (target === "settings") {
    loadAutostart().catch(() => {});
  }
}

function showStudioTab(tabName) {
  const target = tabName === "intelligence" ? "intelligence" : "appearance";
  document.querySelectorAll("#studioTabs .tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.studioTab === target);
  });
  document.querySelectorAll("#view-studio .tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `studioTab-${target}`);
  });
}

async function openCreationStudioPopup(tab = "appearance") {
  // 이미 생성 스튜디오 팝업 창이라면 현재 창에서 탭만 전환
  if (state.isStudioPopup) {
    showView("studio");
    showStudioTab(tab);
    return;
  }
  // 1) pywebview 멀티 윈도우 API 우선
  try {
    if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.open_studio_popup === "function") {
      const res = await window.pywebview.api.open_studio_popup(tab, state.packId);
      if (res && res.ok) return;
    }
  } catch {}

  // 2) 브라우저 별도 팝업 창 시도
  const popupUrl = `/?view=studio&tab=${encodeURIComponent(tab)}&pack=${encodeURIComponent(state.packId)}`;
  try {
    const popup = window.open(popupUrl, "ai_vtuber_creation_studio", "width=1340,height=880,resizable=yes,scrollbars=yes");
    if (popup && !popup.closed) {
      popup.focus();
      return;
    }
  } catch {}

  // 3) 팝업 차단 시 인앱 스튜디오 뷰로 즉시 폴백
  showView("studio");
  showStudioTab(tab);
}

/* --- 음성 / 립싱크 / 채팅 --- */
function speakBrowserFallback(text, visemes, playAvatar = true) {
  if (playAvatar && visemes) activeRenderers().forEach((r) => r.playVisemes(visemes));
  if (!("speechSynthesis" in window)) return;
  try {
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "ko-KR";
    u.rate = Number(state.pack?.voice?.rate || 1.05);
    u.pitch = Number(state.pack?.voice?.pitch || 1.1);
    const ko = window.speechSynthesis.getVoices().find((v) => v.lang && v.lang.startsWith("ko"));
    if (ko) u.voice = ko;
    window.speechSynthesis.speak(u);
  } catch {}
}

function playSpeakAudio(msg) {
  const playAvatar = msg.render_avatar !== false;
  if (msg.audio_url) {
    const audio = $("ttsAudio");
    audio.onloadedmetadata = () => {
      if (playAvatar && isFinite(audio.duration) && audio.duration > 0) {
        const durationMs = Math.round(audio.duration * 1000);
        if (state.ws && state.ws.readyState === WebSocket.OPEN) {
          state.ws.send(JSON.stringify({
            type: "sync_audio_duration",
            pack_id: state.packId,
            duration_ms: durationMs,
            visemes: msg.visemes,
          }));
        }
      }
    };
    audio.onerror = () => speakBrowserFallback(msg.text, msg.visemes, playAvatar);
    audio.src = msg.audio_url;
    if (playAvatar) activeRenderers().forEach((r) => r.playVisemesWithAudio(msg.visemes, audio));
    audio.play().catch(() => speakBrowserFallback(msg.text, msg.visemes, playAvatar));
  } else if (msg.fallback_browser_tts) {
    speakBrowserFallback(msg.text, msg.visemes, playAvatar);
  } else if (playAvatar && msg.visemes) {
    activeRenderers().forEach((r) => r.playVisemes(msg.visemes));
  }
}

function highlightEmotion(em) {
  document.querySelectorAll("#emotionRow .chip, #studioEmotionRow .chip").forEach((b) => {
    b.classList.toggle("active", b.dataset.emotion === em);
  });
}

function applyEmotionEverywhere(emotion, broadcast = true) {
  activeRenderers().forEach((r) => r.setEmotion(emotion));
  highlightEmotion(emotion);
  if (broadcast) {
    api("/api/emotion", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pack_id: state.packId, emotion }),
    }).catch(() => {});
  }
}

function appendChat(role, text, meta = "") {
  const box = $("chatLog");
  if (!box) return;
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = text;
  if (meta) {
    const m = document.createElement("div");
    m.className = "msg-meta";
    m.textContent = meta;
    div.appendChild(m);
  }
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => { $("wsBadge").textContent = "실시간 연결됨"; $("wsBadge").classList.add("ok"); };
  ws.onclose = () => { $("wsBadge").textContent = "재연결 중..."; $("wsBadge").classList.remove("ok"); setTimeout(connectWS, 1500); };
  ws.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.pack_id && msg.pack_id !== state.packId) return;
      if (msg.type === "emotion") {
        activeRenderers().forEach((r) => r.setEmotion(msg.emotion));
        highlightEmotion(msg.emotion);
      } else if (msg.type === "speak") {
        activeRenderers().forEach((r) => r.setEmotion(msg.emotion));
        highlightEmotion(msg.emotion);
        if ($("subtitleBox")) $("subtitleBox").textContent = msg.text;
        if ($("lastEngineBadge")) $("lastEngineBadge").textContent = `엔진: ${msg.engine || "-"} · ${msg.latency_ms ?? "-"}ms`;
      }
    } catch {}
  };
  state.ws = ws;
}

/* --- 캐릭터 팩 로드 --- */
async function loadPacksList() {
  const data = await api("/api/packs");
  state.packs = data.packs || [];
  const sel = $("packSelect");
  if (sel) {
    sel.innerHTML = "";
    state.packs.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = `${p.display_name} (${p.id})`;
      sel.appendChild(opt);
    });
    sel.value = state.packId;
  }
  const intelPackSel = $("intel-appearancePack");
  if (intelPackSel) {
    const prev = intelPackSel.value;
    intelPackSel.innerHTML = `<option value="">(없음 — 모습 없음/헤드리스 전용)</option>`;
    state.packs.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = `${p.display_name} (${p.id})`;
      intelPackSel.appendChild(opt);
    });
    if (prev) intelPackSel.value = prev;
  }
}

/* --- Live2D 파이프라인 & 리깅 실행기 (v2.1.0 유지) --- */
function stopRigPolling() {
  if (state.rigPollTimer) {
    clearTimeout(state.rigPollTimer);
    state.rigPollTimer = null;
  }
}

function renderRigToolBadges(tools) {
  const wrap = $("rigToolBadges");
  if (!wrap) return;
  const t = tools || {};
  const vers = t.versions || {};
  const items = [
    { key: "node", label: "Node", ok: Boolean(t.node), info: vers.node || (t.node ? "설치됨" : "미설치") },
    { key: "pnpm", label: "pnpm", ok: Boolean(t.pnpm), info: vers.pnpm || (t.pnpm ? "설치됨" : "미설치") },
    { key: "uv", label: "uv", ok: Boolean(t.uv), info: vers.uv || (t.uv ? "설치됨" : "미설치") },
    { key: "java", label: "Java", ok: Boolean(t.java), info: vers.java || (t.java ? "설치됨" : "미설치") },
    { key: "psd2live", label: "psd2live", ok: Boolean(t.psd2live), info: vers.psd2live || (t.psd2live ? "준비됨" : "미설치/미설정") },
    { key: "live2d_from_image", label: "live2d-from-image", ok: Boolean(t.live2d_from_image), info: t.live2d_from_image ? "폴더 확인됨" : "미설정" },
  ];
  wrap.innerHTML = items
    .map((it) => {
      const cls = it.ok ? "badge ok" : "badge warn";
      return `<span class="${cls}" title="${escapeHtml(t[it.key] || "미설치")}">${escapeHtml(it.label)}: ${escapeHtml(it.info)}</span>`;
    })
    .join("");
}

function renderRigJob(job) {
  const stageBar = $("rigStageBar");
  const alertBox = $("rigAlertBox");
  const logBox = $("rigLogBox");
  const meta = $("rigJobMeta");
  const startBtn = $("startRigBtn");
  const cancelBtn = $("cancelRigBtn");
  if (!stageBar || !logBox) return;

  const order = ["validating", "running", "verifying", "deploying", "done"];
  const pills = stageBar.querySelectorAll(".stage-pill");

  if (!job) {
    pills.forEach((p) => p.classList.remove("active", "done", "failed", "canceled"));
    if (alertBox) { alertBox.className = "rig-alert"; alertBox.textContent = ""; }
    if (meta) meta.textContent = "";
    logBox.textContent = "아직 실행된 리깅 작업이 없습니다.";
    if (startBtn) startBtn.disabled = false;
    if (cancelBtn) cancelBtn.disabled = true;
    return;
  }

  state.rigJobId = job.job_id || "";
  const isRunning = job.status === "running";
  if (startBtn) startBtn.disabled = isRunning;
  if (cancelBtn) cancelBtn.disabled = !isRunning;

  const stageLabelMap = {
    validating: "입력/도구 검증 중",
    running: "외부 CLI 실행 중",
    verifying: "결과물(.moc3/model3.json/텍스처) 검증 중",
    deploying: "원자 배포 중",
    done: "완료 (live2d_moc3 적용됨)",
    failed: "실패",
    canceled: "취소됨",
  };
  if (meta) {
    meta.textContent = `작업: ${job.job_id} · 상태: ${stageLabelMap[job.stage] || job.stage} (${job.progress ?? 0}%)`;
  }

  const curIdx = order.indexOf(job.stage);
  pills.forEach((pill) => {
    pill.classList.remove("active", "done", "failed", "canceled");
    const st = pill.dataset.stage;
    const idx = order.indexOf(st);
    if (job.stage === "done") pill.classList.add("done");
    else if (job.stage === "failed") { if (st === "done") pill.classList.add("failed"); }
    else if (job.stage === "canceled") { if (st === "done") pill.classList.add("canceled"); }
    else if (curIdx >= 0) {
      if (idx < curIdx) pill.classList.add("done");
      else if (idx === curIdx) pill.classList.add("active");
    }
  });

  if (alertBox) {
    if (job.status === "done") {
      alertBox.className = "rig-alert ok";
      const moc = job.verified_files?.moc3_file || ".moc3";
      alertBox.textContent = `✅ Live2D 모델(${moc}) 검증 및 원자 배포가 완료되어 live2d_moc3 상태로 전환되었습니다. 기존 appearance/parts/ 파츠는 안전하게 보존되었습니다.`;
    } else if (job.status === "failed") {
      alertBox.className = "rig-alert err";
      const rbNote = job.rollback_performed ? " [자동 롤백 완료: 이전 live2d 모델이 .backup_prev에서 복원되었습니다]" : "";
      alertBox.textContent = `⚠️ 리깅 실패: ${job.error || "상세 원인은 아래 실시간 로그를 확인하세요."}${rbNote}`;
    } else if (job.status === "canceled") {
      alertBox.className = "rig-alert warn";
      alertBox.textContent = `⏹️ ${job.error || "리깅 작업이 취소되었습니다. 기존 appearance/parts/ 파츠는 보존되었습니다."}`;
    } else {
      alertBox.className = "rig-alert";
      alertBox.textContent = "";
    }
  }

  // XSS 방지: 실시간 로그는 반드시 textContent로만 렌더링
  const lines = Array.isArray(job.logs) ? job.logs : [];
  logBox.textContent = lines.length ? lines.join("\n") : "로그 수신 대기 중...";
  logBox.scrollTop = logBox.scrollHeight;
}

function startRigPolling(jobId) {
  stopRigPolling();
  if (!jobId) return;
  const tick = async () => {
    try {
      const res = await api(`/api/pipeline/rig/status/${encodeURIComponent(jobId)}`);
      const job = res.job;
      renderRigJob(job);
      if (job && job.status === "running") {
        state.rigPollTimer = setTimeout(tick, 800);
      } else {
        stopRigPolling();
        await loadPipelineStatus({ skipJobSync: true });
      }
    } catch (e) {
      stopRigPolling();
      const alertBox = $("rigAlertBox");
      if (alertBox) {
        alertBox.className = "rig-alert err";
        alertBox.textContent = `리깅 상태 조회 오류: ${e.message}`;
      }
      if ($("startRigBtn")) $("startRigBtn").disabled = false;
      if ($("cancelRigBtn")) $("cancelRigBtn").disabled = true;
    }
  };
  state.rigPollTimer = setTimeout(tick, 400);
}

async function loadPipelineStatus({ skipJobSync = false } = {}) {
  const box = $("pipelineStatusBox");
  if (!box) return;
  try {
    const st = await api(`/api/pipeline/status?pack=${encodeURIComponent(state.packId)}`);
    state.pipelineStatus = st;
    const t = st.tools || {};
    const stageBadge = st.stage === "live2d_moc3"
      ? `<span class="badge ok" style="margin-left:6px;">live2d_moc3 활성화</span>`
      : `<span class="badge" style="margin-left:6px;">${escapeHtml(st.stage || "vector_fallback")}</span>`;
    const mocNote = Array.isArray(st.moc3_files) && st.moc3_files.length
      ? `<br/><small style="color:var(--ok);">감지된 .moc3: ${escapeHtml(st.moc3_files.join(", "))}</small>`
      : "";
    box.innerHTML =
      `<strong>외형·리깅 파이프라인:</strong> ${escapeHtml(st.summary)}${stageBadge}${mocNote}`;

    renderRigToolBadges(t);

    const cfg = t.config || {};
    if ($("rig-psd2liveCmd") && document.activeElement !== $("rig-psd2liveCmd")) $("rig-psd2liveCmd").value = cfg.psd2live_cmd || "";
    if ($("rig-l2iDir") && document.activeElement !== $("rig-l2iDir")) $("rig-l2iDir").value = cfg.live2d_from_image_dir || "";
    if ($("rig-outputDir") && document.activeElement !== $("rig-outputDir")) $("rig-outputDir").value = cfg.output_dir || "";
    if ($("rig-timeoutSec") && document.activeElement !== $("rig-timeoutSec")) $("rig-timeoutSec").value = cfg.timeout_sec ?? 600;

    if (!skipJobSync) {
      const latest = st.rigging?.latest_job || null;
      renderRigJob(latest);
      if (latest && latest.status === "running") startRigPolling(latest.job_id);
      else stopRigPolling();
    }
  } catch (e) {
    box.textContent = `파이프라인 상태 조회 오류: ${e.message}`;
  }
}

/* --- 외형 스튜디오 체크리스트 --- */
async function loadStudioChecklist() {
  const box = $("studioChecklistBox");
  const summary = $("checklistSummary");
  if (!box) return;
  try {
    const chk = await api(`/api/studio/checklist?pack=${encodeURIComponent(state.packId)}`);
    if (summary) {
      const segMsg = chk.external_segmenter?.installed ? "외부 자동 분할 CLI 연결됨" : "외부 자동 분할 미설치 (수동 드로잉 지원)";
      summary.textContent = `참고 체크리스트(작업을 막지 않음) · ${chk.completed_count}/${chk.total_required} · ${segMsg}`;
    }
    box.innerHTML = (chk.required_layers || []).map((item) => {
      const cls = item.present ? "chk-pill ok" : "chk-pill miss";
      const icon = item.present ? "✓" : "○";
      return `<div class="${cls}" title="${escapeHtml((item.sources || []).join(", ") || "미등록")}"><span>${escapeHtml(item.label)}</span><strong>${icon}</strong></div>`;
    }).join("");
  } catch (e) {
    if (summary) summary.textContent = `체크리스트 조회 오류: ${e.message}`;
  }
}

/* --- 에이전트 프리셋 CRUD & 실행 공간 --- */
function renderKnowledgeDocsList() {
  const box = $("intel-docsList");
  if (!box) return;
  if (!state.editingKnowledgeDocs.length) {
    box.innerHTML = `<div style="font-size:12px;color:var(--muted);">연결된 참고 지식 문서가 없습니다.</div>`;
    return;
  }
  box.innerHTML = "";
  state.editingKnowledgeDocs.forEach((doc, idx) => {
    const row = document.createElement("div");
    row.className = "doc-item";
    const info = document.createElement("div");
    info.textContent = `📄 ${doc.title} — ${String(doc.content || "").slice(0, 70)}`;
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn small danger";
    del.textContent = "삭제";
    del.onclick = () => {
      state.editingKnowledgeDocs.splice(idx, 1);
      renderKnowledgeDocsList();
    };
    row.appendChild(info);
    row.appendChild(del);
    box.appendChild(row);
  });
}

function populateIntelFormFromPreset(preset) {
  if (!preset) {
    state.editingPresetId = "";
    $("intel-presetId").value = "";
    $("intel-presetId").disabled = false;
    $("intel-presetName").value = "";
    $("intel-presetDesc").value = "";
    $("intel-presetMode").value = "vtuber";
    $("intel-appearancePack").value = state.packId || "aki";
    state.editingKnowledgeDocs = [];
    renderKnowledgeDocsList();
    return;
  }
  state.editingPresetId = preset.id;
  $("intel-presetId").value = preset.id;
  $("intel-presetId").disabled = true;
  $("intel-presetName").value = preset.name || preset.id;
  $("intel-presetDesc").value = preset.description || "";
  $("intel-presetMode").value = preset.mode || "headless";
  $("intel-appearancePack").value = preset.appearance_pack_id || "";

  const p = preset.persona || {};
  $("char-name").value = p.display_name || "";
  $("char-style").value = p.speech_style || "";
  $("char-prompt").value = p.persona_prompt || "";
  $("char-safety").value = p.safety_rules || "";
  $("char-forbidden").value = Array.isArray(p.forbidden) ? p.forbidden.join(", ") : "";

  const m = preset.memory || {};
  $("memory-summary").value = m.summary || "";
  state.editingKnowledgeDocs = Array.isArray(preset.knowledge_docs) ? preset.knowledge_docs.map((d) => ({ ...d })) : [];
  renderKnowledgeDocsList();

  const b = preset.brain_profile || {};
  $("brain-provider").value = b.provider || "ollama";
  $("brain-ollamaUrl").value = b.ollama_url || "http://127.0.0.1:11434";
  $("brain-model").value = b.model || "qwen2.5:7b";
  $("brain-apiBaseUrl").value = b.api_base_url || "https://generativelanguage.googleapis.com/v1beta/openai";
  $("brain-apiModel").value = b.api_model || "gemini-2.0-flash";
  $("brain-apiKeyEnv").value = b.api_key_env || "VTUBER_API_KEY";
  $("brain-callLimit").value = b.daily_call_limit ?? 50;
  $("brain-costLimit").value = b.daily_cost_limit_usd ?? 0.5;
  $("brain-minInterval").value = b.min_interval_sec ?? 2.0;

  const v = preset.voice_profile || {};
  $("voice-provider").value = v.provider || "edge_tts";
  $("voice-model").value = v.model || "ko-KR-SunHiNeural";
  $("voice-rate").value = v.rate ?? 1.05;
  $("val-voiceRate").textContent = $("voice-rate").value;
  $("voice-endpoint").value = v.local_endpoint || "http://127.0.0.1:9880";

  const wl = preset.tools_whitelist || {};
  $("perm-memoryRead").checked = wl.memory_read !== false;
  $("perm-memoryWrite").checked = wl.memory_write !== false;
  $("perm-knowledgeRead").checked = wl.knowledge_read !== false;
  $("perm-ttsSpeak").checked = wl.tts_speak !== false;
  $("perm-obsControl").checked = Boolean(wl.obs_control);
  $("perm-webFetch").checked = Boolean(wl.web_fetch);
  $("perm-fileRead").checked = Boolean(wl.file_read_workspace);
}

function applyActivePresetUI(active) {
  state.activePreset = active || null;
  const ws = $("runWorkspace");
  const stage = $("runStageCard");
  const title = $("runPanelTitle");
  const modeBadge = $("runModeBadge");
  const stopBtn = $("stopActivePresetBtn");
  if (!ws || !stage) return;

  if (!active) {
    stage.style.display = "flex";
    ws.classList.remove("headless-only");
    if (title) title.textContent = `기본 캐릭터 팩 대화 (${state.pack?.character?.display_name || state.packId})`;
    if (modeBadge) { modeBadge.textContent = "기본 버튜버 팩 모드"; modeBadge.className = "badge"; }
    if (stopBtn) stopBtn.style.display = "none";
    return;
  }

  const isHeadless = active.mode === "headless" || !active.render_avatar;
  if (isHeadless) {
    stage.style.display = "none";
    ws.classList.add("headless-only");
    if (title) title.textContent = `⚡ ${active.name} (모습 없음 · 헤드리스 에이전트)`;
    if (modeBadge) { modeBadge.textContent = "헤드리스 실행 중 (경량 채팅/음성)"; modeBadge.className = "badge ok"; }
  } else {
    stage.style.display = "flex";
    ws.classList.remove("headless-only");
    if (title) title.textContent = `🎭 ${active.name} (버튜버 · OBS 실행 중)`;
    if (modeBadge) { modeBadge.textContent = `버튜버/OBS 실행 중 · 팩: ${active.appearance_pack_id}`; modeBadge.className = "badge ok"; }
  }
  if (stopBtn) stopBtn.style.display = "inline-block";
}

function renderPresetCards() {
  const grid = $("presetCardsGrid");
  const homeBadge = $("homePresetCountBadge");
  const intelSel = $("intel-presetSelect");
  const autoSel = $("auto-presetId");

  if (homeBadge) homeBadge.textContent = `프리셋 ${state.presets.length}개`;

  if (intelSel) {
    intelSel.innerHTML = `<option value="">-- 새 프리셋 작성 --</option>`;
    state.presets.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = `${p.name} (${p.id})`;
      intelSel.appendChild(opt);
    });
    if (state.editingPresetId) intelSel.value = state.editingPresetId;
  }

  if (autoSel) {
    const prev = autoSel.value;
    autoSel.innerHTML = `<option value="">(선택 안 함 — 홈 런처만 시작)</option>`;
    state.presets.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = `${p.name} (${p.id} · ${p.mode})`;
      autoSel.appendChild(opt);
    });
    if (prev) autoSel.value = prev;
  }

  if (!grid) return;
  if (!state.presets.length) {
    grid.innerHTML = `<div class="info-box" style="grid-column:1/-1;margin:0;">저장된 에이전트 프리셋이 없습니다. 위 <strong>⚡ 아키 기본 프리셋 추가</strong>를 누르거나 <strong>생성 공간 &gt; 지능 스튜디오</strong>에서 새 프리셋을 만들어 보세요.</div>`;
    return;
  }

  grid.innerHTML = "";
  state.presets.forEach((preset) => {
    const isRunning = state.activePreset && state.activePreset.preset_id === preset.id;
    const card = document.createElement("div");
    card.className = `preset-card ${isRunning ? "running" : ""}`;

    const modeSelId = `run-mode-${preset.id}`;
    const hasPack = Boolean(preset.appearance_pack_id);
    const shownMode = isRunning && state.activePreset && state.activePreset.mode ? state.activePreset.mode : preset.mode;
    card.innerHTML =
      `<div class="preset-head">` +
      `  <div><strong>${escapeHtml(preset.name)}</strong><div class="preset-meta">ID: ${escapeHtml(preset.id)} · 외형팩: ${escapeHtml(preset.appearance_pack_id || "없음(헤드리스)")}</div></div>` +
      `  <span class="badge ${isRunning ? "ok" : ""}">${isRunning ? "실행 중" : escapeHtml(preset.mode)}</span>` +
      `</div>` +
      `<div class="preset-meta">${escapeHtml(preset.description || "설명 없음")} · 두뇌: ${escapeHtml(preset.brain_profile?.provider || "ollama")} · 음성: ${escapeHtml(preset.voice_profile?.provider || "edge_tts")}</div>` +
      `<div class="preset-actions">` +
      `  <select id="${escapeHtml(modeSelId)}" style="width:auto;min-width:140px;padding:4px 8px;font-size:12px;">` +
      `    <option value="headless" ${shownMode === "headless" ? "selected" : ""}>모습 없음 · 헤드리스</option>` +
      `    <option value="vtuber" ${shownMode === "vtuber" ? "selected" : ""} ${hasPack ? "" : "disabled"}>버튜버 · OBS${hasPack ? "" : " (외형팩 필요)"}</option>` +
      `  </select>` +
      `  <button class="btn small ${isRunning ? "danger" : "ok"}" data-action="${isRunning ? "stop" : "start"}" type="button">${isRunning ? "⏹️ 중지" : "▶️ 실행"}</button>` +
      `  <button class="btn small" data-action="edit" type="button">편집</button>` +
      `</div>`;

    const actBtn = card.querySelector('button[data-action="start"], button[data-action="stop"]');
    actBtn.onclick = async () => {
      try {
        if (isRunning) {
          await api(`/api/presets/${encodeURIComponent(preset.id)}/stop`, { method: "POST" });
          applyActivePresetUI(null);
          flash("runSpaceNotice", `'${preset.name}' 실행을 중지했습니다.`);
        } else {
          const chosenMode = $(modeSelId)?.value || preset.mode;
          const res = await api(`/api/presets/${encodeURIComponent(preset.id)}/start`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ mode: chosenMode }),
          });
          if (res.active.appearance_pack_id && res.active.appearance_pack_id !== state.packId) {
            await loadPack(res.active.appearance_pack_id);
          }
          applyActivePresetUI(res.active);
          $("chatLog").innerHTML = "";
          (res.active.preset?.memory?.history || []).slice(-12).forEach((h) => appendChat(h.role, h.content, h.emotion ? `감정: ${h.emotion}` : ""));
          flash("runSpaceNotice", `'${preset.name}'을(를) ${chosenMode === "headless" ? "모습 없음(헤드리스)" : "버튜버/OBS"} 모드로 실행했습니다!`);
        }
        renderPresetCards();
      } catch (e) {
        flash("runSpaceNotice", `실행 오류: ${e.message}`, 6000);
      }
    };

    card.querySelector('button[data-action="edit"]').onclick = () => {
      populateIntelFormFromPreset(preset);
      openCreationStudioPopup("intelligence");
    };

    grid.appendChild(card);
  });
}

async function loadPresets() {
  const data = await api("/api/presets");
  state.presets = data.presets || [];
  applyActivePresetUI(data.active || null);
  renderPresetCards();
}

/* --- PC 시작 시 자동 실행 설정 --- */
async function loadAutostart() {
  try {
    const res = await api("/api/autostart");
    if ($("auto-enabled")) $("auto-enabled").checked = Boolean(res.enabled);
    if ($("auto-presetId")) $("auto-presetId").value = res.preset_id || "";
    if ($("auto-minimized")) $("auto-minimized").checked = Boolean(res.minimized);
    if ($("autostartBadge")) {
      $("autostartBadge").textContent = res.registered ? "Windows 등록됨" : (res.supported ? "미등록" : "비-Windows 환경");
      $("autostartBadge").className = `badge ${res.registered ? "ok" : "warn"}`;
    }
    if ($("homeAutostartSummary")) {
      $("homeAutostartSummary").textContent = res.enabled
        ? `켜짐 (프리셋: ${res.preset_id || "홈 런처"}${res.minimized ? ", 최소화 시작" : ""})`
        : "꺼짐 (설정에서 켤 수 있습니다)";
    }
  } catch (e) {
    if ($("homeAutostartSummary")) $("homeAutostartSummary").textContent = `확인 오류: ${e.message}`;
  }
}

/* --- 팩 로드 --- */
async function loadPack(packId) {
  state.packId = packId;
  const pack = await api(`/api/packs/${encodeURIComponent(packId)}`);
  state.pack = pack;
  activeRenderers().forEach((r) => r.setPack(pack));
  if ($("stagePackName")) $("stagePackName").textContent = `캐릭터: ${pack.character?.display_name || packId}`;
  if ($("packSelect")) $("packSelect").value = packId;

  const ps = pack.parts_status || {};
  const banner = $("partsWarningBanner");
  if (ps.warning) {
    banner.style.display = "block";
    banner.textContent = "⚠️ " + ps.warning;
    if ($("partsStatusBox")) $("partsStatusBox").innerHTML = `<strong>상태:</strong> 기본 벡터 폴백 중<br/>${escapeHtml(ps.warning)}`;
  } else {
    banner.style.display = "none";
    if ($("partsStatusBox")) $("partsStatusBox").innerHTML = `<strong>상태:</strong> 실제 2D 컷팅 파츠 연결됨 (${escapeHtml(ps.total_pngs)}장 로드 완료)<br/>위치: ${escapeHtml(ps.parts_dir)}`;
  }

  const a = pack.appearance || {};
  ["eyeSize", "mouthSize", "headTilt", "breathAmount", "hairSway", "blinkRate"].forEach((k) => {
    const el = $(`rig-${k}`);
    if (el && a[k] !== undefined) { el.value = a[k]; $(`val-${k}`).textContent = el.value; }
  });

  if (!state.editingPresetId) {
    const c = pack.character || {};
    if ($("char-name")) $("char-name").value = c.display_name || "";
    if ($("char-style")) $("char-style").value = c.speech_style || "";
    if ($("char-prompt")) $("char-prompt").value = c.persona_prompt || "";
    if ($("char-safety")) $("char-safety").value = c.safety_rules || "";
    if ($("char-forbidden")) $("char-forbidden").value = Array.isArray(c.forbidden) ? c.forbidden.join(", ") : "";
    const v = pack.voice || {};
    if ($("voice-provider")) $("voice-provider").value = v.provider || "edge_tts";
    if ($("voice-model")) $("voice-model").value = v.model || "ko-KR-SunHiNeural";
    if ($("voice-rate")) { $("voice-rate").value = v.rate ?? 1.05; $("val-voiceRate").textContent = $("voice-rate").value; }
    if ($("voice-endpoint")) $("voice-endpoint").value = v.local_endpoint || "http://127.0.0.1:9880";
    const m = pack.memory || {};
    if ($("memory-summary")) $("memory-summary").value = m.summary || "";
  }

  if (!state.activePreset) {
    $("chatLog").innerHTML = "";
    ((pack.memory || {}).history || []).slice(-12).forEach((h) => appendChat(h.role, h.content, h.emotion ? `감정: ${h.emotion}` : ""));
  }
  await loadPipelineStatus();
  await loadStudioChecklist();
  if (state.canvasEditor && state.currentView === "studio") {
    await state.canvasEditor.loadFromServer().catch(() => {});
  }
  loadAutoPartsInfo().catch(() => {});
}

/* --- v2.4.0 자동 파츠 생성·분할·배치 --- */
function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const s = String(reader.result || "");
      const idx = s.indexOf(",");
      resolve(idx >= 0 ? s.slice(idx + 1) : s);
    };
    reader.onerror = () => reject(new Error("파일을 읽지 못했습니다."));
    reader.readAsDataURL(file);
  });
}

async function uploadAutoPartsFile(file) {
  const b64 = await fileToBase64(file);
  return api("/api/parts/auto/upload", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename: file.name, data_base64: b64 }),
  });
}

function showAutoPartsLog(lines) {
  const box = $("autoPartsResultLog");
  if (!box) return;
  const arr = Array.isArray(lines) ? lines : [lines];
  box.textContent = arr.join("\n");
  box.style.display = arr.length ? "block" : "none";
}

async function loadAutoPartsInfo() {
  const box = $("autoPartsApiStatus");
  if (!box) return;
  try {
    const info = await api(`/api/parts/auto/info?pack=${encodeURIComponent(state.packId)}`);
    const api = info.image_api || {};
    box.textContent = `이미지 API: ${api.note || "정보 없음"}`;
    box.style.borderColor = api.configured ? "rgba(52, 211, 153, 0.5)" : "rgba(251, 191, 36, 0.5)";
  } catch (e) {
    box.textContent = `자동 파츠 정보 조회 오류: ${e.message}`;
  }
}

async function afterAutoPartsApplied() {
  await loadPack(state.packId);
  await loadStudioChecklist();
  await loadPipelineStatus({ skipJobSync: true });
  if (state.canvasEditor) {
    try { await state.canvasEditor.loadFromServer(); } catch {}
  }
  await loadAutoPartsInfo();
}

/* --- 앱 설정 / 업데이트 / 환경 점검 --- */
async function loadAppConfig() {
  try {
    const cfg = await api("/api/app-config");
    state.appConfig = cfg;
    const upd = cfg.updater || {};
    if ($("upd-enabled")) $("upd-enabled").checked = upd.enabled !== false;
    if ($("upd-manifestUrl")) $("upd-manifestUrl").value = upd.manifest_url || "https://api.github.com/repos/seabar18lom-alt/ai-vtuber-tool/releases/latest";
    if ($("upd-tokenEnv")) $("upd-tokenEnv").value = upd.token_env || "VTUBER_GITHUB_TOKEN";
    if ($("upd-autoApply")) $("upd-autoApply").checked = Boolean(upd.auto_apply);
  } catch (e) {
    flash("updaterStatus", `앱 설정 로드 실패: ${e.message}`, 6000);
  }
}

async function checkForUpdates({ silent = false } = {}) {
  if (!silent && $("updaterStatus")) $("updaterStatus").textContent = "업데이트 확인 중...";
  try {
    const res = await api("/api/updater/check");
    if (res.has_update) {
      state.pendingUpdate = res;
      if ($("updaterStatus")) $("updaterStatus").textContent = res.message;
      if ($("applyUpdateBtn")) $("applyUpdateBtn").style.display = "inline-block";
      $("updateBannerText").textContent = `🚀 ${res.message} (character-pack · agent-presets · 설정 · 로그는 보존됩니다)`;
      $("updateBanner").style.display = "block";
      if (state.appConfig?.updater?.auto_apply) await applyPendingUpdate({ skipConfirm: true });
    } else {
      state.pendingUpdate = null;
      if ($("applyUpdateBtn")) $("applyUpdateBtn").style.display = "none";
      if (!silent && $("updaterStatus")) $("updaterStatus").textContent = res.message || "현재 최신 버전입니다.";
    }
  } catch (e) {
    if (!silent && $("updaterStatus")) $("updaterStatus").textContent = `업데이트 확인 오류: ${e.message}`;
  }
}

async function applyPendingUpdate({ skipConfirm = false } = {}) {
  const targetVer = state.pendingUpdate?.latest_version || "최신 버전";
  if (!skipConfirm) {
    const ok = window.confirm(`새 버전 ${targetVer}을(를) 다운로드·SHA-256 검증 후 적용할까요?\n(character-pack, agent-presets, config/app_config.json, logs는 보존됩니다)`);
    if (!ok) return;
  }
  $("updaterStatus").textContent = "업데이트 다운로드 및 SHA-256 검증 중...";
  $("bannerApplyUpdateBtn").disabled = true;
  $("applyUpdateBtn").disabled = true;
  try {
    const res = await api("/api/updater/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force_check: true }),
    });
    $("updaterStatus").textContent = res.message || "업데이트가 적용되었습니다.";
    $("updateBannerText").textContent = `✅ ${res.message || "업데이트 적용 완료"}`;
    if (res.requires_exit) {
      $("bannerApplyUpdateBtn").style.display = "none";
      $("applyUpdateBtn").style.display = "none";
    }
  } catch (e) {
    $("updaterStatus").textContent = `업데이트 적용 실패: ${e.message}`;
    $("updateBannerText").textContent = `⚠️ 업데이트 실패: ${e.message}`;
  } finally {
    $("bannerApplyUpdateBtn").disabled = false;
    $("applyUpdateBtn").disabled = false;
  }
}

async function loadEnvCheck() {
  const box = $("envCheckBox");
  if (!box) return;
  box.textContent = "환경 점검 실행 중...";
  try {
    const res = await api(`/api/check-env?pack=${encodeURIComponent(state.packId)}`);
    const labelMap = { OK: "정상", WARN: "안내", FAIL: "실패" };
    const rows = (res.checks || []).map((c) => {
      const tag = labelMap[c.status] || c.status;
      let html = `<div style="margin-bottom:4px;"><strong>[${escapeHtml(tag)}] ${escapeHtml(c.name)}:</strong> ${escapeHtml(c.detail)}`;
      if (c.status !== "OK" && c.cause) html += `<div style="padding-left:14px;font-size:12px;color:var(--muted);">원인: ${escapeHtml(c.cause)}</div>`;
      if (c.status !== "OK" && c.fix) html += `<div style="padding-left:14px;font-size:12px;color:var(--muted);">해결: ${escapeHtml(c.fix)}</div>`;
      html += "</div>";
      return html;
    }).join("");
    const summary = res.ok
      ? `<div style="margin-top:6px;font-weight:600;color:#4ade80;">종합 결과: 통과 (바로 실행 가능)</div>`
      : `<div style="margin-top:6px;font-weight:600;color:#f87171;">종합 결과: 실패 항목을 먼저 확인해 주세요.</div>`;
    box.innerHTML = rows + summary;
  } catch (e) {
    box.textContent = `환경 점검 오류: ${e.message}`;
  }
}

/* --- 채팅 전송 (활성 프리셋 우선, 헤드리스/버튜버 모드 분기) --- */
async function sendChat() {
  const input = $("chatInput");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  appendChat("user", text);
  $("runtimeNotice").textContent = "응답 생성 중...";
  try {
    let res;
    if (state.activePreset && state.activePreset.preset_id) {
      res = await api(`/api/presets/${encodeURIComponent(state.activePreset.preset_id)}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
    } else {
      res = await api("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: state.packId, text }),
      });
    }
    const modeTag = res.mode === "headless" ? "헤드리스" : `감정: ${res.emotion}`;
    appendChat("assistant", res.reply, `${modeTag} · ${res.engine} · ${res.tts_provider} · ${res.latency_ms}ms`);
    $("runtimeNotice").textContent = res.notice || "";
    playSpeakAudio(res);
  } catch (e) {
    $("runtimeNotice").textContent = `오류: ${e.message}`;
  }
}

function initMic() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const btn = $("micBtn");
  if (!btn) return;
  if (state.textOnly || !SR) {
    btn.onclick = () => { $("runtimeNotice").textContent = "마이크 음성인식은 Chrome/Edge에서 지원됩니다. 텍스트 입력창으로 바로 대화할 수 있습니다."; };
    return;
  }
  const rec = new SR();
  rec.lang = "ko-KR";
  rec.interimResults = false;
  let listening = false;
  btn.onclick = () => {
    if (listening) { rec.stop(); return; }
    listening = true;
    btn.textContent = "🛑 듣는 중...";
    rec.start();
  };
  rec.onresult = (e) => { $("chatInput").value = e.results[0][0].transcript; sendChat(); };
  rec.onerror = (e) => {
    const code = (e && e.error) || "";
    const advises = {
      "not-allowed": "마이크 권한이 거부되었습니다 — Windows 설정 > 개인정보 및 보안 > 마이크에서 마이크 접근을 허용하고, 주소창의 마이크 아이콘도 허용해 주세요.",
      "service-not-allowed": "이 데스크톱 창(WebView2)에서는 음성인식 서비스가 막혀 있습니다 — Chrome/Edge에서 http://127.0.0.1:8765 를 열어 시도해 주세요.",
      "network": "음성인식 네트워크 오류 — 데스크톱 WebView2 창의 제한일 수 있으니 Chrome/Edge에서 http://127.0.0.1:8765 를 열어 시도해 주세요.",
      "no-speech": "말소리가 들리지 않았습니다 — 버튼을 누르고 다시 말해 주세요.",
      "audio-capture": "마이크 장치를 찾지 못했습니다 — 마이크 연결과 Windows 입력 장치 설정을 확인해 주세요.",
      "aborted": "음성인식이 취소되었습니다.",
    };
    const msg = advises[code] || `마이크 입력 오류(${code || "알 수 없음"})`;
    $("runtimeNotice").textContent = `${msg} 텍스트 입력으로 계속 대화할 수 있습니다.`;
  };
  rec.onend = () => { listening = false; btn.textContent = "🎤 말하기"; };
}

/* --- 이벤트 바인딩 --- */
function bindEvents() {
  // 홈 런처 & 상단 네비게이션
  $("brandHomeBtn").onclick = () => showView("home");
  $("homeOpenStudioCard").onclick = () => openCreationStudioPopup("appearance");
  $("homeOpenRunCard").onclick = () => showView("run");
  $("homeOpenSettingsBtn").onclick = () => showView("settings");
  $("runOpenStudioBtn").onclick = () => openCreationStudioPopup("intelligence");

  document.querySelectorAll("#mainTopNav .nav-pill").forEach((btn) => {
    btn.onclick = () => {
      if (btn.dataset.view === "studio") openCreationStudioPopup("appearance");
      else showView(btn.dataset.view);
    };
  });

  document.querySelectorAll("#studioTabs .tab").forEach((t) => {
    t.onclick = () => showStudioTab(t.dataset.studioTab);
  });

  // 표정 단축키 1~6 (입력 필드에 포커스가 없을 때)
  const emotionShortcuts = { "1": "neutral", "2": "happy", "3": "shy", "4": "surprised", "5": "sad", "6": "angry" };
  window.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName || "").toUpperCase();
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (emotionShortcuts[e.key]) {
      applyEmotionEverywhere(emotionShortcuts[e.key], true);
    }
  });

  $("packSelect").onchange = async (e) => {
    try {
      await loadPack(e.target.value);
      await loadEnvCheck();
    } catch (err) {
      flash("runtimeNotice", `팩 전환 실패: ${err.message}`);
    }
  };

  const copyObsUrl = async (btnEl) => {
    const url = `${location.origin}/obs?pack=${encodeURIComponent(state.packId)}`;
    try {
      await navigator.clipboard.writeText(url);
      const orig = btnEl.textContent;
      btnEl.textContent = "복사됨!";
      setTimeout(() => { btnEl.textContent = orig; }, 1600);
    } catch {
      window.prompt("OBS 브라우저 소스 주소를 복사하세요:", url);
    }
  };
  $("copyObsBtn").onclick = () => copyObsUrl($("copyObsBtn"));
  $("studioCopyObsBtn").onclick = () => copyObsUrl($("studioCopyObsBtn"));

  $("topCheckUpdateBtn").onclick = async () => {
    showView("settings");
    await checkForUpdates({ silent: false });
  };
  $("bannerApplyUpdateBtn").onclick = () => applyPendingUpdate({ skipConfirm: false });
  $("bannerDismissBtn").onclick = () => { $("updateBanner").style.display = "none"; };

  document.querySelectorAll("#emotionRow .chip, #studioEmotionRow .chip").forEach((btn) => {
    btn.onclick = () => applyEmotionEverywhere(btn.dataset.emotion, true);
  });

  // 외형 스튜디오 배경 전환 & 실시간 테스트 슬라이더
  $("studioBgMode").onchange = (e) => {
    const mode = e.target.value;
    if (state.studioRenderer) state.studioRenderer.setBackgroundMode(mode);
    const wrap = $("studioStageWrap");
    if (wrap) {
      wrap.classList.remove("bg-transparent", "bg-chroma-green", "bg-chroma-blue");
      if (mode === "transparent") wrap.classList.add("bg-transparent");
      else if (mode === "chroma_green") wrap.classList.add("bg-chroma-green");
      else if (mode === "chroma_blue") wrap.classList.add("bg-chroma-blue");
    }
  };
  $("test-eyeOpen").oninput = (e) => {
    const v = Number(e.target.value);
    const auto = v < 0;
    $("val-testEye").textContent = auto ? "자동" : v.toFixed(2);
    if (state.studioRenderer) state.studioRenderer.setTestOverrides({ eyeOpen: auto ? null : v });
  };
  $("test-mouthOpen").oninput = (e) => {
    const v = Number(e.target.value);
    const auto = v < 0;
    $("val-testMouth").textContent = auto ? "자동" : v.toFixed(2);
    if (state.studioRenderer) state.studioRenderer.setTestOverrides({ mouthOpen: auto ? null : v });
  };
  $("test-headTilt").oninput = (e) => {
    const v = Number(e.target.value);
    $("val-testHead").textContent = v > 0 ? `+${v}` : String(v);
    if (state.studioRenderer) state.studioRenderer.setTestOverrides({ headTurn: v === 0 ? null : v });
  };
  $("resetTestOverridesBtn").onclick = () => {
    $("test-eyeOpen").value = "-0.05"; $("val-testEye").textContent = "자동";
    $("test-mouthOpen").value = "-0.05"; $("val-testMouth").textContent = "자동";
    $("test-headTilt").value = "0"; $("val-testHead").textContent = "0";
    if (state.studioRenderer) state.studioRenderer.clearTestOverrides();
  };

  // 리깅 슬라이더 & 저장
  ["eyeSize", "mouthSize", "headTilt", "breathAmount", "hairSway", "blinkRate"].forEach((k) => {
    $(`rig-${k}`).oninput = (e) => {
      $(`val-${k}`).textContent = e.target.value;
      activeRenderers().forEach((r) => r.setRigging({ [k]: Number(e.target.value) }));
    };
  });
  $("saveAppearanceBtn").onclick = async () => {
    try {
      const data = {
        ...(state.pack.appearance || {}),
        eyeSize: Number($("rig-eyeSize").value),
        mouthSize: Number($("rig-mouthSize").value),
        headTilt: Number($("rig-headTilt").value),
        breathAmount: Number($("rig-breathAmount").value),
        hairSway: Number($("rig-hairSway").value),
        blinkRate: Number($("rig-blinkRate").value),
      };
      state.pack = await api(`/api/packs/${encodeURIComponent(state.packId)}/appearance`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
      });
      flash("appearanceStatus", "외형 저장 및 OBS 동기화 완료!");
    } catch (e) {
      flash("appearanceStatus", `저장 실패: ${e.message}`);
    }
  };

  // PSD 준비: 외부 자동 분할 & rig_manifest.json 표준 내보내기
  $("autoSegmentBtn").onclick = async () => {
    const src = $("autoSegmentSource").value.trim();
    if (!src) return flash("studioPrepStatus", "분할할 원본 이미지(.png/.jpg) 또는 .psd 경로를 입력하세요.", 5000);
    flash("studioPrepStatus", "외부 자동 분할 CLI 실행 중...", 0);
    try {
      const res = await api("/api/studio/auto-segment", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: state.packId, source_path: src }),
      });
      flash("studioPrepStatus", `자동 분할 완료! ${res.imported_count}개 레이어를 스튜디오에 등록했습니다.`);
      await loadStudioChecklist();
      if (state.canvasEditor) await state.canvasEditor.loadFromServer();
    } catch (e) {
      flash("studioPrepStatus", `안내: ${e.message}`, 9000);
    }
  };
  $("exportRigPackBtn").onclick = async () => {
    try {
      const res = await api("/api/studio/export-rig-pack", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: state.packId, allow_incomplete: true }),
      });
      const readyMsg = res.ready_for_psd2live ? "필수 레이어 11종 충족!" : `미충족 레이어 ${res.missing_required_layers.length}종`;
      flash("studioPrepStatus", `rig_manifest.json 내보내기 완료 (${res.layer_count}개 레이어 · ${readyMsg}) → ${res.export_dir}`, 9000);
    } catch (e) {
      flash("studioPrepStatus", `내보내기 실패: ${e.message}`, 7000);
    }
  };

  // v2.4.0 자동 파츠 생성·분할·배치
  $("autoPartsSplitBtn").onclick = async () => {
    const btn = $("autoPartsSplitBtn");
    try {
      let src = $("autoPartsSheetPath").value.trim();
      const file = $("autoPartsSheetFile").files && $("autoPartsSheetFile").files[0];
      if (file) {
        flash("autoPartsStatus", `'${file.name}' 업로드 중...`, 0);
        const up = await uploadAutoPartsFile(file);
        if (up.kind !== "image") throw new Error("①번에는 PNG/JPG 파츠 시트 이미지만 넣어 주세요.");
        src = up.path;
      }
      if (!src) throw new Error("파츠 시트 이미지 파일을 선택하거나 PC 경로를 입력해 주세요.");
      btn.disabled = true;
      flash("autoPartsStatus", "파츠 시트 분할·배치 중...", 0);
      const res = await api("/api/parts/auto/split", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: state.packId, source_path: src, sheet_type: $("autoPartsSheetType").value || "auto" }),
      });
      await afterAutoPartsApplied();
      flash("autoPartsStatus", `자동 분할 완료 — ${res.sheet_label} ${res.detected_cells}컷 → 슬롯 ${res.slots_assigned.length}개 배치 (미리보기 바로 반영)`, 9000);
      showAutoPartsLog([
        `[✓] ${res.source}: ${res.sheet_label} · 감지방식 ${res.detection_method} · ${res.detected_cells}컷`,
        `    배치 슬롯: ${res.slots_assigned.join(", ")}`,
      ]);
    } catch (e) {
      flash("autoPartsStatus", `분할 실패: ${e.message}`, 12000);
      showAutoPartsLog([`[✗] ${e.message}`]);
    } finally {
      btn.disabled = false;
    }
  };
  $("autoPartsImportBtn").onclick = async () => {
    const btn = $("autoPartsImportBtn");
    try {
      const file = $("autoPartsZipFile").files && $("autoPartsZipFile").files[0];
      if (!file) throw new Error("자동 배치할 파츠 ZIP 파일을 선택해 주세요.");
      btn.disabled = true;
      flash("autoPartsStatus", `'${file.name}' 업로드 중...`, 0);
      const up = await uploadAutoPartsFile(file);
      if (up.kind !== "zip") throw new Error("③번에는 ZIP 파일만 넣어 주세요.");
      flash("autoPartsStatus", "ZIP 파츠 자동 매핑·배치 중...", 0);
      const res = await api("/api/parts/auto/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: state.packId, source_path: up.path }),
      });
      await afterAutoPartsApplied();
      flash("autoPartsStatus", `ZIP 자동 배치 완료 — ${res.mapped_count}개 슬롯 매핑 (미배치 ${res.unmapped_count}개)`, 9000);
      showAutoPartsLog([
        `[✓] ${res.source}: 파일 ${res.detected_files}개 중 ${res.mapped_count}개 슬롯 배치 (unmapped ${res.unmapped_count})`,
        `    배치 슬롯: ${res.slots_assigned.join(", ")}`,
      ]);
    } catch (e) {
      flash("autoPartsStatus", `ZIP 배치 실패: ${e.message}`, 12000);
      showAutoPartsLog([`[✗] ${e.message}`]);
    } finally {
      btn.disabled = false;
    }
  };
  $("autoPartsGenerateBtn").onclick = async () => {
    const btn = $("autoPartsGenerateBtn");
    try {
      const desc = $("autoPartsDescription").value.trim();
      const types = Array.from(document.querySelectorAll(".auto-parts-ai-sheet:checked")).map((el) => el.value);
      if (desc.length < 4) throw new Error("캐릭터 설명을 4자 이상 입력해 주세요.");
      if (!types.length) throw new Error("생성할 시트 종류를 하나 이상 선택해 주세요.");
      btn.disabled = true;
      flash("autoPartsStatus", `AI 파츠 시트 ${types.length}장 생성 중... (시트마다 시간이 걸릴 수 있습니다)`, 0);
      const res = await api("/api/parts/auto/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: state.packId, description: desc, sheet_types: types }),
      });
      await afterAutoPartsApplied();
      const lines = (res.results || []).map((r) => (r.ok
        ? `[✓] ${r.label}: ${r.detected_cells}컷 → ${(r.slots || []).length}슬롯 배치 (${r.image_path || ""})`
        : `[✗] ${r.label}: ${r.code} — ${r.message}`));
      flash("autoPartsStatus", res.partial ? "일부 시트만 성공했습니다 — 아래 결과를 확인해 주세요." : "AI 파츠 시트 생성·자동 배치 완료!", 10000);
      showAutoPartsLog(lines);
    } catch (e) {
      flash("autoPartsStatus", `AI 파츠 생성 실패: ${e.message}`, 15000);
      showAutoPartsLog([`[✗] ${e.message}`]);
    } finally {
      btn.disabled = false;
    }
  };

  // 내장 HTML5 Canvas 에디터 버튼 바인딩
  document.querySelectorAll(".ed-tool-btn").forEach((btn) => {
    btn.onclick = () => {
      if (!state.canvasEditor) return;
      state.canvasEditor.tool = btn.dataset.tool;
      document.querySelectorAll(".ed-tool-btn").forEach((x) => x.classList.toggle("primary", x === btn));
    };
  });
  $("ed-color").oninput = (e) => { if (state.canvasEditor) state.canvasEditor.color = e.target.value; };
  $("ed-size").oninput = (e) => { if (state.canvasEditor) state.canvasEditor.brushSize = Number(e.target.value); };
  $("ed-opacity").oninput = (e) => { if (state.canvasEditor) state.canvasEditor.brushOpacity = Number(e.target.value); };
  $("ed-undoBtn").onclick = () => state.canvasEditor?.undo();
  $("ed-redoBtn").onclick = () => state.canvasEditor?.redo();
  $("ed-zoomInBtn").onclick = () => { if (state.canvasEditor) { state.canvasEditor.zoom = Math.min(3, +(state.canvasEditor.zoom + 0.25).toFixed(2)); state.canvasEditor.render(); } };
  $("ed-zoomOutBtn").onclick = () => { if (state.canvasEditor) { state.canvasEditor.zoom = Math.max(0.5, +(state.canvasEditor.zoom - 0.25).toFixed(2)); state.canvasEditor.render(); } };
  $("ed-zoomResetBtn").onclick = () => { if (state.canvasEditor) { state.canvasEditor.zoom = 1; state.canvasEditor.panX = 0; state.canvasEditor.panY = 0; state.canvasEditor.render(); } };
  $("ed-frameSlot").onchange = (e) => { if (state.canvasEditor) { state.canvasEditor.frameSlot = e.target.value; state.canvasEditor.render(); } };
  $("ed-onionSkin").onchange = (e) => { if (state.canvasEditor) { state.canvasEditor.onionSkin = e.target.checked; state.canvasEditor.render(); } };
  $("ed-saveFrameBtn").onclick = () => state.canvasEditor?.saveActiveFrame().catch((e) => flash("ed-status", `저장 오류: ${e.message}`, 6000));
  $("ed-saveLayersBtn").onclick = () => state.canvasEditor?.saveLayerMetadata().catch((e) => flash("ed-status", `저장 오류: ${e.message}`, 6000));
  $("ed-addLayerBtn").onclick = () => state.canvasEditor?.addLayer();
  $("ed-dupLayerBtn").onclick = () => state.canvasEditor?.duplicateActiveLayer();
  $("ed-delLayerBtn").onclick = () => state.canvasEditor?.deleteActiveLayer();
  $("ed-upLayerBtn").onclick = () => state.canvasEditor?.moveActiveLayer(-1);
  $("ed-downLayerBtn").onclick = () => state.canvasEditor?.moveActiveLayer(1);

  // Live2D CLI 리깅 파이프라인 이벤트 (v2.1.0 유지)
  $("rig-sourceKind").onchange = () => {
    const kind = $("rig-sourceKind").value;
    if (kind === "image") {
      $("rig-sourcePath").placeholder = "예: C:\\art\\character.png 또는 character.jpg";
      $("rig-mode").value = "live2d-from-image + psd2live";
    } else if (kind === "parts_dir") {
      $("rig-sourcePath").placeholder = `예: character-pack/${state.packId}/appearance/parts`;
    } else {
      $("rig-sourcePath").placeholder = "예: C:\\art\\character.psd";
      $("rig-mode").value = "psd2live";
    }
  };
  $("fillPackPartsPathBtn").onclick = () => {
    $("rig-sourceKind").value = "parts_dir";
    $("rig-sourcePath").value = `character-pack/${state.packId}/appearance/parts`;
  };
  $("savePipelineConfigBtn").onclick = async () => {
    try {
      const res = await api("/api/pipeline/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          psd2live_cmd: $("rig-psd2liveCmd").value.trim(),
          live2d_from_image_dir: $("rig-l2iDir").value.trim(),
          output_dir: $("rig-outputDir").value.trim(),
          timeout_sec: Number($("rig-timeoutSec").value || 600),
        }),
      });
      renderRigToolBadges(res.tools);
      flash("pipelineConfigStatus", "도구 설정 저장 및 상태 갱신 완료!");
      await loadPipelineStatus({ skipJobSync: true });
    } catch (e) {
      flash("pipelineConfigStatus", `설정 저장 실패: ${e.message}`, 7000);
    }
  };
  $("refreshPipelineBtn").onclick = async () => {
    await loadPipelineStatus({ skipJobSync: true });
    flash("pipelineConfigStatus", "외부 도구 상태를 다시 점검했습니다.");
  };
  $("startRigBtn").onclick = async () => {
    const sourcePath = $("rig-sourcePath").value.trim();
    const mode = $("rig-mode").value || "psd2live";
    const alertBox = $("rigAlertBox");
    if (!sourcePath) {
      alertBox.className = "rig-alert warn";
      alertBox.textContent = "원본 파일(.psd/.png/.jpg) 또는 2D 파츠 폴더 경로를 먼저 입력해 주세요.";
      return;
    }
    alertBox.className = "rig-alert";
    alertBox.textContent = "";
    $("startRigBtn").disabled = true;
    try {
      const res = await api("/api/pipeline/rig/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: state.packId, source_path: sourcePath, mode }),
      });
      renderRigJob(res.job);
      startRigPolling(res.job.job_id);
    } catch (e) {
      $("startRigBtn").disabled = false;
      alertBox.className = "rig-alert err";
      alertBox.textContent = `⚠️ 리깅 시작 실패: ${e.message}`;
    }
  };
  $("cancelRigBtn").onclick = async () => {
    if (!state.rigJobId) return;
    $("cancelRigBtn").disabled = true;
    try {
      const res = await api(`/api/pipeline/rig/cancel/${encodeURIComponent(state.rigJobId)}`, { method: "POST" });
      renderRigJob(res.job);
    } catch (e) {
      $("rigAlertBox").className = "rig-alert err";
      $("rigAlertBox").textContent = `⚠️ 취소 요청 오류: ${e.message}`;
    }
  };

  // 지능 스튜디오 프리셋 CRUD & 도구/기억/지식문서
  $("intel-presetSelect").onchange = (e) => {
    const pid = e.target.value;
    const found = state.presets.find((p) => p.id === pid) || null;
    populateIntelFormFromPreset(found);
  };
  $("intel-newPresetBtn").onclick = () => {
    $("intel-presetSelect").value = "";
    populateIntelFormFromPreset(null);
    flash("intelStatus", "새 에이전트 프리셋 작성 모드입니다.");
  };
  $("intel-appearancePack").onchange = (e) => {
    if (!e.target.value) $("intel-presetMode").value = "headless";
  };
  $("intel-addDocBtn").onclick = () => {
    const title = $("intel-docTitle").value.trim();
    const content = $("intel-docContent").value.trim();
    if (!title || !content) return flash("intelStatus", "지식 문서 제목과 본문을 모두 입력해 주세요.");
    state.editingKnowledgeDocs.push({ title, content });
    $("intel-docTitle").value = "";
    $("intel-docContent").value = "";
    renderKnowledgeDocsList();
  };
  $("intel-clearMemoryBtn").onclick = async () => {
    if (!state.editingPresetId) return flash("intelStatus", "먼저 저장된 프리셋을 선택해 주세요.");
    try {
      const res = await api(`/api/presets/${encodeURIComponent(state.editingPresetId)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ memory: { summary: $("memory-summary").value.trim(), clear_history: true } }),
      });
      await loadPresets();
      populateIntelFormFromPreset(res.preset);
      flash("intelStatus", "프리셋 대화 기록을 초기화했습니다.");
    } catch (e) {
      flash("intelStatus", `초기화 실패: ${e.message}`);
    }
  };
  $("intel-exportMemoryBtn").onclick = () => {
    if (!state.editingPresetId) return flash("intelStatus", "먼저 저장된 프리셋을 선택해 주세요.");
    location.href = `/api/presets/${encodeURIComponent(state.editingPresetId)}/memory/export`;
  };
  $("savePresetBtn").onclick = async () => {
    const pid = $("intel-presetId").value.trim();
    const name = $("intel-presetName").value.trim() || pid;
    if (!pid) return flash("intelStatus", "프리셋 ID를 입력해 주세요 (예: aki-live).");
    const payload = {
      id: pid,
      name,
      description: $("intel-presetDesc").value.trim(),
      mode: $("intel-presetMode").value,
      appearance_pack_id: $("intel-appearancePack").value,
      persona: {
        display_name: $("char-name").value.trim() || name,
        speech_style: $("char-style").value.trim(),
        persona_prompt: $("char-prompt").value.trim(),
        safety_rules: $("char-safety").value.trim(),
        forbidden: $("char-forbidden").value.split(",").map((s) => s.trim()).filter(Boolean),
      },
      memory: { summary: $("memory-summary").value.trim() },
      knowledge_docs: state.editingKnowledgeDocs,
      brain_profile: {
        provider: $("brain-provider").value,
        ollama_url: $("brain-ollamaUrl").value.trim(),
        model: $("brain-model").value.trim(),
        api_base_url: $("brain-apiBaseUrl").value.trim(),
        api_model: $("brain-apiModel").value.trim(),
        api_key_env: $("brain-apiKeyEnv").value.trim() || "VTUBER_API_KEY",
        daily_call_limit: Number($("brain-callLimit").value || 50),
        daily_cost_limit_usd: Number($("brain-costLimit").value || 0.5),
        min_interval_sec: Number($("brain-minInterval").value || 2.0),
      },
      voice_profile: {
        provider: $("voice-provider").value,
        model: $("voice-model").value.trim(),
        rate: Number($("voice-rate").value || 1.05),
        local_endpoint: $("voice-endpoint").value.trim(),
      },
      tools_whitelist: {
        memory_read: $("perm-memoryRead").checked,
        memory_write: $("perm-memoryWrite").checked,
        knowledge_read: $("perm-knowledgeRead").checked,
        tts_speak: $("perm-ttsSpeak").checked,
        obs_control: $("perm-obsControl").checked,
        web_fetch: $("perm-webFetch").checked,
        file_read_workspace: $("perm-fileRead").checked,
        raw_shell: false,
      },
    };
    try {
      const exists = state.presets.some((p) => p.id === pid.toLowerCase());
      const res = exists
        ? await api(`/api/presets/${encodeURIComponent(pid)}`, {
            method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
          })
        : await api("/api/presets", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
          });
      await loadPresets();
      populateIntelFormFromPreset(res.preset);
      flash("intelStatus", `에이전트 프리셋 '${res.preset.name}' 저장 완료! 실행 공간에서 바로 실행할 수 있습니다.`);
    } catch (e) {
      flash("intelStatus", `프리셋 저장 실패: ${e.message}`, 7000);
    }
  };
  $("intel-deletePresetBtn").onclick = async () => {
    if (!state.editingPresetId) return flash("intelStatus", "삭제할 저장된 프리셋을 선택해 주세요.");
    if (!window.confirm(`프리셋 '${state.editingPresetId}'을(를) 삭제할까요?`)) return;
    try {
      await api(`/api/presets/${encodeURIComponent(state.editingPresetId)}`, { method: "DELETE" });
      await loadPresets();
      populateIntelFormFromPreset(null);
      flash("intelStatus", "프리셋을 삭제했습니다.");
    } catch (e) {
      flash("intelStatus", `삭제 실패: ${e.message}`);
    }
  };
  $("savePackFromIntelBtn").onclick = async () => {
    try {
      await api(`/api/packs/${encodeURIComponent(state.packId)}/character`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...(state.pack?.character || {}),
          display_name: $("char-name").value.trim(),
          speech_style: $("char-style").value.trim(),
          persona_prompt: $("char-prompt").value.trim(),
          safety_rules: $("char-safety").value.trim(),
          forbidden: $("char-forbidden").value.split(",").map((s) => s.trim()).filter(Boolean),
        }),
      });
      await api(`/api/packs/${encodeURIComponent(state.packId)}/voice`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...(state.pack?.voice || {}),
          provider: $("voice-provider").value,
          model: $("voice-model").value.trim(),
          rate: Number($("voice-rate").value || 1.05),
          local_endpoint: $("voice-endpoint").value.trim(),
        }),
      });
      flash("intelStatus", `캐릭터 팩 '${state.packId}'에 성격·목소리 동기화 완료!`);
    } catch (e) {
      flash("intelStatus", `팩 동기화 실패: ${e.message}`);
    }
  };

  $("seedQuickPresetBtn").onclick = async () => {
    try {
      const id = `aki-live-${Date.now().toString(36).slice(-3)}`;
      await api("/api/presets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id,
          name: "아키 기본 버튜버",
          description: "로컬 Ollama/오프라인 + Edge-TTS 빠른 시작 프리셋",
          mode: "vtuber",
          appearance_pack_id: state.packId || "aki",
          persona: state.pack?.character || { display_name: "아키" },
          voice_profile: state.pack?.voice || { provider: "edge_tts", model: "ko-KR-SunHiNeural", rate: 1.05 },
        }),
      });
      await loadPresets();
      flash("runSpaceNotice", "기본 버튜버 프리셋을 생성했습니다! 카드의 실행 버튼을 눌러 시작하세요.");
    } catch (e) {
      flash("runSpaceNotice", `생성 실패: ${e.message}`);
    }
  };
  $("stopActivePresetBtn").onclick = async () => {
    if (!state.activePreset) return;
    await api(`/api/presets/${encodeURIComponent(state.activePreset.preset_id)}/stop`, { method: "POST" });
    applyActivePresetUI(null);
    renderPresetCards();
    flash("runSpaceNotice", "에이전트 실행을 중지했습니다.");
  };

  // 음성/두뇌 테스트 & 채팅
  $("voice-rate").oninput = (e) => { $("val-voiceRate").textContent = e.target.value; };
  $("testVoiceBtn").onclick = async () => {
    try {
      const res = await api("/api/speak-test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: state.packId, text: $("voiceTestText").value.trim(), emotion: "happy" }),
      });
      playSpeakAudio(res);
      flash("voiceStatus", res.notice || `재생 완료 (${res.tts_provider})`);
    } catch (e) {
      flash("voiceStatus", `음성 테스트 실패: ${e.message}`);
    }
  };
  $("checkOllamaBtn").onclick = async () => {
    $("ollamaStatus").textContent = "확인 중...";
    try {
      const res = await api(`/api/ollama-check?url=${encodeURIComponent($("brain-ollamaUrl").value.trim())}`);
      $("ollamaStatus").textContent = res.connected ? `연결됨 (${res.models.join(", ") || "모델 없음"})` : "미연결 (오프라인 폴백)";
    } catch (e) {
      $("ollamaStatus").textContent = `확인 오류: ${e.message}`;
    }
  };
  $("sendBtn").onclick = sendChat;
  $("chatInput").onkeydown = (e) => { if (e.key === "Enter") sendChat(); };

  // 설정: PC 시작 시 자동 실행 · 환경 점검 · 업데이트 · 팩 관리
  $("saveAutostartBtn").onclick = async () => {
    try {
      const res = await api("/api/autostart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          enabled: $("auto-enabled").checked,
          preset_id: $("auto-presetId").value,
          minimized: $("auto-minimized").checked,
        }),
      });
      flash("autostartStatus", res.message || "자동 실행 설정을 저장했습니다.", 7000);
      await loadAutostart();
    } catch (e) {
      flash("autostartStatus", `자동 실행 저장 실패: ${e.message}`, 7000);
    }
  };
  $("recheckEnvBtn").onclick = loadEnvCheck;
  $("viewLogsBtn").onclick = async () => {
    const box = $("recentLogBox");
    if (box.style.display === "block") { box.style.display = "none"; return; }
    try {
      const res = await api("/api/logs/recent?lines=60");
      box.textContent = res.log_file
        ? `[로그 파일: ${res.log_file}]\n` + (res.lines || []).join("\n")
        : "저장된 로그 파일이 아직 없습니다.";
      box.style.display = "block";
    } catch (e) {
      flash("setupStatus", `로그 조회 실패: ${e.message}`);
    }
  };
  $("saveUpdaterBtn").onclick = async () => {
    try {
      const saved = await api("/api/app-config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          updater: {
            enabled: $("upd-enabled").checked,
            manifest_url: $("upd-manifestUrl").value.trim(),
            token_env: $("upd-tokenEnv").value.trim() || "VTUBER_GITHUB_TOKEN",
            auto_apply: $("upd-autoApply").checked,
          },
        }),
      });
      state.appConfig = saved;
      flash("updaterStatus", "업데이트 설정을 저장하고 즉시 반영했습니다!");
    } catch (e) {
      flash("updaterStatus", `설정 저장 실패: ${e.message}`);
    }
  };
  $("checkUpdateBtn").onclick = () => checkForUpdates({ silent: false });
  $("applyUpdateBtn").onclick = () => applyPendingUpdate({ skipConfirm: false });
  $("createPackBtn").onclick = async () => {
    const id = $("newPackId").value.trim();
    const name = $("newPackName").value.trim();
    if (!id || !name) return flash("setupStatus", "팩 ID와 이름을 모두 입력하세요.");
    try {
      const created = await api("/api/packs", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: id, display_name: name, clone_from: state.packId }),
      });
      await loadPacksList();
      await loadPack(created.id);
      flash("setupStatus", `'${name}' 캐릭터 팩 생성 완료!`);
    } catch (e) { flash("setupStatus", `오류: ${e.message}`); }
  };
  $("exportPackBtn").onclick = () => { location.href = `/api/packs/${encodeURIComponent(state.packId)}/export`; };
}

async function init() {
  try {
    const params = new URLSearchParams(location.search);
    const health = await api("/api/health");
    if (health.version) {
      $("appVersionBadge").textContent = `v${health.version}`;
      document.title = `AI 버튜버 제작 툴 v${health.version}`;
    }
    state.packId = params.get("pack") || health.default_pack || "aki";
    state.textOnly = params.get("text") === "1" || health.text_only;
    state.isStudioPopup = params.get("view") === "studio";

    if ($("avatarCanvas")) state.runRenderer = new window.AvatarRenderer($("avatarCanvas"));
    if ($("studioAvatarCanvas")) state.studioRenderer = new window.AvatarRenderer($("studioAvatarCanvas"));
    if ($("studioEditorCanvas") && window.StudioCanvasEditor) {
      state.canvasEditor = new window.StudioCanvasEditor({
        displayCanvas: $("studioEditorCanvas"),
        getPackId: () => state.packId,
        api,
        escapeHtml,
        onSaved: () => loadStudioChecklist().catch(() => {}),
        onStatus: (m) => flash("ed-status", m, 5000),
      });
    }
    if (window.SetupWizardController) {
      state.setupWizard = new window.SetupWizardController({
        api,
        escapeHtml,
        showView,
      });
    }

    bindEvents();
    initMic();
    connectWS();
    await loadAppConfig();
    await loadPacksList();
    await loadPresets();
    await loadPack(state.packId);
    await loadAutostart();
    await loadEnvCheck();
    if (state.setupWizard) {
      state.setupWizard.refresh().catch(() => {});
    }

    const initView = params.get("view") || (params.get("preset") || health.startup_preset ? "run" : "home");
    if (initView === "studio") {
      document.title = `생성 스튜디오 — AI 버튜버 제작 툴 v${health.version || "2.4.0"}`;
      showView("studio");
      showStudioTab(params.get("tab") || "appearance");
    } else {
      showView(initView);
    }

    if (state.appConfig?.updater?.enabled && !state.isStudioPopup) {
      checkForUpdates({ silent: true });
    }
  } catch (e) {
    flash("runtimeNotice", `초기화 오류: ${e.message}`, 0);
  }
}

init();
