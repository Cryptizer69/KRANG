// --- Live Artifact Split Pane ---
function setArtifactPaneOpen(open) {
  const pane = $("#artifact-pane");
  const resizer = $("#resizer");
  const btn = $("#btn-artifact");
  pane.classList.toggle("open", open);
  resizer.classList.toggle("visible", open);
  btn.classList.toggle("active", open);
  if (window.innerWidth <= 980) {
    $("#backdrop").classList.toggle("open", open);
  }
  if (open && !state.activeArtifact && !state.artifactTreeOpen) {
    const first = state.artifactTabs[0] || state.snippetFiles[0];
    if (first) openArtifactByPath(first.path, { silent: true });
    else toggleArtifactTree(true);
  }
}

function getActivePinnedContext(cid = null) {
  const key = cid || state.activeId || "__new__";
  return state.pinnedContext[key] || [];
}

function syncArtPinBtn() {
  const btn = $("#art-pin-ctx-btn");
  if (!btn) return;
  if (!state.activeArtifact || state.activeArtifact.is_image || state.artifactTreeOpen) {
    btn.style.display = "none";
    return;
  }
  btn.style.display = "inline-flex";
  const pinned = getActivePinnedContext().includes(state.activeArtifact.path);
  btn.classList.toggle("active", pinned);
  btn.textContent = pinned ? "📌 Pinned" : "📌 Context";
  btn.title = pinned ? "Unpin this file from active chat context" : "Pin this file as active chat context";
}

function renderPinnedContextBar() {
  const bar = $("#pinned-ctx-bar");
  if (!bar) return;
  const list = getActivePinnedContext();
  if (!list.length) {
    bar.style.display = "none";
    bar.innerHTML = "";
    return;
  }
  bar.style.display = "flex";
  bar.innerHTML = "";
  for (const p of list) {
    const chip = document.createElement("span");
    chip.className = "pinned-ctx-chip";
    chip.title = `Pinned workspace context: ${p}`;
    chip.innerHTML = `<span>📌 ${escHtml(p)}</span>`;
    const rm = document.createElement("button");
    rm.type = "button";
    rm.textContent = "×";
    rm.title = "Remove from chat context";
    rm.addEventListener("click", () => togglePinContextFile(p));
    chip.appendChild(rm);
    bar.appendChild(chip);
  }
}

function togglePinContextFile(relPath) {
  if (!relPath) return;
  const key = state.activeId || "__new__";
  const cur = [...(state.pinnedContext[key] || [])];
  const idx = cur.indexOf(relPath);
  if (idx >= 0) cur.splice(idx, 1);
  else {
    if (cur.length >= 5) cur.shift();
    cur.push(relPath);
  }
  if (cur.length) state.pinnedContext[key] = cur;
  else delete state.pinnedContext[key];
  renderPinnedContextBar();
  syncArtPinBtn();
}

function renderRelatedChatsBar(chats) {
  const bar = $("#art-related-bar");
  if (!bar) return;
  if (!Array.isArray(chats) || !chats.length || state.artifactTreeOpen) {
    bar.style.display = "none";
    bar.innerHTML = "";
    return;
  }
  const RELATED_VISIBLE = 3;
  const expanded = localStorage.getItem("krang_related_expanded") === "1";
  const hidden = Math.max(0, chats.length - RELATED_VISIBLE);
  const shown = expanded || !hidden ? chats : chats.slice(0, RELATED_VISIBLE);
  bar.style.display = "flex";
  bar.classList.toggle("expanded", expanded);
  bar.innerHTML = `<span class="art-related-lbl">💬 Chats:</span>`;
  for (const c of shown) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "art-related-chip";
    btn.title = `${c.title} (${c.engine})`;
    btn.innerHTML = `<span class="dot ${escHtml(engineDotClass(c.engine))}"></span><span>${escHtml(c.title)}</span>`;
    btn.addEventListener("click", () => selectConversation(c.id));
    bar.appendChild(btn);
  }
  if (hidden) {
    const tog = document.createElement("button");
    tog.type = "button";
    tog.className = "art-related-chip art-related-toggle";
    tog.textContent = expanded ? "Show less" : `+${hidden} more`;
    tog.title = expanded ? "Show only the 3 most recent chats" : "Show all chats that touched this file";
    tog.addEventListener("click", () => {
      localStorage.setItem("krang_related_expanded", expanded ? "0" : "1");
      renderRelatedChatsBar(chats);
    });
    bar.appendChild(tog);
  }
}

