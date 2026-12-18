const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function lsGet(key, legacyKey) {
  const v = localStorage.getItem(key);
  return v !== null ? v : (legacyKey ? localStorage.getItem(legacyKey) : null);
}

const state = {
  limits: {},
  engine: "claude",
  engines: [],
  integrations: [],
  config: { app_name: "Krang", obsidian_vault: "", snippets_dir: "", playbooks_dir: "", workspace_name: "", workspace_abs: "" },
  topics: [],
  models: {},
  topicFilter: "all",
  conversations: [],
  activeId: null,
  activeConv: null,
  activeMessages: [],
  visibleLimitByConv: {}, // convId -> aantal zichtbare berichten vanaf onderen
  pendingAttachments: [],
  pendingPastes: [],    // [{ id, raw, lineCount, bytes, errCount, excerpt, lastLine, mode, previewOpen, uploadedAtt, uploadPromise }]
  drafts: {},           // convId -> { text, attachments, pastes }
  replyTo: {},          // convId -> { preview, excerpt }
  queues: {},           // convId -> [{ text, attachments }] (extra context terwijl Krang bezig is)
  runs: new Map(),      // convId -> lopende stream-state (echt parallel per gesprek)
  remoteRunning: new Set(), // convIds actief op een ander apparaat of via /api/share
  remoteLive: null,     // { convId, row, mdDiv, toolsDiv, text, activities, startedAt, raf }
  remoteLoadingConv: null,
  lastSyncKey: "",
  activeLastMsgId: 0,
  bgPollingConvId: null,
  unreadDone: new Set(),// convId klaar op de achtergrond
  streaming: false,
  autoScroll: true,
  hasUnreadBelow: false,
  abortController: null,
  reviewAuto: lsGet("krang_review", "brainui_review") !== "0",
  verbosity: lsGet("krang_verbosity", "brainui_verbosity") || "concise",
  settings: {
    review_auto: lsGet("krang_review", "brainui_review") !== "0",
    review_models: ["claude", "codex"],
    permission_mode: "workspace",
    verbosity: lsGet("krang_verbosity", "brainui_verbosity") || "concise",
    suggestions_enabled: false,
    byom_models: [],
    theme: { preset: "kinky_pink", colors: {} },
  },
  uiVersion: null,
  snippetReviews: {},   // code_hash -> {verdict, reviewer, reviewer_short, summary, at}
  autoReviewedFiles: new Set(), // "path:mtime" al automatisch gecheckt
  artifactReviewInFlight: false,
  snippetFiles: [],
  playbooks: [],
  activePlaybookByConv: {},
  playbookPickerOpen: false,
  artifactTabs: [],     // array of {path, name}
  activeArtifact: null, // {path, name, content, mtime}
  artifactEditing: false,
  artifactDiffOpen: false,
  artifactTreeOpen: false,
  vaultTreeCache: null,
  pinnedContext: {},    // convId -> string[]
  vaultIsGit: false,
  notifyEnabled: lsGet("krang_notify", "brainui_notify") === "1",
  autocompleteMatch: "",
  authRequired: false,
};

