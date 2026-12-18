const MSG_WINDOW_STEP = 40;
const SMART_PASTE_LINE_THRESHOLD = 35;
const SMART_PASTE_CHAR_THRESHOLD = 2500;
const USER_FOLD_LINE_THRESHOLD = 14;
const USER_FOLD_CHAR_THRESHOLD = 900;

const TERM_ERR_RE = /\b(?:error|err|fatal|panic|exception|traceback|failed|failure|permission denied|access denied|no such file|not found|oom|killed|timed?\s*out|missing original|corrupt|warning|warn)\b|^(?:zsh|bash|sh|python3?|sqlite3|ssh|cp|mv|rsync|zfs|zpool|docker):\s/i;
const TERM_ERR_IGNORE_RE = /\b0\s+(?:errors?|warnings?|failures?|missing)\b/i;
const TERM_MARKER_RE = /<<<TERMINAL-LOG \(([^)\n]+)\)>>>\n([\s\S]*?)\n<<<(?:END|EINDE) TERMINAL-LOG>>>/g;

function fmtBytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) {
    const kb = n / 1024;
    return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`;
  }
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function uint8ToBase64(bytes) {
  const CHUNK = 0x8000;
  const parts = [];
  for (let i = 0; i < bytes.length; i += CHUNK) {
    parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK)));
  }
  return btoa(parts.join(""));
}

function analyzeTerminalPaste(rawText) {
  const raw = String(rawText || "").replace(/\r\n/g, "\n");
  const lines = raw.split("\n");
  const bytes = new TextEncoder().encode(raw).length;
  const HEAD = 25;
  const TAIL = 55;

  let totalErrs = 0;
  for (let i = 0; i < lines.length; i++) {
    const t = lines[i].trim();
    if (t && TERM_ERR_RE.test(t) && !TERM_ERR_IGNORE_RE.test(t)) totalErrs++;
  }

  let excerpt = raw;
  let canTrim = false;
  if (lines.length > HEAD + TAIL + 12 || raw.length > 9000) {
    canTrim = true;
    if (lines.length > HEAD + TAIL + 12) {
      const headPart = lines.slice(0, HEAD).map((l) => l.slice(0, 400)).join("\n");
      const tailPart = lines.slice(-TAIL).map((l) => l.slice(0, 400)).join("\n");
      const midStart = HEAD;
      const midEnd = lines.length - TAIL;
      const midErrs = [];
      const seenErr = new Set();
      for (let i = midStart; i < midEnd; i++) {
        const t = lines[i].trim();
        if (!t || !TERM_ERR_RE.test(t) || TERM_ERR_IGNORE_RE.test(t)) continue;
        const norm = t.replace(/\d+/g, "#").slice(0, 120);
        if (seenErr.has(norm) && midErrs.length >= 12) continue;
        seenErr.add(norm);
        midErrs.push(`L${i + 1}: ${lines[i].slice(0, 260)}`);
        if (midErrs.length >= 35) break;
      }
      const omitted = midEnd - midStart;
      const midHeader = midErrs.length
        ? `--- [${omitted} middle lines omitted; ${midErrs.length} error/warning lines extracted:] ---\n${midErrs.join("\n")}`
        : `--- [${omitted} middle lines omitted, no error lines detected] ---`;
      excerpt =
        `--- Head (lines 1-${HEAD} of ${lines.length}) ---\n${headPart}\n\n` +
        `${midHeader}\n\n` +
        `--- Tail (last ${TAIL} of ${lines.length} lines) ---\n${tailPart}`;
    } else {
      excerpt =
        `--- Head (first 2500 chars of ${fmtBytes(bytes)}) ---\n${raw.slice(0, 2500)}\n\n` +
        `--- [Middle ${fmtBytes(bytes - 6000)} omitted] ---\n\n` +
        `--- Tail (last 3500 chars) ---\n${raw.slice(-3500)}`;
    }
  }

  let lastLine = "";
  for (let i = lines.length - 1; i >= 0; i--) {
    const t = lines[i].trim();
    if (t) {
      lastLine = t.length > 105 ? t.slice(0, 105) + "…" : t;
      break;
    }
  }

  const excerptBytes = new TextEncoder().encode(excerpt).length;
  const defaultMode = canTrim && excerptBytes < bytes * 0.75 ? "smart" : "full";
  return {
    raw,
    lineCount: lines.length,
    bytes,
    errCount: totalErrs,
    excerpt,
    excerptBytes,
    canTrim: canTrim && excerptBytes < bytes * 0.85,
    lastLine,
    defaultMode,
  };
}

function buildTermFoldEl(label, metaText, bodyText) {
  const details = document.createElement("details");
  details.className = "term-fold";

  const lines = bodyText.split("\n");
  let tailHint = "";
  for (let i = lines.length - 1; i >= 0; i--) {
    const t = lines[i].trim();
    if (t && !t.startsWith("--- Tail") && !t.startsWith("--- Staart")) {
      tailHint = t.length > 96 ? t.slice(0, 96) + "…" : t;
      break;
    }
  }

  const summary = document.createElement("summary");
  summary.innerHTML =
    `<div class="term-fold-sum-col">` +
      `<span class="term-fold-sum-left">` +
        `<span>📟 ${escHtml(label)}</span>` +
        `<span class="term-fold-meta">${escHtml(metaText)}</span>` +
      `</span>` +
      (tailHint ? `<span class="term-fold-sub">↳ ${escHtml(tailHint)}</span>` : "") +
    `</div>` +
    `<span class="term-fold-caret">▸</span>`;
  details.appendChild(summary);

  const bodyWrap = document.createElement("div");
  bodyWrap.className = "term-fold-body";
  const bar = document.createElement("div");
  bar.className = "term-fold-bar";
  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "code-copy";
  copyBtn.textContent = "Copy";
  copyBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    copyText(bodyText, copyBtn);
  });
  bar.appendChild(copyBtn);
  const pre = document.createElement("pre");
  pre.className = "term-fold-pre";
  bodyWrap.appendChild(bar);
  bodyWrap.appendChild(pre);
  details.appendChild(bodyWrap);

  // Lazy DOM-vulling: grote logs van 300+ KB kosten 0 DOM-layout zolang ze dichtgeklapt zijn
  details.addEventListener("toggle", () => {
    if (details.open && !pre.dataset.loaded) {
      pre.dataset.loaded = "1";
      pre.textContent = bodyText;
    }
  });
  return details;
}

function appendLinkifiedText(el, text) {
  const src = String(text || "");
  const re = /(?:https?:\/\/|www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)[^\s<>"']+/gi;
  let last = 0;
  let m;
  while ((m = re.exec(src)) !== null) {
    if (m.index > last) {
      el.appendChild(document.createTextNode(src.slice(last, m.index)));
    }
    const { clean, trail } = splitTrailingUrlPunct(m[0], false);
    if (clean) {
      const a = document.createElement("a");
      a.href = /^https?:\/\//i.test(clean) ? clean : `https://${clean}`;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = clean;
      el.appendChild(a);
      if (trail) el.appendChild(document.createTextNode(trail));
    } else {
      el.appendChild(document.createTextNode(m[0]));
    }
    last = m.index + m[0].length;
  }
  if (last < src.length) {
    el.appendChild(document.createTextNode(src.slice(last)));
  }
}