function renderVaultTreeNodes(nodes, filterLow, activePath, matchState = null) {
  const frag = document.createDocumentFragment();
  for (const node of nodes || []) {
    if (node.type === "dir") {
      const children = node.children || [];
      if (!children.length) continue;
      const det = document.createElement("details");
      det.className = "art-tree-dir";
      const sum = document.createElement("summary");
      sum.textContent = `${node.is_snippet ? "📋" : "📁"} ${node.name}`;
      det.appendChild(sum);
      const childWrap = document.createElement("div");
      childWrap.className = "art-tree-children";

      if (filterLow) {
        const subFrag = renderVaultTreeNodes(children, filterLow, activePath, matchState);
        if (!subFrag.childNodes.length) continue;
        det.open = true;
        childWrap.appendChild(subFrag);
      } else {
        const shouldOpen = Boolean(node.is_snippet || (activePath && activePath.startsWith(node.path + "/")));
        if (shouldOpen) {
          det.open = true;
          childWrap.appendChild(renderVaultTreeNodes(children, "", activePath, null));
        } else {
          det.addEventListener("toggle", () => {
            if (det.open && !childWrap.childNodes.length) {
              childWrap.appendChild(renderVaultTreeNodes(children, "", activePath, null));
            }
          });
        }
      }
      det.appendChild(childWrap);
      frag.appendChild(det);
    } else {
      if (filterLow) {
        if (!node.path.toLowerCase().includes(filterLow)) continue;
        if (matchState) {
          if (matchState.count >= matchState.limit) {
            matchState.capped = true;
            continue;
          }
          matchState.count += 1;
        }
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "art-tree-file" + (activePath === node.path ? " active" : "");
      btn.title = node.path;
      btn.textContent = `${node.is_snippet ? "📋" : node.is_image ? "🖼" : "📄"} ${node.name}`;
      btn.addEventListener("click", () => openArtifactByPath(node.path));
      frag.appendChild(btn);
    }
  }
  return frag;
}

async function toggleArtifactTree(forceOpen = null) {
  const next = forceOpen !== null ? Boolean(forceOpen) : !state.artifactTreeOpen;
  if (!next) {
    if (state.activeArtifact) {
      showArtifact(state.activeArtifact, false);
    } else {
      state.artifactTreeOpen = false;
      $("#art-tree-btn")?.classList.remove("active");
      $("#art-body").innerHTML = "";
    }
    return;
  }
  setArtifactPaneOpen(true);
  state.artifactTreeOpen = true;
  state.artifactEditing = false;
  state.artifactDiffOpen = false;
  $("#art-tree-btn")?.classList.add("active");
  $("#art-save-btn").style.display = "none";
  $("#art-edit-btn").style.display = "none";
  if ($("#art-diff-btn")) $("#art-diff-btn").style.display = "none";
  if ($("#art-review-btn")) $("#art-review-btn").style.display = "none";
  if ($("#art-pin-ctx-btn")) $("#art-pin-ctx-btn").style.display = "none";
  renderRelatedChatsBar([]);
  const body = $("#art-body");
  body.className = "art-body";
  body.innerHTML = `<div class="set-sub">Loading workspace tree…</div>`;
  try {
    const res = await api("/api/vault/tree");
    state.vaultTreeCache = res.tree || [];
    state.vaultTreeMeta = { total: res.total || 0, truncated: Boolean(res.truncated) };
    if (!state.artifactTreeOpen) return;
    $("#art-path").textContent = `${res.workspace || "workspace"} /`;
    const wrap = document.createElement("div");
    wrap.className = "art-tree-wrap";
    const inp = document.createElement("input");
    inp.type = "text";
    inp.className = "art-tree-filter";
    inp.placeholder = "Filter files in workspace…";
    const list = document.createElement("div");
    list.className = "art-tree-list";
    const activePath = state.activeArtifact ? state.activeArtifact.path : "";
    const draw = (q) => {
      list.innerHTML = "";
      const qLow = q.trim().toLowerCase();
      const matchState = qLow ? { count: 0, limit: 250, capped: false } : null;
      const frag = renderVaultTreeNodes(state.vaultTreeCache, qLow, activePath, matchState);
      if (!frag.childNodes.length) {
        list.innerHTML = `<div class="set-sub">No matching files.</div>`;
      } else {
        list.appendChild(frag);
        if (matchState && matchState.capped) {
          const note = document.createElement("div");
          note.className = "set-sub";
          note.textContent = `Showing first ${matchState.limit} matches — type more to narrow down.`;
          list.appendChild(note);
        } else if (!qLow && state.vaultTreeMeta && state.vaultTreeMeta.truncated) {
          const note = document.createElement("div");
          note.className = "set-sub";
          note.textContent = `Showing first ${state.vaultTreeMeta.total} workspace items.`;
          list.appendChild(note);
        }
      }
    };
    inp.addEventListener("input", () => draw(inp.value));
    wrap.appendChild(inp);
    wrap.appendChild(list);
    body.innerHTML = "";
    body.appendChild(wrap);
    draw("");
    inp.focus();
  } catch (err) {
    body.innerHTML = `<div class="integ-msg err">Failed to load tree: ${escHtml(err.message)}</div>`;
  }
}

function ensureArtifactTab(path, name) {
  if (!state.artifactTabs.some((t) => t.path === path)) {
    state.artifactTabs.unshift({ path, name: name || path.split("/").pop() });
    if (state.artifactTabs.length > 10) state.artifactTabs.pop();
  }
  renderArtifactTabs();
}

function renderArtifactTabs() {
  const bar = $("#art-tabs");
  bar.innerHTML = "";
  const seen = new Set();
  const combined = [];
  for (const t of state.artifactTabs) {
    if (!seen.has(t.path)) { seen.add(t.path); combined.push(t); }
  }
  for (const k of state.snippetFiles) {
    if (!seen.has(k.path)) { seen.add(k.path); combined.push(k); }
  }
  for (const item of combined.slice(0, 12)) {
    const btn = document.createElement("button");
    const active = state.activeArtifact && state.activeArtifact.path === item.path;
    btn.className = "art-tab" + (active ? " active" : "");
    btn.type = "button";
    const icon = isSnippetPath(item.path) ? "📋" : "📄";
    btn.textContent = `${icon} ${item.name.replace(/\.md$/, "")}`;
    btn.title = item.path;
    btn.addEventListener("click", () => openArtifactByPath(item.path));
    bar.appendChild(btn);
  }
}

function showArtifact(fileObj, flashLive = false) {
  state.activeArtifact = fileObj;
  state.artifactEditing = false;
  state.artifactDiffOpen = false;
  state.artifactTreeOpen = false;
  $("#art-tree-btn")?.classList.remove("active");
  ensureArtifactTab(fileObj.path, fileObj.name);
  setArtifactPaneOpen(true);

  $("#art-path").textContent = fileObj.path;
  renderRelatedChatsBar(fileObj.related_chats || []);
  syncArtPinBtn();
  const obsLink = $("#art-obs-link");
  const obsVault = state.config?.obsidian_vault || "";
  if (obsLink) {
    if (obsVault) {
      obsLink.style.display = "inline-flex";
      obsLink.href = `obsidian://open?vault=${encodeURIComponent(obsVault)}&file=${encodeURIComponent(fileObj.path)}`;
    } else {
      obsLink.style.display = "none";
    }
  }
  $("#art-edit-btn").style.display = "inline-flex";
  $("#art-save-btn").style.display = "none";
  const diffBtn = $("#art-diff-btn");
  if (diffBtn) {
    diffBtn.style.display = (state.vaultIsGit && !fileObj.is_image) ? "inline-flex" : "none";
    diffBtn.classList.remove("active");
  }

  const pill = $("#art-live-pill");
  pill.classList.remove("show");
  if (flashLive) {
    void pill.offsetWidth;
    pill.classList.add("show");
  }

  const body = $("#art-body");
  body.className = "art-body md";
  const isSnippet = isSnippetPath(fileObj.path);
  body.innerHTML = renderMarkdown(fileObj.content, {
    interactiveChecks: true,
    detectCommands: isSnippet,
  });
  wireInteractiveElements(body, null, fileObj.path);
  if (fileObj.snippet_reviews) mergeSnippetReviews(fileObj.snippet_reviews);
  applySnippetBadges(body, fileObj.snippet_reviews || null);
  if (fileObj.file_review) renderArtifactReviewBanner(body, fileObj.file_review);
  const hasCopyFields = Boolean($(".code-wrap, .cmd-row", body));
  const revBtn = $("#art-review-btn");
  if (revBtn) {
    revBtn.style.display = hasCopyFields ? "inline-flex" : "none";
    revBtn.disabled = false;
    revBtn.textContent = "🛡 Check";
  }

  if (state.activeId && state.activeConv) {
    state.activeConv.active_artifact = fileObj.path;
  }

  // Automatically run missing security reviews on snippet folder files
  // (e.g. after a restart, crash, or edit outside a chat turn)
  if (isSnippet && hasCopyFields && state.reviewAuto) {
    const snippetTexts = [
      ...$$(".code-wrap pre code", body).map((el) => el.textContent),
      ...$$(".cmd-row .cmd-text", body).map((el) => el.textContent),
    ];
    const hasUnchecked =
      !fileObj.file_review ||
      snippetTexts.some((txt) => {
        const h = snippetHash(txt);
        return !((fileObj.snippet_reviews && fileObj.snippet_reviews[h]) || state.snippetReviews[h]);
      });
    const fileSig = `${fileObj.path}:${fileObj.mtime}`;
    const isConvRunning = Boolean(
      state.activeId && (state.runs.has(state.activeId) || state.remoteRunning.has(state.activeId))
    );
    if (hasUnchecked && isConvRunning) {
      applySnippetBadges(body, fileObj.snippet_reviews || null, { pending: true });
    } else if (hasUnchecked && !isConvRunning && !state.artifactReviewInFlight && !state.autoReviewedFiles.has(fileSig)) {
      state.autoReviewedFiles.add(fileSig);
      reviewActiveArtifact();
    }
  }
}

function renderArtifactReviewBanner(body, r) {
  let box = $("#art-review-box", body);
  if (!box) {
    box = document.createElement("div");
    box.id = "art-review-box";
    box.className = "review-box art-review-compact";
    body.insertBefore(box, body.firstChild);
  }
  const v = normVerdict(r.verdict);
  const cls = r.pending ? "pending" : v === "OK" ? "ok" : v === "CAUTION" ? "warn" : v === "DO NOT RUN" ? "stop" : "error";
  box.className = `review-box art-review-compact ${cls}`;
  const who = r.reviewer ? ` by ${escHtml(r.reviewer)}` : "";
  if (r.pending) {
    box.innerHTML = `<div class="review-head-row"><div class="review-head"><span class="sec-spinner" aria-hidden="true"></span> Security check${who} running…</div></div>`;
    return;
  }
  const label = { ok: "OK", warn: "CAUTION", stop: "DO NOT RUN", error: v || "ERROR" }[cls];
  const bodyText = (r.text || r.summary || "").trim();
  box.innerHTML =
    `<div class="review-head-row">` +
      `<div class="review-head">🛡 Check${who}: <strong>${escHtml(label)}</strong>${buildReviewFailedTag(r)}</div>` +
      `<div class="review-head-actions"></div>` +
    `</div>` +
    (bodyText ? `<div class="review-details md" style="display:none">${renderMarkdown(bodyText)}</div>` : "");
  const actionsEl = $(".review-head-actions", box);
  if (bodyText && actionsEl) {
    const detEl = $(".review-details", box);
    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "review-toggle-btn";
    toggleBtn.textContent = "Details ▾";
    toggleBtn.addEventListener("click", () => {
      const open = detEl.style.display !== "none";
      detEl.style.display = open ? "none" : "block";
      toggleBtn.textContent = open ? "Details ▾" : "Details ▴";
    });
    actionsEl.appendChild(toggleBtn);
  }
  if ((v === "CAUTION" || v === "DO NOT RUN") && bodyText && actionsEl) {
    const fixAllBtn = document.createElement("button");
    fixAllBtn.type = "button";
    fixAllBtn.className = "review-fix-btn compact";
    fixAllBtn.textContent = "🔧 Fix all";
    fixAllBtn.title = "Send all review items to the agent to resolve directly";
    fixAllBtn.addEventListener("click", () => {
      const cid = state.activeId;
      if (cid && state.runs.has(cid)) return;
      fixAllBtn.disabled = true;
      fixAllBtn.textContent = "…";
      const artPath = state.activeArtifact ? state.activeArtifact.path : "";
      const targetRef = artPath ? ` about \`${artPath}\`` : "";
      const prompt = `Address this security review (${v}${r.reviewer ? ` by ${r.reviewer}` : ""})${targetRef}: update the valid points directly in the snippet file, briefly note any false-positive noise, and reply in the conversation's language.\n\n${bodyText}`;
      if (cid) {
        sendMessage({ convId: cid, text: prompt, attachments: [] });
      } else {
        const inp = $("#input");
        if (inp) { inp.value = prompt; sendMessage(); }
      }
    });
    actionsEl.appendChild(fixAllBtn);
  }
}

async function reviewActiveArtifact() {
  if (!state.activeArtifact || state.artifactReviewInFlight) return;
  const targetPath = state.activeArtifact.path;
  state.artifactReviewInFlight = true;
  const btn = $("#art-review-btn");
  const body = $("#art-body");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Check…"; }
  renderArtifactReviewBanner(body, { pending: true });
  applySnippetBadges(body, null, { pending: true, forcePending: true });
  try {
    const mainEngine = (state.activeConv && state.activeConv.engine) || state.engine || "claude";
    const r = await api("/api/vault/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: targetPath, main_engine: mainEngine }),
    });
    if (r.snippet_reviews) {
      mergeSnippetReviews(r.snippet_reviews);
    }
    const sameView = state.activeArtifact &&
      state.activeArtifact.path === targetPath &&
      !state.artifactTreeOpen &&
      !state.artifactEditing &&
      !state.artifactDiffOpen;
    if (sameView) {
      if (r.snippet_reviews) state.activeArtifact.snippet_reviews = r.snippet_reviews;
      if (r.file_review) state.activeArtifact.file_review = r.file_review;
      renderArtifactReviewBanner(body, r);
      applySnippetBadges(body, r.snippet_reviews || null, { pending: false });
    }
  } catch (err) {
    const sameView = state.activeArtifact &&
      state.activeArtifact.path === targetPath &&
      !state.artifactTreeOpen &&
      !state.artifactEditing &&
      !state.artifactDiffOpen;
    if (sameView) {
      renderArtifactReviewBanner(body, { verdict: "ERROR", text: `Security check failed: ${err.message}` });
      applySnippetBadges(body, null, { pending: false });
    }
  } finally {
    state.artifactReviewInFlight = false;
    if (btn) { btn.disabled = false; btn.textContent = "🛡 Check"; }
  }
}

