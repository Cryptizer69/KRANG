# AGENTS.md — Guide for AI Agents Working on or Installing Krang

> Read this first if a user asks you to **install, configure, troubleshoot, or modify Krang**.

## What Krang Is

Krang is a local, single-user, zero-bloat web cockpit for CLI coding/assistant agents and OpenAI-compatible (BYOM) models, designed around the principle **"Humans in Control"**:

- **Zero external dependencies:** Python 3.10+ standard-library backend (`server.py` entrypoint + `krang/` package), one SQLite database (`data/krang.db`), and vanilla HTML/CSS/JS (`static/app.js` + `static/js/*.js`). No Docker, no npm build step, no cloud relay, no telemetry.
- **Workspace-native:** points at any local folder (Markdown notes, Obsidian vault, or Git repository) via `--workspace`, `KRANG_WORKSPACE`, or `config.json`.

## Complete Feature Map

1. **CLI Agents + BYOM Models**
   - CLI engines (with full local workspace tools): `claude`, `codex`, `agy` (Gemini/Antigravity).
   - BYOM engines (streaming chat + read-only security review): any OpenAI-compatible `/chat/completions` endpoint (Ollama, LM Studio, OpenRouter, OpenAI, Groq). Configured in **Settings → Bring Your Own Model (BYOM)** or `config.json`.
   - **`@file` workspace context for BYOM:** typing `@path/to/file.md` (or using the composer `@` picker) reads workspace text files and attaches them cleanly to BYOM prompts.

2. **AI Code Guard (Cross-Model Verification)**
   - Read-only review with zero tools and zero write access by *other* enabled models (`claude`, `codex`, `gemini`, or BYOM).
   - Rates code blocks as `OK` (green `✓` / `✓✓`), `CAUTION` (orange), or `DO NOT RUN` (red), keyed by SHA-256 hash in SQLite (`code_reviews`).
   - Inline warning banners include a one-click **`🔧 Fix block`** / **`🔧 Apply feedback`** loop.

3. **Execution Modes ("Humans in Control")**
   - Agents run headless, so no engine can ask per action. "In control" means: the user picks the boundary, sees every move (refused tool calls marked `denied` / ⛔), and can undo a turn. See README → *What "Humans in Control" means* for the exact flags per engine.
   - `readonly` (UI: **Read-only**): agents read and advise only.
   - `guarded` (UI: **Plan first**): agents propose a read-only plan; AI Code Guard audits it; execution only proceeds when the user clicks **Approve & execute**.
   - `workspace` (UI: **Autonomous**, default): agents act without asking. Claude runs in auto mode (Claude Code's classifier allows or blocks each action, shaped by the user's `~/.claude/settings.json`); Codex runs with `approval_policy="never"` in a `workspace-write` sandbox; Gemini runs with `--dangerously-skip-permissions --sandbox`.
   - There is no separate `auto` mode (removed 17-12-2026); old configs fall back to `workspace`.
   - **Undo turn:** in a Git workspace each writing turn is snapshotted before and after (own index in `data/snap-*.index`, stored per message in `messages.snapshot_json`); `POST /api/messages/<id>/undo` (`{"dry_run": true}` to preview) restores changed files and skips files edited since.

4. **Live Workspace Artifacts, Explorer & Git Control**
   - Browse the workspace folder tree right inside the split pane (`GET /api/vault/tree`), jump between **related chats** that touched a file (`find_related_chats`), and **pin open files into active chat context** (`📌 Context`, passed as `context_files` to both CLI agents and BYOM endpoints).
   - File edits inside the workspace auto-open in the right split pane; interactive Markdown checkboxes write directly back to disk (`POST /api/vault/toggle-checkbox`).
   - **`± Diff` & `↩ Revert changes`:** when the workspace is a Git repository, users can inspect uncommitted changes (or the last commit on that file) and revert uncommitted edits in one click (`GET /api/vault/diff`, `POST /api/vault/revert`).
   - Optional `snippets_dir` (e.g. `snippets`): Markdown files inside this subfolder auto-open as interactive step-by-step copy-paste runbooks.

5. **Decoupled Background Turn Workers**
   - Each chat turn spawns an independent detached Python worker (`server.py --worker <job.json>` with `start_new_session=True`), streaming JSONL events to `data/runs/events-*.jsonl` and persisting results + AI Code Guard reviews directly to SQLite.
   - Web server restarts (`systemctl --user restart krang`) do **not** interrupt running agents as long as the service unit sets `KillMode=process`; on boot, `reattach_running_workers()` reconnects tailers automatically.

6. **Multi-Device, Mobile PWA (iOS & Android) & `/api/share`**
   - Live SSE sync (`/api/events`) across desktop tabs and mobile devices.
   - Full mobile responsive layout + PWA manifest (`static/manifest.json`) for **iOS** (*Share → Add to Home Screen*) and **Android** (*Install app* / *Add to Home screen*).
   - `POST /api/share` accepts multipart uploads, JSON, form-data, plain text, or raw files (screenshots, PDFs, URLs) from Apple Shortcuts (built-in guide in Settings) or Android *HTTP Shortcuts*.

