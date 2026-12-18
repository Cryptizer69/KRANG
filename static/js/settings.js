// --- Theme & Settings ---
const THEME_PRESETS = {
  kinky_pink: {
    label: "Krang Pink",
    swatch: "#1a0817",
    vars: {
      "--bg": "#140612", "--bg-elev": "#1d091b", "--bg-card": "#2a0e27", "--bg-hover": "#3a1436",
      "--border": "rgba(255, 105, 180, 0.20)", "--border-strong": "rgba(255, 105, 180, 0.38)",
      "--text": "#ffeef8", "--text-muted": "#d49bbd", "--text-dim": "#9c6288",
      "--accent": "#ff2e93", "--user-bg": "#3d1136", "--code-bg": "#0e040d", "--code-text": "#ffd6ee",
    },
  },
  midnight: {
    label: "Midnight",
    swatch: "#0b0f19",
    vars: {
      "--bg": "#0b0f19", "--bg-elev": "#111726", "--bg-card": "#161f33", "--bg-hover": "#1d2842",
      "--border": "rgba(148, 163, 184, 0.14)", "--border-strong": "rgba(148, 163, 184, 0.28)",
      "--text": "#e6edf7", "--text-muted": "#8b9bb4", "--text-dim": "#5f708a",
      "--accent": "#7c8cff", "--user-bg": "#1e2942", "--code-bg": "#090d16", "--code-text": "#dbeafe",
    },
  },
  oled: {
    label: "OLED Black",
    swatch: "#000000",
    vars: {
      "--bg": "#000000", "--bg-elev": "#0a0a0f", "--bg-card": "#12121a", "--bg-hover": "#1c1c28",
      "--border": "rgba(148, 163, 184, 0.16)", "--border-strong": "rgba(148, 163, 184, 0.30)",
      "--text": "#f1f5f9", "--text-muted": "#94a3b8", "--text-dim": "#64748b",
      "--accent": "#818cf8", "--user-bg": "#171726", "--code-bg": "#050508", "--code-text": "#e2e8f0",
    },
  },
  slate: {
    label: "Slate",
    swatch: "#1b1d24",
    vars: {
      "--bg": "#1b1d24", "--bg-elev": "#22252e", "--bg-card": "#2a2e3a", "--bg-hover": "#343947",
      "--border": "rgba(226, 232, 240, 0.12)", "--border-strong": "rgba(226, 232, 240, 0.24)",
      "--text": "#eceff4", "--text-muted": "#a3acb9", "--text-dim": "#757e8c",
      "--accent": "#f59e0b", "--user-bg": "#313646", "--code-bg": "#14161c", "--code-text": "#e5e9f0",
    },
  },
  forest: {
    label: "Forest",
    swatch: "#0b1411",
    vars: {
      "--bg": "#0b1411", "--bg-elev": "#101e19", "--bg-card": "#162922", "--bg-hover": "#1d352c",
      "--border": "rgba(167, 243, 208, 0.13)", "--border-strong": "rgba(167, 243, 208, 0.26)",
      "--text": "#ecfdf5", "--text-muted": "#94b8a8", "--text-dim": "#5f8574",
      "--accent": "#34d399", "--user-bg": "#183329", "--code-bg": "#070f0c", "--code-text": "#d1fae5",
    },
  },
  light: {
    label: "Light",
    swatch: "#f4f6fb",
    vars: {
      "--bg": "#f4f6fb", "--bg-elev": "#ffffff", "--bg-card": "#eef2f8", "--bg-hover": "#e2e8f2",
      "--border": "rgba(15, 23, 42, 0.12)", "--border-strong": "rgba(15, 23, 42, 0.22)",
      "--text": "#0f172a", "--text-muted": "#475569", "--text-dim": "#64748b",
      "--accent": "#4f46e5", "--user-bg": "#e0e7ff", "--code-bg": "#1e2433", "--code-text": "#e2e8f0",
    },
  },
};

