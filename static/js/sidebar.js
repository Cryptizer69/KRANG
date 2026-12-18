function engineLabel(eng) {
  const hit = (state.engines || []).find((e) => e.id === eng);
  if (hit) return hit.label;
  return eng === "gemini" ? "Gemini" : eng === "codex" ? "Codex" : eng === "claude" ? "Claude" : eng;
}

function engineDotClass(eng) {
  return (eng === "claude" || eng === "gemini" || eng === "codex" || eng === "local") ? eng : "byom";
}

function renderEnginePills() {
  const bar = $("#engine-pills");
  if (!bar) return;
  const avail = (state.engines || []).filter((e) => e.available);
  if (!avail.length) return;
  if (!avail.some((e) => e.id === state.engine)) {
    state.engine = avail[0].id;
  }
  bar.innerHTML = "";
  for (const eng of avail) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "engine-pill" + (eng.id === state.engine ? " active" : "");
    btn.dataset.engine = eng.id;
    btn.innerHTML = `<span class="dot ${engineDotClass(eng.id)}"></span>${escHtml(eng.label)}`;
    btn.addEventListener("click", () => {
      state.engine = eng.id;
      $$(".engine-pill", bar).forEach((p) => p.classList.toggle("active", p.dataset.engine === eng.id));
      if (!state.activeId) syncTopbarControls(null);
    });
    bar.appendChild(btn);
  }
}

function topicLabel(tid) {
  const t = state.topics.find((x) => x.id === tid);
  return t ? t.label : (tid && tid !== "los" ? tid : "General");
}

function timeGroup(ts) {
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000;
  const startYest = startToday - 86400;
  const startWeek = startToday - 6 * 86400;
  if (ts >= startToday) return "Today";
  if (ts >= startYest) return "Yesterday";
  if (ts >= startWeek) return "This week";
  return "Older";
}

// --- Sidebar rendering (topic/archive filter + time groups + pin/archive/rename) ---
function renderTopicBar() {
  const sel = $("#topic-filter-select");
  if (!sel) return;
  const counts = new Map();
  let activeTotal = 0;
  let archivedCount = 0;
  for (const c of state.conversations) {
    if (c.archived) {
      archivedCount++;
      continue;
    }
    activeTotal++;
    const tid = c.topic || "los";
    counts.set(tid, (counts.get(tid) || 0) + 1);
  }
  const opts = [`<option value="all"${state.topicFilter === "all" ? " selected" : ""}>All topics (${activeTotal})</option>`];
  for (const t of state.topics) {
    const n = counts.get(t.id) || 0;
    opts.push(`<option value="${escHtml(t.id)}"${state.topicFilter === t.id ? " selected" : ""}>${escHtml(t.label)}${n ? ` (${n})` : ""}</option>`);
  }
  if (archivedCount > 0 || state.topicFilter === "__archived__") {
    opts.push(`<option value="__archived__"${state.topicFilter === "__archived__" ? " selected" : ""}>📦 Archived (${archivedCount})</option>`);
  }
  sel.innerHTML = opts.join("");
  if (!sel.dataset.wired) {
    sel.dataset.wired = "1";
    sel.addEventListener("change", (e) => {
      state.topicFilter = e.target.value;
      renderSidebar();
    });
  }
}