7. **UX & Lifecycle**
   - First-run browser onboarding wizard (shown automatically when `config.json` does not exist yet).
   - Task **Playbooks / Presets** (`playbooks/` + optional workspace `playbooks_dir`): engine-independent Markdown instructions with optional `permission_mode` / `verbosity` frontmatter overrides, armed per turn from the composer `📋` picker.
   - Parallel chats, per-chat drafts, queued follow-up messages, smart terminal-log paste folding, `⌘K` / `Ctrl+K` search, conversation archive (`archived`), Markdown export (`GET /api/conversations/<id>/export`), custom themes, and live CLI quota indicators.

## Safe Installation Recipe (When a User Asks You to Set Up Krang)

1. **Check prerequisites:**
   - `python3 --version` (must be **3.10+**)
   - Check which CLI tools are available: `command -v claude codex agy ollama`
2. **Install & start:**
   - For a Linux systemd user service (recommended):
     ```bash
     ./install.sh --systemd --workspace <PATH_TO_USER_WORKSPACE>
     ```
   - Or run directly without systemd:
     ```bash
     python3 server.py --workspace <PATH_TO_USER_WORKSPACE>
     ```
3. **Configure `config.json` (only if customizing beyond defaults/wizard):**
   - Copy `config.example.json` to `config.json` (`config.json` is gitignored).
   - Key fields:
     - `workspace`: path to notes, Obsidian vault, or repo.
     - `snippets_dir`: optional subfolder for auto-opening step-by-step runbooks (`""` disables).
     - `playbooks_dir`: optional workspace subfolder of custom `.md` playbooks overriding built-in `playbooks/` (`""` disables).
     - `obsidian_vault`: optional Obsidian vault name for `obsidian://` deep links (`""` disables).
     - `extra_commands`: extra program names (e.g. `["pct", "zfs"]`) whose lines count as terminal commands for copy buttons and the AI Code Guard, on top of the built-in list.
     - `local_agent`: `{"provider": "ollama" | "lmstudio", "model": "..."}` for the **Local** engine: a full agent (read/edit files, run commands, live diffs) with the model running on your own machine. Krang uses the Codex CLI as the agent harness and points it at Ollama (`127.0.0.1:11434`) or LM Studio (`127.0.0.1:1234`); no OpenAI account needed. The engine shows up once Codex is installed and the local server is running. Small models (7-14B) are hit-and-miss at tool use; `gpt-oss:20b` or `qwen2.5-coder:14b` and up work best.
     - `share_engines`, `share_models`, `share_prompt`: what handles phone shares (`/api/share`). Engines are tried in order (default `claude`, `codex`, `local`, `gemini`), skipping any that is unavailable or at its usage limit; `share_models` picks a model per engine (e.g. `{"claude": "haiku"}` for cheap filing); `share_prompt` is a standing instruction placed before every shared item (e.g. "file this in the right folder of my notes").
     - `topics_mode`: `"auto"` (folder discovery) or `"manual"`.
     - `default_permission_mode`: `"readonly"`, `"guarded"` or `"workspace"` (default). UI names: Read-only, Plan first, Autonomous.
     - `extra_review_rules`: optional custom local rules appended to AI Code Guard.
     - `api_token`: optional shared secret (or env `KRANG_TOKEN`).
     - `topic_default_prompts`: optional per-topic starter chip overrides.
     - `byom_models`: OpenAI-compatible endpoints (use `api_key_env` instead of plaintext secrets in files whenever possible).
4. **Optional mobile HTTPS over private VPN:**
   - Tailscale: `tailscale serve --bg --https=8443 http://127.0.0.1:6969` (HTTPS is required on iOS Safari for clipboard API & desktop PWA notifications).
   - NetBird: bind automatic overlay IP (`http://<netbird-ip>:6969`) or put a private reverse proxy in front.

## Hard Security & Maintenance Rules

- **Never bind to `0.0.0.0`** unless the user explicitly asks for LAN/public exposure AND configures `KRANG_TOKEN` / `api_token`. Default binding (`127.0.0.1` + private Tailscale/NetBird overlay IP) is intentional; whenever Krang binds beyond loopback without a token, it automatically generates and persists a mandatory `api_token` in `config.json` (mode `0600`).
- **Keep `KillMode=process`** in any systemd service file (`krang.service.example` and `install.sh` already set it) so server restarts do not kill active detached worker turns.
- **Never commit user data:** `config.json`, `data/`, and `uploads/` are gitignored and must stay out of git.
- **Host allowlist, CSRF & auth:** keep `_check_host_header` (HTTP 421 on unknown `Host` headers to prevent DNS rebinding), `_check_request_security`, `Origin`/`Host` validation, `Sec-Fetch-Site` check, constant-time `hmac.compare_digest`, `$HOME` non-hidden workspace validation, BYOM `*_API_KEY` env filtering, and unconditional upload `Content-Security-Policy` sandboxing intact.
- **Verify after any code edits:**
  ```bash
  python3 -m py_compile server.py krang/*.py
  python3 -m unittest discover -s tests -v
  for f in static/app.js static/js/*.js; do node --check "$f"; done
  bash -n install.sh
  ```
