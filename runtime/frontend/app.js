const state = {
  packId: "aki",
  pack: null,
  ws: null,
  renderer: null,
  textOnly: false,
  appConfig: null,
  pendingUpdate: null,
  pipelineStatus: null,
  rigJobId: "",
  rigPollTimer: null,
};
const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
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

function speakBrowserFallback(text, visemes) {
  if (visemes) state.renderer.playVisemes(visemes);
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

/** Bug #2 & #6: 실제 오디오 재생 시간(duration/currentTime)에 맞춰 립싱크하고, 오류/빈 오디오 시 브라우저 폴백 */
function playSpeakAudio(msg) {
  if (msg.audio_url) {
    const audio = $("ttsAudio");
    audio.onloadedmetadata = () => {
      if (isFinite(audio.duration) && audio.duration > 0) {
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
    audio.onerror = () => speakBrowserFallback(msg.text, msg.visemes);
    audio.src = msg.audio_url;
    state.renderer.playVisemesWithAudio(msg.visemes, audio);
    audio.play().catch(() => speakBrowserFallback(msg.text, msg.visemes));
  } else if (msg.fallback_browser_tts) {
    speakBrowserFallback(msg.text, msg.visemes);
  } else if (msg.visemes) {
    state.renderer.playVisemes(msg.visemes);
  }
}

function highlightEmotion(em) {
  document.querySelectorAll("#emotionRow .chip").forEach((b) => {
    b.classList.toggle("active", b.dataset.emotion === em);
  });
}

function appendChat(role, text, meta = "") {
  const box = $("chatLog");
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
        state.renderer.setEmotion(msg.emotion);
        highlightEmotion(msg.emotion);
      } else if (msg.type === "speak") {
        state.renderer.setEmotion(msg.emotion);
        highlightEmotion(msg.emotion);
        $("subtitleBox").textContent = msg.text;
        $("lastEngineBadge").textContent = `엔진: ${msg.engine || "-"} · ${msg.latency_ms ?? "-"}ms`;
      }
    } catch {}
  };
  state.ws = ws;
}

async function loadPacksList() {
  const data = await api("/api/packs");
  const sel = $("packSelect");
  sel.innerHTML = "";
  data.packs.forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = `${p.display_name} (${p.id})`;
    sel.appendChild(opt);
  });
  sel.value = state.packId;
}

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
    if (job.stage === "done") {
      pill.classList.add("done");
    } else if (job.stage === "failed") {
      if (st === "done") pill.classList.add("failed");
    } else if (job.stage === "canceled") {
      if (st === "done") pill.classList.add("canceled");
    } else if (curIdx >= 0) {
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
    if ($("rig-psd2liveCmd") && document.activeElement !== $("rig-psd2liveCmd")) {
      $("rig-psd2liveCmd").value = cfg.psd2live_cmd || "";
    }
    if ($("rig-l2iDir") && document.activeElement !== $("rig-l2iDir")) {
      $("rig-l2iDir").value = cfg.live2d_from_image_dir || "";
    }
    if ($("rig-outputDir") && document.activeElement !== $("rig-outputDir")) {
      $("rig-outputDir").value = cfg.output_dir || "";
    }
    if ($("rig-timeoutSec") && document.activeElement !== $("rig-timeoutSec")) {
      $("rig-timeoutSec").value = cfg.timeout_sec ?? 600;
    }

    if (!skipJobSync) {
      const latest = st.rigging?.latest_job || null;
      renderRigJob(latest);
      if (latest && latest.status === "running") {
        startRigPolling(latest.job_id);
      } else {
        stopRigPolling();
      }
    }
  } catch (e) {
    box.textContent = `파이프라인 상태 조회 오류: ${e.message}`;
  }
}

