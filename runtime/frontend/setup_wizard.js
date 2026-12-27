/* AI 버튜버 제작 툴 v2.3.0 — PC 사양 진단 · 화이트리스트 원클릭 설치 마법사 · 외부 오픈소스 동의 팝업 */
window.SetupWizardController = class SetupWizardController {
  constructor(opts) {
    this.api = opts.api;
    this.escapeHtml = opts.escapeHtml;
    this.showView = opts.showView;
    this.onComponentsLoaded = opts.onComponentsLoaded || (() => {});

    this.hardware = null;
    this.catalog = null;
    this.jobId = "";
    this.pollTimer = null;
    this.pendingInstallPayload = null;
    this._bindEvents();
  }

  $(id) { return document.getElementById(id); }

  _stopPolling() {
    if (this.pollTimer) {
      clearTimeout(this.pollTimer);
      this.pollTimer = null;
    }
  }

  async refresh() {
    try {
      const [hw, cat] = await Promise.all([
        this.api("/api/setup/hardware"),
        this.api("/api/setup/catalog"),
      ]);
      this.hardware = hw;
      this.catalog = cat;
      this._renderHardware(hw);
      this._renderCatalog(cat, hw);
      this._applyComponentsState(hw.components || { runtime: true, studio: true });
      this.onComponentsLoaded(hw.components || { runtime: true, studio: true });
    } catch (e) {
      const box = this.$("wizardRecBox");
      if (box) box.textContent = `사양 진단 오류: ${e.message}`;
    }
  }

  _applyComponentsState(comp) {
    const studioInstalled = comp.studio !== false;
    const cardBadge = this.$("studioNeedInstallBadge");
    const navBadge = this.$("navStudioNeedBadge");
    const notice = this.$("homeStudioOnlyNotice");

    if (cardBadge) cardBadge.style.display = studioInstalled ? "none" : "inline-block";
    if (navBadge) navBadge.style.display = studioInstalled ? "none" : "inline-block";
    if (notice) {
      if (!studioInstalled) {
        notice.style.display = "block";
        notice.textContent =
          "ℹ️ 현재 '에이전트 실행기 전용' 구성(components.json: studio=false)으로 설치되어 있습니다. " +
          "AI 생성 스튜디오를 사용하려면 AI-VTuber-Tool-Setup.exe를 다시 실행해 'AI 생성 스튜디오' 구성 요소를 선택 설치하세요.";
      } else {
        notice.style.display = "none";
      }
    }
  }

  _renderHardware(hw) {
    const cpu = hw.cpu || {};
    const gpu = hw.gpu || {};
    const rec = hw.recommendation || {};
    const vramText = gpu.detected ? `${gpu.vram_gb} GB (${gpu.vram_mb} MB)` : "전용 NVIDIA GPU 없음";

    const homeBanner = this.$("homeHardwareSummary");
    if (homeBanner) {
      homeBanner.textContent =
        `감지 사양: CPU ${cpu.cores || "-"}코어 · RAM ${hw.ram_gb ?? "-"}GB · ` +
        `GPU ${gpu.name || "없음"} (${vramText}) · 여유 디스크 ${hw.disk_free_gb ?? "-"}GB → 추천 등급: ${rec.tier_label || rec.tier}`;
    }

    const statsEl = this.$("wizardSpecGrid");
    if (statsEl) {
      statsEl.innerHTML =
        `<div class="spec-card"><div class="spec-label">CPU</div><div class="spec-val">${this.escapeHtml(cpu.cores || "-")} 코어</div></div>` +
        `<div class="spec-card"><div class="spec-label">RAM</div><div class="spec-val">${this.escapeHtml(hw.ram_gb ?? "-")} GB</div></div>` +
        `<div class="spec-card"><div class="spec-label">GPU / VRAM</div><div class="spec-val">${this.escapeHtml(gpu.name || "미감지")}<br/><small style="color:var(--muted);">${this.escapeHtml(vramText)}</small></div></div>` +
        `<div class="spec-card"><div class="spec-label">남은 디스크</div><div class="spec-val">${this.escapeHtml(hw.disk_free_gb ?? "-")} GB</div></div>`;
    }

    const recBox = this.$("wizardRecBox");
    if (recBox) {
      const warnHtml = rec.disk_warning
        ? `<div style="margin-top:6px;color:var(--warn);">⚠️ ${this.escapeHtml(rec.disk_warning)}</div>`
        : "";
      recBox.innerHTML =
        `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">` +
        `  <strong>추천 등급: ${this.escapeHtml(rec.tier_label || rec.tier)}</strong>` +
        `  <span class="badge ok">예상 용량: ${this.escapeHtml(rec.estimated_disk_label || "-")}</span>` +
        `</div>` +
        `<div style="margin-top:6px;">${this.escapeHtml(rec.reason || "")}</div>` +
        `<div style="margin-top:4px;font-size:12.5px;color:var(--muted);">권장 구성: ${this.escapeHtml(rec.recommended_summary || "")}</div>` +
        warnHtml;
    }

    const modelSel = this.$("wizardModelTag");
    if (modelSel && rec.recommended_model_tag) {
      modelSel.value = rec.recommended_model_tag;
    }
  }

  _renderCatalog(cat, hw) {
    const listEl = this.$("wizardCatalogList");
    if (!listEl) return;
    const recItems = new Set((hw?.recommendation?.recommended_items) || []);
    const items = Array.isArray(cat?.items) ? cat.items : [];
    listEl.innerHTML = "";

    items.forEach((item) => {
      const installed = Boolean(item.status?.installed);
      const isRec = recItems.has(item.id);
      const isThirdParty = Boolean(item.requires_third_party_consent);

      const row = document.createElement("label");
      row.className = `wizard-item ${isThirdParty ? "third-party" : ""}`;

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "wizard-item-cb";
      cb.value = item.id;
      cb.checked = isRec && !installed;

      const body = document.createElement("div");
      body.style.flex = "1";
      const badges = [];
      badges.push(installed
        ? `<span class="badge ok">설치됨</span>`
        : `<span class="badge">미설치</span>`);
      if (isRec) badges.push(`<span class="badge ok">추천</span>`);
      if (isThirdParty) badges.push(`<span class="badge warn">외부 오픈소스 · 동의 필요</span>`);
      badges.push(`<span class="badge">${this.escapeHtml(item.estimated_size_label || "")}</span>`);

      body.innerHTML =
        `<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">` +
        `  <strong>${this.escapeHtml(item.name)}</strong>` +
        `  <span style="display:flex;gap:4px;flex-wrap:wrap;">${badges.join("")}</span>` +
        `</div>` +
        `<div style="font-size:12px;color:var(--muted);margin-top:2px;">${this.escapeHtml(item.description || "")}</div>` +
        `<div style="font-size:11.5px;color:var(--muted);margin-top:2px;">출처: <code>${this.escapeHtml(item.source_url || "")}</code> · 상태: ${this.escapeHtml(item.status?.detail || "")}</div>`;

      row.appendChild(cb);
      row.appendChild(body);
      listEl.appendChild(row);
    });
  }

  _selectedItems() {
    return Array.from(document.querySelectorAll(".wizard-item-cb:checked")).map((el) => el.value);
  }

  _selectRecommended() {
    const recSet = new Set((this.hardware?.recommendation?.recommended_items) || []);
    document.querySelectorAll(".wizard-item-cb").forEach((cb) => {
      cb.checked = recSet.has(cb.value);
    });
    const modelSel = this.$("wizardModelTag");
    if (modelSel && this.hardware?.recommendation?.recommended_model_tag) {
      modelSel.value = this.hardware.recommendation.recommended_model_tag;
    }
  }

  _openThirdPartyModal(selectedIds) {
    const modal = this.$("thirdPartyConsentModal");
    const listBox = this.$("consentItemsSummary");
    const c1 = this.$("consentCheck1");
    const c2 = this.$("consentCheck2");
    const okBtn = this.$("consentConfirmBtn");
    if (!modal || !listBox || !c1 || !c2 || !okBtn) return;

    const tpItems = (this.catalog?.items || []).filter(
      (it) => it.requires_third_party_consent && selectedIds.includes(it.id)
    );
    listBox.innerHTML = tpItems
      .map((it) =>
        `<div style="margin-bottom:6px;padding:7px 9px;background:var(--bg);border:1px solid var(--border);border-radius:8px;">` +
        `<strong>${this.escapeHtml(it.name)}</strong><br/>` +
        `<small style="color:var(--muted);">출처: ${this.escapeHtml(it.source_url)}<br/>` +
        `예상 용량: ${this.escapeHtml(it.estimated_size_label)} · 저장 위치: tools/${this.escapeHtml(it.install_subdir || it.id)} · 예상 시간: ${this.escapeHtml(it.estimated_time || "-")}<br/>` +
        `라이선스: ${this.escapeHtml(it.license_note || "원작자 저장소 정책 준수")}</small></div>`
      )
      .join("");

    c1.checked = false;
    c2.checked = false;
    okBtn.disabled = true;
    modal.style.display = "flex";
  }

  _closeThirdPartyModal() {
    const modal = this.$("thirdPartyConsentModal");
    if (modal) modal.style.display = "none";
  }

  _renderJob(job) {
    const logBox = this.$("wizardLogBox");
    const statusBox = this.$("wizardJobStatus");
    const startBtn = this.$("wizardStartInstallBtn");
    const cancelBtn = this.$("wizardCancelInstallBtn");
    if (!logBox) return;

    const isRunning = job && job.status === "running";
    if (startBtn) startBtn.disabled = Boolean(isRunning);
    if (cancelBtn) cancelBtn.disabled = !isRunning;

    if (statusBox && job) {
      const label = {
        running: "설치 진행 중",
        done: "설치 완료",
        failed: "일부 실패 (로그 확인)",
        canceled: "사용자 중지됨",
        unsupported: "현재 OS 미지원 안내",
      }[job.status] || job.status;
      statusBox.textContent = `작업 ${job.job_id} · 상태: ${label} (${job.progress ?? 0}%)${job.error ? ` — ${job.error}` : ""}`;
    }

    // XSS 방지: 로그는 반드시 textContent로만 렌더링
    const lines = Array.isArray(job?.logs) ? job.logs : [];
    logBox.textContent = lines.length ? lines.join("\n") : "설치 로그 대기 중...";
    logBox.scrollTop = logBox.scrollHeight;
  }

  _startPolling(jobId) {
    this._stopPolling();
    const tick = async () => {
      try {
        const res = await this.api(`/api/setup/jobs/${encodeURIComponent(jobId)}`);
        const job = res.job;
        this._renderJob(job);
        if (job && job.status === "running") {
          this.pollTimer = setTimeout(tick, 700);
        } else {
          this._stopPolling();
          await this.refresh();
        }
      } catch (e) {
        this._stopPolling();
        const st = this.$("wizardJobStatus");
        if (st) st.textContent = `설치 상태 조회 오류: ${e.message}`;
        if (this.$("wizardStartInstallBtn")) this.$("wizardStartInstallBtn").disabled = false;
        if (this.$("wizardCancelInstallBtn")) this.$("wizardCancelInstallBtn").disabled = true;
      }
    };
    this.pollTimer = setTimeout(tick, 350);
  }

  async _dispatchInstall(payload) {
    const st = this.$("wizardJobStatus");
    if (this.$("wizardStartInstallBtn")) this.$("wizardStartInstallBtn").disabled = true;
    try {
      const res = await this.api("/api/setup/install", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      this.jobId = res.job.job_id;
      this._renderJob(res.job);
      this._startPolling(this.jobId);
    } catch (e) {
      if (this.$("wizardStartInstallBtn")) this.$("wizardStartInstallBtn").disabled = false;
      if (st) st.textContent = `⚠️ 설치 시작 차단/오류: ${e.message}`;
    }
  }

  _bindEvents() {
    const openBtn = this.$("homeOpenWizardBtn");
    if (openBtn) {
      openBtn.onclick = async () => {
        this.showView("wizard");
        await this.refresh();
      };
    }
    const refreshBtn = this.$("wizardRefreshBtn");
    if (refreshBtn) refreshBtn.onclick = () => this.refresh();

    const recBtn = this.$("wizardSelectRecBtn");
    if (recBtn) recBtn.onclick = () => this._selectRecommended();

    const startBtn = this.$("wizardStartInstallBtn");
    if (startBtn) {
      startBtn.onclick = async () => {
        const items = this._selectedItems();
        if (!items.length) {
          const st = this.$("wizardJobStatus");
          if (st) st.textContent = "설치할 항목을 1개 이상 체크해 주세요.";
          return;
        }
        const modelTag = this.$("wizardModelTag")?.value || "";
        const tpSet = new Set(this.catalog?.third_party_ids || ["live2d_from_image", "psd2live", "gpt_sovits"]);
        const needsConsent = items.some((id) => tpSet.has(id));
        if (needsConsent) {
          this.pendingInstallPayload = {
            items,
            model_tag: modelTag,
            confirmed: true,
            third_party_consent: true,
          };
          this._openThirdPartyModal(items);
        } else {
          await this._dispatchInstall({
            items,
            model_tag: modelTag,
            confirmed: true,
            third_party_consent: false,
          });
        }
      };
    }

    const cancelBtn = this.$("wizardCancelInstallBtn");
    if (cancelBtn) {
      cancelBtn.onclick = async () => {
        if (!this.jobId) return;
        cancelBtn.disabled = true;
        try {
          const res = await this.api(`/api/setup/jobs/${encodeURIComponent(this.jobId)}/cancel`, { method: "POST" });
          this._renderJob(res.job);
        } catch (e) {
          const st = this.$("wizardJobStatus");
          if (st) st.textContent = `중지 요청 오류: ${e.message}`;
        }
      };
    }

    // 동의 모달 체크박스 2개 모두 체크해야 [동의하고 설치] 활성화
    const syncConsentBtn = () => {
      const c1 = this.$("consentCheck1")?.checked;
      const c2 = this.$("consentCheck2")?.checked;
      const okBtn = this.$("consentConfirmBtn");
      if (okBtn) okBtn.disabled = !(c1 && c2);
    };
    if (this.$("consentCheck1")) this.$("consentCheck1").onchange = syncConsentBtn;
    if (this.$("consentCheck2")) this.$("consentCheck2").onchange = syncConsentBtn;

    if (this.$("consentCancelBtn")) {
      this.$("consentCancelBtn").onclick = () => {
        this.pendingInstallPayload = null;
        this._closeThirdPartyModal();
      };
    }
    if (this.$("consentConfirmBtn")) {
      this.$("consentConfirmBtn").onclick = async () => {
        if (!(this.$("consentCheck1")?.checked && this.$("consentCheck2")?.checked)) return;
        const payload = this.pendingInstallPayload;
        this.pendingInstallPayload = null;
        this._closeThirdPartyModal();
        if (payload) await this._dispatchInstall(payload);
      };
    }
  }
};
