// Display names for the internal permission-mode ids (ids stay stable for config.json and playbooks).
const PERM_LABEL = { readonly: "Read-only", guarded: "Plan first", workspace: "Autonomous" };

// --- Task Playbooks / Presets ---
function getActivePlaybookKey(convId = null) {
  return convId || state.activeId || "__new__";
}

function getActivePlaybook(convId = null) {
  const key = getActivePlaybookKey(convId);
  const pid = state.activePlaybookByConv[key];
  if (!pid) return null;
  return (state.playbooks || []).find((p) => p.id === pid) || null;
}

function setActivePlaybook(playbookId, convId = null) {
  const key = getActivePlaybookKey(convId);
  if (playbookId) state.activePlaybookByConv[key] = playbookId;
  else delete state.activePlaybookByConv[key];
  renderActivePlaybookBar();
}

function renderActivePlaybookBar() {
  const bar = $("#active-playbook-bar");
  const btn = $("#btn-playbook");
  const pb = getActivePlaybook();
  if (btn) {
    btn.classList.toggle("active", Boolean(pb));
    btn.title = pb ? `Active playbook: ${pb.name} (applies to next turn)` : "Select task playbook / preset";
  }
  if (!bar) return;
  if (!pb) {
    bar.style.display = "none";
    bar.innerHTML = "";
    if (typeof syncComposerForActive === "function") syncComposerForActive();
    return;
  }
  const tags = [];
  if (pb.permission_mode) tags.push(`<span class="playbook-tag">${escHtml(PERM_LABEL[pb.permission_mode] || pb.permission_mode)}</span>`);
  if (pb.verbosity) tags.push(`<span class="playbook-tag">${escHtml(pb.verbosity)}</span>`);
  bar.style.display = "flex";
  bar.innerHTML = (
    `<span class="playbook-pill" title="${escHtml(pb.description || pb.name)}">` +
      `<span>${escHtml(pb.icon || "📋")} ${escHtml(pb.name)}</span>` +
      tags.join("") +
      `<span class="playbook-hint">next turn</span>` +
      `<button type="button" class="playbook-clear-btn" aria-label="Clear playbook" title="Clear playbook">×</button>` +
    `</span>`
  );
  $(".playbook-clear-btn", bar)?.addEventListener("click", () => {
    setActivePlaybook(null);
    if (state.playbookPickerOpen) renderPlaybookPicker();
  });
  if (typeof syncComposerForActive === "function") syncComposerForActive();
}

function closePlaybookPicker() {
  state.playbookPickerOpen = false;
  const picker = $("#playbook-picker");
  if (picker) {
    picker.style.display = "none";
    picker.innerHTML = "";
  }
}

function renderPlaybookPicker() {
  const picker = $("#playbook-picker");
  if (!picker) return;
  if (!state.playbookPickerOpen) {
    closePlaybookPicker();
    return;
  }
  const items = state.playbooks || [];
  const active = getActivePlaybook();
  picker.innerHTML = "";

  const head = document.createElement("div");
  head.className = "playbook-picker-head";
  head.innerHTML = `<span>Task playbooks</span><span class="playbook-picker-sub">Applies to next turn</span>`;
  picker.appendChild(head);

  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "playbook-empty";
    empty.textContent = "No playbooks available.";
    picker.appendChild(empty);
  } else {
    items.forEach((pb) => {
      const isSelected = Boolean(active && active.id === pb.id);
      const row = document.createElement("div");
      row.className = "playbook-item" + (isSelected ? " active" : "");

      const mainBtn = document.createElement("button");
      mainBtn.type = "button";
      mainBtn.className = "playbook-item-main";
      const tags = [];
      if (pb.permission_mode) tags.push(`<span class="playbook-tag">${escHtml(PERM_LABEL[pb.permission_mode] || pb.permission_mode)}</span>`);
      if (pb.verbosity) tags.push(`<span class="playbook-tag">${escHtml(pb.verbosity)}</span>`);
      if (pb.source === "workspace") tags.push(`<span class="playbook-tag workspace">workspace</span>`);
      mainBtn.innerHTML = (
        `<div class="playbook-item-top">` +
          `<span class="playbook-item-title">${escHtml(pb.icon || "📋")} ${escHtml(pb.name)}</span>` +
          `<span class="playbook-item-tags">${tags.join("")}${isSelected ? '<span class="playbook-check">✓</span>' : ""}</span>` +
        `</div>` +
        (pb.description ? `<div class="playbook-item-desc">${escHtml(pb.description)}</div>` : "")
      );
      mainBtn.addEventListener("click", () => {
        setActivePlaybook(isSelected ? null : pb.id);
        closePlaybookPicker();
        $("#input")?.focus();
      });
      row.appendChild(mainBtn);

      if (pb.source === "workspace" && pb.rel_path) {
        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "playbook-edit-btn";
        editBtn.title = `Open ${pb.rel_path}`;
        editBtn.textContent = "✎";
        editBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          closePlaybookPicker();
          openArtifactByPath(pb.rel_path);
        });
        row.appendChild(editBtn);
      }

      picker.appendChild(row);
    });
  }
  picker.style.display = "block";
}

async function togglePlaybookPicker(force = null) {
  const next = force !== null ? Boolean(force) : !state.playbookPickerOpen;
  if (!next) {
    closePlaybookPicker();
    return;
  }
  state.playbookPickerOpen = true;
  renderPlaybookPicker();
  try {
    const res = await api("/api/playbooks");
    if (Array.isArray(res.playbooks)) {
      state.playbooks = res.playbooks;
      renderActivePlaybookBar();
      if (state.playbookPickerOpen) renderPlaybookPicker();
    }
  } catch (_) {}
}