// silent: automatic opens (chat switch, live refresh) never pop up an alert. A file that
// no longer exists is dropped from the panel and unlinked from the chat instead.
async function openArtifactByPath(relPath, { silent = false } = {}) {
  try {
    const data = await api(`/api/vault/file?path=${encodeURIComponent(relPath)}`);
    showArtifact(data, false);
  } catch (err) {
    const gone = /not found|HTTP 404/i.test(err.message || "");
    if (gone) forgetMissingArtifact(relPath);
    if (!silent) alert(`Could not open ${relPath}: ${err.message}`);
  }
}

function forgetMissingArtifact(relPath) {
  if (Array.isArray(state.artifactTabs)) {
    state.artifactTabs = state.artifactTabs.filter((t) => t.path !== relPath);
    if (typeof renderArtifactTabs === "function" && $("#art-tabs")) renderArtifactTabs();
  }
  const conv = state.activeConv;
  if (state.activeId && conv && conv.active_artifact === relPath) {
    conv.active_artifact = "";
    api(`/api/conversations/${encodeURIComponent(state.activeId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active_artifact: "" }),
    }).catch(() => {});
  }
}

async function openArtifactByWiki(wikiName) {
  try {
    const data = await api(`/api/vault/resolve?name=${encodeURIComponent(wikiName)}`);
    showArtifact(data, false);
  } catch (_) {
    alert(`Note [[${wikiName}]] not found in workspace.`);
  }
}

function enterArtifactEditMode() {
  if (!state.activeArtifact) return;
  state.artifactEditing = true;
  $("#art-edit-btn").style.display = "none";
  $("#art-save-btn").style.display = "inline-flex";
  const body = $("#art-body");
  body.className = "art-body";
  body.innerHTML = `<textarea class="art-editor" id="art-editor-ta"></textarea>`;
  $("#art-editor-ta").value = state.activeArtifact.content;
  $("#art-editor-ta").focus();
}

async function saveArtifactEdit() {
  if (!state.activeArtifact) return;
  const ta = $("#art-editor-ta");
  if (!ta) return;
  try {
    const updated = await api("/api/vault/file", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: state.activeArtifact.path, content: ta.value }),
    });
    showArtifact(updated, true);
  } catch (err) {
    alert(`Save failed: ${err.message}`);
  }
}

async function toggleArtifactDiff() {
  if (!state.activeArtifact) return;
  if (state.artifactDiffOpen) {
    showArtifact(state.activeArtifact, false);
    return;
  }
  const body = $("#art-body");
  const diffBtn = $("#art-diff-btn");
  state.artifactDiffOpen = true;
  state.artifactEditing = false;
  $("#art-save-btn").style.display = "none";
  $("#art-edit-btn").style.display = "inline-flex";
  if (diffBtn) diffBtn.classList.add("active");
  body.className = "art-body";
  body.innerHTML = `<div class="set-sub">Loading Git diff…</div>`;
  try {
    const d = await api(`/api/vault/diff?path=${encodeURIComponent(state.activeArtifact.path)}`);
    if (!state.artifactDiffOpen || !state.activeArtifact) return;
    const metaText = d.source === "working"
      ? "Uncommitted changes in workspace"
      : d.source === "untracked"
        ? "New untracked file"
        : d.source === "last_commit"
          ? `Last commit: ${d.commit || ""}`
          : "No changes against HEAD";
    const bar = document.createElement("div");
    bar.className = "art-diff-bar";
    bar.innerHTML = `<span class="art-diff-meta">${escHtml(metaText)}</span><div class="art-diff-btns"></div>`;
    const btns = $(".art-diff-btns", bar);
    const backBtn = document.createElement("button");
    backBtn.type = "button";
    backBtn.className = "btn-icon";
    backBtn.textContent = "← Back to file";
    backBtn.addEventListener("click", () => showArtifact(state.activeArtifact, false));
    btns.appendChild(backBtn);
    if (d.can_revert) {
      const revBtn = document.createElement("button");
      revBtn.type = "button";
      revBtn.className = "btn-danger";
      revBtn.textContent = "↩ Revert changes";
      revBtn.addEventListener("click", async () => {
        if (!confirm(`Revert uncommitted Git changes in ${state.activeArtifact.path}?`)) return;
        revBtn.disabled = true;
        try {
          const fresh = await api("/api/vault/revert", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: state.activeArtifact.path }),
          });
          showArtifact(fresh, true);
        } catch (err) {
          alert(`Revert failed: ${err.message}`);
          revBtn.disabled = false;
        }
      });
      btns.appendChild(revBtn);
    }
    body.innerHTML = "";
    body.appendChild(bar);
    if (d.diff) {
      const pre = document.createElement("pre");
      pre.className = "art-diff-pre";
      for (const line of d.diff.split("\n")) {
        const sp = document.createElement("span");
        let cls = "diff-line";
        if (line.startsWith("+") && !line.startsWith("+++")) cls += " diff-add";
        else if (line.startsWith("-") && !line.startsWith("---")) cls += " diff-del";
        else if (line.startsWith("@@")) cls += " diff-hunk";
        else if (line.startsWith("diff ") || line.startsWith("index ") || line.startsWith("--- ") || line.startsWith("+++ ")) cls += " diff-meta";
        sp.className = cls;
        sp.textContent = line;
        pre.appendChild(sp);
      }
      body.appendChild(pre);
    }
  } catch (err) {
    body.innerHTML = `<div class="integ-msg err">Diff failed: ${escHtml(err.message)}</div>`;
  }
}

// --- Resizer drag ---
function initResizer() {
  const saved = Number(lsGet("krang_art_width", "brainui_art_width"));
  if (saved >= 300 && saved <= 900) {
    $("#artifact-pane").style.width = `${saved}px`;
  }
  const resizer = $("#resizer");
  let dragging = false;
  let lastWidth = null;
  resizer.addEventListener("mousedown", (e) => {
    e.preventDefault();
    dragging = true;
    lastWidth = null;
    resizer.classList.add("dragging");
  });
  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const w = Math.max(300, Math.min(window.innerWidth * 0.65, window.innerWidth - e.clientX));
    lastWidth = Math.round(w);
    $("#artifact-pane").style.width = `${w}px`;
  });
  window.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    resizer.classList.remove("dragging");
    if (lastWidth !== null) {
      try { localStorage.setItem("krang_art_width", String(lastWidth)); } catch (_) {}
    }
  });
}