function contrastInk(hex) {
  if (!/^#[0-9a-fA-F]{6}$/.test(hex || "")) return "#ffffff";
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return (0.299 * r + 0.587 * g + 0.114 * b) > 168 ? "#090d16" : "#ffffff";
}

function applyTheme(themeObj) {
  const t = themeObj || { preset: "kinky_pink", colors: {} };
  const preset = THEME_PRESETS[t.preset] || THEME_PRESETS.kinky_pink;
  const merged = { ...preset.vars, ...(t.colors || {}) };
  const ink = contrastInk(merged["--accent"]);
  const root = document.documentElement;
  for (const [k, v] of Object.entries(merged)) {
    root.style.setProperty(k, v);
  }
  root.style.setProperty("--accent-ink", ink);
  root.style.colorScheme = (t.preset === "light") ? "light" : "dark";
  const metaTheme = $('meta[name="theme-color"]');
  if (metaTheme && merged["--bg"]) metaTheme.setAttribute("content", merged["--bg"]);
  try {
    localStorage.setItem("krang_theme", JSON.stringify(t));
    localStorage.setItem("krang_theme_vars", JSON.stringify({ ...merged, "--accent-ink": ink }));
  } catch (_) {}
}

function applySettings(s, saveLocal = true) {
  if (!s) return;
  state.settings = {
    review_auto: Boolean(s.review_auto),
    review_models: Array.isArray(s.review_models) && s.review_models.length ? s.review_models : ["claude", "codex"],
    permission_mode: s.permission_mode || "workspace",
    verbosity: VERBOSITY_META[s.verbosity] ? s.verbosity : "concise",
    suggestions_enabled: Boolean(s.suggestions_enabled),
    byom_models: Array.isArray(s.byom_models) ? s.byom_models : [],
    theme: s.theme || { preset: "kinky_pink", colors: {} },
  };
  state.reviewAuto = state.settings.review_auto;
  state.verbosity = state.settings.verbosity;
  if (!state.settings.suggestions_enabled) renderSuggestions([]);
  if (saveLocal) {
    localStorage.setItem("krang_review", state.reviewAuto ? "1" : "0");
    localStorage.setItem("krang_verbosity", state.verbosity);
  }
  updateVerbosityButton();
  updateReviewButton();
  applyTheme(state.settings.theme);
  syncSettingsModal();
  $$(".msg-row.assistant .msg-bubble").forEach((b) => applySnippetBadges(b));
  if (state.activeArtifact) applySnippetBadges($("#art-body"));
}

let settingsSaveTimer = null;
function persistSettings(patch, immediateRefresh = false) {
  const next = { ...state.settings, ...patch };
  applySettings(next, true);
  clearTimeout(settingsSaveTimer);
  settingsSaveTimer = setTimeout(async () => {
    try {
      const data = await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(next),
      });
      if (data.settings) state.settings = data.settings;
      if (immediateRefresh) await refreshStatus();
    } catch (_) {}
  }, 150);
}

const PERM_DESC = {
  readonly: "Read-only: agents can read and advise, but cannot edit files or run commands that change anything.",
  guarded: "Plan first: the agent proposes a read-only plan, AI Code Guard audits it, and nothing runs until you click Approve & execute. The only mode where you approve before anything happens.",
  workspace: "Autonomous: agents edit files and run commands without asking you. Codex and Gemini run in a sandbox; Claude relies on its own safety classifier (auto mode). Blocked actions show up as ⛔ and every turn can be undone with ⟲ Undo turn (Git workspaces).",
};

let openIntegId = null;

function scrollToSettingsSection(secId, focusId = null) {
  const sec = $(secId);
  if (!sec) return;
  sec.scrollIntoView({ behavior: "smooth", block: "start" });
  sec.classList.remove("flash-highlight");
  void sec.offsetWidth;
  sec.classList.add("flash-highlight");
  setTimeout(() => sec.classList.remove("flash-highlight"), 1400);
  if (focusId) setTimeout(() => $(focusId)?.focus(), 220);
}

async function refreshIntegrations(force = true) {
  const btn = $("#btn-integ-refresh");
  if (btn) { btn.disabled = true; btn.textContent = "…"; }
  try {
    const data = await api(`/api/integrations${force ? "?force=1" : ""}`);
    if (Array.isArray(data.integrations)) state.integrations = data.integrations;
    if (Array.isArray(data.engines)) {
      state.engines = data.engines;
      renderEnginePills();
    }
    if (Array.isArray(data.topics)) {
      state.topics = data.topics;
      renderTopicBar();
    }
    if (data.config) state.config = data.config;
    syncSettingsModal();
  } catch (_) {
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "↻ Re-check"; }
  }
}

