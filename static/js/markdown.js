// Command words come from the server (state.config.command_words = defaults + config.json "extra_commands").
const CMD_FALLBACK_WORDS = "sudo ssh scp rsync curl wget git docker kubectl npm python3 brew apt systemctl bash cd ls cp mv rm mkdir chmod grep sed awk cat echo".split(" ");
let _cmdRe = null;
let _cmdReKey = "";
function cmdLineRe() {
  const words = (state.config && Array.isArray(state.config.command_words) && state.config.command_words.length)
    ? state.config.command_words : CMD_FALLBACK_WORDS;
  const key = words.join(" ");
  if (_cmdRe && key === _cmdReKey) return _cmdRe;
  const alt = [...words].sort((a, b) => b.length - a.length).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  _cmdRe = new RegExp(
    "^(?:(?:" + alt + ")(?=$|[\\s;|>&(])" +
    "|(?:for\\s+\\w+\\s+in\\b|while\\s+|if\\s+(?:\\[|!|test\\b|grep\\b|command\\b))" +
    "|[A-Za-z_][A-Za-z0-9_]*=(?:\\S|$)|\\[[\\s\\[]|\\.\\/|\\/(?:usr|opt|bin|sbin|etc|var|mnt|srv|home)\\/)"
  );
  _cmdReKey = key;
  return _cmdRe;
}
const HEREDOC_RE = /<<-?\s*['"]?([A-Za-z_][A-Za-z0-9_]*)['"]?/;
const CONT_END_RE = /(?:\\|\||&&|\|\|)\s*$/;

function looksLikeCommand(line) {
  const t = (line || "").trim();
  return t.length >= 2 && cmdLineRe().test(t);
}

// --- Markdown renderer (vault-links, [[wikilinks]], interactieve checkboxes, 1-klik kopieerknoppen) ---
function renderEmphasis(s) {
  return s
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>")
    .replace(/~~([^~]+)~~/g, "<del>$1</del>");
}

function splitTrailingUrlPunct(url, isEscapedHtml) {
  let clean = url;
  let trail = "";
  while (clean.length > 0) {
    const ch = clean[clean.length - 1];
    if (ch === ")" ) {
      const opens = (clean.match(/\(/g) || []).length;
      const closes = (clean.match(/\)/g) || []).length;
      if (closes > opens) {
        trail = ch + trail;
        clean = clean.slice(0, -1);
        continue;
      }
      break;
    }
    if (ch === ";") {
      if (isEscapedHtml && /&(?:amp|lt|gt|quot);$/.test(clean)) break;
      trail = ch + trail;
      clean = clean.slice(0, -1);
      continue;
    }
    if (/[.,:!?\]']/.test(ch)) {
      trail = ch + trail;
      clean = clean.slice(0, -1);
      continue;
    }
    break;
  }
  return { clean, trail };
}

function formatLink(label, url) {
  const href = url.trim().replace(/&amp;/g, "&");
  const renderedLabel = renderEmphasis(label);
  const wsAbs = (state.config?.workspace_abs || "").replace(/\/+$/, "");
  if (wsAbs) {
    const wsPrefix = `file://${wsAbs}/`;
    if (href.startsWith(wsPrefix)) {
      const rel = safeDecodeURI(href.slice(wsPrefix.length).split("#")[0]);
      if (rel) return `<a class="vault-link" href="#" data-vault-path="${escHtml(rel)}">📄 ${renderedLabel}</a>`;
    }
  }
  if (!/^(https?:|obsidian:|mailto:)/i.test(href)) {
    return renderedLabel;
  }
  return `<a href="${escHtml(href)}" target="_blank" rel="noopener noreferrer">${renderedLabel}</a>`;
}

function renderInline(raw) {
  const codeSlots = [];
  let s = raw.replace(/`([^`\n]+)`/g, (_, code) => {
    const idx = codeSlots.length;
    const trimmed = code.trim();
    if (/^(?:https?:\/\/|www\.)\S+$/i.test(trimmed) && !/[{}]/.test(trimmed)) {
      const href = /^https?:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
      codeSlots.push(
        `<a class="inline-code-link" href="${escHtml(href)}" target="_blank" rel="noopener noreferrer"><code>${escHtml(code)}</code></a>`
      );
    } else {
      codeSlots.push(`<code>${escHtml(code)}</code>`);
    }
    return `\u0000CODE${idx}\u0000`;
  });

  s = escHtml(s);
  const tagSlots = [];
  const stashTag = (html) => {
    const idx = tagSlots.length;
    tagSlots.push(html);
    return `\u0000TAG${idx}\u0000`;
  };

  // ![[afbeelding.png|bijschrift]] en ![alt](pad) -> afbeelding uit de vault
  const IMG_RE = /\.(png|jpe?g|gif|webp|svg)$/i;
  s = s.replace(/!\[\[([^\]]+)\]\]/g, (m, inner) => {
    const [target, alias] = inner.split("|");
    if (!IMG_RE.test(target.trim())) return m;
    const src = `/api/vault/raw?path=${encodeURIComponent(target.trim())}`;
    return stashTag(`<img class="md-img" src="${escHtml(src)}" alt="${escHtml((alias || target).trim())}" loading="lazy">`);
  });
  s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (m, alt, url) => {
    if (/^https?:/i.test(url) || !IMG_RE.test(url)) return m;
    const cleanUrl = safeDecodeURI(url);
    const src = (/^\/(uploads|static)\//.test(cleanUrl)) ? cleanUrl : `/api/vault/raw?path=${encodeURIComponent(cleanUrl)}`;
    return stashTag(`<img class="md-img" src="${escHtml(src)}" alt="${alt}" loading="lazy">`);
  });
  // [[wikilinks]] -> klikbare vault-link
  s = s.replace(/\[\[([^\]]+)\]\]/g, (_, inner) => {
    const [target, alias] = inner.split("|");
    const label = (alias || target).trim();
    return stashTag(`<a class="vault-link" href="#" data-wiki="${escHtml(target.trim())}">📄 ${label}</a>`);
  });
  // [text](url) — strikt lineair O(n) zonder geneste quantifiers (voorkomt ReDoS tijdens streamen)
  s = s.replace(/\[([^\]]+)\]\(([^()\s]*(?:\([^()\s]*\)[^()\s]*)*)\)/g, (m, label, url) =>
    url ? stashTag(formatLink(label, url)) : m
  );
  // Angle-bracket autolinks <https://...>
  s = s.replace(/&lt;(https?:\/\/(?:(?!&gt;)[^\s<>"])+)&gt;/gi, (_, url) =>
    stashTag(`<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>`)
  );

  // Bold, italic, strike
  s = renderEmphasis(s);

  // Bare https:// en www. URLs (ook na > zoals in **https://...**)
  s = s.replace(
    /(^|[\s(>\[])((?:https?:\/\/|www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)[^\s<>"\u0000]*)/gi,
    (_, pre, url) => {
      const { clean, trail } = splitTrailingUrlPunct(url, true);
      if (!clean) return `${pre}${url}`;
      const href = /^https?:\/\//i.test(clean) ? clean : `https://${clean}`;
      return `${pre}${stashTag(`<a href="${href}" target="_blank" rel="noopener noreferrer">${clean}</a>`)}${trail}`;
    }
  );

  s = s.replace(/\u0000TAG(\d+)\u0000/g, (_, i) => tagSlots[Number(i)]);
  s = s.replace(/\u0000CODE(\d+)\u0000/g, (_, i) => codeSlots[Number(i)]);
  return s;
}