function renderUserMessageContent(bubble, plainUserText) {
  const raw = String(plainUserText || "");
  if (raw.includes("<<<TERMINAL-LOG (")) {
    let lastIdx = 0;
    let match;
    TERM_MARKER_RE.lastIndex = 0;
    let matchedAny = false;
    while ((match = TERM_MARKER_RE.exec(raw)) !== null) {
      matchedAny = true;
      const before = raw.slice(lastIdx, match.index).trim();
      if (before) {
        const lead = document.createElement("div");
        lead.className = "user-lead-text";
        appendLinkifiedText(lead, before);
        bubble.appendChild(lead);
      }
      bubble.appendChild(buildTermFoldEl("Terminal-log", match[1], match[2]));
      lastIdx = match.index + match[0].length;
    }
    if (matchedAny) {
      const after = raw.slice(lastIdx).trim();
      if (after) {
        const tailTxt = document.createElement("div");
        tailTxt.className = "user-lead-text";
        tailTxt.style.marginTop = "8px";
        tailTxt.style.marginBottom = "0";
        appendLinkifiedText(tailTxt, after);
        bubble.appendChild(tailTxt);
      }
      return;
    }
  }

  const lines = raw.split("\n");
  if (lines.length > USER_FOLD_LINE_THRESHOLD || raw.length > USER_FOLD_CHAR_THRESHOLD) {
    let leadText = "";
    let foldBody = raw;
    const dblIdx = raw.indexOf("\n\n");
    if (dblIdx > 0 && dblIdx <= 220) {
      leadText = raw.slice(0, dblIdx).trim();
      foldBody = raw.slice(dblIdx + 2);
    } else if (lines[0].length <= 160 && lines.length > 4 && /[?!]$/.test(lines[0].trim())) {
      leadText = lines[0].trim();
      foldBody = lines.slice(1).join("\n");
    }
    if (leadText) {
      const lead = document.createElement("div");
      lead.className = "user-lead-text";
      appendLinkifiedText(lead, leadText);
      bubble.appendChild(lead);
    }
    const fLines = foldBody.split("\n").length;
    const fBytes = new TextEncoder().encode(foldBody).length;
    bubble.appendChild(buildTermFoldEl("Terminal output", `${fLines} lines · ${fmtBytes(fBytes)}`, foldBody));
    return;
  }

  const txt = document.createElement("div");
  appendLinkifiedText(txt, raw);
  bubble.appendChild(txt);
}