function buildIntegrationPanelHtml(it) {
  const m = it.meta || {};
  if (it.id === "workspace") {
    return (
      `<div class="integ-form">` +
        `<label class="integ-field"><span>Workspace folder</span><input type="text" id="cfg-workspace" value="${escHtml(m.workspace || "")}" placeholder="~/notes" /></label>` +
        `<label class="integ-field"><span>Snippets folder (optional)</span><input type="text" id="cfg-snippets" value="${escHtml(m.snippets_dir || "")}" placeholder="snippets" /></label>` +
        `<label class="integ-field"><span>Playbooks folder (optional)</span><input type="text" id="cfg-playbooks" value="${escHtml(m.playbooks_dir || "")}" placeholder="playbooks" /></label>` +
        `<div class="integ-save-row">` +
          `<button type="button" class="btn-icon integ-save-btn" data-save-cfg="workspace">Save to config.json</button>` +
          `<span class="integ-msg" id="integ-msg-workspace"></span>` +
        `</div>` +
      `</div>`
    );
  }
  if (it.id === "obsidian") {
    return (
      `<div class="integ-form">` +
        `<label class="integ-field"><span>Obsidian vault name (for obsidian:// links, empty = off)</span><input type="text" id="cfg-obsidian-vault" value="${escHtml(m.obsidian_vault || "")}" placeholder="notes" /></label>` +
        `<div class="integ-save-row">` +
          `<button type="button" class="btn-icon integ-save-btn" data-save-cfg="obsidian">Save to config.json</button>` +
          `<span class="integ-msg" id="integ-msg-obsidian"></span>` +
        `</div>` +
      `</div>`
    );
  }
  if (it.id === "cli_agents") {
    const rows = (m.clis || []).map((c) => {
      const badge = c.available
        ? `<span class="integ-cli-ok">✓ Found</span>`
        : `<span class="integ-cli-off">Not found</span>`;
      let sub = c.available
        ? `<div class="integ-cli-path">${escHtml(c.path || "")}</div>`
        : `<div class="integ-cmd-box"><code>${escHtml(c.install || "")}</code><button type="button" class="integ-copy-btn" data-copy-cmd="${escHtml(c.install || "")}">Copy</button></div>`;
      if (c.available && c.sandbox === "broken") {
        sub += `<div class="integ-sub">⚠ Sandbox blocked: AppArmor stops bubblewrap, so every Codex shell command fails. Run once on this machine (needs sudo, safe to re-run):</div>` +
          `<div class="integ-cmd-box"><code>${escHtml(c.sandbox_fix || "")}</code><button type="button" class="integ-copy-btn" data-copy-cmd="${escHtml(c.sandbox_fix || "")}">Copy</button></div>`;
      } else if (c.available && c.sandbox === "ok") {
        sub += `<div class="integ-cli-path">Sandbox: ok</div>`;
      }
      return `<div class="integ-cli-row"><div class="integ-cli-top"><strong>${escHtml(c.label)}</strong>${badge}</div>${sub}</div>`;
    }).join("");
    return `${rows}<div class="integ-save-row"><button type="button" class="btn-icon" data-recheck="1">↻ Re-scan</button></div>`;
  }
  if (it.id === "network") {
    const urls = [m.local_url];
    const port = m.port || state.config?.port || 6969;
    if (m.tailscale_ip) urls.push(`http://${m.tailscale_ip}:${port}`, `https://…:8443 (tailscale serve)`);
    if (m.netbird_ip) urls.push(`http://${m.netbird_ip}:${port}`);
    const list = urls.filter(Boolean).map((u) => `<code>${escHtml(u)}</code>`).join(" · ");
    const setup = (!m.tailscale_ip && !m.netbird_ip && m.setup_cmd)
      ? `<div class="integ-sub">No Tailscale/NetBird detected. For mobile HTTPS access:</div><div class="integ-cmd-box"><code>${escHtml(m.setup_cmd)}</code><button type="button" class="integ-copy-btn" data-copy-cmd="${escHtml(m.setup_cmd)}">Copy</button></div>`
      : "";
    return `<div class="integ-sub">Reachable at: ${list}</div>${setup}${installAppHelpHtml()}`;
  }
  if (it.id === "github") {
    if (m.user) {
      return `<div class="integ-sub">Signed in as <strong>${escHtml(m.user)}</strong> via <code>gh</code>.</div>`;
    }
    return (
      `<div class="integ-sub">Sign in once on the host so agents can access PRs/repos:</div>` +
      `<div class="integ-cmd-box"><code>${escHtml(m.setup_cmd || "gh auth login")}</code><button type="button" class="integ-copy-btn" data-copy-cmd="${escHtml(m.setup_cmd || "gh auth login")}">Copy</button></div>` +
      `<div class="integ-save-row"><button type="button" class="btn-icon" data-recheck="1">↻ Re-check</button></div>`
    );
  }
  if (it.id === "mcp") {
    if (Array.isArray(m.servers) && m.servers.length) {
      return `<div class="integ-sub">Active servers: <code>${escHtml(m.servers.join(", "))}</code></div>`;
    }
    return `<div class="integ-sub">${escHtml(m.hint || "Add MCP servers in ~/.claude.json or ~/.codex/config.toml.")}</div>`;
  }
  return "";
}