function renderSidebar() {
  const list = $("#conv-list");
  list.innerHTML = "";
  const showArch = state.topicFilter === "__archived__";
  const filtered = state.conversations.filter((c) => {
    if (showArch) return Boolean(c.archived);
    if (c.archived) return false;
    return state.topicFilter === "all" || (c.topic || "los") === state.topicFilter;
  });

  if (!filtered.length) {
    list.innerHTML = `<div style="padding:16px 10px;color:var(--text-dim);font-size:12.5px">${showArch ? "No archived chats." : "No chats in this topic."}</div>`;
    return;
  }

  const groups = new Map();
  for (const c of filtered) {
    const grp = showArch ? "📦 Archived" : (c.pinned ? "📌 Pinned" : timeGroup(c.updated_at));
    if (!groups.has(grp)) groups.set(grp, []);
    groups.get(grp).push(c);
  }

  const order = showArch ? ["📦 Archived"] : ["📌 Pinned", "Today", "Yesterday", "This week", "Older"];
  for (const grp of order) {
    const items = groups.get(grp);
    if (!items || !items.length) continue;
    const lbl = document.createElement("div");
    lbl.className = "time-group-label";
    lbl.textContent = grp;
    list.appendChild(lbl);

    for (const c of items) {
      const el = document.createElement("div");
      el.className = "conv-item" + (c.id === state.activeId ? " active" : "") + (c.pinned ? " pinned" : "");
      const topicTag = state.topicFilter === "all" && c.topic && c.topic !== "los"
        ? `<span class="conv-topic-tag">${escHtml(topicLabel(c.topic))}</span>` : "";
      const isBusy = state.runs.has(c.id) || state.remoteRunning.has(c.id);
      const isUnread = !isBusy && state.unreadDone.has(c.id);
      const draft = state.drafts[c.id];
      const hasDraft = !isBusy && c.id !== state.activeId && draft && ((draft.text || "").trim() || (draft.attachments || []).length || (draft.pastes || []).length);
      const statusBadge = isBusy
        ? `<span class="conv-run-badge busy">● running</span>`
        : isUnread
          ? `<span class="conv-run-badge done">✓ done</span>`
          : hasDraft
            ? `<span class="conv-run-badge draft">draft</span>`
            : "";
      el.innerHTML = `
        <span class="dot ${escHtml(engineDotClass(c.engine))}"></span>
        <div class="conv-main">
          <span class="conv-title">${escHtml(c.title)}</span>
          ${topicTag ? `<div class="conv-meta">${topicTag}</div>` : ""}
        </div>
        ${statusBadge}
        <div class="conv-btns">
          <button class="conv-btn" data-act="rename" title="Rename" type="button">✎</button>
          <button class="conv-btn ${c.pinned ? "pinned" : ""}" data-act="pin" title="${c.pinned ? "Unpin" : "Pin"}" type="button">📌</button>
          <button class="conv-btn" data-act="archive" title="${c.archived ? "Unarchive" : "Archive"}" type="button">${c.archived ? "📤" : "📦"}</button>
          <button class="conv-btn del" data-act="del" title="Delete" type="button">×</button>
        </div>
      `;
      el.addEventListener("click", (e) => {
        if (e.target.closest(".conv-btn, .inline-title-input")) return;
        selectConversation(c.id);
        closeMobileSidebar();
      });
      el.addEventListener("dblclick", (e) => {
        if (e.target.closest(".conv-btn, .inline-title-input")) return;
        startInlineRename(c, $(".conv-title", el));
      });
      $('[data-act="rename"]', el).addEventListener("click", (e) => {
        e.stopPropagation();
        startInlineRename(c, $(".conv-title", el));
      });
      $('[data-act="pin"]', el).addEventListener("click", async (e) => {
        e.stopPropagation();
        await api(`/api/conversations/${c.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pinned: !c.pinned }),
        });
        await loadConversations();
      });
      $('[data-act="archive"]', el).addEventListener("click", async (e) => {
        e.stopPropagation();
        await api(`/api/conversations/${c.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ archived: !c.archived }),
        });
        await loadConversations();
      });
      $('[data-act="del"]', el).addEventListener("click", (e) => {
        e.stopPropagation();
        openDeleteConfirm(c);
      });
      list.appendChild(el);
    }
  }
}

let pendingDeleteConv = null;

function openDeleteConfirm(c) {
  const modal = $("#confirm-delete-modal");
  if (!modal) return;
  pendingDeleteConv = c;
  const nameEl = $("#confirm-delete-name");
  if (nameEl) nameEl.textContent = `“${c.title || "New chat"}”`;
  const warnEl = $("#confirm-delete-warn");
  if (warnEl) {
    const notes = [];
    if (state.runs.has(c.id) || state.remoteRunning.has(c.id)) {
      notes.push("This chat is still running and will be aborted.");
    }
    if (c.pinned) {
      notes.push("This chat is pinned.");
    }
    if (notes.length) {
      warnEl.textContent = `⚠ ${notes.join(" ")}`;
      warnEl.style.display = "";
    } else {
      warnEl.textContent = "";
      warnEl.style.display = "none";
    }
  }
  const okBtn = $("#confirm-delete-ok");
  if (okBtn) okBtn.disabled = false;
  modal.classList.add("open");
  $("#confirm-delete-cancel")?.focus();
}

function closeDeleteConfirm() {
  pendingDeleteConv = null;
  $("#confirm-delete-modal")?.classList.remove("open");
}

