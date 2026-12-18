// --- AI Code Guard (second-model security check) ---
function hasReviewable(content, changedFiles) {
  return /```/.test(content || "") || (changedFiles || []).some((f) => isSnippetPath(f.path));
}

function activeReviewerCount(forEngine = null) {
  const eng = forEngine || (state.activeConv && state.activeConv.engine) || state.engine || "claude";
  const models = state.settings.review_models || [];
  return models.filter((m) => m !== eng).length;
}

let _secPopEl = null;
let _secPopHideTimer = null;

function getSecPopover() {
  if (!_secPopEl) {
    _secPopEl = document.createElement("div");
    _secPopEl.id = "sec-popover";
    _secPopEl.className = "sec-popover";
    _secPopEl.addEventListener("mouseenter", () => {
      if (_secPopHideTimer) { clearTimeout(_secPopHideTimer); _secPopHideTimer = null; }
    });
    _secPopEl.addEventListener("mouseleave", () => scheduleHideSecPopover());
    document.body.appendChild(_secPopEl);
  }
  return _secPopEl;
}

function scheduleHideSecPopover() {
  if (_secPopHideTimer) clearTimeout(_secPopHideTimer);
  _secPopHideTimer = setTimeout(() => {
    if (_secPopEl) _secPopEl.classList.remove("open");
  }, 120);
}

function showSecPopover(badgeEl, info, verdict, who) {
  if (_secPopHideTimer) { clearTimeout(_secPopHideTimer); _secPopHideTimer = null; }
  const pop = getSecPopover();
  const nv = normVerdict(verdict);
  const cls = nv === "OK" ? "ok" : nv === "CAUTION" ? "warn" : "stop";
  const raw = (info.summary || "").trim();
  const items = raw
    ? raw.split(/\s+\|\s+/).map((s) => s.trim()).filter(Boolean)
    : [nv === "OK" ? "No issues found." : "No details available."];
  const bodyHtml = items.length > 1
    ? `<ul class="sec-pop-list">${items.map((it) => `<li>${renderInline(it)}</li>`).join("")}</ul>`
    : `<div class="sec-pop-text">${renderInline(items[0])}</div>`;
  const reviewerLabel = info.reviewer || who || "AI reviewer";
  pop.className = `sec-popover ${cls} open`;
  pop.innerHTML =
    `<div class="sec-pop-head">🛡 ${escHtml(reviewerLabel)} — <strong>${escHtml(nv)}</strong></div>` +
    bodyHtml +
    `<div class="sec-pop-foot">Click badge for full review</div>`;

  const rect = badgeEl.getBoundingClientRect();
  const pad = 10;
  const popW = Math.min(360, window.innerWidth - pad * 2);
  pop.style.width = `${popW}px`;
  let left = rect.right - popW;
  if (left < pad) left = pad;
  if (left + popW > window.innerWidth - pad) left = window.innerWidth - popW - pad;
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(rect.bottom + 8)}px`;
  const popRect = pop.getBoundingClientRect();
  if (popRect.bottom > window.innerHeight - pad && rect.top - popRect.height - 8 > pad) {
    pop.style.top = `${Math.round(rect.top - popRect.height - 8)}px`;
  }
}