function renderIntegrations() {
  const list = $("#set-integrations");
  if (!list) return;
  const items = state.integrations || [];
  if (!items.length) {
    list.innerHTML = `<div class="set-sub">Loading connected services…</div>`;
    return;
  }
  list.innerHTML = "";
  for (const it of items) {
    const cls = it.status === "connected" ? "connected" : it.status === "local" ? "local" : "off";
    const badge = it.status === "connected" ? "● Connected" : it.status === "local" ? "● Local" : "Off";
    const isJump = it.id === "byom" || it.id === "mobile_share";
    const isOpen = !isJump && openIntegId === it.id;

    const card = document.createElement("div");
    card.className = `integ-card${isOpen ? " open" : ""}`;

    const row = document.createElement("div");
    row.className = "integ-row clickable";
    row.tabIndex = 0;
    row.setAttribute("role", "button");
    row.setAttribute("aria-expanded", isOpen ? "true" : "false");
    row.innerHTML =
      `<div class="integ-left">` +
        `<span class="integ-icon">${escHtml(it.icon || "🔗")}</span>` +
        `<div class="integ-info">` +
          `<div class="integ-name">${escHtml(it.name || "")}</div>` +
          `<div class="integ-detail" title="${escHtml(it.detail || "")}">${escHtml(it.detail || "")}</div>` +
        `</div>` +
      `</div>` +
      `<div class="integ-right">` +
        `<span class="integ-pill ${cls}">${badge}</span>` +
        `<span class="integ-caret">${isJump ? "↗" : "▾"}</span>` +
      `</div>`;

    const activate = () => {
      if (it.id === "byom") {
        scrollToSettingsSection("#settings-sec-byom", "#byom-label");
        return;
      }
      if (it.id === "mobile_share") {
        scrollToSettingsSection("#settings-sec-share");
        return;
      }
      openIntegId = openIntegId === it.id ? null : it.id;
      renderIntegrations();
    };
    row.addEventListener("click", activate);
    row.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        activate();
      }
    });
    card.appendChild(row);

    if (isOpen) {
      const panel = document.createElement("div");
      panel.className = "integ-panel";
      panel.innerHTML = buildIntegrationPanelHtml(it);

      $$(".integ-copy-btn", panel).forEach((btn) => {
        btn.addEventListener("click", () => copyText(btn.dataset.copyCmd || "", btn));
      });
      $$("[data-recheck]", panel).forEach((btn) => {
        btn.addEventListener("click", () => refreshIntegrations(true));
      });
      $$("[data-save-cfg]", panel).forEach((btn) => {
        btn.addEventListener("click", async () => {
          const kind = btn.dataset.saveCfg;
          const msgEl = $(`#integ-msg-${kind}`, panel);
          let patch = {};
          if (kind === "workspace") {
            patch = {
              workspace: ($("#cfg-workspace", panel)?.value || "").trim(),
              snippets_dir: ($("#cfg-snippets", panel)?.value || "").trim(),
              playbooks_dir: ($("#cfg-playbooks", panel)?.value || "").trim(),
            };
          } else if (kind === "obsidian") {
            patch = { obsidian_vault: ($("#cfg-obsidian-vault", panel)?.value || "").trim() };
          }
          btn.disabled = true;
          if (msgEl) { msgEl.className = "integ-msg"; msgEl.textContent = "Saving…"; }
          try {
            const res = await api("/api/config", {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(patch),
            });
            if (res.config) state.config = res.config;
            if (Array.isArray(res.integrations)) state.integrations = res.integrations;
            if (Array.isArray(res.topics)) {
              state.topics = res.topics;
              renderTopicBar();
            }
            if (Array.isArray(res.snippets)) {
              state.snippetFiles = res.snippets;
              renderArtifactTabs();
            }
            if (Array.isArray(res.playbooks)) {
              state.playbooks = res.playbooks;
              renderActivePlaybookBar();
            }
            renderIntegrations();
            const freshMsg = $(`#integ-msg-${kind}`);
            if (freshMsg) {
              freshMsg.className = "integ-msg ok";
              freshMsg.textContent = "✓ Saved";
            }
            refreshStatus();
          } catch (err) {
            btn.disabled = false;
            if (msgEl) {
              msgEl.className = "integ-msg err";
              msgEl.textContent = err.message || "Save failed";
            }
          }
        });
      });

      card.appendChild(panel);
    }

    list.appendChild(card);
  }
}

