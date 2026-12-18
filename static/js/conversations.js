// --- Suggestion chips + Tab autocomplete (learned from prompt history) ---
function renderSuggestions(items) {
  const bar = $("#suggestions-bar");
  bar.innerHTML = "";
  if (!items || !items.length || state.streaming) return;
  for (const s of items) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "sug-chip" + (s.kind === "learned" ? " learned" : "");
    const icon = s.kind === "learned" ? "↺" : "✨";
    btn.textContent = `${icon} ${s.text}`;
    btn.title = s.kind === "learned"
      ? "Learned from your previous prompts — click to send"
      : "Contextual follow-up — click to send";
    btn.addEventListener("click", () => {
      const inp = $("#input");
      if (s.text.endsWith(":")) {
        inp.value = s.text + " ";
        autoResize(inp);
        inp.focus();
      } else {
        inp.value = s.text;
        sendMessage();
      }
    });
    bar.appendChild(btn);
  }
}

async function refreshSuggestions() {
  if (state.streaming) {
    renderSuggestions([]);
    return;
  }
  const topic = state.activeConv?.topic || (state.topicFilter === "all" ? "los" : state.topicFilter);
  const qs = new URLSearchParams({ topic });
  if (state.activeId) qs.set("conv_id", state.activeId);
  try {
    const data = await api(`/api/suggestions?${qs.toString()}`);
    renderSuggestions(data.suggestions || []);
  } catch (_) {}
}

function clearAutocomplete() {
  state.autocompleteMatch = "";
  $("#autocomplete-hint").classList.remove("show");
}

let acTimer = null;
function scheduleAutocomplete(val) {
  clearTimeout(acTimer);
  const trimmed = val.trim();
  if (trimmed.length < 2 || trimmed.includes("\n")) {
    clearAutocomplete();
    return;
  }
  acTimer = setTimeout(async () => {
    const topic = state.activeConv?.topic || (state.topicFilter === "all" ? "los" : state.topicFilter);
    try {
      const res = await api(`/api/autocomplete?q=${encodeURIComponent(trimmed)}&topic=${encodeURIComponent(topic)}`);
      const top = (res.matches || [])[0] || "";
      if (top && $("#input").value.trim().toLowerCase() === trimmed.toLowerCase()) {
        state.autocompleteMatch = top;
        $("#autocomplete-text").textContent = top;
        $("#autocomplete-hint").classList.add("show");
      } else {
        clearAutocomplete();
      }
    } catch (_) {
      clearAutocomplete();
    }
  }, 110);
}

// --- Per-gesprek concepten (drafts) & parallelle runs ---
function saveCurrentDraft() {
  const key = state.activeId || "__new__";
  const inp = $("#input");
  const text = inp ? inp.value : "";
  const atts = (state.pendingAttachments || []).slice();
  const pastes = (state.pendingPastes || []).slice();
  if (text || atts.length || pastes.length) state.drafts[key] = { text, attachments: atts, pastes };
  else delete state.drafts[key];
}

function restoreDraft(convId) {
  const key = convId || "__new__";
  const d = state.drafts[key] || { text: "", attachments: [], pastes: [] };
  const inp = $("#input");
  if (inp) {
    inp.value = d.text || "";
    autoResize(inp);
  }
  clearAutocomplete();
  state.pendingAttachments = (d.attachments || []).slice();
  state.pendingPastes = (d.pastes || []).slice();
  renderPendingAttachments();
  renderPendingPastes();
}

function getActiveRun() {
  return state.activeId ? state.runs.get(state.activeId) || null : null;
}

function setReplyTarget(rawText) {
  const cid = state.activeId || "__new__";
  const flat = (rawText || "").replace(/```[\s\S]*?```/g, "[code]").replace(/\s+/g, " ").trim();
  if (!flat) return;
  const excerpt = flat.length > 260 ? flat.slice(0, 260) + "…" : flat;
  const preview = flat.length > 120 ? flat.slice(0, 120) + "…" : flat;
  state.replyTo[cid] = { preview, excerpt };
  renderReplyBar();
  $("#input")?.focus();
}