function applySnippetBadges(container, reviewMap = null, opts = {}) {
  if (!container) return;
  if (reviewMap) mergeSnippetReviews(reviewMap);
  const pending = Boolean(opts.pending);
  const pendingReviewer = opts.reviewer ? ` (${opts.reviewer})` : "";

  const decorate = (el, actionsEl, rawText) => {
    if (!actionsEl) return;
    el.classList.remove("sec-ok", "sec-warn", "sec-stop");
    const old = $(".sec-badge", actionsEl);
    if (old) old.remove();
    const oldNote = el.nextElementSibling && el.nextElementSibling.classList.contains("sec-inline-note")
      ? el.nextElementSibling
      : null;
    if (oldNote) oldNote.remove();
    const h = snippetHash(rawText);
    const info = (reviewMap && reviewMap[h]) || state.snippetReviews[h];
    if (pending && (!info || opts.forcePending)) {
      const b = document.createElement("span");
      b.className = "sec-badge pending";
      b.innerHTML = `<span class="sec-spinner" aria-hidden="true"></span> Check…`;
      b.title = `AI Code Guard is inspecting this block…${pendingReviewer}`;
      actionsEl.insertBefore(b, actionsEl.firstChild);
      return;
    }
    if (!info) return;
    const v = normVerdict(info.verdict);
    if (v !== "OK" && v !== "CAUTION" && v !== "DO NOT RUN") return;
    const needCount = Math.max(1, activeReviewerCount(info.main_engine || null));
    const gotCount = Number(info.reviewer_count || 1);
    const who = info.reviewer_short || (info.reviewer || "other AI").replace(/ \(GPT\)/g, "");
    const badge = document.createElement("span");
    if (v === "OK") {
      if (gotCount < needCount) {
        badge.className = "sec-badge pending";
        badge.textContent = `${gotCount}/${needCount} checked`;
        badge.title = `Checked by ${gotCount} of ${needCount} selected reviewers (${info.reviewer || who}). Click 🛡 Check to re-run with all ${needCount}.`;
        actionsEl.insertBefore(badge, actionsEl.firstChild);
        return;
      }
      badge.className = "sec-badge ok";
      const ticks = gotCount >= 2 ? "✓✓" : "✓";
      badge.textContent = `${ticks} ${who}`;
      el.classList.add("sec-ok");
    } else if (v === "CAUTION") {
      badge.className = "sec-badge warn";
      badge.textContent = `⚠ Caution`;
      el.classList.add("sec-warn");
    } else {
      badge.className = "sec-badge stop";
      badge.textContent = `⛔ Do not run`;
      el.classList.add("sec-stop");
    }
    badge.tabIndex = 0;
    badge.classList.add("clickable");
    badge.addEventListener("mouseenter", () => showSecPopover(badge, info, v, who));
    badge.addEventListener("focus", () => showSecPopover(badge, info, v, who));
    badge.addEventListener("mouseleave", () => scheduleHideSecPopover());
    badge.addEventListener("blur", () => scheduleHideSecPopover());
    badge.addEventListener("click", () => {
      if (_secPopEl) _secPopEl.classList.remove("open");
      const inlineNote = el.nextElementSibling && el.nextElementSibling.classList.contains("sec-inline-note")
        ? el.nextElementSibling
        : null;
      if (inlineNote) {
        inlineNote.scrollIntoView({ behavior: "smooth", block: "nearest" });
        inlineNote.classList.remove("flash-highlight");
        void inlineNote.offsetWidth;
        inlineNote.classList.add("flash-highlight");
        return;
      }
      const artBox = container.id === "art-body" ? $("#art-review-box", container) : null;
      const targetBox = artBox || $(".review-box", container);
      if (targetBox) {
        targetBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
        targetBox.classList.remove("flash-highlight");
        void targetBox.offsetWidth;
        targetBox.classList.add("flash-highlight");
      }
    });
    actionsEl.insertBefore(badge, actionsEl.firstChild);

    // Per-block inline feedback banner directly below CAUTION / DO NOT RUN blocks
    if (v === "CAUTION" || v === "DO NOT RUN") {
      const rawSum = (info.summary || "").trim();
      if (rawSum) {
        const noteEl = document.createElement("div");
        const cls = v === "DO NOT RUN" ? "stop" : "warn";
        noteEl.className = `sec-inline-note ${cls}`;
        const parts = rawSum.split(/\s+\|\s+/).map((s) => s.trim()).filter(Boolean);
        const isLegacyDump = parts.length === 1 && rawSum.includes("\n") && rawSum.length > 240;
        const bodyHtml = isLegacyDump
          ? `<div class="sec-inline-text">${renderInline(rawSum.split("\n").find((l) => l.trim() && !l.startsWith("**")) || rawSum.slice(0, 180))}</div>`
          : parts.length > 1
            ? `<ul class="sec-inline-list">${parts.map((it) => `<li>${renderInline(it)}</li>`).join("")}</ul>`
            : `<div class="sec-inline-text">${renderInline(parts[0])}</div>`;
        const bodyWrap = document.createElement("div");
        bodyWrap.className = "sec-inline-body";
        bodyWrap.innerHTML = bodyHtml;
        noteEl.appendChild(bodyWrap);

        const fixBtn = document.createElement("button");
        fixBtn.type = "button";
        fixBtn.className = "sec-inline-fix";
        fixBtn.textContent = "🔧 Fix block";
        fixBtn.title = "Have the agent resolve this feedback directly for this code block";
        fixBtn.addEventListener("click", () => {
          const cid = state.activeId;
          if (cid && state.runs.has(cid)) return;
          fixBtn.disabled = true;
          fixBtn.textContent = "…";
          const artRef = container.id === "art-body" && state.activeArtifact ? ` in \`${state.activeArtifact.path}\`` : "";
          const preview = rawText.trim().slice(0, 4000);
          const prompt = `Address this security review feedback (${v}) for the block below${artRef} — update the block directly and keep your reply concise (in the conversation's language).\n\nFeedback: ${rawSum}\n\nBlock:\n\`\`\`bash\n${preview}\n\`\`\``;
          if (cid) {
            sendMessage({ convId: cid, text: prompt, attachments: [] });
          } else {
            const inp = $("#input");
            if (inp) { inp.value = prompt; sendMessage(); }
          }
        });
        noteEl.appendChild(fixBtn);
        el.insertAdjacentElement("afterend", noteEl);
      }
    }
  };

  $$(".code-wrap", container).forEach((wrap) => {
    const codeEl = $("pre code", wrap);
    const actionsEl = $(".code-head-actions", wrap) || $(".code-head", wrap);
    if (codeEl) decorate(wrap, actionsEl, codeEl.textContent);
  });
  $$(".cmd-row", container).forEach((row) => {
    const txtEl = $(".cmd-text", row);
    const actionsEl = $(".cmd-actions", row);
    if (txtEl) decorate(row, actionsEl, txtEl.textContent);
  });
}