function syncSettingsModal() {
  renderIntegrations();
  const autoCb = $("#set-review-auto");
  if (autoCb) autoCb.checked = Boolean(state.settings.review_auto);

  // Dynamically render reviewer checkboxes (installed CLIs + enabled BYOM models)
  const revWrap = $("#set-review-models");
  const selected = state.settings.review_models || [];
  const enabled = new Set(selected);
  if (revWrap) {
    const avail = (state.engines || []).filter((e) => e.available);
    const list = avail.length ? avail : [
      { id: "claude", label: "Claude" },
      { id: "codex", label: "Codex (GPT)" },
      { id: "gemini", label: "Gemini" },
    ];
    revWrap.innerHTML = "";
    for (const eng of list) {
      const lbl = document.createElement("label");
      lbl.className = "model-check";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = eng.id;
      cb.checked = enabled.has(eng.id);
      cb.addEventListener("change", () => {
        const picked = $$("#set-review-models input[type=checkbox]:checked").map((x) => x.value);
        if (!picked.length) { cb.checked = true; return; }
        persistSettings({ review_models: picked });
      });
      lbl.appendChild(cb);
      const dot = document.createElement("span");
      dot.className = `dot ${engineDotClass(eng.id)}`;
      lbl.appendChild(dot);
      lbl.appendChild(document.createTextNode(eng.label));
      revWrap.appendChild(lbl);
    }
  }

  const pill = $("#set-reviewer-count-pill");
  const sum = $("#set-reviewer-summary");
  const curCnt = activeReviewerCount();
  const curEng = (state.activeConv && state.activeConv.engine) || state.engine || "claude";
  if (pill) {
    pill.textContent = `${selected.length} selected · ${curCnt} active here`;
  }
  if (sum) {
    if (selected.length === 1) {
      sum.textContent = `Tip: select at least 2 models so every chat always has another AI to review it (active chat model is skipped).`;
    } else if (curCnt >= 2) {
      sum.textContent = `${curCnt} other AIs review this chat in parallel (${engineLabel(curEng)} is skipped). Green ✓✓ requires all to return OK.`;
    } else {
      sum.textContent = `Active chat model (${engineLabel(curEng)}) is skipped automatically — ${curCnt} ${curCnt === 1 ? "other AI" : "other AIs"} will review this chat.`;
    }
  }

  // Execution mode buttons
  const pm = state.settings.permission_mode || "workspace";
  $$("#set-perm-mode .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === pm);
  });
  const pDesc = $("#set-perm-desc");
  if (pDesc) pDesc.textContent = PERM_DESC[pm] || PERM_DESC.workspace;

  // Response style / verbosity buttons
  const vm = VERBOSITY_META[state.settings.verbosity] ? state.settings.verbosity : "concise";
  $$("#set-verbosity-mode .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.verbosity === vm);
  });
  const vDesc = $("#set-verbosity-desc");
  if (vDesc) vDesc.textContent = (VERBOSITY_META[vm] || VERBOSITY_META.concise).desc;
  const sugCb = $("#set-suggestions-enabled");
  if (sugCb) sugCb.checked = Boolean(state.settings.suggestions_enabled);
  updateNotifyButton();

  // BYOM list
  const byomWrap = $("#byom-list");
  if (byomWrap) {
    byomWrap.innerHTML = "";
    const byoms = state.settings.byom_models || [];
    byoms.forEach((m, idx) => {
      const row = document.createElement("div");
      row.className = "byom-item";
      row.innerHTML = `<div class="byom-item-info"><div class="byom-item-name">${escHtml(m.label)}</div>` +
        `<div class="byom-item-sub">${escHtml(m.model)} · ${escHtml(m.base_url)}${m.has_api_key ? " · 🔑" : ""}</div></div>` +
        `<button class="queued-rm" type="button" title="Remove model">×</button>`;
      $(".queued-rm", row).addEventListener("click", () => {
        const next = byoms.filter((_, i) => i !== idx);
        persistSettings({ byom_models: next }, true);
      });
      byomWrap.appendChild(row);
    });
  }

  const t = state.settings.theme || { preset: "kinky_pink", colors: {} };
  const preset = THEME_PRESETS[t.preset] || THEME_PRESETS.kinky_pink;
  const merged = { ...preset.vars, ...(t.colors || {}) };
  $$("#theme-presets .preset-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.preset === t.preset);
  });
  $$("#color-grid input[type=color]").forEach((inp) => {
    const val = merged[inp.dataset.var];
    if (val && /^#[0-9a-fA-F]{6}$/.test(val)) inp.value = val;
  });
}

function formatResetTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const now = new Date();
  const sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  const hhmm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (sameDay) return `resets ${hhmm}`;
  const dayStr = d.toLocaleDateString([], { day: "numeric", month: "short" });
  return `resets ${dayStr} ${hhmm}`;
}

function renderQuota(data) {
  const box = $("#set-quota-body");
  if (!box) return;
  if (!data) {
    box.innerHTML = `<div class="set-sub">Loading quota…</div>`;
    return;
  }
  const parts = [];
  const nowS = Date.now() / 1000;
  const labs = ["claude", "codex", "gemini"].filter((e) => (state.engines || []).some((x) => x.id === e && x.available));
  for (const eng of labs) {
    const lim = state.limits[eng];
    const wins = lim && Array.isArray(lim.windows) ? [...lim.windows].sort((a, b) => (a.key === "5h" ? 0 : 1) - (b.key === "5h" ? 0 : 1)) : [];
    let rows;
    if (!wins.length) {
      rows = `<div class="set-sub">No data yet; appears after your next turn.</div>`;
    } else {
      rows = wins.map((w) => {
        const reset = w.resets_at && nowS > w.resets_at;
        const pct = reset ? 100 : Math.max(0, Math.min(100, Math.round(100 - (w.used_pct || 0))));
        const lvl = pct <= 20 ? "low" : pct <= 50 ? "warn" : "";
        const winLabel = w.key === "5h" ? "5-hour window" : "Weekly limit";
        const rst = w.resets_at ? (reset ? "just reset" : `resets ${fmtReset(w.resets_at)}`) : "";
        return `<div class="quota-row">` +
          `<div class="quota-row-head">` +
            `<span class="quota-label">${escHtml(winLabel)}</span>` +
            (rst ? `<span class="quota-meta">${escHtml(rst)}</span>` : "") +
            `<span class="quota-pct ${lvl}">${pct}% left</span>` +
          `</div>` +
          `<div class="quota-bar-track"><div class="quota-bar-fill ${lvl}" style="width:${pct}%"></div></div>` +
        `</div>`;
      }).join("");
      const age = Math.round((nowS - (lim.updated_at || nowS)) / 60);
      rows += `<div class="set-sub">Updated ${age <= 0 ? "just now" : age + " min ago"}</div>`;
    }
    parts.push(`<div class="quota-group"><div class="quota-group-title">${escHtml(engineLabel(eng))}</div>${rows}</div>`);
  }

  const today = data.today || {};
  const turns = today.turns_by_engine || {};
  const pills = Object.entries(turns)
    .sort((a, b) => b[1] - a[1])
    .map(([eng, cnt]) => `<span class="quota-pill">${escHtml(engineLabel(eng))}: <b>${cnt}</b> ${cnt === 1 ? "turn" : "turns"}</span>`);
  if (today.reviews) {
    pills.push(`<span class="quota-pill">🛡 <b>${today.reviews}</b> ${today.reviews === 1 ? "check" : "checks"}</span>`);
  }
  if (pills.length) {
    parts.push(`<div class="quota-today"><span>Today in Krang:</span>${pills.join("")}</div>`);
  } else if (!parts.length) {
    parts.push(`<div class="set-sub">No activity yet today.</div>`);
  }
  box.innerHTML = parts.join("");
}