function createMessageEl(msg) {
  const row = document.createElement("div");
  row.className = `msg-row ${msg.role}`;
  if (msg.streaming) row.classList.add("is-streaming");
  const bubble = document.createElement("div");
  bubble.className = "msg-bubble";

  if (msg.attachments && msg.attachments.length) {
    const attWrap = document.createElement("div");
    attWrap.className = "msg-attachments";
    for (const att of msg.attachments) {
      if (att.is_image) {
        const img = document.createElement("img");
        img.src = att.url;
        img.alt = att.name;
        img.addEventListener("click", () => openLightbox(att.url));
        attWrap.appendChild(img);
      } else if (att.url) {
        const link = document.createElement("a");
        link.className = "att-file-badge";
        link.href = att.url;
        link.target = "_blank";
        link.rel = "noopener";
        link.style.textDecoration = "none";
        link.style.color = "inherit";
        link.textContent = `📎 ${att.name}`;
        attWrap.appendChild(link);
      } else {
        const badge = document.createElement("span");
        badge.className = "att-file-badge";
        badge.textContent = `📎 ${att.name}`;
        attWrap.appendChild(badge);
      }
    }
    bubble.appendChild(attWrap);
  }

  if (msg.role === "assistant") {
    const toolsDiv = document.createElement("div");
    toolsDiv.className = "msg-tools";
    if ((msg.tools && msg.tools.length) || msg.streaming) {
      renderActivityLog(toolsDiv, msg.tools || [], { streaming: Boolean(msg.streaming), startedAt: msg.startedAt });
    } else {
      toolsDiv.style.display = "none";
    }
    bubble.appendChild(toolsDiv);

    const mdDiv = document.createElement("div");
    mdDiv.className = "md";
    mdDiv.innerHTML = msg.streaming
      ? `<span class="typing-dot">working…</span>`
      : renderMarkdown(msg.content);
    bubble.appendChild(mdDiv);

    const actions = document.createElement("div");
    actions.className = "msg-actions";
    actions.innerHTML = `<button class="msg-explain-btn" type="button" title="Ask for a detailed explanation of this reply (one-off Deep)">📖 Explain more</button><button class="msg-reply-btn" type="button" title="Reply to this message">↩ Reply</button><button class="msg-copy-btn" type="button" title="Copy the full message (including prose)">Copy message</button>`;
    if (msg.streaming) actions.style.display = "none";
    bubble.appendChild(actions);

    if (!msg.streaming) {
      renderChangedFilesBar(bubble, msg.changed_files);
      if (msg.can_undo) addUndoTurnButton(bubble, msg.id);
      wireInteractiveElements(bubble, msg.content);
      if (msg.snippet_reviews) mergeSnippetReviews(msg.snippet_reviews);
      applySnippetBadges(bubble, msg.snippet_reviews || null);
      if (msg.review) renderReviewBox(bubble, msg.review, msg.id);
      else if (hasReviewable(msg.content, msg.changed_files)) addReviewButton(bubble, msg.id);
    }
  } else if (msg.role === "user") {
    const m = (msg.content || "").match(/^> \[Reply to earlier message\]\n> ([^\n]+)\n\n([\s\S]*)$/);
    let plainUserText = msg.content || "";
    if (m) {
      const qDiv = document.createElement("div");
      qDiv.className = "user-reply-quote";
      qDiv.textContent = `↩ ${m[1]}`;
      bubble.appendChild(qDiv);
      plainUserText = m[2];
    }
    renderUserMessageContent(bubble, plainUserText);
    const uAct = document.createElement("div");
    uAct.className = "user-msg-actions";
    uAct.innerHTML = `<button class="msg-reply-btn" type="button" title="Reply to this message">↩ Reply</button>`;
    $(".msg-reply-btn", uAct).addEventListener("click", () => setReplyTarget(plainUserText));
    bubble.appendChild(uAct);
  } else {
    bubble.textContent = msg.content;
  }

  row.appendChild(bubble);
  return row;
}