function buildReviewFailedTag(r) {
  const failed = Array.isArray(r?.failed_reviewers) ? r.failed_reviewers.filter(Boolean) : [];
  if (!failed.length) return "";
  return ` <span class="review-fail-pill" title="This reviewer crashed or returned an invalid verdict">⚠ ${escHtml(failed.join(", "))} error</span>`;
}

function wireFixFeedbackButton(box, r, artifactPath = null) {
  const v = normVerdict(r?.verdict);
  if (v !== "CAUTION" && v !== "DO NOT RUN") return;
  const reviewText = (r.text || r.summary || "").trim();
  if (!reviewText) return;
  const bar = document.createElement("div");
  bar.className = "review-fix-bar";
  const btn = document.createElement("button");
  btn.className = "review-fix-btn";
  btn.type = "button";
  btn.textContent = "🔧 Apply feedback";
  btn.title = "Send this security review to the agent to fix valid issues directly";
  btn.addEventListener("click", () => {
    const cid = state.activeId;
    if (cid && state.runs.has(cid)) return;
    btn.disabled = true;
    btn.textContent = "Sending…";
    const targetRef = artifactPath ? ` about \`${artifactPath}\`` : "";
    const prompt = `Address this security review (${v}${r.reviewer ? ` by ${r.reviewer}` : ""})${targetRef}: update the valid points directly in the snippet file or commands, briefly note anything that was false-positive noise, and reply in the conversation's language.\n\n${reviewText}`;
    if (cid) {
      sendMessage({ convId: cid, text: prompt, attachments: [] });
    } else {
      const inp = $("#input");
      if (inp) {
        inp.value = prompt;
        sendMessage();
      }
    }
  });
  bar.appendChild(btn);
  box.appendChild(bar);
}

function renderReviewBox(bubble, r, msgId = null) {
  let box = $(".review-box", bubble);
  if (!box) {
    box = document.createElement("div");
    box.className = "review-box";
    const actions = $(".msg-actions", bubble);
    bubble.insertBefore(box, actions || null);
  }
  const v = normVerdict(r.verdict);
  const cls = r.pending ? "pending" : v === "OK" ? "ok" : v === "CAUTION" ? "warn" : v === "DO NOT RUN" ? "stop" : "error";
  box.className = `review-box ${cls}`;
  const who = r.reviewer ? ` by ${escHtml(r.reviewer)}` : "";
  if (r.pending) {
    box.innerHTML = `<div class="review-head"><span class="sec-spinner" aria-hidden="true"></span> Security check${who} running…</div>`;
    applySnippetBadges(bubble, null, { pending: true, reviewer: r.reviewer });
    if (state.activeArtifact && isSnippetPath(state.activeArtifact.path)) {
      renderArtifactReviewBanner($("#art-body"), { pending: true, reviewer: r.reviewer });
      applySnippetBadges($("#art-body"), null, { pending: true, reviewer: r.reviewer });
    }
    return;
  }
  const label = { ok: "OK", warn: "CAUTION", stop: "DO NOT RUN", error: v || "ERROR" }[cls];
  box.innerHTML = `<div class="review-head">🛡 Security check${who}: <strong>${escHtml(label)}</strong>${buildReviewFailedTag(r)}</div>` +
    `<div class="md">${renderMarkdown(r.text || "")}</div>`;
  wireInteractiveElements(box);
  wireFixFeedbackButton(box, r, state.activeArtifact && isSnippetPath(state.activeArtifact.path) ? state.activeArtifact.path : null);
  if (r.snippet_reviews) mergeSnippetReviews(r.snippet_reviews);
  applySnippetBadges(bubble, r.snippet_reviews || null, { pending: false });
  if (state.activeArtifact) {
    const artPath = state.activeArtifact.path;
    const artRev = (r.file_reviews && r.file_reviews[artPath]) || (isSnippetPath(artPath) ? r : null);
    if (artRev) {
      state.activeArtifact.file_review = artRev;
      renderArtifactReviewBanner($("#art-body"), artRev);
    }
    applySnippetBadges($("#art-body"), r.snippet_reviews || null, { pending: false });
  }
  const btn = $(".review-btn", bubble);
  if (cls === "error") {
    if (btn) { btn.disabled = false; btn.textContent = "🛡 Retry"; }
    else if (msgId) addReviewButton(bubble, msgId, "🛡 Retry");
  } else if (btn) {
    btn.remove();
  }
}