// --- Live limits as battery indicators (5h and weekly) for the active engine ---
function fmtReset(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const now = new Date();
  const hm = d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === now.toDateString()) return `today ${hm}`;
  return `${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })} ${hm}`;
}

function renderBatteries() {
  const box = $("#limit-batteries");
  if (!box) return;
  const engine = state.activeConv ? state.activeConv.engine : state.engine;
  const data = state.limits[engine];
  if (!data || !Array.isArray(data.windows) || !data.windows.length) {
    const tip = `${engineLabel(engine)}: no data yet. Appears after your next turn.`;
    box.innerHTML = ["5h", "week"].map((n) =>
      `<span class="batt none" title="${escHtml(tip)}"><span class="batt-name">${n}</span>` +
      `<span class="batt-body"><span class="batt-fill" style="width:0%"></span></span>` +
      `<span class="batt-cap"></span><span class="batt-pct">–</span></span>`).join("");
    box.style.display = "inline-flex";
    return;
  }
  const nowS = Date.now() / 1000;
  const order = { "5h": 0, week: 1 };
  const wins = [...data.windows].sort((a, b) => (order[a.key] ?? 9) - (order[b.key] ?? 9));
  const ageMin = Math.round((nowS - (data.updated_at || nowS)) / 60);
  box.innerHTML = wins.map((w) => {
    const reset = w.resets_at && nowS > w.resets_at;
    const left = reset ? 100 : Math.max(0, Math.min(100, Math.round(100 - (w.used_pct || 0))));
    const lvl = left > 50 ? "ok" : left > 20 ? "warn" : "low";
    const name = w.key === "5h" ? "5h" : "week";
    const tip = [
      `${engineLabel(engine)} · ${w.key === "5h" ? "5-hour window" : "weekly window"}: ${left}% left`,
      w.resets_at ? (reset ? "just reset" : `resets ${fmtReset(w.resets_at)}`) : "",
      w.note || "",
      `updated ${ageMin <= 0 ? "just now" : ageMin + " min ago"}`,
    ].filter(Boolean).join("\n");
    return `<span class="batt ${lvl}" title="${escHtml(tip)}">` +
      `<span class="batt-name">${name}</span>` +
      `<span class="batt-body"><span class="batt-fill" style="width:${left}%"></span></span>` +
      `<span class="batt-cap"></span>` +
      `<span class="batt-pct">${left}%</span></span>`;
  }).join("");
  box.style.display = "inline-flex";
}

function renderLimitsPopover() {
  const pop = $("#limits-popover");
  if (!pop) return;
  const activeEngine = state.activeConv ? state.activeConv.engine : state.engine;
  const avail = ["claude", "gemini", "codex"].filter((id) =>
    !(state.engines || []).length || (state.engines || []).some((e) => e.id === id && e.available)
  );
  const labs = avail.length ? avail : ["claude", "gemini", "codex"];
  const nowS = Date.now() / 1000;
  const order = { "5h": 0, week: 1 };

  const sections = labs.map((eng) => {
    const data = state.limits[eng];
    const isAct = eng === activeEngine;
    const head =
      `<div class="lp-eng-head">` +
        `<span class="dot ${escHtml(engineDotClass(eng))}"></span>` +
        `<span>${escHtml(engineLabel(eng))}</span>` +
        (isAct ? `<span class="lp-active-pill">active</span>` : "") +
      `</div>`;
    if (!data || !Array.isArray(data.windows) || !data.windows.length) {
      return `<div class="lp-eng">${head}<div class="lp-empty">No data yet (appears after a turn)</div></div>`;
    }
    const wins = [...data.windows].sort((a, b) => (order[a.key] ?? 9) - (order[b.key] ?? 9));
    const rows = wins.map((w) => {
      const reset = w.resets_at && nowS > w.resets_at;
      const left = reset ? 100 : Math.max(0, Math.min(100, Math.round(100 - (w.used_pct || 0))));
      const lvl = left > 50 ? "ok" : left > 20 ? "warn" : "low";
      const name = w.key === "5h" ? "5h" : "week";
      const resetTxt = w.resets_at ? (reset ? "reset" : `resets ${fmtReset(w.resets_at)}`) : "";
      return (
        `<div class="lp-win">` +
          `<span class="lp-win-name">${name}</span>` +
          `<span class="lp-bar"><span class="lp-fill ${lvl}" style="width:${left}%"></span></span>` +
          `<span class="lp-pct ${lvl}">${left}%</span>` +
          (resetTxt ? `<span class="lp-reset">${escHtml(resetTxt)}</span>` : "") +
        `</div>`
      );
    }).join("");
    return `<div class="lp-eng">${head}${rows}</div>`;
  }).join("");

  pop.innerHTML =
    `<div class="lp-head">` +
      `<span>Usage limits</span>` +
      `<button type="button" class="lp-refresh" id="lp-refresh-btn">↻ Refresh</button>` +
    `</div>` +
    sections;

  $("#lp-refresh-btn", pop)?.addEventListener("click", async (e) => {
    e.stopPropagation();
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "…";
    await loadLimits(true);
    if (pop.classList.contains("open")) renderLimitsPopover();
  });
}