function renderMarkdown(md, opts = {}) {
  if (!md) return "";
  const interactiveChecks = Boolean(opts.interactiveChecks);
  const detectCommands = Boolean(opts.detectCommands);
  const codeBlocks = [];

  let text = md.replace(/(^|\n)[ \t]*```([^\n`]*)\n([\s\S]*?)```/g, (_, pre, lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push({ lang: (lang || "").trim() || "text", code: code.replace(/\n$/, "") });
    return `${pre}\n\u0000BLOCK${idx}\u0000\n`;
  });
  text = text.replace(/(^|\n)[ \t]*```([^\n`]*)(?:\n([\s\S]*))?$/, (_, pre, lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push({ lang: (lang || "").trim() || "text", code: code || "" });
    return `${pre}\n\u0000BLOCK${idx}\u0000\n`;
  });

  const lines = text.split("\n");
  const out = [];
  let i = 0;
  let cbIdx = 0;

  while (i < lines.length) {
    const line = lines[i];

    const bMatch = line.trim().match(/^\u0000BLOCK(\d+)\u0000$/);
    if (bMatch) {
      const blk = codeBlocks[Number(bMatch[1])];
      const lineCount = blk.code.split("\n").length;
      const footHtml = lineCount >= 10
        ? `<div class="code-foot"><span>${escHtml(blk.lang)}</span><button class="code-copy" type="button">Copy code</button></div>`
        : "";
      out.push(
        `<div class="code-wrap"><div class="code-head"><span>${escHtml(blk.lang)}</span>` +
        `<span class="code-head-actions"><button class="code-copy" type="button">Copy code</button></span></div>` +
        `<pre><code>${escHtml(blk.code)}</code></pre>${footHtml}</div>`
      );
      i++;
      continue;
    }

    if (/^\s*$/.test(line)) { i++; continue; }

    if (/^---+$/.test(line.trim())) { out.push("<hr>"); i++; continue; }

    if (detectCommands && looksLikeCommand(line)) {
      const buf = [line];
      const hm = line.match(HEREDOC_RE);
      let delim = hm ? hm[1] : null;
      i++;
      while (i < lines.length) {
        const cur = lines[i];
        if (delim) {
          buf.push(cur);
          i++;
          if (cur.trim() === delim) delim = null;
          continue;
        }
        if (/^\s*$/.test(cur)) break;
        const prev = buf[buf.length - 1];
        if (
          looksLikeCommand(cur) ||
          CONT_END_RE.test(prev) ||
          cur.trimStart().startsWith("#") ||
          cur.startsWith("  ") ||
          cur.startsWith("\t")
        ) {
          buf.push(cur);
          const hm2 = cur.match(HEREDOC_RE);
          if (hm2) delim = hm2[1];
          i++;
        } else {
          break;
        }
      }
      if (buf.length === 1) {
        const cleanCmd = buf[0].trim();
        out.push(
          `<div class="cmd-row"><div class="cmd-text">${escHtml(cleanCmd)}</div>` +
          `<div class="cmd-actions"><button class="code-copy" type="button">Copy</button></div></div>`
        );
      } else {
        const blockText = buf.join("\n").replace(/\n+$/, "");
        const footHtml = buf.length >= 10
          ? `<div class="code-foot"><span>sh</span><button class="code-copy" type="button">Copy code</button></div>`
          : "";
        out.push(
          `<div class="code-wrap"><div class="code-head"><span>sh</span>` +
          `<span class="code-head-actions"><button class="code-copy" type="button">Copy code</button></span></div>` +
          `<pre><code>${escHtml(blockText)}</code></pre>${footHtml}</div>`
        );
      }
      continue;
    }

    const hMatch = line.match(/^(#{1,3})\s+(.*)$/);
    if (hMatch) {
      out.push(`<h${hMatch[1].length}>${renderInline(hMatch[2])}</h${hMatch[1].length}>`);
      i++;
      continue;
    }

    // Markdown table
    if (line.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      const parseRow = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const headers = parseRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && !/^\s*$/.test(lines[i])) {
        rows.push(parseRow(lines[i]));
        i++;
      }
      out.push(
        "<table><thead><tr>" +
        headers.map((h) => `<th>${renderInline(h)}</th>`).join("") +
        "</tr></thead><tbody>" +
        rows.map((r) => "<tr>" + r.map((c) => `<td>${renderInline(c)}</td>`).join("") + "</tr>").join("") +
        "</tbody></table>"
      );
      continue;
    }

    if (line.startsWith(">")) {
      const bq = [];
      while (i < lines.length && lines[i].startsWith(">")) {
        bq.push(lines[i].replace(/^>\s?/, ""));
        i++;
      }
      out.push(`<blockquote>${bq.map(renderInline).join("<br>")}</blockquote>`);
      continue;
    }

    const consumeListContinuations = (baseIndent) => {
      const parts = [];
      while (i < lines.length) {
        const cur = lines[i];
        if (/^\s*$/.test(cur)) break;
        const indent = cur.match(/^(\s*)/)[1].length;
        if (indent <= baseIndent) break;
        if (/\u0000BLOCK\d+\u0000/.test(cur)) break;
        if (detectCommands && looksLikeCommand(cur)) break;
        const subUl = cur.match(/^\s+[-*]\s+(.*)$/);
        if (subUl) {
          const subItems = [];
          while (i < lines.length) {
            const sm = lines[i].match(/^\s+[-*]\s+(.*)$/);
            if (!sm) break;
            const sIndent = lines[i].match(/^(\s*)/)[1].length;
            if (sIndent <= baseIndent) break;
            subItems.push(`<li>${renderInline(sm[1])}</li>`);
            i++;
          }
          parts.push(`<ul>${subItems.join("")}</ul>`);
          continue;
        }
        if (/^\s+\d+\.\s+/.test(cur)) break;
        parts.push(`<br>${renderInline(cur.trim())}`);
        i++;
      }
      return parts.join("");
    };

    // Task list or bullet list
    const ulHead = line.match(/^(\s*)[-*]\s+(.*)$/);
    if (ulHead) {
      const baseIndent = ulHead[1].length;
      const items = [];
      let hasTask = false;
      while (i < lines.length) {
        if (/^\s*$/.test(lines[i])) {
          const nextUl = (i + 1 < lines.length) ? lines[i + 1].match(/^(\s*)[-*]\s+/) : null;
          if (nextUl && nextUl[1].length <= baseIndent + 1) { i++; continue; }
          break;
        }
        const m = lines[i].match(/^(\s*)[-*]\s+(.*)$/);
        if (!m || m[1].length > baseIndent + 1) break;
        const tm = lines[i].match(/^\s*[-*]\s+\[([ xX~])\]\s+(.*)$/);
        i++;
        const cont = consumeListContinuations(m[1].length);
        if (tm) {
          hasTask = true;
          const checked = tm[1].toLowerCase() === "x";
          const thisIdx = cbIdx++;
          const dis = interactiveChecks ? "" : "disabled";
          items.push(
            `<li class="task-item ${checked ? "checked" : ""}">` +
            `<input type="checkbox" data-cb-idx="${thisIdx}" ${checked ? "checked" : ""} ${dis} />` +
            `<span>${renderInline(tm[2])}${cont}</span></li>`
          );
        } else {
          items.push(`<li>${renderInline(m[2])}${cont}</li>`);
        }
      }
      out.push(`<ul class="${hasTask ? "task-list" : ""}">${items.join("")}</ul>`);
      continue;
    }

    const olHead = line.match(/^(\s*)(\d+)\.\s+(.*)$/);
    if (olHead) {
      const baseIndent = olHead[1].length;
      const startNum = parseInt(olHead[2], 10);
      let expectedNum = startNum;
      const items = [];
      while (i < lines.length) {
        if (/^\s*$/.test(lines[i])) {
          const nextOl = (i + 1 < lines.length) ? lines[i + 1].match(/^(\s*)(\d+)\.\s+/) : null;
          if (nextOl && nextOl[1].length <= baseIndent + 1) { i++; continue; }
          break;
        }
        const m = lines[i].match(/^(\s*)(\d+)\.\s+(.*)$/);
        if (!m || m[1].length > baseIndent + 1) break;
        const num = parseInt(m[2], 10);
        const valAttr = (num !== expectedNum) ? ` value="${num}"` : "";
        expectedNum = num + 1;
        i++;
        const cont = consumeListContinuations(m[1].length);
        items.push(`<li${valAttr}>${renderInline(m[3])}${cont}</li>`);
      }
      out.push(`<ol${startNum !== 1 ? ` start="${startNum}"` : ""}>${items.join("")}</ol>`);
      continue;
    }

    const para = [];
    while (
      i < lines.length &&
      !/^\s*$/.test(lines[i]) &&
      !/^(#{1,3}\s|```|>|\s*[-*]\s|\s*\d+\.\s|---+$|\u0000BLOCK)/.test(lines[i]) &&
      !(detectCommands && looksLikeCommand(lines[i]))
    ) {
      para.push(renderInline(lines[i]));
      i++;
    }
    if (para.length) {
      out.push(`<p>${para.join("<br>")}</p>`);
    } else {
      out.push(`<p>${renderInline(lines[i])}</p>`);
      i++;
    }
  }

  return out.join("");
}