function addApproveExecuteBar(bubble, convId) {
  if (!bubble || $(".approve-exec-bar", bubble)) return;
  const bar = document.createElement("div");
  bar.className = "approve-exec-bar";
  bar.innerHTML = `<span>🔒 Plan first: review the plan and the audit above before executing.</span>` +
    `<button class="approve-exec-btn" type="button">✓ Approve &amp; execute</button>`;
  const btn = $(".approve-exec-btn", bar);
  btn.addEventListener("click", () => {
    if (state.runs.has(convId)) return;
    btn.disabled = true;
    btn.textContent = "Executing…";
    sendMessage({
      convId,
      text: "Approved — execute the proposed plan above and report the result.",
      attachments: [],
      executeApproved: true,
    });
  });
  const actions = $(".msg-actions", bubble);
  bubble.insertBefore(bar, actions || null);
}

function addReviewButton(bubble, msgId, label = "🛡 Check") {
  const actions = $(".msg-actions", bubble);
  if (!actions || !msgId || $(".review-btn", actions)) return;
  if (label === "🛡 Check" && $(".review-box", bubble)) return;
  const btn = document.createElement("button");
  btn.className = "review-btn";
  btn.type = "button";
  btn.textContent = label;
  btn.title = "Have a second AI model audit the code in this reply";
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    renderReviewBox(bubble, { pending: true }, msgId);
    try {
      const r = await api(`/api/messages/${msgId}/review`, { method: "POST" });
      renderReviewBox(bubble, r, msgId);
    } catch (err) {
      renderReviewBox(bubble, { verdict: "ERROR", text: `Security check failed: ${err.message}` }, msgId);
    }
  });
  actions.appendChild(btn);
}

const VERBOSITY_ORDER = ["concise", "normal", "detailed"];
const VERBOSITY_META = {
  concise: {
    label: "⚡ Concise",
    desc: "Short, direct answers (3–6 lines). Use 📖 Explain more below a reply for details.",
    title: "Response style: Concise (3–6 lines). Click to switch to Normal.",
  },
  normal: {
    label: "Normal",
    desc: "Standard response length without extra brevity limits.",
    title: "Response style: Normal. Click to switch to Deep.",
  },
  detailed: {
    label: "📖 Deep",
    desc: "Comprehensive explanation with rationale, alternatives, and caveats.",
    title: "Response style: Deep (detailed). Click to switch to Concise.",
  },
};

function updateVerbosityButton() {
  const b = $("#btn-verbosity");
  if (!b) return;
  const mode = VERBOSITY_META[state.verbosity] ? state.verbosity : "concise";
  const meta = VERBOSITY_META[mode];
  b.textContent = meta.label;
  b.title = meta.title;
  b.classList.toggle("active", mode === "concise");
  b.classList.toggle("mode-detailed", mode === "detailed");
}

function updateReviewButton() {
  const b = $("#btn-review");
  if (!b) return;
  const cnt = activeReviewerCount();
  b.classList.toggle("active", state.reviewAuto && cnt > 0);
  b.textContent = state.reviewAuto ? `🛡 Auto (${cnt}×)` : "🛡 Auto off";
  b.title = state.reviewAuto
    ? `AI Code Guard is ON (${cnt} ${cnt === 1 ? "other AI" : "other AIs"} for this chat). Click to toggle; configure reviewers in ⚙ Settings.`
    : "AI Code Guard is OFF: use 🛡 Check on any reply or artifact. Click to enable auto-review.";
}