function closeLimitsPopover() {
  const pop = $("#limits-popover");
  if (!pop) return;
  pop.classList.remove("open");
  pop.setAttribute("aria-hidden", "true");
}

function toggleLimitsPopover(anchorEl) {
  const pop = $("#limits-popover");
  if (!pop || !anchorEl) return;
  if (pop.classList.contains("open")) {
    closeLimitsPopover();
    return;
  }
  renderLimitsPopover();
  pop.classList.add("open");
  pop.setAttribute("aria-hidden", "false");
  const rect = anchorEl.getBoundingClientRect();
  const popWidth = pop.offsetWidth || 320;
  const top = Math.round(rect.bottom + 8);
  const left = Math.round(Math.max(10, Math.min(rect.right - popWidth, window.innerWidth - popWidth - 10)));
  pop.style.top = `${top}px`;
  pop.style.left = `${left}px`;
  loadLimits(false);
}

async function loadLimits(force = false) {
  try {
    const data = await api(`/api/limits${force ? "?force=1" : ""}`);
    state.limits = (data && data.engines) || {};
    renderBatteries();
    if ($("#limits-popover")?.classList.contains("open")) renderLimitsPopover();
  } catch (_) {}
}

async function loadQuota(force = false) {
  const btn = $("#btn-quota-refresh");
  if (btn) { btn.disabled = true; btn.textContent = "…"; }
  try {
    const [data] = await Promise.all([
      api(force ? "/api/quota?force=1" : "/api/quota"),
      loadLimits(force),
    ]);
    renderQuota(data);
  } catch (err) {
    const box = $("#set-quota-body");
    if (box) box.innerHTML = `<div class="set-sub">Could not load quota: ${escHtml(err.message)}</div>`;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "↻ Refresh"; }
  }
}

function openSettingsModal() {
  syncSettingsModal();
  $("#settings-modal").classList.add("open");
  loadQuota(false);
}
function closeSettingsModal() {
  $("#settings-modal").classList.remove("open");
}