// --- SHA-256 (werkt ook op plain HTTP over Tailscale waar crypto.subtle ontbreekt) ---
const SHA256_K = new Uint32Array([
  0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
  0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
  0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
  0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
  0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
  0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
  0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
  0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
]);
function sha256Hex(str) {
  const bytes = new TextEncoder().encode(str);
  const bitLen = bytes.length * 8;
  const paddedLen = Math.ceil((bytes.length + 9) / 64) * 64;
  const buf = new Uint8Array(paddedLen);
  buf.set(bytes);
  buf[bytes.length] = 0x80;
  const view = new DataView(buf.buffer);
  view.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
  view.setUint32(paddedLen - 4, bitLen >>> 0, false);
  let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
  let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
  const w = new Uint32Array(64);
  for (let off = 0; off < paddedLen; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(off + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = ((w[i - 15] >>> 7) | (w[i - 15] << 25)) ^ ((w[i - 15] >>> 18) | (w[i - 15] << 14)) ^ (w[i - 15] >>> 3);
      const s1 = ((w[i - 2] >>> 17) | (w[i - 2] << 15)) ^ ((w[i - 2] >>> 19) | (w[i - 2] << 13)) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ ((~e) & g);
      const t1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
  }
  return [h0, h1, h2, h3, h4, h5, h6, h7].map((x) => x.toString(16).padStart(8, "0")).join("");
}

function snippetHash(text) {
  return sha256Hex((text || "").replace(/\r\n/g, "\n").trim()).slice(0, 24);
}

function mergeSnippetReviews(map) {
  if (map && typeof map === "object") Object.assign(state.snippetReviews, map);
}

function loadCopiedSnippets() {
  try {
    const raw = JSON.parse(lsGet("krang_copied_snips", "brainui_copied_snips") || "[]");
    return new Set(Array.isArray(raw) ? raw : []);
  } catch (_) {
    return new Set();
  }
}
const copiedSnippets = loadCopiedSnippets();

function markSnippetCopied(key) {
  if (!key) return;
  copiedSnippets.delete(key);
  copiedSnippets.add(key);
  while (copiedSnippets.size > 200) {
    const first = copiedSnippets.values().next().value;
    copiedSnippets.delete(first);
  }
  try {
    localStorage.setItem("krang_copied_snips", JSON.stringify([...copiedSnippets]));
  } catch (_) {}
}

// --- Clipboard (works over HTTPS and plain HTTP localhost/VPN) ---
function isSnippetPath(path) {
  const dir = (state.config?.snippets_dir || "").replace(/^\/+|\/+$/g, "");
  return Boolean(dir) && (path || "").startsWith(`${dir}/`);
}

function normVerdict(v) {
  const u = String(v || "").trim().toUpperCase();
  if (u === "LET OP") return "CAUTION";
  if (u === "NIET UITVOEREN") return "DO NOT RUN";
  return u;
}

async function copyText(text, btn, opts = {}) {
  let ok = false;
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch (_) {}
  }
  if (!ok) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    ta.style.top = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    try { ok = document.execCommand("copy"); } catch (_) {}
    ta.remove();
  }
  if (btn && ok) {
    const persistKey = opts.persistKey || "";
    const orig = btn.dataset.origLabel || btn.textContent;
    btn.dataset.origLabel = orig;
    const doneLabel = orig.startsWith("✓ ") ? orig : `✓ ${orig}`;
    if (persistKey) {
      markSnippetCopied(persistKey);
      const wrap = btn.closest(".code-wrap, .cmd-row");
      if (wrap) {
        wrap.classList.add("snippet-copied");
        $$(".code-copy", wrap).forEach((b) => {
          const bOrig = b.dataset.origLabel || b.textContent;
          b.dataset.origLabel = bOrig;
          b.classList.add("copied-done");
          if (b !== btn) b.textContent = bOrig.startsWith("✓ ") ? bOrig : `✓ ${bOrig}`;
        });
      } else {
        btn.classList.add("copied-done");
      }
    }
    btn.textContent = "✓ Copied";
    btn.classList.add("copied");
    if (btn._copyTimer) clearTimeout(btn._copyTimer);
    btn._copyTimer = setTimeout(() => {
      btn.classList.remove("copied");
      btn.textContent = persistKey ? doneLabel : orig;
    }, 1400);
  }
}

function escHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeDecodeURI(s) {
  try {
    return decodeURIComponent(s);
  } catch (_) {
    return s;
  }
}

// --- API ---
function openAuthModal() {
  state.authRequired = true;
  const m = $("#auth-modal");
  if (!m) return;
  if ($("#auth-msg")) { $("#auth-msg").className = "integ-msg"; $("#auth-msg").textContent = ""; }
  m.classList.add("open");
  setTimeout(() => $("#auth-token-input")?.focus(), 40);
}

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      if (j.error) msg = j.error;
    } catch (_) {}
    if (res.status === 401 && path !== "/api/auth/login") {
      openAuthModal();
    }
    throw new Error(msg);
  }
  return res.json();
}