async function loadPack(packId) {
  state.packId = packId;
  const pack = await api(`/api/packs/${encodeURIComponent(packId)}`);
  state.pack = pack;
  state.renderer.setPack(pack);
  $("stagePackName").textContent = `캐릭터: ${pack.character?.display_name || packId}`;

  const ps = pack.parts_status || {};
  const banner = $("partsWarningBanner");
  if (ps.warning) {
    banner.style.display = "block";
    banner.textContent = "⚠️ " + ps.warning;
    $("partsStatusBox").innerHTML = `<strong>상태:</strong> 기본 벡터 폴백 중<br/>${escapeHtml(ps.warning)}`;
  } else {
    banner.style.display = "none";
    $("partsStatusBox").innerHTML = `<strong>상태:</strong> 실제 2D 컷팅 파츠 연결됨 (${escapeHtml(ps.total_pngs)}장 로드 완료)<br/>위치: ${escapeHtml(ps.parts_dir)}`;
  }

  const a = pack.appearance || {};
  ["eyeSize", "mouthSize", "headTilt", "breathAmount", "hairSway", "blinkRate"].forEach((k) => {
    const el = $(`rig-${k}`);
    if (el && a[k] !== undefined) { el.value = a[k]; $(`val-${k}`).textContent = el.value; }
  });

  const v = pack.voice || {};
  $("voice-provider").value = v.provider || "edge_tts";
  $("voice-model").value = v.model || "ko-KR-SunHiNeural";
  $("voice-rate").value = v.rate ?? 1.05;
  $("val-voiceRate").textContent = $("voice-rate").value;
  $("voice-endpoint").value = v.local_endpoint || "http://127.0.0.1:9880";

  const c = pack.character || {};
  $("char-name").value = c.display_name || "";
  $("char-style").value = c.speech_style || "";
  $("char-prompt").value = c.persona_prompt || "";
  $("char-safety").value = c.safety_rules || "";
  $("char-forbidden").value = Array.isArray(c.forbidden) ? c.forbidden.join(", ") : (c.forbidden || "");

  const b = pack.brain || {};
  $("brain-provider").value = b.provider || "ollama";
  $("brain-ollamaUrl").value = b.ollama_url || "http://127.0.0.1:11434";
  $("brain-model").value = b.model || "qwen2.5:7b";
  $("brain-apiBaseUrl").value = b.api_base_url || "https://generativelanguage.googleapis.com/v1beta/openai";
  $("brain-apiModel").value = b.api_model || "gemini-2.0-flash";
  $("brain-apiKey").value = b.api_key || "";
  $("brain-callLimit").value = b.daily_call_limit ?? 50;
  $("brain-costLimit").value = b.daily_cost_limit_usd ?? 0.5;
  $("brain-minInterval").value = b.min_interval_sec ?? 2.0;
  const u = b.daily_usage || {};
  $("usageInfo").textContent = `오늘 API 사용량: ${u.api_calls || 0}회 / $${Number(u.estimated_cost_usd || 0).toFixed(3)} (상한 ${b.daily_call_limit ?? 50}회 / $${b.daily_cost_limit_usd ?? 0.5})`;

  const m = pack.memory || {};
  $("memory-summary").value = m.summary || "";
  $("chatLog").innerHTML = "";
  (m.history || []).slice(-12).forEach((h) => appendChat(h.role, h.content, h.emotion ? `감정: ${h.emotion}` : ""));
  await loadPipelineStatus();
}

async function loadAppConfig() {
  try {
    const cfg = await api("/api/app-config");
    state.appConfig = cfg;
    const upd = cfg.updater || {};
    $("upd-enabled").checked = upd.enabled !== false;
    $("upd-manifestUrl").value = upd.manifest_url || "https://api.github.com/repos/seabar18lom-alt/ai-vtuber-tool/releases/latest";
    $("upd-tokenEnv").value = upd.token_env || "VTUBER_GITHUB_TOKEN";
    $("upd-autoApply").checked = Boolean(upd.auto_apply);
  } catch (e) {
    flash("updaterStatus", `앱 설정 로드 실패: ${e.message}`, 6000);
  }
}

async function checkForUpdates({ silent = false } = {}) {
  if (!silent) {
    $("updaterStatus").textContent = "업데이트 확인 중...";
  }
  try {
    const res = await api("/api/updater/check");
    if (res.has_update) {
      state.pendingUpdate = res;
      $("updaterStatus").textContent = res.message;
      $("applyUpdateBtn").style.display = "inline-block";
      $("updateBannerText").textContent = `🚀 ${res.message} (character-pack · 설정 · 로그는 보존됩니다)`;
      $("updateBanner").style.display = "block";
      if (state.appConfig?.updater?.auto_apply) {
        await applyPendingUpdate({ skipConfirm: true });
      }
    } else {
      state.pendingUpdate = null;
      $("applyUpdateBtn").style.display = "none";
      if (!silent) {
        $("updaterStatus").textContent = res.message || "현재 최신 버전입니다.";
      }
    }
  } catch (e) {
    if (!silent) {
      $("updaterStatus").textContent = `업데이트 확인 오류: ${e.message}`;
    }
  }
}