async function executeDeleteConversation() {
  const c = pendingDeleteConv;
  if (!c) return;
  const okBtn = $("#confirm-delete-ok");
  if (okBtn) okBtn.disabled = true;
  try {
    await api(`/api/conversations/${c.id}`, { method: "DELETE" });
    state.conversations = state.conversations.filter((x) => x.id !== c.id);
    delete state.visibleLimitByConv[c.id];
    if (state.activeId === c.id) {
      state.activeId = null;
      state.activeConv = null;
      state.activeMessages = [];
      renderEmptyState();
    }
    closeDeleteConfirm();
    renderSidebar();
  } catch (err) {
    if (okBtn) okBtn.disabled = false;
    console.error("Delete failed:", err);
  }
}

function applyConversationTitle(convId, title, flash = false) {
  if (!convId || !title) return;
  const item = state.conversations.find((x) => x.id === convId);
  if (item) item.title = title;
  if (state.activeConv && state.activeConv.id === convId) {
    state.activeConv.title = title;
  }
  if (state.activeId === convId) {
    const el = $("#active-title");
    if (el) {
      el.textContent = title;
      if (flash) {
        el.classList.remove("title-flash");
        void el.offsetWidth;
        el.classList.add("title-flash");
        setTimeout(() => el.classList.remove("title-flash"), 1400);
      }
    }
  }
  renderSidebar();
}

