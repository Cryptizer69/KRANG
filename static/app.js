function initViewportSync() {
  document.addEventListener("focusin", (e) => {
    if (window.innerWidth <= 820 && e.target && e.target.id === "input") {
      document.documentElement.classList.add("kb-open");
    }
  });
  document.addEventListener("focusout", (e) => {
    if (e.target && e.target.id === "input") {
      setTimeout(() => document.documentElement.classList.remove("kb-open"), 100);
    }
  });
}

// --- Init ---
async function init() {
  initViewportSync();
  initResizer();
  initSidebarResizer();
  updateNotifyButton();

  $$(".engine-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".engine-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.engine = btn.dataset.engine;
      if (!state.activeId) syncTopbarControls(null);
    });
  });

  $("#btn-new").addEventListener("click", () => {
    createConversation(state.engine);
    closeMobileSidebar();
  });

  $("#active-title").addEventListener("dblclick", () => startInlineRename(state.activeConv, $("#active-title")));
  $("#btn-rename").addEventListener("click", () => startInlineRename(state.activeConv, $("#active-title")));
  $("#btn-export-md")?.addEventListener("click", () => {
    if (!state.activeId) return;
    window.location.href = `/api/conversations/${encodeURIComponent(state.activeId)}/export`;
  });
  $("#btn-autotitle")?.addEventListener("click", () => triggerAutoTitle(state.activeConv, $("#btn-autotitle")));

  $("#topic-select").addEventListener("change", async (e) => {
    const topic = e.target.value;
    if (!state.activeId) return;
    await api(`/api/conversations/${state.activeId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ topic }),
    });
    if (state.activeConv) state.activeConv.topic = topic;
    await loadConversations();
  });

  $("#engine-badge").addEventListener("change", async (e) => {
    if (e.target.id !== "engine-switch" || !state.activeId) return;
    const engine = e.target.value;
    const prev = state.activeConv ? state.activeConv.engine : "";
    try {
      const res = await api(`/api/conversations/${state.activeId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ engine }),
      });
      if (res && res.conversation) state.activeConv = { ...state.activeConv, ...res.conversation };
      else if (state.activeConv) { state.activeConv.engine = engine; state.activeConv.model = ""; }
    } catch (err) {
      alert(`Switch failed: ${err.message || err}`);
      if (state.activeConv) state.activeConv.engine = prev;
    }
    syncTopbarControls(state.activeConv);
    await loadConversations();
  });

  $("#model-select").addEventListener("change", async (e) => {
    const model = e.target.value;
    if (!state.activeId) return;
    await api(`/api/conversations/${state.activeId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model }),
    });
    if (state.activeConv) state.activeConv.model = model;
  });

  initSettingsUI();
  $("#btn-verbosity")?.addEventListener("click", () => {
    const idx = VERBOSITY_ORDER.indexOf(state.verbosity);
    const next = VERBOSITY_ORDER[(idx + 1) % VERBOSITY_ORDER.length];
    persistSettings({ verbosity: next });
  });
  updateVerbosityButton();
  $("#btn-review").addEventListener("click", () => {
    persistSettings({ review_auto: !state.reviewAuto });
  });
  updateReviewButton();

  $("#set-notify-enabled")?.addEventListener("change", async (e) => {
    const want = e.target.checked;
    if (want && "Notification" in window && Notification.permission === "default") {
      await Notification.requestPermission();
    }
    state.notifyEnabled = want;
    localStorage.setItem("krang_notify", state.notifyEnabled ? "1" : "0");
    updateNotifyButton();
  });

  $("#btn-artifact").addEventListener("click", () => {
    const open = !$("#artifact-pane").classList.contains("open");
    setArtifactPaneOpen(open);
  });
  $("#art-close-btn").addEventListener("click", () => setArtifactPaneOpen(false));
  $("#art-tree-btn")?.addEventListener("click", () => toggleArtifactTree());
  $("#art-pin-ctx-btn")?.addEventListener("click", () => {
    if (state.activeArtifact) togglePinContextFile(state.activeArtifact.path);
  });
  $("#art-review-btn").addEventListener("click", reviewActiveArtifact);
  $("#art-diff-btn")?.addEventListener("click", toggleArtifactDiff);
  $("#art-edit-btn").addEventListener("click", enterArtifactEditMode);

  // Token auth modal
  const submitAuthToken = async () => {
    const inp = $("#auth-token-input");
    const msgEl = $("#auth-msg");
    const btn = $("#auth-submit-btn");
    const tok = (inp?.value || "").trim();
    if (!tok) {
      if (msgEl) { msgEl.className = "integ-msg err"; msgEl.textContent = "Enter a token."; }
      return;
    }
    if (btn) btn.disabled = true;
    try {
      await api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: tok }),
      });
      $("#auth-modal")?.classList.remove("open");
      window.location.reload();
    } catch (err) {
      if (msgEl) { msgEl.className = "integ-msg err"; msgEl.textContent = err.message; }
    } finally {
      if (btn) btn.disabled = false;
    }
  };
  $("#auth-submit-btn")?.addEventListener("click", submitAuthToken);
  $("#auth-token-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); submitAuthToken(); }
  });
  $("#art-save-btn").addEventListener("click", saveArtifactEdit);
  $("#art-copy-btn").addEventListener("click", (e) => {
    if (state.activeArtifact) copyText(state.activeArtifact.content, e.target);
  });

  // Onboarding wizard
  let onbMode = state.settings.permission_mode || "workspace";
  const syncOnbPerm = (pm) => {
    onbMode = pm;
    $$("#onb-perm-mode .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === pm));
    const d = $("#onb-perm-desc");
    if (d) d.textContent = PERM_DESC[pm] || PERM_DESC.workspace;
  };
  function openOnboardingModal() {
    const m = $("#onboarding-modal");
    if (!m) return;
    if ($("#onb-workspace")) $("#onb-workspace").value = state.config?.workspace || "";
    if ($("#onb-snippets")) $("#onb-snippets").value = state.config?.snippets_dir || "";
    if ($("#onb-obsidian")) $("#onb-obsidian").value = state.config?.obsidian_vault || "";
    const engBox = $("#onb-engines");
    if (engBox) {
      const list = (state.engines || []).filter((e) => e.kind !== "byom");
      engBox.innerHTML = list.map((e) =>
        `<span class="onb-eng-pill ${e.available ? "" : "off"}"><span class="dot ${escHtml(engineDotClass(e.id))}"></span>${escHtml(e.label)} · ${e.available ? "ready" : "not found"}</span>`
      ).join("");
    }
    if ($("#onb-msg")) { $("#onb-msg").className = "integ-msg"; $("#onb-msg").textContent = ""; }
    syncOnbPerm(state.settings.permission_mode || "workspace");
    m.classList.add("open");
    $("#onb-workspace")?.focus();
  }
  function closeOnboardingModal(skipped = false) {
    $("#onboarding-modal")?.classList.remove("open");
    if (skipped) {
      try { sessionStorage.setItem("krang_onb_skipped", "1"); } catch (_) {}
    }
  }
  $$("#onb-perm-mode .seg-btn").forEach((b) => b.addEventListener("click", () => syncOnbPerm(b.dataset.mode)));
  $("#onb-close-btn")?.addEventListener("click", () => closeOnboardingModal(true));
  $("#onb-skip-btn")?.addEventListener("click", () => closeOnboardingModal(true));
  $("#onb-save-btn")?.addEventListener("click", async () => {
    const btn = $("#onb-save-btn");
    const msgEl = $("#onb-msg");
    const ws = ($("#onb-workspace")?.value || "").trim();
    if (!ws) {
      if (msgEl) { msgEl.className = "integ-msg err"; msgEl.textContent = "Please enter a workspace folder."; }
      return;
    }
    btn.disabled = true;
    if (msgEl) { msgEl.className = "integ-msg"; msgEl.textContent = "Saving…"; }
    try {
      const res = await api("/api/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          workspace: ws,
          snippets_dir: ($("#onb-snippets")?.value || "").trim(),
          obsidian_vault: ($("#onb-obsidian")?.value || "").trim(),
          default_permission_mode: onbMode,
        }),
      });
      if (res.config) state.config = res.config;
      if (Array.isArray(res.topics)) { state.topics = res.topics; renderTopicBar(); }
      if (Array.isArray(res.snippets)) { state.snippetFiles = res.snippets; renderArtifactTabs(); }
      if (Array.isArray(res.integrations)) state.integrations = res.integrations;
      await refreshStatus();
      closeOnboardingModal(false);
      if (!state.conversations.length) renderEmptyState();
    } catch (err) {
      if (msgEl) { msgEl.className = "integ-msg err"; msgEl.textContent = err.message; }
    } finally {
      btn.disabled = false;
    }
  });

  // Confirm delete modal
  $("#confirm-delete-close")?.addEventListener("click", closeDeleteConfirm);
  $("#confirm-delete-cancel")?.addEventListener("click", closeDeleteConfirm);
  $("#confirm-delete-ok")?.addEventListener("click", executeDeleteConversation);
  $("#confirm-delete-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#confirm-delete-modal")) closeDeleteConfirm();
  });

  // Search modal & ⌘K shortcut
  $("#btn-search").addEventListener("click", openSearchModal);
  $("#search-modal").addEventListener("click", (e) => {
    if (e.target === $("#search-modal")) closeSearchModal();
  });
  $("#search-input").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => runSearch(e.target.value), 120);
  });
  window.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if ($("#search-modal").classList.contains("open")) closeSearchModal();
      else openSearchModal();
    } else if (e.key === "Escape") {
      const modalOpen = $("#search-modal").classList.contains("open") ||
        $("#settings-modal").classList.contains("open") ||
        $("#confirm-delete-modal")?.classList.contains("open") ||
        $("#onboarding-modal")?.classList.contains("open") ||
        $("#lightbox").classList.contains("open");
      if (!modalOpen && state.streaming) {
        e.preventDefault();
        retractLast();
        return;
      }
      closeSearchModal();
      closeSettingsModal();
      closeDeleteConfirm();
      closeOnboardingModal(true);
      closePlaybookPicker();
      clearReplyTarget();
      $("#lightbox").classList.remove("open");
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      if (!state.streaming) {
        document.title = "Krang";
        refreshStatus();
      }
      if (!eventSource || eventSource.readyState === EventSource.CLOSED) connectEvents();
      pollSync();
    }
  });
  const reloadBtn = $("#btn-reload-ui");
  if (reloadBtn) reloadBtn.addEventListener("click", () => window.location.reload());
  const msgBox = $("#messages");
  if (msgBox) {
    msgBox.addEventListener("scroll", () => {
      const near = isNearBottom();
      state.autoScroll = near;
      if (near) state.hasUnreadBelow = false;
      updateScrollButton();
    }, { passive: true });
  }
  $("#btn-scroll-bottom")?.addEventListener("click", () => {
    const m = $("#messages");
    if (!m) return;
    state.autoScroll = true;
    state.hasUnreadBelow = false;
    m.scrollTo({ top: m.scrollHeight, behavior: "smooth" });
    updateScrollButton();
  });
  setInterval(() => {
    if (!document.hidden && !state.streaming) refreshStatus();
    if (!document.hidden && (!eventSource || eventSource.readyState !== EventSource.OPEN)) {
      pollSync();
    }
  }, 30000);

  $("#btn-send").addEventListener("click", sendMessage);
  $("#btn-stop").addEventListener("click", stopStream);

  const input = $("#input");
  const wsPicker = $("#ws-picker");
  let wsItems = [];
  let wsIdx = 0;
  let wsTimer = null;

  const closeWsPicker = () => {
    wsItems = [];
    wsIdx = 0;
    if (wsPicker) { wsPicker.style.display = "none"; wsPicker.innerHTML = ""; }
  };

  const insertWsFile = (relPath) => {
    const val = input.value;
    const cur = input.selectionStart ?? val.length;
    const before = val.slice(0, cur);
    const after = val.slice(cur);
    const replaced = before.replace(/(?:^|\s)@[^\s@]*$/, (m) => (m.startsWith(" ") || m.startsWith("\n") ? m[0] : "") + `@${relPath} `);
    input.value = (replaced === before ? `${before}${before && !/\s$/.test(before) ? " " : ""}@${relPath} ` : replaced) + after;
    closeWsPicker();
    autoResize(input);
    input.focus();
  };

  const renderWsPicker = () => {
    if (!wsPicker) return;
    if (!wsItems.length) { closeWsPicker(); return; }
    wsPicker.innerHTML = "";
    wsItems.forEach((f, idx) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "ws-picker-item" + (idx === wsIdx ? " active" : "");
      b.innerHTML = `<span>${f.is_snippet ? "📋" : "📄"} ${escHtml(f.name)}</span><span class="ws-picker-path">${escHtml(f.path)}</span>`;
      b.addEventListener("click", () => insertWsFile(f.path));
      wsPicker.appendChild(b);
    });
    wsPicker.style.display = "block";
  };

  const fetchWsMatches = async (q) => {
    try {
      const res = await api(`/api/vault/search?q=${encodeURIComponent(q)}`);
      wsItems = (res.files || []).slice(0, 8);
      wsIdx = 0;
      renderWsPicker();
    } catch (_) {
      closeWsPicker();
    }
  };

  $("#btn-attach-ws")?.addEventListener("click", () => {
    closePlaybookPicker();
    if (wsPicker && wsPicker.style.display === "block") {
      closeWsPicker();
      return;
    }
    const val = input.value;
    if (!/(?:^|\s)@[^\s@]*$/.test(val)) {
      input.value = val + (val && !/\s$/.test(val) ? " @" : "@");
      autoResize(input);
    }
    input.focus();
    fetchWsMatches("");
  });

  $("#btn-playbook")?.addEventListener("click", (e) => {
    e.stopPropagation();
    closeWsPicker();
    togglePlaybookPicker();
  });

  document.addEventListener("click", (e) => {
    if (!state.playbookPickerOpen) return;
    const picker = $("#playbook-picker");
    const btn = $("#btn-playbook");
    if ((picker && picker.contains(e.target)) || (btn && btn.contains(e.target))) return;
    closePlaybookPicker();
  });

  input.addEventListener("input", () => {
    autoResize(input);
    scheduleAutocomplete(input.value);
    const cur = input.selectionStart ?? input.value.length;
    const before = input.value.slice(0, cur);
    const mAt = before.match(/(?:^|\s)@([^\s@]*)$/);
    if (mAt) {
      clearTimeout(wsTimer);
      wsTimer = setTimeout(() => fetchWsMatches(mAt[1]), 110);
    } else {
      closeWsPicker();
    }
  });
  input.addEventListener("keydown", (e) => {
    if (wsItems.length && wsPicker && wsPicker.style.display === "block") {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        wsIdx = (wsIdx + 1) % wsItems.length;
        renderWsPicker();
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        wsIdx = (wsIdx - 1 + wsItems.length) % wsItems.length;
        renderWsPicker();
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        insertWsFile(wsItems[wsIdx].path);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        closeWsPicker();
        return;
      }
    }
    if (e.key === "Tab" && state.autocompleteMatch) {
      e.preventDefault();
      input.value = state.autocompleteMatch;
      autoResize(input);
      clearAutocomplete();
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });
  $("#autocomplete-hint").addEventListener("click", () => {
    if (!state.autocompleteMatch) return;
    input.value = state.autocompleteMatch;
    autoResize(input);
    clearAutocomplete();
    input.focus();
  });

  input.addEventListener("paste", (e) => {
    const items = e.clipboardData?.items;
    if (items) {
      const files = [];
      for (const item of items) {
        if (item.kind === "file") {
          const f = item.getAsFile();
          if (f) files.push(f);
        }
      }
      if (files.length) {
        e.preventDefault();
        uploadFiles(files);
        return;
      }
    }
    const pastedText = e.clipboardData?.getData("text/plain") || "";
    if (pastedText) {
      let nl = 1;
      for (let i = 0; i < pastedText.length; i++) {
        if (pastedText.charCodeAt(i) === 10) nl++;
      }
      if (nl > SMART_PASTE_LINE_THRESHOLD || pastedText.length > SMART_PASTE_CHAR_THRESHOLD) {
        e.preventDefault();
        addSmartPaste(pastedText);
      }
    }
  });

  $("#btn-attach").addEventListener("click", () => $("#file-input").click());
  $("#file-input").addEventListener("change", (e) => {
    if (e.target.files?.length) uploadFiles(e.target.files);
    e.target.value = "";
  });

  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    if (e.dataTransfer?.types?.includes("Files")) {
      dragDepth++;
      $("#drop-overlay").classList.add("active");
    }
  });
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) $("#drop-overlay").classList.remove("active");
  });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    $("#drop-overlay").classList.remove("active");
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
  });

  $("#backdrop").addEventListener("click", () => {
    closeMobileSidebar();
    if (window.innerWidth <= 980) setArtifactPaneOpen(false);
  });
  $("#btn-menu").addEventListener("click", () => {
    $("#sidebar").classList.add("open");
    $("#backdrop").classList.add("open");
  });
  $("#lightbox").addEventListener("click", () => $("#lightbox").classList.remove("open"));

  const initQs = new URLSearchParams(window.location.search);
  if (initQs.has("token")) {
    initQs.delete("token");
    const cleanQs = initQs.toString();
    window.history.replaceState({}, "", cleanQs ? `/?${cleanQs}` : "/");
  }

  await refreshStatus();
  if (state.authRequired) return;
  await loadConversations();
  if (state.config?.needs_onboarding && !sessionStorage.getItem("krang_onb_skipped")) {
    openOnboardingModal();
  }
  const urlConv = new URLSearchParams(window.location.search).get("conv");
  if (urlConv) {
    try {
      await selectConversation(urlConv);
      window.history.replaceState({}, "", "/");
    } catch (_) {
      if (state.conversations.length) await selectConversation(state.conversations[0].id);
      else renderEmptyState();
    }
  } else if (state.conversations.length) {
    await selectConversation(state.conversations[0].id);
  } else {
    renderEmptyState();
  }
  connectEvents();
}

document.addEventListener("DOMContentLoaded", init);