function appendMessageEl(msg, opts = {}) {
  const empty = $(".empty-state", $("#messages"));
  if (empty) empty.remove();
  const row = createMessageEl(msg);
  $("#messages").appendChild(row);
  if (!opts.skipScroll) scrollBottom();
  return row;
}

function normalizeActivities(tools) {
  return (tools || []).map((t, idx) => {
    if (typeof t === "string") {
      return { id: `legacy-${idx}`, icon: "⚙", label: t, detail: "", state: "done" };
    }
    return {
      id: t.id || `act-${idx}`,
      icon: t.icon || "⚙",
      label: t.label || t.name || "tool",
      detail: t.detail || "",
      state: t.state || "done",
    };
  });
}

// "Undo turn": restores every workspace file this turn changed (snapshot taken before/after the turn).
// Files edited since the turn are skipped by the server, never overwritten.
function addUndoTurnButton(bubble, msgId) {
  const actions = $(".msg-actions", bubble);
  if (!actions || !msgId || $(".undo-turn-btn", actions)) return;
  const btn = document.createElement("button");
  btn.className = "undo-turn-btn";
  btn.type = "button";
  btn.textContent = "⟲ Undo turn";
  btn.title = "Restore every file this turn changed to how it was before the turn";
  btn.addEventListener("click", async () => {
    const post = (dry) => api(`/api/messages/${msgId}/undo`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: dry }),
    });
    btn.disabled = true;
    try {
      const pre = await post(true);
      const lines = [
        ...pre.restored.map((p) => `↩ ${p}`),
        ...pre.removed.map((p) => `✕ ${p} (created by this turn)`),
        ...pre.skipped.map((s) => `– ${s.path}: skipped, ${s.reason}`),
      ];
      if (!pre.restored.length && !pre.removed.length) {
        alert(lines.length ? `Nothing to undo:\n\n${lines.join("\n")}` : "Nothing to undo: the workspace already matches.");
        return;
      }
      if (!confirm(`Undo this turn?\n\n${lines.slice(0, 25).join("\n")}${lines.length > 25 ? `\n… +${lines.length - 25} more` : ""}`)) return;
      const res = await post(false);
      const n = res.restored.length + res.removed.length;
      btn.textContent = `⟲ Undone (${n} file${n === 1 ? "" : "s"})`;
      if (res.skipped.length) alert(`Undone, but skipped:\n\n${res.skipped.map((s) => `${s.path}: ${s.reason}`).join("\n")}`);
      return;
    } catch (err) {
      alert(`Undo failed: ${err.message}`);
    } finally {
      if (!btn.textContent.startsWith("⟲ Undone")) btn.disabled = false;
    }
  });
  actions.appendChild(btn);
}