function renderFailoverBar(bubble, convId, payload, run) {
  const isLimit = Boolean(payload?.is_limit) ||
    /rate.?limit|usage.?limit|session.?limit|out of usage credits|quota|\b429\b|credits|overloaded|capacity|hit your limit/i.test(payload?.message || "");
  if (!isLimit) return;
  const hasPayload = Boolean((payload?.retry_prompt || "").trim()) || Boolean((payload?.retry_attachments || []).length);
  if (!hasPayload) return;
  const alts = (state.engines || []).filter((e) => e.available && e.id !== payload.engine);
  if (!alts.length) return;

  const nowS = Date.now() / 1000;
  const usageInfo = (engId) => {
    const wins = state.limits?.[engId]?.windows;
    if (!Array.isArray(wins) || !wins.length) return { sortVal: 50, pctText: "" };
    const w = wins.find((x) => x.key === "5h") || wins[0];
    const reset = w.resets_at && nowS > w.resets_at;
    const used = reset ? 0 : Math.max(0, Math.min(100, Number(w.used_pct || 0)));
    const rem = Math.round(100 - used);
    return { sortVal: used, pctText: ` (${rem}% left)` };
  };
  const sorted = [...alts].sort((a, b) => usageInfo(a.id).sortVal - usageInfo(b.id).sortVal);

  const bar = document.createElement("div");
  bar.className = "failover-bar";
  const lbl = document.createElement("span");
  lbl.className = "failover-label";
  lbl.textContent = "Limit reached — continue with:";
  bar.appendChild(lbl);

  for (const target of sorted) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "failover-btn";
    const { pctText } = usageInfo(target.id);
    btn.textContent = `⚡ ${target.label}${pctText}`;
    btn.addEventListener("click", async () => {
      $$(".failover-btn", bar).forEach((b) => { b.disabled = true; });
      btn.textContent = `Switching to ${target.label}…`;
      try {
        const res = await api(`/api/conversations/${convId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ engine: target.id }),
        });
        if (state.activeId === convId && state.activeConv) {
          if (res && res.conversation) state.activeConv = { ...state.activeConv, ...res.conversation };
          else { state.activeConv.engine = target.id; state.activeConv.model = ""; }
          syncTopbarControls(state.activeConv);
          updateReviewButton();
        }
        renderSidebar();
        loadLimits(false);
        run.assistantRow?.remove();
        run.userRow?.remove();
        sendMessage({
          convId,
          text: payload.retry_prompt || "",
          attachments: payload.retry_attachments || [],
          replaceUserMsgId: payload.failed_user_msg_id || null,
        });
      } catch (err) {
        $$(".failover-btn", bar).forEach((b) => { b.disabled = false; });
        btn.textContent = `⚡ ${target.label}${pctText}`;
        alert(`Switch failed: ${err.message}`);
      }
    });
    bar.appendChild(btn);
  }
  bubble.appendChild(bar);
}

function requestMoreExplanation(rawText, container) {
  if (!state.activeId) return;
  const row = container?.closest?.(".msg-row.assistant");
  const allAsst = $$("#messages .msg-row.assistant");
  const isLatest = Boolean(row && allAsst.length && allAsst[allAsst.length - 1] === row);
  let text;
  if (isLatest) {
    text = "Please provide a more detailed explanation and rationale for your previous reply (why it works, alternatives, and potential pitfalls), in the same language as this conversation.";
  } else {
    const flat = (rawText || "").replace(/```[\s\S]*?```/g, "[code]").replace(/\s+/g, " ").trim();
    const excerpt = flat.length > 260 ? flat.slice(0, 260) + "…" : flat;
    text = excerpt
      ? `> [Reply to earlier message]\n> ${excerpt}\n\nPlease provide a more detailed explanation and rationale for this earlier reply (why it works, alternatives, and potential pitfalls), in the same language as this conversation.`
      : "Please provide a more detailed explanation and rationale for this reply (why it works, alternatives, and potential pitfalls), in the same language as this conversation.";
  }
  sendMessage({ convId: state.activeId, text, attachments: [], verbosityOverride: "detailed" });
}

function clearReplyTarget(cid = null) {
  const key = cid || state.activeId || "__new__";
  delete state.replyTo[key];
  renderReplyBar();
}

function renderReplyBar() {
  const bar = $("#reply-bar");
  if (!bar) return;
  const key = state.activeId || "__new__";
  const target = state.replyTo[key];
  if (!target) {
    bar.style.display = "none";
    bar.innerHTML = "";
    return;
  }
  bar.style.display = "flex";
  bar.innerHTML = `<span class="queued-tag">↩ Reply</span><span class="reply-bar-text" title="${escHtml(target.excerpt)}">${escHtml(target.preview)}</span><button class="queued-rm" type="button" title="Cancel reply">×</button>`;
  $(".queued-rm", bar).addEventListener("click", () => clearReplyTarget(key));
}

async function enqueueOnServer(cid, text, attachments, verbosityOverride = null, playbookId = null) {
  try {
    const res = await api(`/api/conversations/${cid}/queue`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text,
        attachments,
        verbosity_override: verbosityOverride || undefined,
        playbook_id: playbookId || undefined,
      }),
    });
    if (Array.isArray(res.queue) && res.queue.length) state.queues[cid] = res.queue;
    else delete state.queues[cid];
    if (state.activeId === cid) renderQueuedBar();
  } catch (_) {
    if (!state.queues[cid]) state.queues[cid] = [];
    state.queues[cid].push({ id: `local-${Date.now()}`, text, attachments });
    if (state.activeId === cid) renderQueuedBar();
  }
}

async function removeQueuedItem(cid, item, idx) {
  const list = state.queues[cid] || [];
  if (item && item.id && !String(item.id).startsWith("local-")) {
    try {
      const res = await api(`/api/conversations/${cid}/queue/${encodeURIComponent(item.id)}`, { method: "DELETE" });
      if (Array.isArray(res.queue) && res.queue.length) state.queues[cid] = res.queue;
      else delete state.queues[cid];
    } catch (_) {
      list.splice(idx, 1);
      if (!list.length) delete state.queues[cid];
    }
  } else {
    list.splice(idx, 1);
    if (!list.length) delete state.queues[cid];
  }
  if (state.activeId === cid) renderQueuedBar();
}

function renderQueuedBar() {
  const bar = $("#queued-bar");
  if (!bar) return;
  const cid = state.activeId;
  const list = (cid && state.queues[cid]) ? state.queues[cid] : [];
  bar.innerHTML = "";
  list.forEach((item, idx) => {
    const row = document.createElement("div");
    row.className = "queued-item";
    const label = item.text || (item.attachments?.length ? `📎 ${item.attachments.length} attachment(s)` : "");
    row.innerHTML = `<span class="queued-tag">↳ Queued</span><span class="queued-text" title="Click to move back to input">${escHtml(label)}</span><button class="queued-rm" type="button" title="Remove from queue">×</button>`;
    $(".queued-text", row).addEventListener("click", async () => {
      await removeQueuedItem(cid, item, idx);
      const inp = $("#input");
      inp.value = inp.value ? `${item.text}\n${inp.value}` : (item.text || "");
      if (item.attachments?.length) {
        state.pendingAttachments = [...item.attachments, ...state.pendingAttachments];
        renderPendingAttachments();
      }
      autoResize(inp);
      inp.focus();
    });
    $(".queued-rm", row).addEventListener("click", () => {
      removeQueuedItem(cid, item, idx);
    });
    bar.appendChild(row);
  });
}

function syncComposerForActive() {
  const run = getActiveRun();
  const active = Boolean(run);
  state.streaming = active;
  state.abortController = run ? run.controller : null;
  const sendBtn = $("#btn-send");
  const stopBtn = $("#btn-stop");
  const inp = $("#input");
  if (sendBtn) {
    sendBtn.style.display = "inline-block";
    sendBtn.textContent = active ? "+ Queue" : "Send";
    sendBtn.classList.toggle("queue-mode", active);
    sendBtn.title = active
      ? "Add extra context — sent automatically once this turn finishes"
      : "Send message (Enter)";
  }
  if (stopBtn) stopBtn.style.display = active ? "inline-block" : "none";
  if (inp) {
    const pb = !active && typeof getActivePlaybook === "function" ? getActivePlaybook() : null;
    inp.placeholder = active
      ? "Type extra context while Krang is running (Enter = queue)…"
      : pb
        ? (pb.placeholder || `${pb.name}: describe the target or @file…`)
        : state.pendingPastes.length
          ? "Ask a question about this terminal log (or press Enter)…"
          : "Ask a question, use @file, or paste a screenshot with ⌘V…";
  }
  renderReplyBar();
  renderQueuedBar();
  document.title = state.runs.size > 0 ? "⏳ Krang" : "Krang";
}

// --- Conversations ---
async function loadConversations() {
  const data = await api("/api/conversations");
  state.conversations = data.conversations || [];
  renderSidebar();
}

let selectSeq = 0;
let bgPollTimer = null;

function clearRemoteLive() {
  if (state.remoteLive && state.remoteLive.timer) {
    clearInterval(state.remoteLive.timer);
  }
  state.remoteLive = null;
}

function stopBgPoll() {
  if (bgPollTimer) {
    clearTimeout(bgPollTimer);
    bgPollTimer = null;
  }
  state.bgPollingConvId = null;
}

function startBgPoll(convId, bgRow) {
  stopBgPoll();
  state.bgPollingConvId = convId;
  const tick = async () => {
    if (state.activeId !== convId || state.runs.has(convId)) return stopBgPoll();
    try {
      const d = await api(`/api/conversations/${convId}`);
      if (state.activeId !== convId) return stopBgPoll();
      if (d.bg_run && d.bg_run.running) {
        const mdDiv = $(".md", bgRow);
        const toolsDiv = $(".msg-tools", bgRow);
        const acts = (d.bg_run.activities && d.bg_run.activities.length) ? d.bg_run.activities : (d.bg_run.tools || []);
        if (mdDiv && d.bg_run.text) mdDiv.innerHTML = renderMarkdown(d.bg_run.text);
        if (toolsDiv) renderActivityLog(toolsDiv, acts, { streaming: true, startedAt: d.bg_run.started_at });
        scrollBottom();
        bgPollTimer = setTimeout(tick, 1200);
      } else {
        stopBgPoll();
        clearRemoteLive();
        await loadConversations();
        if (state.activeId === convId) {
          await selectConversation(convId, { preserveInput: true, preserveScroll: !isNearBottom() });
        }
      }
    } catch (_) {
      bgPollTimer = setTimeout(tick, 2000);
    }
  };
  bgPollTimer = setTimeout(tick, 1200);
}

function renderHistoryMoreBar(box, convId, startIdx) {
  const existing = $(".history-more-bar", box);
  if (existing) existing.remove();
  if (startIdx <= 0) return;

  const bar = document.createElement("div");
  bar.className = "history-more-bar";
  const step = Math.min(MSG_WINDOW_STEP, startIdx);
  const btnStep = document.createElement("button");
  btnStep.type = "button";
  btnStep.className = "history-more-btn";
  btnStep.textContent = startIdx <= MSG_WINDOW_STEP
    ? `↑ Show ${startIdx} earlier ${startIdx === 1 ? "message" : "messages"}`
    : `↑ Show ${step} earlier messages`;
  btnStep.addEventListener("click", () => loadOlderMessages(convId, MSG_WINDOW_STEP));
  bar.appendChild(btnStep);

  if (startIdx > MSG_WINDOW_STEP) {
    const btnAll = document.createElement("button");
    btnAll.type = "button";
    btnAll.className = "history-more-btn secondary";
    btnAll.textContent = `Show all (${startIdx} hidden)`;
    btnAll.addEventListener("click", () => loadOlderMessages(convId, Infinity));
    bar.appendChild(btnAll);
  }
  box.insertBefore(bar, box.firstChild);
}

function loadOlderMessages(convId, count) {
  if (state.activeId !== convId) return;
  const box = $("#messages");
  if (!box) return;
  const total = state.activeMessages.length;
  const oldLimit = state.visibleLimitByConv[convId] || MSG_WINDOW_STEP;
  const oldStart = Math.max(0, total - oldLimit);
  if (oldStart <= 0) return;

  const newLimit = count === Infinity ? total : oldLimit + count;
  state.visibleLimitByConv[convId] = newLimit;
  const newStart = Math.max(0, total - newLimit);

  const prevHeight = box.scrollHeight;
  const prevTop = box.scrollTop;
  const frag = document.createDocumentFragment();
  for (let i = newStart; i < oldStart; i++) {
    frag.appendChild(createMessageEl(state.activeMessages[i]));
  }
  const bar = $(".history-more-bar", box);
  if (bar) bar.after(frag);
  else box.insertBefore(frag, box.firstChild);
  renderHistoryMoreBar(box, convId, newStart);
  box.scrollTop = prevTop + (box.scrollHeight - prevHeight);
}

async function selectConversation(id, opts = {}) {
  const preserveInput = Boolean(opts.preserveInput);
  const preserveScroll = Boolean(opts.preserveScroll);
  const box = $("#messages");
  const prevScrollTop = preserveScroll && box ? box.scrollTop : 0;
  const prevActiveId = state.activeId;
  stopBgPoll();
  clearRemoteLive();
  if (prevActiveId && prevActiveId !== id) {
    saveCurrentDraft();
    delete state.visibleLimitByConv[prevActiveId];
  }
  const seq = ++selectSeq;
  state.remoteLoadingConv = id;
  let data;
  try {
    data = await api(`/api/conversations/${id}`);
  } finally {
    if (seq === selectSeq) state.remoteLoadingConv = null;
  }
  if (seq !== selectSeq) return;
  state.activeId = id;
  state.activeConv = data.conversation;
  state.activeMessages = data.messages || [];
  state.activeLastMsgId = state.activeMessages.length ? (state.activeMessages[state.activeMessages.length - 1].id || 0) : 0;
  if (Array.isArray(data.queue) && data.queue.length) state.queues[id] = data.queue;
  else delete state.queues[id];
  state.unreadDone.delete(id);
  if (!preserveInput) restoreDraft(id);
  renderPinnedContextBar();
  renderActivePlaybookBar();
  syncArtPinBtn();
  syncTopbarControls(data.conversation);
  box.innerHTML = "";
  const run = state.runs.get(id);
  const bgRun = !run && data.bg_run && data.bg_run.running ? data.bg_run : null;
  if (!state.activeMessages.length && !run && !bgRun) {
    renderEmptyState();
  } else {
    const total = state.activeMessages.length;
    const limit = state.visibleLimitByConv[id] || MSG_WINDOW_STEP;
    const startIdx = Math.max(0, total - limit);
    renderHistoryMoreBar(box, id, startIdx);
    const frag = document.createDocumentFragment();
    for (let i = startIdx; i < total; i++) {
      frag.appendChild(createMessageEl(state.activeMessages[i]));
    }
    box.appendChild(frag);
    if (run) {
      const lastDb = state.activeMessages[state.activeMessages.length - 1];
      const userAlreadyInDb = lastDb && lastDb.role === "user" && lastDb.content === run.userMsg.content;
      run.userRow = userAlreadyInDb ? box.lastElementChild : appendMessageEl(run.userMsg, { skipScroll: true });
      run.assistantRow = appendMessageEl({
        role: "assistant",
        content: run.accText,
        tools: run.accActivities,
        streaming: true,
        startedAt: run.startedAt,
      }, { skipScroll: true });
      run.mdDiv = $(".md", run.assistantRow);
      run.toolsDiv = $(".msg-tools", run.assistantRow);
      run.actionsDiv = $(".msg-actions", run.assistantRow);
      run.bubble = $(".msg-bubble", run.assistantRow);
      if (run.accText) run.mdDiv.innerHTML = renderMarkdown(run.accText);
      renderActivityLog(run.toolsDiv, run.accActivities, { streaming: true, startedAt: run.startedAt });
    } else if (bgRun) {
      const initActs = (bgRun.activities && bgRun.activities.length)
        ? bgRun.activities.slice()
        : (bgRun.tools || []).map((t, i) => ({
            id: `rt-${i}`,
            icon: "⚙",
            label: t.name || "tool",
            detail: t.detail || "",
            state: "done",
          }));
      const startedAt = bgRun.started_at || Date.now();
      const bgRow = appendMessageEl({
        role: "assistant",
        content: bgRun.text || "",
        tools: initActs,
        streaming: true,
        startedAt,
      });
      const mdDiv = $(".md", bgRow);
      const toolsDiv = $(".msg-tools", bgRow);
      if (bgRun.text) mdDiv.innerHTML = renderMarkdown(bgRun.text);
      renderActivityLog(toolsDiv, initActs, { streaming: true, startedAt });
      const rl = {
        convId: id,
        row: bgRow,
        mdDiv,
        toolsDiv,
        text: bgRun.text || "",
        activities: initActs,
        startedAt,
        raf: 0,
        timer: null,
      };
      rl.timer = setInterval(() => {
        if (state.remoteLive !== rl || state.activeId !== id) {
          clearInterval(rl.timer);
          return;
        }
        renderActivityLog(rl.toolsDiv, rl.activities, { streaming: true, startedAt: rl.startedAt });
      }, 1000);
      state.remoteLive = rl;
      if (!eventSource || eventSource.readyState !== EventSource.OPEN) {
        startBgPoll(id, bgRow);
      }
    }
  }
  syncComposerForActive();
  renderSidebar();
  if (preserveScroll) {
    box.scrollTop = prevScrollTop;
  } else {
    scrollBottom(true);
  }
  if (!preserveInput && data.conversation.active_artifact && window.innerWidth > 980) {
    openArtifactByPath(data.conversation.active_artifact, { silent: true });
  }
  if (!preserveInput) {
    refreshSuggestions();
    $("#input").focus();
  }
}

async function createConversation(engine = state.engine) {
  saveCurrentDraft();
  const topic = state.topicFilter === "all" ? "los" : state.topicFilter;
  const data = await api("/api/conversations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ engine, topic }),
  });
  const conv = data.conversation;
  state.conversations.unshift(conv);
  state.activeId = conv.id;
  state.activeConv = conv;
  state.activeMessages = [];
  restoreDraft(conv.id);
  renderActivePlaybookBar();
  syncComposerForActive();
  renderSidebar();
  renderEmptyState();
  syncTopbarControls(conv);
  refreshSuggestions();
  $("#input").focus();
  return conv;
}

// --- Uploads & Slimme Terminal-Pastes ---
function addSmartPaste(rawText) {
  const info = analyzeTerminalPaste(rawText);
  const now = new Date();
  const stamp = [now.getHours(), now.getMinutes(), now.getSeconds()]
    .map((n) => String(n).padStart(2, "0")).join("");
  const item = {
    id: `paste-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    ...info,
    mode: info.defaultMode,
    previewOpen: false,
    uploadedAtt: null,
    uploadPromise: null,
  };
  if (info.bytes <= 20 * 1024 * 1024) {
    const b64 = uint8ToBase64(new TextEncoder().encode(info.raw));
    item.uploadPromise = api("/api/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: `terminal-${stamp}.log`, data: b64 }),
    })
      .then((att) => { item.uploadedAtt = att; return att; })
      .catch(() => null);
  }
  state.pendingPastes.push(item);
  renderPendingPastes();
  syncComposerForActive();
  $("#input")?.focus();
}

function renderPendingPastes() {
  const wrap = $("#pending-pastes");
  if (!wrap) return;
  wrap.innerHTML = "";
  state.pendingPastes.forEach((p, idx) => {
    const card = document.createElement("div");
    card.className = "paste-chip";

    const isSmart = p.mode === "smart" && p.canTrim;
    const errBadge = p.errCount > 0
      ? `<span class="paste-err-pill" title="Detected error or warning lines">⚠ ${p.errCount} ${p.errCount === 1 ? "error line" : "error lines"}</span>`
      : "";
    const modeBtnHtml = p.canTrim
      ? `<button type="button" class="paste-mode-btn ${isSmart ? "smart" : ""}" data-act="mode" title="${
          isSmart
            ? `Sends head + error lines + tail (${fmtBytes(p.excerptBytes)}) inline and attaches full .log (${fmtBytes(p.bytes)}). Click to send all inline.`
            : `Sends all ${p.lineCount} lines (${fmtBytes(p.bytes)}) inline. Click to smart-trim.`
        }">${isSmart ? `✂ Smart (${fmtBytes(p.excerptBytes)} + .log)` : `📄 Full (${fmtBytes(p.bytes)})`}</button>`
      : "";

    card.innerHTML =
      `<div class="paste-chip-top">` +
        `<div class="paste-chip-info">` +
          `<span class="paste-chip-title">📟 Terminal log</span>` +
          `<span class="paste-chip-meta">${p.lineCount} lines · ${fmtBytes(p.bytes)}</span>` +
          errBadge +
        `</div>` +
        `<div class="paste-chip-controls">` +
          modeBtnHtml +
          `<button type="button" class="paste-act-btn" data-act="preview" title="Show/hide preview">${p.previewOpen ? "👁 Hide" : "👁 Preview"}</button>` +
          `<button type="button" class="paste-act-btn" data-act="expand" title="Insert as plain text in the composer">↳ Text</button>` +
          `<button type="button" class="paste-act-btn rm" data-act="rm" title="Remove pasted log">×</button>` +
        `</div>` +
      `</div>` +
      (p.lastLine ? `<div class="paste-chip-hint">↳ ${escHtml(p.lastLine)}</div>` : "");

    if (p.previewOpen) {
      const pre = document.createElement("pre");
      pre.className = "paste-chip-preview";
      pre.textContent = isSmart
        ? p.excerpt
        : (p.raw.length > 16000 ? `${p.raw.slice(0, 16000)}\n… [${fmtBytes(p.bytes - 16000)} more]` : p.raw);
      card.appendChild(pre);
    }

    $('[data-act="mode"]', card)?.addEventListener("click", () => {
      p.mode = p.mode === "smart" ? "full" : "smart";
      renderPendingPastes();
    });
    $('[data-act="preview"]', card)?.addEventListener("click", () => {
      p.previewOpen = !p.previewOpen;
      renderPendingPastes();
    });
    $('[data-act="expand"]', card)?.addEventListener("click", () => {
      state.pendingPastes.splice(idx, 1);
      renderPendingPastes();
      const inp = $("#input");
      if (inp) {
        inp.value = inp.value ? `${inp.value}\n${p.raw}` : p.raw;
        autoResize(inp);
        inp.focus();
      }
      syncComposerForActive();
    });
    $('[data-act="rm"]', card)?.addEventListener("click", () => {
      state.pendingPastes.splice(idx, 1);
      renderPendingPastes();
      syncComposerForActive();
    });

    wrap.appendChild(card);
  });
}

async function packagePendingPastes(typedText, baseAttachments, pastes) {
  if (!pastes || !pastes.length) {
    return { text: typedText, attachments: baseAttachments };
  }
  const attachments = baseAttachments.slice();
  const blocks = [];
  for (const p of pastes) {
    const isSmart = p.mode === "smart" && p.canTrim;
    if (isSmart && p.uploadPromise && !p.uploadedAtt) {
      await Promise.race([p.uploadPromise, new Promise((r) => setTimeout(r, 1500))]);
    }
    if (isSmart) {
      if (p.uploadedAtt) attachments.push(p.uploadedAtt);
      const logHint = p.uploadedAtt ? ` · full log in ${p.uploadedAtt.name}` : "";
      const meta = `${p.lineCount} lines · ${fmtBytes(p.bytes)} · smart-trimmed${logHint}`;
      blocks.push(`<<<TERMINAL-LOG (${meta})>>>\n${p.excerpt}\n<<<END TERMINAL-LOG>>>`);
    } else {
      const meta = `${p.lineCount} lines · ${fmtBytes(p.bytes)} · full`;
      blocks.push(`<<<TERMINAL-LOG (${meta})>>>\n${p.raw}\n<<<END TERMINAL-LOG>>>`);
    }
  }
  const combined = [typedText, ...blocks].filter(Boolean).join("\n\n");
  return { text: combined, attachments };
}

function renderPendingAttachments() {
  const wrap = $("#pending-atts");
  wrap.innerHTML = "";
  state.pendingAttachments.forEach((att, idx) => {
    const chip = document.createElement("div");
    chip.className = "pending-chip";
    if (att.is_image) chip.innerHTML = `<img src="${escHtml(att.url)}" alt="${escHtml(att.name)}">`;
    else chip.innerHTML = `<span>📎 ${escHtml(att.name)}</span>`;
    const rm = document.createElement("button");
    rm.className = "pending-remove";
    rm.type = "button";
    rm.textContent = "×";
    rm.addEventListener("click", () => {
      state.pendingAttachments.splice(idx, 1);
      renderPendingAttachments();
    });
    chip.appendChild(rm);
    wrap.appendChild(chip);
  });
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

async function uploadFiles(fileList) {
  for (const file of Array.from(fileList)) {
    if (file.size > 25 * 1024 * 1024) {
      alert(`${file.name} is larger than 25 MB.`);
      continue;
    }
    const dataUrl = await fileToBase64(file);
    const name = file.name || `screenshot-${Date.now()}.png`;
    const uploaded = await api("/api/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, data: dataUrl }),
    });
    state.pendingAttachments.push(uploaded);
    renderPendingAttachments();
  }
}

// --- Notifications & Tab Title ---
function updateNotifyButton() {
  const cb = $("#set-notify-enabled");
  if (cb) cb.checked = Boolean(state.notifyEnabled);
  const btn = $("#btn-notify");
  if (btn) {
    btn.classList.toggle("active", state.notifyEnabled);
    btn.title = state.notifyEnabled
      ? "Background notifications ON (click to turn off)"
      : "Enable background notifications when a reply completes";
  }
}

function notifyDone(title) {
  if (!document.hidden) return;
  document.title = "✓ Krang";
  if (state.notifyEnabled && "Notification" in window && Notification.permission === "granted") {
    try {
      new Notification("Krang is done", { body: title || "Reply is ready.", icon: "/static/krang-icon-512.png?v=12" });
    } catch (_) {}
  }
}