async function saveTitle(conv, rawTitle) {
  const next = (rawTitle || "").trim().slice(0, 80);
  if (!conv || !next || next === conv.title) return false;
  await api(`/api/conversations/${conv.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: next }),
  });
  conv.title_locked = 1;
  applyConversationTitle(conv.id, next, false);
  return true;
}

function startInlineRename(conv, anchorEl) {
  if (!conv || !anchorEl || anchorEl.dataset.editing === "1") return;
  anchorEl.dataset.editing = "1";
  const input = document.createElement("input");
  input.type = "text";
  input.className = "inline-title-input";
  input.maxLength = 80;
  input.value = conv.title || "";
  anchorEl.style.display = "none";
  anchorEl.parentNode.insertBefore(input, anchorEl.nextSibling);
  input.focus();
  input.select();

  let finished = false;
  const finish = async (commit) => {
    if (finished) return;
    finished = true;
    const val = input.value;
    input.remove();
    anchorEl.style.display = "";
    delete anchorEl.dataset.editing;
    if (commit) {
      try {
        await saveTitle(conv, val);
      } catch (err) {
        console.error("Rename failed:", err);
      }
    }
  };

  input.addEventListener("click", (e) => e.stopPropagation());
  input.addEventListener("dblclick", (e) => e.stopPropagation());
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      finish(true);
    } else if (e.key === "Escape") {
      e.preventDefault();
      finish(false);
    }
  });
  input.addEventListener("blur", () => finish(true));
}

async function triggerAutoTitle(conv, btnEl) {
  if (!conv || (btnEl && btnEl.disabled)) return;
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.classList.add("spinning");
  }
  try {
    const res = await api(`/api/conversations/${conv.id}/autotitle`, { method: "POST" });
    if (res && res.title) {
      conv.title_locked = 0;
      applyConversationTitle(conv.id, res.title, true);
    }
  } catch (err) {
    console.warn("AI title failed:", err.message || err);
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.classList.remove("spinning");
    }
  }
}

function syncTopbarControls(conv) {
  const engine = conv ? conv.engine : state.engine;
  const topic = conv ? (conv.topic || "los") : (state.topicFilter === "all" ? "los" : state.topicFilter);
  const model = conv ? (conv.model || "") : "";

  $("#active-title").textContent = conv ? conv.title : "New chat";
  $("#btn-rename").style.display = conv ? "inline-flex" : "none";
  const expBtn = $("#btn-export-md");
  if (expBtn) expBtn.style.display = conv ? "inline-flex" : "none";
  const autoTitleBtn = $("#btn-autotitle");
  if (autoTitleBtn) autoTitleBtn.style.display = "none";
  const badge = $("#engine-badge");
  const availEngines = (state.engines || []).filter((e) => e.available);
  if (conv && availEngines.length > 1) {
    badge.innerHTML = `<span class="dot ${escHtml(engineDotClass(engine))}"></span><select id="engine-switch" title="Hand over conversation to another AI">${
      availEngines.map((e) => `<option value="${escHtml(e.id)}"${e.id === engine ? " selected" : ""}>${escHtml(e.label)}</option>`).join("")
    }</select>`;
  } else {
    badge.innerHTML = `<span class="dot ${escHtml(engineDotClass(engine))}"></span>${escHtml(engineLabel(engine))}`;
  }

  const tSel = $("#topic-select");
  tSel.innerHTML = state.topics
    .map((t) => `<option value="${escHtml(t.id)}"${t.id === topic ? " selected" : ""}>${escHtml(t.label)}</option>`)
    .join("");

  const mSel = $("#model-select");
  const mList = [...(state.models[engine] || [{ id: "", label: "Default" }])];
  if (model && !mList.some((m) => m.id === model)) {
    mList.push({ id: model, label: model });
  }
  // Groepen (Current/Older) als optgroup; modellen buiten je abonnement zichtbaar maar niet kiesbaar.
  const optHtml = (m) => {
    const dis = m.available === false && m.id !== model;
    return `<option value="${escHtml(m.id)}"${m.id === model ? " selected" : ""}${dis ? " disabled" : ""}>${escHtml(m.label)}</option>`;
  };
  let html = "";
  let curGroup = null;
  for (const m of mList) {
    const g = m.group || "";
    if (g !== curGroup) {
      if (curGroup) html += "</optgroup>";
      if (g) html += `<optgroup label="${escHtml(g)}">`;
      curGroup = g;
    }
    html += optHtml(m);
  }
  if (curGroup) html += "</optgroup>";
  mSel.innerHTML = html;
  updateReviewButton();
  renderBatteries();
}

function renderEmptyState() {
  syncTopbarControls(state.activeConv);
  const box = $("#messages");
  const wsLabel = state.config?.workspace || "your workspace";
  const snDir = (state.config?.snippets_dir || "").replace(/^\/+|\/+$/g, "");
  const snChip = snDir
    ? `<button class="tip-chip" data-prompt="Check what is currently open in ${escHtml(snDir)}/.">Open ${escHtml(snDir)}</button>`
    : "";
  box.innerHTML = `
    <div class="empty-state">
      <img src="/static/krang-logo.svg?v=12" alt="Krang" />
      <h2>KRANG</h2>
      <p>Working directly in <code>${escHtml(wsLabel)}</code>. Paste screenshots with <strong>⌘V</strong>, search with <strong>⌘K</strong>, and track live artifacts in the right pane.</p>
      <div class="quick-tips">
        <button class="tip-chip" data-prompt="Summarize the current status and top 3 next actions.">Current status</button>
        <button class="tip-chip" data-prompt="Review recent changes in this workspace.">Recent changes</button>
        ${snChip}
      </div>
    </div>
  `;
  $$(".tip-chip", box).forEach((chip) => {
    chip.addEventListener("click", () => {
      $("#input").value = chip.dataset.prompt;
      sendMessage();
    });
  });
}

function renderChangedFilesBar(container, files) {
  if (!files || !files.length) return;
  let bar = $(".changed-files", container);
  if (!bar) {
    bar = document.createElement("div");
    bar.className = "changed-files";
    const actions = $(".msg-actions", container);
    if (actions) container.insertBefore(bar, actions);
    else container.appendChild(bar);
  }
  bar.innerHTML = "";
  for (const f of files) {
    const btn = document.createElement("button");
    btn.className = "changed-chip";
    btn.type = "button";
    const icon = f.action === "created" ? "✨" : "📝";
    btn.textContent = `${icon} ${f.path}`;
    btn.addEventListener("click", () => openArtifactByPath(f.path));
    bar.appendChild(btn);
  }
}



// --- Sidebar width drag (desktop) ---
function initSidebarResizer() {
  const sidebar = $("#sidebar");
  const handle = $("#sidebar-resizer");
  if (!sidebar || !handle) return;
  const MIN = 200, MAX = 560;
  const clamp = (w) => Math.max(MIN, Math.min(MAX, Math.min(window.innerWidth * 0.5, w)));
  const saved = Number(localStorage.getItem("krang_sidebar_width"));
  if (saved >= MIN && saved <= MAX) sidebar.style.width = `${saved}px`;
  let dragging = false;
  let lastWidth = null;
  handle.addEventListener("mousedown", (e) => {
    e.preventDefault();
    dragging = true;
    lastWidth = null;
    handle.classList.add("dragging");
    document.body.style.cursor = "col-resize";
  });
  handle.addEventListener("dblclick", () => {
    sidebar.style.width = "";
    try { localStorage.removeItem("krang_sidebar_width"); } catch (_) {}
  });
  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    lastWidth = Math.round(clamp(e.clientX - sidebar.getBoundingClientRect().left));
    sidebar.style.width = `${lastWidth}px`;
  });
  window.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    handle.classList.remove("dragging");
    document.body.style.cursor = "";
    if (lastWidth !== null) {
      try { localStorage.setItem("krang_sidebar_width", String(lastWidth)); } catch (_) {}
    }
  });
}