function wireInteractiveElements(container, rawMessageText = null, artifactPath = null) {
  const scope = artifactPath || "chat";
  const wireCopyBtn = (btn, text) => {
    if (!btn || btn.dataset.wired) return;
    btn.dataset.wired = "1";
    const orig = btn.dataset.origLabel || btn.textContent;
    btn.dataset.origLabel = orig;
    const key = `${scope}:${snippetHash(text)}`;
    if (copiedSnippets.has(key)) {
      btn.classList.add("copied-done");
      btn.closest(".code-wrap, .cmd-row")?.classList.add("snippet-copied");
      btn.textContent = orig.startsWith("✓ ") ? orig : `✓ ${orig}`;
    }
    btn.addEventListener("click", () => copyText(text, btn, { persistKey: key }));
  };
  $$(".code-wrap", container).forEach((wrap) => {
    const codeEl = $("pre code", wrap);
    if (!codeEl) return;
    $$(".code-copy", wrap).forEach((btn) => wireCopyBtn(btn, codeEl.textContent));
  });
  $$(".cmd-row", container).forEach((row) => {
    const btn = $(".code-copy", row);
    const txt = $(".cmd-text", row);
    if (btn && txt) wireCopyBtn(btn, txt.textContent);
  });
  if (rawMessageText !== null) {
    const msgBtn = $(".msg-copy-btn", container);
    if (msgBtn && !msgBtn.dataset.wired) {
      msgBtn.dataset.wired = "1";
      msgBtn.addEventListener("click", () => copyText(rawMessageText, msgBtn));
    }
    const replyBtn = $(".msg-reply-btn", container);
    if (replyBtn && !replyBtn.dataset.wired) {
      replyBtn.dataset.wired = "1";
      replyBtn.addEventListener("click", () => setReplyTarget(rawMessageText));
    }
    const explainBtn = $(".msg-explain-btn", container);
    if (explainBtn && !explainBtn.dataset.wired) {
      explainBtn.dataset.wired = "1";
      explainBtn.addEventListener("click", () => requestMoreExplanation(rawMessageText, container));
    }
  }
  $$("img.md-img", container).forEach((img) => {
    if (img.dataset.wired) return;
    img.dataset.wired = "1";
    img.addEventListener("click", () => openLightbox(img.src));
  });
  $$("a.vault-link", container).forEach((a) => {
    if (a.dataset.wired) return;
    a.dataset.wired = "1";
    a.addEventListener("click", (e) => {
      e.preventDefault();
      if (a.dataset.vaultPath) openArtifactByPath(a.dataset.vaultPath);
      else if (a.dataset.wiki) openArtifactByWiki(a.dataset.wiki);
    });
  });
  if (artifactPath) {
    $$('input[type="checkbox"][data-cb-idx]', container).forEach((cb) => {
      if (cb.dataset.wired) return;
      cb.dataset.wired = "1";
      cb.addEventListener("change", async () => {
        try {
          const updated = await api("/api/vault/toggle-checkbox", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              path: artifactPath,
              index: Number(cb.dataset.cbIdx),
              checked: cb.checked,
            }),
          });
          showArtifact(updated, false);
        } catch (err) {
          cb.checked = !cb.checked;
          alert(`Checkbox update failed: ${err.message}`);
        }
      });
    });
  }
}