function initSettingsUI() {
  // Direct lokaal gecachte thema toepassen voor nul flits
  try {
    const cached = JSON.parse(lsGet("krang_theme", "brainui_theme") || "null");
    if (cached) applyTheme(cached);
  } catch (_) {}

  const wrap = $("#theme-presets");
  if (wrap) {
    wrap.innerHTML = "";
    for (const [id, p] of Object.entries(THEME_PRESETS)) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-btn";
      btn.dataset.preset = id;
      btn.innerHTML = `<span class="preset-swatch" style="background:${p.swatch};box-shadow:inset 0 0 0 3px ${p.vars["--accent"]}"></span>${escHtml(p.label)}`;
      btn.addEventListener("click", () => {
        persistSettings({ theme: { preset: id, colors: {} } });
      });
      wrap.appendChild(btn);
    }
  }

  $("#btn-settings")?.addEventListener("click", openSettingsModal);
  $("#btn-settings-mobile")?.addEventListener("click", openSettingsModal);
  $("#settings-close-btn")?.addEventListener("click", closeSettingsModal);
  $("#btn-integ-refresh")?.addEventListener("click", () => refreshIntegrations(true));
  $("#btn-quota-refresh")?.addEventListener("click", () => loadQuota(true));
  loadLimits(false);
  setInterval(() => { if (!document.hidden) loadLimits(false); }, 60000);
  $("#limit-batteries")?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleLimitsPopover(e.currentTarget);
  });
  document.addEventListener("click", (e) => {
    const pop = $("#limits-popover");
    if (pop && pop.classList.contains("open") && !pop.contains(e.target) && !e.target.closest("#limit-batteries")) {
      closeLimitsPopover();
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeLimitsPopover();
  });
  $("#settings-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#settings-modal")) closeSettingsModal();
  });

  const shareUrl = `${window.location.origin}/api/share`;
  const shareCode = $("#share-endpoint-url");
  if (shareCode) shareCode.textContent = shareUrl;
  $("#btn-copy-share-url")?.addEventListener("click", (e) => copyText(shareUrl, e.currentTarget));

  // Install KRANG as app: actual address, HTTPS check, Computer/Mobile tabs
  $$(".install-origin").forEach((el) => { el.textContent = window.location.origin; });
  $("#btn-copy-install-url")?.addEventListener("click", (e) => copyText(window.location.origin, e.currentTarget));
  const insecureWarn = $("#install-insecure-warn");
  if (insecureWarn) insecureWarn.hidden = window.isSecureContext;
  const standalone = window.matchMedia?.("(display-mode: standalone)").matches || window.navigator.standalone === true;
  const installedNote = $("#install-already");
  if (installedNote) installedNote.hidden = !standalone;
  const installTabs = $$("[data-install-tab]");
  const selectInstallTab = (name, focus = false) => {
    installTabs.forEach((btn) => {
      const on = btn.dataset.installTab === name;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
      btn.tabIndex = on ? 0 : -1;
      const panel = $(`#install-panel-${btn.dataset.installTab}`);
      if (panel) panel.hidden = !on;
      if (on && focus) btn.focus();
    });
  };
  installTabs.forEach((btn, i) => {
    btn.addEventListener("click", () => selectInstallTab(btn.dataset.installTab));
    btn.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      e.preventDefault();
      const step = e.key === "ArrowRight" ? 1 : installTabs.length - 1;
      const next = installTabs[(i + step) % installTabs.length];
      selectInstallTab(next.dataset.installTab, true);
    });
  });
  const looksMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  selectInstallTab(looksMobile ? "mobile" : "computer");

  $("#set-review-auto")?.addEventListener("change", (e) => {
    persistSettings({ review_auto: e.target.checked });
  });

  $$("#set-perm-mode .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      persistSettings({ permission_mode: btn.dataset.mode });
    });
  });

  $$("#set-verbosity-mode .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      persistSettings({ verbosity: btn.dataset.verbosity });
    });
  });

  $("#set-suggestions-enabled")?.addEventListener("change", (e) => {
    persistSettings({ suggestions_enabled: e.target.checked });
  });

  $$(".byom-quick").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.preset === "ollama") {
        $("#byom-label").value = "Ollama";
        $("#byom-url").value = "http://127.0.0.1:11434/v1";
        $("#byom-model").value = "qwen2.5-coder:14b";
        $("#byom-key").value = "";
      } else {
        $("#byom-label").value = "OpenRouter";
        $("#byom-url").value = "https://openrouter.ai/api/v1";
        $("#byom-model").value = "anthropic/claude-sonnet-4";
        $("#byom-key").focus();
      }
    });
  });

  $("#btn-byom-add")?.addEventListener("click", () => {
    const label = ($("#byom-label").value || "").trim();
    const base_url = ($("#byom-url").value || "").trim();
    const model = ($("#byom-model").value || "").trim();
    const api_key = ($("#byom-key").value || "").trim();
    if (!base_url || !model) {
      alert("Enter at least a Base URL and Model ID.");
      return;
    }
    const next = [...(state.settings.byom_models || []), {
      label: label || model,
      base_url,
      model,
      api_key,
      enabled: true,
    }];
    $("#byom-label").value = "";
    $("#byom-url").value = "";
    $("#byom-model").value = "";
    $("#byom-key").value = "";
    persistSettings({ byom_models: next }, true);
  });

  $$("#color-grid input[type=color]").forEach((inp) => {
    inp.addEventListener("input", () => {
      const t = state.settings.theme || { preset: "kinky_pink", colors: {} };
      const colors = { ...(t.colors || {}), [inp.dataset.var]: inp.value };
      persistSettings({ theme: { preset: t.preset, colors } });
    });
  });

  $("#btn-theme-reset")?.addEventListener("click", () => {
    persistSettings({ theme: { preset: "kinky_pink", colors: {} } });
  });
}


// --- "Install as app" help in Settings → Network (iPhone needs Safari + "Open as Web App") ---
function installAppHelpHtml() {
  const standalone = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const status = standalone ? `<div class="integ-sub">✓ You are using Krang as an installed app.</div>` : "";
  const iosTip = ios && !standalone
    ? `<div class="integ-sub"><strong>On this iPhone/iPad:</strong> open this page in <strong>Safari</strong> (other browsers make a bookmark that opens your default browser).</div>`
    : "";
  return (
    `<details class="integ-install"><summary>Install as an app (home screen / dock)</summary>` +
    status + iosTip +
    `<ul class="integ-install-list">` +
    `<li><strong>iPhone / iPad:</strong> in <strong>Safari</strong>: Share → Add to Home Screen → turn on <em>Open as Web App</em> → Add. If it is off, the icon opens your default browser (e.g. Brave) instead of Krang's own window. Use the HTTPS address; notifications only work this way.</li>` +
    `<li><strong>Android:</strong> Chrome/Brave menu → Install app (or Add to Home screen).</li>` +
    `<li><strong>Mac:</strong> Safari → File → Add to Dock, or Chrome/Brave/Edge → install icon in the address bar.</li>` +
    `<li><strong>Windows / Linux:</strong> Chrome/Brave/Edge → install icon in the address bar.</li>` +
    `</ul></details>`
  );
}