async function applyPendingUpdate({ skipConfirm = false } = {}) {
  const targetVer = state.pendingUpdate?.latest_version || "최신 버전";
  if (!skipConfirm) {
    const ok = window.confirm(
      `새 버전 ${targetVer}을(를) 다운로드·SHA-256 검증 후 적용할까요?\n` +
      `(character-pack, config/app_config.json, logs는 보존됩니다)`
    );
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

async function sendChat() {
  const input = $("chatInput");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  appendChat("user", text);
  $("runtimeNotice").textContent = "응답 생성 중...";
  try {
    const res = await api("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pack_id: state.packId, text }),
    });
    appendChat("assistant", res.reply, `감정: ${res.emotion} · ${res.engine} · ${res.tts_provider} · ${res.latency_ms}ms`);
    $("runtimeNotice").textContent = res.notice || "";
    playSpeakAudio(res);
  } catch (e) {
    $("runtimeNotice").textContent = `오류: ${e.message}`;
  }
}

function initMic() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const btn = $("micBtn");
  if (state.textOnly || !SR) {
    btn.onclick = () => {
      $("runtimeNotice").textContent = "마이크 음성인식은 Chrome/Edge에서 지원됩니다. 지금은 텍스트 입력창으로 바로 테스트할 수 있습니다.";
    };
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
  rec.onerror = () => { $("runtimeNotice").textContent = "마이크 입력 오류 — 텍스트 모드로 계속 테스트할 수 있습니다."; };
  rec.onend = () => { listening = false; btn.textContent = "🎤 말하기"; };
}

async function loadEnvCheck() {
  const box = $("envCheckBox");
  box.textContent = "환경 점검 실행 중...";
  try {
    const res = await api(`/api/check-env?pack=${encodeURIComponent(state.packId)}`);
    const labelMap = { OK: "정상", WARN: "안내", FAIL: "실패" };
    const rows = (res.checks || []).map((c) => {
      const tag = labelMap[c.status] || c.status;
      let html = `<div style="margin-bottom:4px;"><strong>[${escapeHtml(tag)}] ${escapeHtml(c.name)}:</strong> ${escapeHtml(c.detail)}`;
      if (c.status !== "OK" && c.cause) {
        html += `<div style="padding-left:14px;font-size:12px;color:var(--muted);">원인: ${escapeHtml(c.cause)}</div>`;
      }
      if (c.status !== "OK" && c.fix) {
        html += `<div style="padding-left:14px;font-size:12px;color:var(--muted);">해결: ${escapeHtml(c.fix)}</div>`;
      }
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

function bindEvents() {
  document.querySelectorAll(".tab").forEach((t) => {
    t.onclick = () => {
      document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((x) => x.classList.remove("active"));
      t.classList.add("active");
      $(`tab-${t.dataset.tab}`).classList.add("active");
    };
  });
  $("packSelect").onchange = async (e) => {
    try {
      await loadPack(e.target.value);
      await loadEnvCheck();
    } catch (err) {
      flash("runtimeNotice", `팩 전환 실패: ${err.message}`);
    }
  };
  $("copyObsBtn").onclick = async () => {
    const url = `${location.origin}/obs?pack=${encodeURIComponent(state.packId)}`;
    try {
      await navigator.clipboard.writeText(url);
      $("copyObsBtn").textContent = "복사됨!";
      setTimeout(() => { $("copyObsBtn").textContent = "OBS 주소 복사"; }, 1800);
    } catch {
      window.prompt("OBS 브라우저 소스 주소를 복사하세요:", url);
    }
  };
  $("topCheckUpdateBtn").onclick = async () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x.dataset.tab === "setup"));
    document.querySelectorAll(".tab-panel").forEach((x) => x.classList.toggle("active", x.id === "tab-setup"));
    await checkForUpdates({ silent: false });
  };
  $("bannerApplyUpdateBtn").onclick = () => applyPendingUpdate({ skipConfirm: false });
  $("bannerDismissBtn").onclick = () => { $("updateBanner").style.display = "none"; };

  document.querySelectorAll("#emotionRow .chip").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await api("/api/emotion", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pack_id: state.packId, emotion: btn.dataset.emotion }),
        });
      } catch (e) {
        flash("runtimeNotice", `감정 변경 오류: ${e.message}`);
      }
    };
  });
  $("sendBtn").onclick = sendChat;
  $("chatInput").onkeydown = (e) => { if (e.key === "Enter") sendChat(); };

  ["eyeSize", "mouthSize", "headTilt", "breathAmount", "hairSway", "blinkRate"].forEach((k) => {
    $(`rig-${k}`).oninput = (e) => {
      $(`val-${k}`).textContent = e.target.value;
      state.renderer.setRigging({ [k]: Number(e.target.value) });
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

  if ($("rig-sourceKind")) {
    $("rig-sourceKind").onchange = () => {
      const kind = $("rig-sourceKind").value;
      const srcInput = $("rig-sourcePath");
      const modeSel = $("rig-mode");
      if (kind === "image") {
        if (srcInput) srcInput.placeholder = "예: C:\\art\\character.png 또는 character.jpg";
        if (modeSel) modeSel.value = "live2d-from-image + psd2live";
      } else if (kind === "parts_dir") {
        if (srcInput) srcInput.placeholder = `예: character-pack/${state.packId}/appearance/parts`;
      } else {
        if (srcInput) srcInput.placeholder = "예: C:\\art\\character.psd";
        if (modeSel) modeSel.value = "psd2live";
      }
    };
  }
  if ($("fillPackPartsPathBtn")) {
    $("fillPackPartsPathBtn").onclick = () => {
      if ($("rig-sourceKind")) $("rig-sourceKind").value = "parts_dir";
      if ($("rig-sourcePath")) $("rig-sourcePath").value = `character-pack/${state.packId}/appearance/parts`;
    };
  }
  if ($("savePipelineConfigBtn")) {
    $("savePipelineConfigBtn").onclick = async () => {
      try {
        const res = await api("/api/pipeline/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            psd2live_cmd: ($("rig-psd2liveCmd")?.value || "").trim(),
            live2d_from_image_dir: ($("rig-l2iDir")?.value || "").trim(),
            output_dir: ($("rig-outputDir")?.value || "").trim(),
            timeout_sec: Number($("rig-timeoutSec")?.value || 600),
          }),
        });
        renderRigToolBadges(res.tools);
        flash("pipelineConfigStatus", "도구 설정 저장 및 상태 갱신 완료!");
        await loadPipelineStatus({ skipJobSync: true });
      } catch (e) {
        flash("pipelineConfigStatus", `설정 저장 실패: ${e.message}`, 7000);
      }
    };
  }
  if ($("refreshPipelineBtn")) {
    $("refreshPipelineBtn").onclick = async () => {
      await loadPipelineStatus({ skipJobSync: true });
      flash("pipelineConfigStatus", "외부 도구 상태를 다시 점검했습니다.");
    };
  }
  if ($("startRigBtn")) {
    $("startRigBtn").onclick = async () => {
      const sourcePath = ($("rig-sourcePath")?.value || "").trim();
      const mode = $("rig-mode")?.value || "psd2live";
      const alertBox = $("rigAlertBox");
      if (!sourcePath) {
        if (alertBox) {
          alertBox.className = "rig-alert warn";
          alertBox.textContent = "원본 파일(.psd/.png/.jpg) 또는 2D 파츠 폴더 경로를 먼저 입력해 주세요.";
        }
        return;
      }
      if (alertBox) { alertBox.className = "rig-alert"; alertBox.textContent = ""; }
      $("startRigBtn").disabled = true;
      try {
        const res = await api("/api/pipeline/rig/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            pack_id: state.packId,
            source_path: sourcePath,
            mode,
          }),
        });
        renderRigJob(res.job);
        startRigPolling(res.job.job_id);
      } catch (e) {
        $("startRigBtn").disabled = false;
        if (alertBox) {
          alertBox.className = "rig-alert err";
          alertBox.textContent = `⚠️ 리깅 시작 실패: ${e.message}`;
        }
      }
    };
  }
  if ($("cancelRigBtn")) {
    $("cancelRigBtn").onclick = async () => {
      if (!state.rigJobId) return;
      $("cancelRigBtn").disabled = true;
      try {
        const res = await api(`/api/pipeline/rig/cancel/${encodeURIComponent(state.rigJobId)}`, {
          method: "POST",
        });
        renderRigJob(res.job);
      } catch (e) {
        const alertBox = $("rigAlertBox");
        if (alertBox) {
          alertBox.className = "rig-alert err";
          alertBox.textContent = `⚠️ 취소 요청 오류: ${e.message}`;
        }
      }
    };
  }

  $("voice-rate").oninput = (e) => { $("val-voiceRate").textContent = e.target.value; };
  $("saveVoiceBtn").onclick = async () => {
    try {
      const data = {
        ...(state.pack.voice || {}),
        provider: $("voice-provider").value,
        model: $("voice-model").value.trim(),
        rate: Number($("voice-rate").value),
        local_endpoint: $("voice-endpoint").value.trim(),
      };
      state.pack = await api(`/api/packs/${encodeURIComponent(state.packId)}/voice`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
      });
      flash("voiceStatus", "목소리 설정 저장 완료!");
    } catch (e) {
      flash("voiceStatus", `저장 실패: ${e.message}`);
    }
  };
  $("testVoiceBtn").onclick = async () => {
    try {
      const res = await api("/api/speak-test", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pack_id: state.packId, text: $("voiceTestText").value.trim(), emotion: "happy" }),
      });
      playSpeakAudio(res);
      flash("voiceStatus", res.notice || `재생 완료 (${res.tts_provider})`);
    } catch (e) {
      flash("voiceStatus", `음성 테스트 실패: ${e.message}`);
    }
  };

  $("saveCharacterBtn").onclick = async () => {
    try {
      const data = {
        ...(state.pack.character || {}),
        display_name: $("char-name").value.trim(),
        speech_style: $("char-style").value.trim(),
        persona_prompt: $("char-prompt").value.trim(),
        safety_rules: $("char-safety").value.trim(),
        forbidden: $("char-forbidden").value.split(",").map((s) => s.trim()).filter(Boolean),
      };
      state.pack = await api(`/api/packs/${encodeURIComponent(state.packId)}/character`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
      });
      await loadPacksList();
      flash("characterStatus", "성격 설정 저장 완료!");
    } catch (e) {
      flash("characterStatus", `저장 실패: ${e.message}`);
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

  /** Bug #7: 저장 전 최신 팩을 다시 조회해 stale history/daily_usage 덮어쓰기 방지 */
  $("saveBrainBtn").onclick = async () => {
    try {
      const latest = await api(`/api/packs/${encodeURIComponent(state.packId)}`);
      const brainData = {
        ...(latest.brain || {}),
        provider: $("brain-provider").value,
        ollama_url: $("brain-ollamaUrl").value.trim(),
        model: $("brain-model").value.trim(),
        api_base_url: $("brain-apiBaseUrl").value.trim(),
        api_model: $("brain-apiModel").value.trim(),
        api_key: $("brain-apiKey").value.trim(),
        daily_call_limit: Number($("brain-callLimit").value || 50),
        daily_cost_limit_usd: Number($("brain-costLimit").value || 0.5),
        min_interval_sec: Number($("brain-minInterval").value || 2.0),
      };
      const memData = {
        ...(latest.memory || {}),
        summary: $("memory-summary").value.trim(),
      };
      await api(`/api/packs/${encodeURIComponent(state.packId)}/brain`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(brainData),
      });
      state.pack = await api(`/api/packs/${encodeURIComponent(state.packId)}/memory`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(memData),
      });
      flash("brainStatus", "두뇌 및 기억 저장 완료! (기존 대화 기록·사용량 보존됨)");
    } catch (e) {
      flash("brainStatus", `저장 실패: ${e.message}`);
    }
  };

  $("recheckEnvBtn").onclick = loadEnvCheck;
  $("viewLogsBtn").onclick = async () => {
    const box = $("recentLogBox");
    if (box.style.display === "block") {
      box.style.display = "none";
      return;
    }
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
    state.renderer = new window.AvatarRenderer($("avatarCanvas"));
    bindEvents();
    initMic();
    connectWS();
    await loadAppConfig();
    await loadPacksList();
    await loadPack(state.packId);
    await loadEnvCheck();
    if (state.appConfig?.updater?.enabled) {
      checkForUpdates({ silent: true });
    }
  } catch (e) {
    flash("runtimeNotice", `초기화 오류: ${e.message}`, 0);
  }
}
init();
