// --- Send & SSE Stream (volledig per gesprek geïsoleerd + extra context wachtrij) ---
async function sendMessage(queuedPayload = null) {
  const isQueuedSend = Boolean(queuedPayload && queuedPayload.convId);
  const executeApproved = Boolean(queuedPayload && queuedPayload.executeApproved);
  const verbosityOverride = (queuedPayload && queuedPayload.verbosityOverride) || null;
  const replaceUserMsgId = (queuedPayload && queuedPayload.replaceUserMsgId) || null;
  let playbookId = (queuedPayload && queuedPayload.playbookId) || null;
  let convId;
  let text;
  let attachments;

  let origInputText = null;
  let origAttachments = null;
  let origPastes = null;
  let origPlaybookId = null;

  if (isQueuedSend) {
    convId = queuedPayload.convId;
    text = (queuedPayload.text || "").trim();
    attachments = (queuedPayload.attachments || []).slice();
    if (!text && !attachments.length) return;
    if (state.runs.has(convId) || state.remoteRunning.has(convId) || state.bgPollingConvId === convId) {
      await enqueueOnServer(convId, text, attachments, verbosityOverride, playbookId);
      return;
    }
  } else {
    const input = $("#input");
    const rawTyped = input.value.trim();
    const rawAtts = state.pendingAttachments.slice();
    const rawPastes = state.pendingPastes.slice();
    if (!rawTyped && !rawAtts.length && !rawPastes.length) return;

    const armedPb = getActivePlaybook();
    if (armedPb) {
      playbookId = armedPb.id;
      origPlaybookId = armedPb.id;
      setActivePlaybook(null);
    }
    closePlaybookPicker();

    origInputText = rawTyped;
    origAttachments = rawAtts;
    origPastes = rawPastes;

    // Direct composer leegmaken zodat dubbel klikken/Enter geen duplicaat stuurt tijdens log-upload
    input.value = "";
    autoResize(input);
    clearAutocomplete();
    state.pendingAttachments = [];
    state.pendingPastes = [];
    renderPendingAttachments();
    renderPendingPastes();

    const packed = await packagePendingPastes(rawTyped, rawAtts, rawPastes);
    text = packed.text;
    attachments = packed.attachments;

    const replyKey = state.activeId || "__new__";
    const replyTarget = state.replyTo[replyKey];
    if (replyTarget) {
      delete state.replyTo[replyKey];
      renderReplyBar();
      text = `> [Reply to earlier message]\n> ${replyTarget.excerpt}\n\n${text}`;
    }

    // Als dit gesprek al bezig is (lokaal of op een ander apparaat): zet op de gedeelde server-wachtrij
    if (getActiveRun() || (state.activeId && (state.remoteRunning.has(state.activeId) || state.bgPollingConvId === state.activeId))) {
      const cid = state.activeId;
      syncComposerForActive();
      await enqueueOnServer(cid, text, attachments, null, playbookId);
      return;
    }

    if (!state.activeId) {
      const prePinned = state.pinnedContext["__new__"];
      await createConversation(state.engine);
      if (prePinned && state.activeId) {
        state.pinnedContext[state.activeId] = prePinned;
        delete state.pinnedContext["__new__"];
        renderPinnedContextBar();
        syncArtPinBtn();
      }
    }
    convId = state.activeId;
    delete state.drafts[convId];

    // Staan er nog eerdere wachtrij-berichten open (bijv. na een server-herstart of Stop)?
    // Voeg ze in exacte FIFO-volgorde VOOR het nieuwe bericht toe zodat een latere vraag nooit voorgaat.
    const pendingQ = state.queues[convId];
    if (pendingQ && pendingQ.length) {
      delete state.queues[convId];
      const parts = [...pendingQ.map((x) => x.text).filter(Boolean), text].filter(Boolean);
      text = parts.join("\n\n");
      attachments = [...pendingQ.flatMap((x) => x.attachments || []), ...attachments];
      renderQueuedBar();
    }

    renderSuggestions([]);
  }

  const startedAt = Date.now();
  const showingThis = state.activeId === convId;
  if (showingThis) {
    state.autoScroll = true;
    state.hasUnreadBelow = false;
  }
  const userMsg = { role: "user", content: text, attachments };
  const userRow = showingThis ? appendMessageEl(userMsg) : null;
  const assistantRow = showingThis ? appendMessageEl({ role: "assistant", content: "", streaming: true, startedAt }) : null;
  if (showingThis) scrollBottom(true);
  const controller = new AbortController();

  const run = {
    convId,
    controller,
    retracting: false,
    finishedEarly: false,
    startedAt,
    userMsg,
    origInputText,
    origAttachments,
    origPastes,
    origPlaybookId,
    userRow,
    assistantRow,
    mdDiv: assistantRow ? $(".md", assistantRow) : null,
    toolsDiv: assistantRow ? $(".msg-tools", assistantRow) : null,
    actionsDiv: assistantRow ? $(".msg-actions", assistantRow) : null,
    bubble: assistantRow ? $(".msg-bubble", assistantRow) : null,
    accText: "",
    accActivities: [],
    snippetPinned: false,
    renderScheduled: false,
    timer: null,
  };
  state.runs.set(convId, run);
  syncComposerForActive();
  renderSidebar();

  const isActive = () => state.activeId === convId && run.bubble && document.body.contains(run.bubble);

  run.timer = setInterval(() => {
    if (isActive() && !run.finishedEarly) {
      renderActivityLog(run.toolsDiv, run.accActivities, { streaming: true, startedAt: run.startedAt });
    }
  }, 1000);

  const scheduleRender = () => {
    if (run.renderScheduled) return;
    run.renderScheduled = true;
    requestAnimationFrame(() => {
      run.renderScheduled = false;
      if (!isActive()) return;
      run.mdDiv.innerHTML = renderMarkdown(run.accText) || `<span class="typing-dot">working…</span>`;
      scrollBottom();
    });
  };

  const upsertActivity = (act) => {
    const idx = run.accActivities.findIndex((x) => x.id && x.id === act.id);
    if (idx >= 0) run.accActivities[idx] = { ...run.accActivities[idx], ...act };
    else run.accActivities.push(act);
    if (isActive()) {
      renderActivityLog(run.toolsDiv, run.accActivities, { streaming: true, startedAt: run.startedAt });
      scrollBottom();
    }
  };

  try {
    const res = await fetch(`/api/conversations/${convId}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: text,
        attachments,
        context_files: getActivePinnedContext(convId),
        review_auto: state.reviewAuto,
        execute_approved: executeApproved,
        verbosity_override: verbosityOverride || undefined,
        replace_user_msg_id: replaceUserMsgId || undefined,
        playbook_id: playbookId || undefined,
      }),
      signal: controller.signal,
    });
    if (res.status === 401) {
      run.userRow?.remove();
      run.assistantRow?.remove();
      run.finishedEarly = true;
      clearInterval(run.timer);
      state.runs.delete(convId);
      syncComposerForActive();
      renderSidebar();
      if (origPlaybookId) setActivePlaybook(origPlaybookId, convId);
      openAuthModal();
      return;
    }
    if (res.status === 409) {
      // Ander apparaat is al bezig in dit gesprek: zet dit bericht op de gedeelde server-wachtrij en kijk live mee
      run.userRow?.remove();
      run.assistantRow?.remove();
      run.finishedEarly = true;
      state.runs.delete(convId);
      syncComposerForActive();
      await enqueueOnServer(convId, text, attachments, verbosityOverride, playbookId);
      if (state.activeId === convId) {
        await selectConversation(convId, { preserveInput: true });
      }
      return;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let sep;
      while ((sep = buf.indexOf("\n\n")) !== -1) {
        const chunk = buf.slice(0, sep);
        buf = buf.slice(sep + 2);
        let evName = "message";
        let dataStr = "";
        for (const line of chunk.split("\n")) {
          if (line.startsWith("event:")) evName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataStr += line.slice(5).trim();
        }
        if (!dataStr) continue;
        let payload;
        try { payload = JSON.parse(dataStr); } catch (_) { continue; }

        if (evName === "meta" && payload.title) {
          applyConversationTitle(convId, payload.title, false);
        } else if (evName === "activity") {
          upsertActivity(payload);
        } else if (evName === "tool") {
          upsertActivity({ id: `t-${run.accActivities.length}`, icon: "⚙", label: payload.name || "tool", detail: "", state: "done" });
        } else if (evName === "artifact") {
          if (isActive()) {
            const isKm = isSnippetPath(payload.path);
            if (isKm) { run.snippetPinned = true; showArtifact(payload, true); }
            else if (run.snippetPinned) ensureArtifactTab(payload.path, payload.name);
            else showArtifact(payload, true);
          }
        } else if (evName === "delta") {
          run.accText += payload.text;
          scheduleRender();
        } else if (evName === "done") {
          run.accText = payload.content || run.accText;
          if (Array.isArray(payload.tools) && payload.tools.length) run.accActivities = payload.tools;
          clearInterval(run.timer);
          run.finishedEarly = true;
          state.runs.delete(convId);
          if (isActive()) {
            run.assistantRow?.classList.remove("is-streaming");
            renderActivityLog(run.toolsDiv, run.accActivities, { streaming: false });
            run.mdDiv.innerHTML = renderMarkdown(run.accText);
            run.actionsDiv.style.display = "flex";
            renderChangedFilesBar(run.bubble, payload.changed_files);
            if (payload.can_undo) addUndoTurnButton(run.bubble, payload.msg_id);
            const kmFile = (payload.changed_files || []).find((f) => isSnippetPath(f.path));
            let kmPath = kmFile ? kmFile.path : null;
            if (!kmPath) {
              const snDir = (state.config?.snippets_dir || "").replace(/^\/+|\/+$/g, "");
              if (snDir) {
                const escDir = snDir.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
                const m = run.accText.match(new RegExp(`${escDir}\\/([\\w.-]+)`));
                if (m) kmPath = `${snDir}/${m[1].replace(/\.md$/, "")}.md`;
              }
            }
            if (kmPath && !(state.activeArtifact && state.activeArtifact.path === kmPath)) {
              api(`/api/vault/file?path=${encodeURIComponent(kmPath)}`)
                .then((data) => showArtifact(data, false))
                .catch(() => {});
            }
            wireInteractiveElements(run.bubble, run.accText);
            applySnippetBadges(run.bubble);
            scrollBottom();
            if (payload.suggestions) renderSuggestions(payload.suggestions);
            if (payload.has_code && !state.reviewAuto && !payload.guarded_plan) addReviewButton(run.bubble, payload.msg_id);
            if (payload.guarded_plan) addApproveExecuteBar(run.bubble, convId);
          } else {
            state.unreadDone.add(convId);
          }
          refreshStatus();
          notifyDone(payload.title);
          syncComposerForActive();
          renderSidebar();
          // Eventuele wachtrij-items worden atomisch door de server doorgestart en via SSE live gepusht.
        } else if (evName === "title" && payload.title) {
          applyConversationTitle(payload.conv_id || convId, payload.title, true);
        } else if (evName === "suggestions" && Array.isArray(payload.suggestions)) {
          if (isActive()) renderSuggestions(payload.suggestions);
        } else if (evName === "review_start") {
          if (isActive()) renderReviewBox(run.bubble, { pending: true, reviewer: payload.reviewer }, payload.msg_id);
        } else if (evName === "review") {
          if (payload.snippet_reviews) mergeSnippetReviews(payload.snippet_reviews);
          if (isActive()) renderReviewBox(run.bubble, payload, payload.msg_id);
          else if (state.activeArtifact) applySnippetBadges($("#art-body"), payload.snippet_reviews || null);
        } else if (evName === "error") {
          if (isActive()) {
            run.assistantRow.classList.remove("is-streaming");
            run.assistantRow.className = "msg-row error";
            run.bubble.textContent = `Error: ${payload.message}`;
            renderFailoverBar(run.bubble, convId, payload, run);
          }
        }
      }
    }
  } catch (err) {
    if (err.name === "AbortError" && run.retracting) {
      // retracted via Esc: retractLast() already removed the rows
    } else if (err.name === "AbortError") {
      if (isActive()) {
        run.assistantRow?.classList.remove("is-streaming");
        renderActivityLog(run.toolsDiv, run.accActivities, { streaming: false });
        run.mdDiv.innerHTML = renderMarkdown(run.accText || "_(stopped)_");
        run.actionsDiv.style.display = "flex";
        wireInteractiveElements(run.bubble, run.accText);
      }
    } else {
      // Server may have restarted mid-turn while the detached worker kept running:
      // try reconnecting briefly via /api/sync before showing a connection error.
      let recovered = false;
      for (let attempt = 0; attempt < 4; attempt++) {
        await new Promise((r) => setTimeout(r, 1500));
        try {
          const sync = await api("/api/sync");
          recovered = true;
          if (isActive()) {
            run.finishedEarly = true;
            state.runs.delete(convId);
            if (Array.isArray(sync.running_cids)) state.remoteRunning = new Set(sync.running_cids);
            await selectConversation(convId, { preserveInput: true, preserveScroll: false });
          }
          break;
        } catch (_) {}
      }
      if (!recovered && isActive()) {
        run.assistantRow.className = "msg-row error";
        run.bubble.textContent = `Connection error: ${err.message}`;
      }
    }
  } finally {
    clearInterval(run.timer);
    const wasHidden = document.hidden;
    if (!run.finishedEarly) {
      state.runs.delete(convId);
      syncComposerForActive();
      renderSidebar();
      // Als de stream onverwacht brak (bijv. server-herstart, niet handmatig gestopt),
      // stuur wachtrij alsnog in volgorde door zodra de server weer bereikbaar is.
      if (!run.retracting && !run.controller.signal.aborted && state.queues[convId]?.length) {
        setTimeout(() => {
          if (state.runs.has(convId)) return;
          const q = state.queues[convId];
          if (!q || !q.length) return;
          delete state.queues[convId];
          if (state.activeId === convId) renderQueuedBar();
          const combinedText = q.map((x) => x.text).filter(Boolean).join("\n\n");
          const combinedAtts = q.flatMap((x) => x.attachments || []);
          sendMessage({ convId, text: combinedText, attachments: combinedAtts });
        }, 1500);
      }
    }
    if (wasHidden && state.runs.size === 0) document.title = "✓ Krang";
    loadConversations();
  }
}

// Esc tijdens een lopend antwoord: alleen de actieve beurt intrekken
async function retractLast() {
  const run = getActiveRun();
  if (!run) return;
  run.retracting = true;
  try { await api(`/api/conversations/${run.convId}/retract`, { method: "POST" }); } catch (_) {}
  run.controller.abort();
  state.runs.delete(run.convId);
  clearInterval(run.timer);
  if (run.userRow) run.userRow.remove();
  if (run.assistantRow) run.assistantRow.remove();
  const input = $("#input");
  input.value = run.origInputText !== null && run.origInputText !== undefined ? run.origInputText : run.userMsg.content;
  state.pendingAttachments = (run.origAttachments || run.userMsg.attachments || []).slice();
  state.pendingPastes = (run.origPastes || []).slice();
  if (run.origPlaybookId) setActivePlaybook(run.origPlaybookId, run.convId);
  renderPendingAttachments();
  renderPendingPastes();
  autoResize(input);
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
  syncComposerForActive();
  renderSidebar();
}

async function stopStream() {
  const run = getActiveRun();
  if (!run) return;
  try { await api(`/api/conversations/${run.convId}/stop`, { method: "POST" }); } catch (_) {}
  run.controller.abort();
}

// --- ⌘K Search Modal ---
let searchTimer = null;
function openSearchModal() {
  const modal = $("#search-modal");
  modal.classList.add("open");
  const inp = $("#search-input");
  inp.value = "";
  inp.focus();
  runSearch("");
}

function closeSearchModal() {
  $("#search-modal").classList.remove("open");
}

async function runSearch(q) {
  const box = $("#search-results");
  const ql = q.trim().toLowerCase();
  const convMatches = state.conversations
    .filter((c) => !ql || c.title.toLowerCase().includes(ql) || (c.topic || "").includes(ql))
    .slice(0, 6);

  let vaultMatches = [];
  try {
    const res = await api(`/api/vault/search?q=${encodeURIComponent(q)}`);
    vaultMatches = res.files || [];
  } catch (_) {}

  box.innerHTML = "";
  if (convMatches.length) {
    const sec = document.createElement("div");
    sec.className = "cmd-section";
    sec.textContent = "Conversations";
    box.appendChild(sec);
    for (const c of convMatches) {
      const el = document.createElement("div");
      el.className = "cmd-res-item";
      el.innerHTML = `<span><span class="dot ${escHtml(engineDotClass(c.engine))}" style="margin-right:7px"></span>${escHtml(c.title)}</span><span class="cmd-res-sub">${escHtml(topicLabel(c.topic))}</span>`;
      el.addEventListener("click", () => {
        closeSearchModal();
        selectConversation(c.id);
      });
      box.appendChild(el);
    }
  }
  if (vaultMatches.length) {
    const sec = document.createElement("div");
    sec.className = "cmd-section";
    sec.textContent = "Workspace files (opens on the right)";
    box.appendChild(sec);
    for (const f of vaultMatches) {
      const el = document.createElement("div");
      el.className = "cmd-res-item";
      const icon = f.is_snippet ? "📋" : "📄";
      el.innerHTML = `<span>${icon} ${escHtml(f.name)}</span><span class="cmd-res-sub">${escHtml(f.path)}</span>`;
      el.addEventListener("click", () => {
        closeSearchModal();
        openArtifactByPath(f.path);
      });
      box.appendChild(el);
    }
  }
  if (!convMatches.length && !vaultMatches.length) {
    box.innerHTML = `<div style="padding:18px;text-align:center;color:var(--text-dim);font-size:13px">No results for "${escHtml(q)}".</div>`;
  }
}

function closeMobileSidebar() {
  $("#sidebar").classList.remove("open");
  if (window.innerWidth > 980 || !$("#artifact-pane").classList.contains("open")) {
    $("#backdrop").classList.remove("open");
  }
}

function openLightbox(url) {
  $("#lightbox-img").src = url;
  $("#lightbox").classList.add("open");
}

function autoResize(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 220) + "px";
}

async function refreshStatus() {
  try {
    const st = await api("/api/status");
    if (st.ui_version) {
      if (state.uiVersion === null) state.uiVersion = st.ui_version;
      else if (state.uiVersion !== st.ui_version) {
        const bar = $("#update-banner");
        if (bar) bar.style.display = "flex";
      }
    }
    if (st.config) {
      state.config = st.config;
      const metaEl = $("#app-meta");
      if (metaEl) {
        const p = window.location.port || st.config.port || 6969;
        metaEl.textContent = `v0.4 · :${p}`;
      }
    }
    if (st.engines) {
      state.engines = st.engines;
      renderEnginePills();
    }
    if (Array.isArray(st.integrations)) {
      state.integrations = st.integrations;
      renderIntegrations();
    }
    if (st.settings) applySettings(st.settings, true);
    state.topics = st.topics || [];
    state.models = st.models || {};
    state.snippetFiles = st.snippets || [];
    state.playbooks = st.playbooks || [];
    renderActivePlaybookBar();
    state.vaultIsGit = Boolean(st.vault?.is_git);
    if ($("#art-diff-btn") && state.activeArtifact) {
      $("#art-diff-btn").style.display = (state.vaultIsGit && !state.activeArtifact.is_image) ? "inline-flex" : "none";
    }
    const vsEl = $("#vault-status");
    if (vsEl) {
      if (st.vault?.is_git === false) {
        vsEl.textContent = st.config?.workspace_name || "";
      } else {
        const dirty = st.vault?.dirty_count ?? 0;
        vsEl.textContent = dirty === 0 ? "git: clean" : `git: ${dirty} changes`;
      }
    }
    renderTopicBar();
    renderArtifactTabs();
    syncTopbarControls(state.activeConv);
  } catch (_) {}
}

// --- Live Server-Sent Events push-sync (/api/events) tussen Mac, iPhone en tabs ---
let eventSource = null;
let convReloadTimer = null;
function scheduleLoadConversations() {
  if (convReloadTimer) return;
  convReloadTimer = setTimeout(() => {
    convReloadTimer = null;
    loadConversations();
  }, 120);
}

function scheduleRemoteRender() {
  const rl = state.remoteLive;
  if (!rl || rl.raf) return;
  rl.raf = requestAnimationFrame(() => {
    rl.raf = 0;
    if (state.remoteLive !== rl || state.activeId !== rl.convId) return;
    if (rl.mdDiv) rl.mdDiv.innerHTML = renderMarkdown(rl.text);
    scrollBottom();
  });
}

function connectEvents() {
  if (eventSource) {
    try { eventSource.close(); } catch (_) {}
    eventSource = null;
  }
  if (typeof EventSource === "undefined") return;
  const es = new EventSource("/api/events");
  eventSource = es;

  const parse = (e) => {
    try { return JSON.parse(e.data || "{}"); } catch (_) { return {}; }
  };

  es.addEventListener("hello", (e) => {
    const d = parse(e);
    state.remoteRunning = new Set(d.running_cids || []);
    renderSidebar();
    if (d.ui_version && state.uiVersion && d.ui_version !== state.uiVersion) {
      const b = $("#update-banner");
      if (b) b.style.display = "flex";
    }
    if (state.activeId && state.remoteRunning.has(state.activeId) && !state.runs.has(state.activeId) && !state.remoteLive) {
      selectConversation(state.activeId, { preserveInput: true, preserveScroll: !isNearBottom() });
    }
  });

  es.addEventListener("conversations", (e) => {
    const d = parse(e);
    scheduleLoadConversations();
    if (d.deleted && d.conv_id === state.activeId) {
      state.activeId = null;
      state.activeConv = null;
      loadConversations().then(() => {
        if (state.conversations.length) selectConversation(state.conversations[0].id);
        else renderEmptyState();
      });
    }
  });

  es.addEventListener("settings", () => {
    refreshStatus();
  });

  es.addEventListener("run_start", (e) => {
    const d = parse(e);
    const cid = d.conv_id;
    if (!cid) return;
    state.remoteRunning.add(cid);
    scheduleLoadConversations();
    if (cid === state.activeId && !state.runs.has(cid)) {
      selectConversation(cid, { preserveInput: true, preserveScroll: !isNearBottom() });
    }
  });

  es.addEventListener("run_delta", (e) => {
    const d = parse(e);
    const cid = d.conv_id;
    if (!cid || cid !== state.activeId || state.runs.has(cid)) return;
    if (state.remoteLive && state.remoteLive.convId === cid) {
      state.remoteLive.text += d.text || "";
      scheduleRemoteRender();
    } else if (state.remoteLoadingConv !== cid) {
      selectConversation(cid, { preserveInput: true, preserveScroll: !isNearBottom() });
    }
  });

  es.addEventListener("run_tool", (e) => {
    const d = parse(e);
    const cid = d.conv_id;
    if (!cid || cid !== state.activeId || state.runs.has(cid)) return;
    const rl = state.remoteLive;
    if (rl && rl.convId === cid) {
      rl.activities.push({
        id: `rt-${rl.activities.length}`,
        icon: "⚙",
        label: d.name || "tool",
        detail: d.detail || "",
        state: "done",
      });
      renderActivityLog(rl.toolsDiv, rl.activities, { streaming: true, startedAt: rl.startedAt });
      scrollBottom();
    }
  });

  es.addEventListener("run_activity", (e) => {
    const d = parse(e);
    const cid = d.conv_id;
    if (!cid || cid !== state.activeId || state.runs.has(cid)) return;
    const rl = state.remoteLive;
    if (rl && rl.convId === cid && d.activity) {
      const act = d.activity;
      const idx = rl.activities.findIndex((x) => x.id && x.id === act.id);
      if (idx >= 0) rl.activities[idx] = { ...rl.activities[idx], ...act };
      else rl.activities.push(act);
      renderActivityLog(rl.toolsDiv, rl.activities, { streaming: true, startedAt: rl.startedAt });
      scrollBottom();
    }
  });

  es.addEventListener("queue_updated", (e) => {
    const d = parse(e);
    const cid = d.conv_id;
    if (!cid) return;
    if (Array.isArray(d.queue) && d.queue.length) state.queues[cid] = d.queue;
    else delete state.queues[cid];
    if (cid === state.activeId) renderQueuedBar();
  });

  es.addEventListener("limits", (e) => {
    try {
      const d = JSON.parse(e.data);
      if (d && d.engine) {
        state.limits[d.engine] = d;
        renderBatteries();
      }
    } catch (_) {}
  });
  es.addEventListener("vault_updated", (e) => {
    const d = parse(e);
    if (!d.path || state.artifactEditing) return;
    if (
      (state.activeArtifact && state.activeArtifact.path === d.path) ||
      (d.conv_id && d.conv_id === state.activeId && isSnippetPath(d.path))
    ) {
      openArtifactByPath(d.path, { silent: true });
    }
  });

  es.addEventListener("run_done", async (e) => {
    const d = parse(e);
    const cid = d.conv_id;
    if (!cid) return;
    state.remoteRunning.delete(cid);
    if (state.remoteLive && state.remoteLive.convId === cid) clearRemoteLive();
    scheduleLoadConversations();
    if (cid === state.activeId && !state.runs.has(cid)) {
      await selectConversation(cid, { preserveInput: true, preserveScroll: !isNearBottom() });
      if (state.activeArtifact && !state.artifactEditing && isSnippetPath(state.activeArtifact.path)) {
        openArtifactByPath(state.activeArtifact.path, { silent: true });
      }
    }
  });

  es.addEventListener("review_done", (e) => {
    const d = parse(e);
    if (d.conv_id && d.conv_id === state.activeId && !state.runs.has(d.conv_id)) {
      selectConversation(d.conv_id, { preserveInput: true, preserveScroll: true });
    }
    if (state.activeArtifact && !state.artifactEditing) {
      const curPath = state.activeArtifact.path;
      const paths = Array.isArray(d.paths) ? d.paths : [];
      if (paths.includes(curPath) || isSnippetPath(curPath)) {
        openArtifactByPath(curPath, { silent: true });
      }
    }
  });
}

let syncInFlight = false;
async function pollSync() {
  if (syncInFlight || document.hidden) return;
  syncInFlight = true;
  try {
    const d = await api("/api/sync");
    const running = d.running_cids || [];
    state.remoteRunning = new Set(running);
    const key = `${d.max_msg_id}:${d.max_updated}:${d.conv_count}:${running.join(",")}`;
    if (!state.lastSyncKey) {
      state.lastSyncKey = key;
      if (state.activeId && state.remoteRunning.has(state.activeId) && !state.runs.has(state.activeId) && state.bgPollingConvId !== state.activeId) {
        await selectConversation(state.activeId, { preserveInput: true, preserveScroll: !isNearBottom() });
      }
      return;
    }
    if (key === state.lastSyncKey) return;
    state.lastSyncKey = key;
    await loadConversations();
    const cid = state.activeId;
    if (cid && !state.runs.has(cid) && state.bgPollingConvId !== cid) {
      const remoteBusy = state.remoteRunning.has(cid);
      if (remoteBusy || (d.max_msg_id || 0) > state.activeLastMsgId) {
        const convData = await api(`/api/conversations/${cid}`);
        const newLastId = convData.messages.length ? (convData.messages[convData.messages.length - 1].id || 0) : 0;
        const hasBg = Boolean(convData.bg_run && convData.bg_run.running);
        if (hasBg || newLastId !== state.activeLastMsgId) {
          await selectConversation(cid, { preserveInput: true, preserveScroll: !isNearBottom() });
        }
      }
    }
  } catch (_) {
  } finally {
    syncInFlight = false;
  }
}