function renderActivityLog(container, tools, opts = {}) {
  if (!container) return;
  const list = normalizeActivities(tools);
  const streaming = Boolean(opts.streaming);
  if (!list.length && !streaming) {
    container.style.display = "none";
    return;
  }
  container.style.display = "flex";
  const elapsed = opts.startedAt ? Math.max(0, Math.floor((Date.now() - opts.startedAt) / 1000)) : null;
  const n = list.length;
  const stepTxt = n === 1 ? "1 step" : `${n} steps`;
  const activeItem = [...list].reverse().find((x) => x.state === "active");
  let sumText;
  if (streaming) {
    const cur = activeItem ? ` · ${activeItem.icon} ${activeItem.label}` : "";
    const sec = elapsed !== null ? ` · ${elapsed}s` : "";
    sumText = `⏳ Working${n ? ` (${stepTxt})` : ""}${sec}${cur}`;
  } else {
    sumText = `⚙ ${stepTxt} completed`;
  }
  const deniedN = list.filter((x) => x.state === "denied").length;
  if (deniedN) sumText += ` · ⛔ ${deniedN} denied`;

  let details = $(".activity-log", container);
  const wasManualToggle = details && details.dataset.userToggled === "1";
  if (!details) {
    details = document.createElement("details");
    details.className = "activity-log";
    details.innerHTML = `<summary></summary><div class="activity-list"></div>`;
    details.addEventListener("toggle", () => {
      if (details.dataset.programmatic !== "1") details.dataset.userToggled = "1";
    });
    container.innerHTML = "";
    container.appendChild(details);
  }
  details.classList.toggle("running", streaming);
  details.classList.toggle("has-denied", deniedN > 0);
  if (!wasManualToggle) {
    details.dataset.programmatic = "1";
    details.open = (streaming && n > 0) || deniedN > 0;
    details.dataset.programmatic = "0";
  }
  $("summary", details).textContent = sumText;
  const listEl = $(".activity-list", details);
  if (!n) {
    listEl.innerHTML = `<div class="act-row active"><span class="act-status">●</span><span class="act-label">Starting…</span></div>`;
  } else {
    listEl.innerHTML = list.map((a) => {
      const stCls = a.state === "denied" ? "denied" : a.state === "error" ? "error" : a.state === "active" ? "active" : "done";
      const stSym = stCls === "denied" ? "⛔" : stCls === "error" ? "✗" : stCls === "active" ? "●" : "✓";
      const det = a.detail ? `<span class="act-detail" title="${escHtml(a.detail)}">${escHtml(a.detail)}</span>` : "";
      return `<div class="act-row ${stCls}"><span class="act-status">${stSym}</span>` +
        `<span class="act-label" title="${escHtml(a.label)}">${escHtml(a.icon)} ${escHtml(a.label)}</span>${det}</div>`;
    }).join("");
    listEl.scrollTop = listEl.scrollHeight;
  }
}

function isNearBottom() {
  const m = $("#messages");
  if (!m) return true;
  return m.scrollHeight - m.scrollTop - m.clientHeight < 90;
}

function updateScrollButton() {
  const btn = $("#btn-scroll-bottom");
  const m = $("#messages");
  if (!btn || !m) return;
  const dist = m.scrollHeight - m.scrollTop - m.clientHeight;
  const show = state.hasUnreadBelow || dist > 220;
  btn.classList.toggle("show", show);
  btn.classList.toggle("has-new", state.hasUnreadBelow);
  btn.textContent = state.hasUnreadBelow ? "↓ New message" : "↓";
}

function scrollBottom(force = false) {
  const m = $("#messages");
  if (!m) return;
  if (force || state.autoScroll) {
    m.scrollTop = m.scrollHeight;
    state.autoScroll = true;
    state.hasUnreadBelow = false;
    updateScrollButton();
  } else {
    state.hasUnreadBelow = true;
    updateScrollButton();
  }
}

