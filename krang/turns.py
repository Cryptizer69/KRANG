"""CLI and BYOM turn execution, stream event parsing, and live workspace change watcher."""
from concurrent.futures import ThreadPoolExecutor  # noqa: F401
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import db, models, playbooks, prompts, state, vault


def is_limit_or_auth_error(msg: str) -> bool:
    return bool(state.LIMIT_ERROR_RE.search(msg or ""))


def _short_path(p: str) -> str:
    s = str(p or "").strip()
    if not s:
        return ""
    vault_prefix = str(state.VAULT_DIR) + "/"
    home_prefix = str(Path.home()) + "/"
    if s.startswith(vault_prefix):
        return s[len(vault_prefix):]
    if s.startswith(home_prefix):
        return "~/" + s[len(home_prefix):]
    return s


def format_tool_activity(tool_name: str, params: dict | None = None, output: str = "") -> tuple[str, str]:
    """Formats a concise terminal-style activity line (icon, label) for a tool call."""
    t = (tool_name or "tool").strip()
    p = params if isinstance(params, dict) else {}
    low = t.lower()

    path = p.get("Path") or p.get("path") or p.get("file_path") or p.get("TargetFile") or ""
    if low in ("read_file", "read", "view_file"):
        sp = _short_path(path)
        s_line = p.get("StartLine") or p.get("offset")
        e_line = p.get("EndLine")
        rng = f" (L{s_line}-{e_line})" if s_line and e_line else (f" (L{s_line}+)" if s_line else "")
        return "📖", f"Read {sp}{rng}" if sp else "Read file"
    if low in ("edit_file", "edit", "multiedit", "replace_file_content", "multi_replace_file_content", "file_change"):
        sp = _short_path(path)
        return "✏️", f"Edit {sp}" if sp else "Edit file"
    if low in ("write_file", "write", "write_to_file"):
        sp = _short_path(path)
        return "📝", f"Write {sp}" if sp else "Write file"
    if low in ("run_command", "bash", "command_execution"):
        summary = p.get("toolSummary") or p.get("description") or ""
        cmd = (p.get("CommandLine") or p.get("command") or "").strip().replace("\n", " ")
        if summary and cmd:
            lbl = f"{summary}: {cmd}"
        else:
            lbl = cmd or summary or "Run command"
        return "💻", lbl[:120]
    if low in ("grep", "grep_search", "glob", "find_by_name", "list_dir"):
        q = p.get("pattern") or p.get("Query") or p.get("Pattern") or p.get("DirectoryPath") or ""
        return "🔍", f"Search {_short_path(q)}"[:110] if q else f"Search ({t})"
    if low in ("search_web", "websearch", "webfetch", "read_url_content"):
        q = p.get("query") or p.get("url") or p.get("Url") or ""
        return "🌐", f"Web: {q}"[:110] if q else "Web search"
    if low in ("update_steps", "todowrite"):
        return "☑️", "Update plan"
    if low == "thinking":
        return "💭", "Thinking…"
    if path:
        return "⚙", f"{t}: {_short_path(path)}"[:110]
    return "⚙", t


def _byom_request(byom: dict, messages: list[dict], stream: bool = False, timeout: int = 120):
    api_key = (byom.get("api_key") or "").strip()
    env_name = str(byom.get("api_key_env") or "").strip()
    if env_name:
        if not state.is_allowed_api_key_env(env_name):
            raise ValueError(f"api_key_env '{env_name}' must end with _API_KEY")
        if not api_key:
            api_key = os.environ.get(env_name, "").strip()
    url = byom["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream" if stream else "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = json.dumps({
        "model": byom["model"],
        "messages": messages,
        "stream": stream,
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    return urllib.request.urlopen(req, timeout=timeout)


TEXT_ATTACHMENT_SUFFIXES = {
    ".txt", ".md", ".log", ".json", ".py", ".js", ".ts", ".jsx", ".tsx",
    ".sh", ".bash", ".zsh", ".yml", ".yaml", ".toml", ".ini", ".cfg",
    ".css", ".html", ".sql", ".csv", ".tsv", ".xml", ".env.example",
}
_AT_FILE_RE = re.compile(r"(?:^|(?<=\s))@([A-Za-z0-9_./-]+\.[A-Za-z0-9_-]+)")


def expand_at_workspace_files(
    text: str,
    extra_paths: list[str] | None = None,
    max_files: int = 6,
    max_chars: int = 18000,
) -> tuple[str, list[str]]:
    """Resolves @relative/path.ext mentions and pinned context_files inside the workspace for BYOM models."""
    seen: list[str] = []
    blocks: list[str] = []
    used_chars = 0
    candidates = [m.group(1).rstrip(".,:;!?)") for m in _AT_FILE_RE.finditer(text or "")]
    for ep in (extra_paths or []):
        if isinstance(ep, str) and ep.strip():
            candidates.append(ep.strip())
    for raw in candidates:
        if not raw or raw in seen:
            continue
        target = None
        try:
            cand = vault.safe_vault_path(raw)
            if cand.is_file():
                target = cand
        except ValueError:
            target = None
        if target is None and raw.lower().endswith(".md"):
            found = vault.resolve_wikilink(raw)
            if found:
                try:
                    cand = vault.safe_vault_path(found)
                    if cand.is_file():
                        target = cand
                except ValueError:
                    target = None
        if target is None or target.suffix.lower() in state.IMAGE_SUFFIXES:
            continue
        try:
            raw_bytes = target.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw_bytes[:4096]:
            continue
        content = raw_bytes[:max_chars].decode("utf-8", errors="replace").strip()
        if not content:
            continue
        rel = str(target.relative_to(state.VAULT_DIR))
        seen.append(raw)
        if used_chars + len(content) > max_chars and blocks:
            break
        used_chars += len(content)
        blocks.append(f"--- Workspace file: {rel} ---\n{content}")
        if len(blocks) >= max_files:
            break
    if not blocks:
        return "", []
    return "\n\n".join(blocks), seen


def _read_text_attachments(attachments: list[dict], max_chars: int = 12000) -> tuple[str, list[str]]:
    blocks: list[str] = []
    names: list[str] = []
    used = 0
    uploads_root = state.UPLOADS_DIR.resolve()
    for att in (attachments or []):
        raw_p = att.get("path") or ""
        if not raw_p:
            continue
        try:
            p = Path(raw_p).resolve()
            p.relative_to(uploads_root)
        except (ValueError, OSError):
            continue
        if not p.is_file():
            continue
        name = att.get("name") or p.name
        if p.suffix.lower() not in TEXT_ATTACHMENT_SUFFIXES:
            continue
        try:
            raw_bytes = p.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw_bytes[:2048]:
            continue
        txt = raw_bytes[:max_chars].decode("utf-8", errors="replace").strip()
        if not txt or (used + len(txt) > max_chars and blocks):
            continue
        used += len(txt)
        names.append(name)
        blocks.append(f"--- Attached file: {name} ---\n{txt}")
    return "\n\n".join(blocks), names


def stream_byom_turn(
    conv: dict,
    byom: dict,
    prompt: str,
    attachments: list[dict],
    emit,
    verbosity: str = "concise",
    context_files: list[str] | None = None,
    stop_event: threading.Event | None = None,
    retract_path: Path | None = None,
    byom_resp_ref: list | None = None,
    playbook: dict | None = None,
):
    """Streams a turn to an OpenAI-compatible BYOM endpoint (Ollama, OpenRouter, LM Studio, etc.)."""
    cid = conv["id"]
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE conv_id=? AND role IN ('user','assistant') ORDER BY id ASC",
            (cid,),
        ).fetchall()
    sys_msg = f"You are a helpful, direct assistant running inside {state.CONFIG.get('app_name') or 'Krang'} (workspace: {state.VAULT_DIR.name})."
    v_note = state.VERBOSITY_PREFIXES.get(verbosity, "").strip()
    if v_note:
        sys_msg = f"{sys_msg}\n\n{v_note}"
    pb_block = playbooks.format_playbook_block(playbook).strip()
    if pb_block:
        sys_msg = f"{sys_msg}\n\n{pb_block}"
    messages: list[dict] = [{"role": "system", "content": sys_msg}]
    ws_ctx, ws_names = expand_at_workspace_files(prompt, extra_paths=context_files)
    att_ctx, att_names = _read_text_attachments(attachments)
    ctx_parts = [x for x in (ws_ctx, att_ctx) if x]
    history = [{"role": r["role"], "content": r["content"]} for r in rows[-30:]]
    last_prompt = prompts.build_prompt_with_attachments(prompt, attachments, conv)
    if ctx_parts:
        last_prompt = f"{last_prompt}\n\n" + "\n\n".join(ctx_parts)
    if history and history[-1]["role"] == "user":
        history[-1]["content"] = last_prompt
    else:
        history.append({"role": "user", "content": last_prompt})
    messages.extend(history)

    acts: list[dict] = []
    all_ctx_names = ws_names + att_names
    if all_ctx_names:
        ctx_act = {
            "id": "byom-ctx",
            "icon": "📄",
            "label": "Workspace context",
            "detail": ", ".join(all_ctx_names[:5]),
            "state": "done",
        }
        acts.append(ctx_act)
        emit("activity", ctx_act)

    emit("activity", {"id": "byom-call", "icon": "🌐", "label": f"{byom['label']} ({byom['model']})", "detail": "", "state": "active"})
    text_chunks: list[str] = []
    t0 = time.time()

    def _should_stop() -> bool:
        return bool(
            (stop_event and stop_event.is_set())
            or (retract_path and retract_path.is_file())
            or (cid in state.RETRACTED)
        )

    try:
        with _byom_request(byom, messages, stream=True, timeout=120) as resp:
            if byom_resp_ref is not None:
                byom_resp_ref[0] = resp
            for raw in resp:
                if _should_stop():
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    ev = json.loads(data)
                except json.JSONDecodeError:
                    continue
                delta = ((ev.get("choices") or [{}])[0].get("delta") or {}).get("content")
                if delta:
                    text_chunks.append(delta)
                    emit("delta", {"text": delta})
    except urllib.error.HTTPError as exc:
        if not _should_stop():
            body = exc.read().decode("utf-8", errors="replace")[:300]
            emit("activity", {"id": "byom-call", "icon": "🌐", "label": f"{byom['label']} ({byom['model']})", "detail": f"HTTP {exc.code}", "state": "error"})
            raise RuntimeError(f"BYOM HTTP {exc.code}: {body}")
    except Exception as exc:
        if not _should_stop():
            emit("activity", {"id": "byom-call", "icon": "🌐", "label": f"{byom['label']} ({byom['model']})", "detail": str(exc)[:60], "state": "error"})
            raise RuntimeError(f"BYOM error ({byom['label']}): {exc}")
    finally:
        if byom_resp_ref is not None:
            byom_resp_ref[0] = None

    dur = time.time() - t0
    act = {"id": "byom-call", "icon": "🌐", "label": f"{byom['label']} ({byom['model']})", "detail": f"{dur:.1f}s", "state": "done"}
    emit("activity", act)
    acts.append(act)
    full_text = "".join(text_chunks).strip() or ("(stopped without a reply)" if _should_stop() else "(empty reply)")
    return full_text, "", acts, []


def build_engine_command(
    engine: str,
    prompt: str,
    perm_mode: str,
    model: str = "",
    session_id: str = "",
    attachments: list[dict] | None = None,
) -> list[str]:
    """Bouwt het CLI-commando voor één beurt. `prompt` is de volledige, al opgebouwde prompt."""
    is_plan_only = perm_mode in ("readonly", "guarded")
    if engine == "claude":
        cmd = [
            state.CLAUDE_BIN,
            "-p",
            "--permission-mode", "plan" if is_plan_only else "auto",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--add-dir", str(state.UPLOADS_DIR),
        ]
        if model:
            cmd += ["--model", model]
        if session_id:
            cmd += ["--resume", session_id]
        return cmd + ["--", prompt]

    if engine == "gemini":
        cmd = [state.AGY_BIN, "--output-format", "stream-json", "--add-dir", str(state.UPLOADS_DIR), "--sandbox"]
        cmd += ["--mode", "plan"] if is_plan_only else ["--dangerously-skip-permissions"]
        if model:
            cmd += ["--model", model]
        if session_id:
            cmd += ["--resume", session_id]
        return cmd + ["-p", prompt]

    if engine in ("codex", "local"):
        uploads_root = state.UPLOADS_DIR.resolve()
        img_args: list[str] = []
        for att in attachments or []:
            if not (att.get("is_image") and att.get("path")):
                continue
            try:
                ap = Path(str(att["path"])).resolve()
                ap.relative_to(uploads_root)
            except (ValueError, OSError):
                continue
            if ap.is_file():
                img_args += ["-i", str(ap)]
        if engine == "local":
            # Same Codex harness (tools, sandbox, sessions), but the model runs on Ollama / LM Studio.
            # model_provider via -c also works for `exec resume`, which has no --oss flag.
            if not model and not state.LOCAL_DEFAULT_MODEL:
                from . import models as _models  # lazy: avoids an import cycle
                with _models._DYNAMIC_MODELS_LOCK:
                    installed = _models._DYNAMIC_MODELS_CACHE["models"].get("local") or []
                model = installed[0]["id"] if installed else ""
            model = model or state.LOCAL_DEFAULT_MODEL or "gpt-oss:20b"
            img_args = [*img_args, "-c", f'model_provider="{state.LOCAL_PROVIDER}"']
        model_args = ["-m", model] if model else []
        sandbox = "read-only" if is_plan_only else "workspace-write"
        codex_auto = ["-c", 'approval_policy="never"', "-c", f'sandbox_mode="{sandbox}"']
        head = [state.CODEX_BIN, "exec", "resume"] if session_id else [state.CODEX_BIN, "exec"]
        tail = ["--", session_id, prompt] if session_id else ["--", prompt]
        return [*head, "--json", *codex_auto, "--skip-git-repo-check", *model_args, *img_args, *tail]

    raise ValueError(f"Unknown engine: {engine}")


class TurnState:
    """Wat één beurt verzamelt terwijl de CLI-output binnenkomt: tekst, sessie-ID, activiteiten en fouten."""

    def __init__(self, emit, session_id: str = ""):
        self.emit = emit
        self.text_chunks: list[str] = []
        self.final_result_text = ""
        self.session_id = session_id
        self.tools_used: list[dict] = []
        self.tools_by_id: dict[str, dict] = {}
        self.api_error = ""
        # Claude streamt tool-input in stukjes; die verzamelen we tot content_block_stop.
        self.claude_cur_tool: dict[str, str] | None = None
        self.claude_tool_json: list[str] = []
        # Tekst van alle tool-aanroepen (paden, commando's, patches) om agent-bewerkingen te herkennen.
        self.tool_input_chunks: list[str] = []

    def touched_by_agent(self, rel: str) -> bool:
        """Komt dit bestand voor in de tool-aanroepen van deze beurt? Zo niet, dan schreef iets anders het."""
        blob = "\n".join(self.tool_input_chunks)
        return bool(rel) and (rel in blob or Path(rel).name in blob)

    def add_text(self, chunk: str) -> None:
        self.text_chunks.append(chunk)
        self.emit("delta", {"text": chunk})

    def activity(self, act_id: str, icon: str, label: str, act_state: str = "active", detail: str = "") -> None:
        entry = self.tools_by_id.get(act_id)
        if entry:
            if icon:
                entry["icon"] = icon
            if label:
                entry["label"] = label
            if detail:
                entry["detail"] = detail
            entry["state"] = act_state
        else:
            entry = {"id": act_id, "icon": icon, "label": label, "detail": detail, "state": act_state}
            self.tools_by_id[act_id] = entry
            self.tools_used.append(entry)
        self.emit("activity", dict(entry))

    def close_open_activities(self) -> None:
        for entry in self.tools_used:
            if entry.get("state") == "active":
                entry["state"] = "done"

    def full_text(self) -> str:
        return "".join(self.text_chunks).strip() or self.final_result_text.strip()


def _first_line(value, limit: int) -> str:
    return str(value or "").strip().splitlines()[0][:limit] if value else ""


# Recognises a tool call that was refused by a permission layer (Claude auto mode / rules / hooks,
# Codex or Gemini sandbox) rather than one that ran and failed. Shown as "denied" so the user sees
# what the agent was not allowed to do, instead of it silently doing less.
DENIAL_RE = re.compile(
    r"permission[s]?\b.{0,60}\b(?:denied|not been granted|haven't granted|has not been granted|rejected)"
    r"|\b(?:denied|blocked) by (?:the )?(?:user|auto[ -]?mode|classifier|policy|hook|sandbox|permission)"
    r"|\bnot (?:permitted|allowed) (?:by|in) (?:the )?(?:sandbox|policy|current (?:mode|approval))"
    r"|operation not permitted|read-only file system"
    r"|tool execution (?:was )?(?:denied|rejected)",
    re.IGNORECASE,
)


def is_denial_text(text) -> bool:
    return bool(text) and bool(DENIAL_RE.search(str(text)[:2000]))


def mark_denied(st: "TurnState", tid: str, reason: str = "") -> None:
    entry = st.tools_by_id.get(tid)
    icon = entry.get("icon", "⚙") if entry else "⛔"
    label = entry.get("label", "tool") if entry else "Blocked action"
    st.activity(tid, icon, label, "denied", ("denied · " + reason)[:110] if reason else "denied")


def handle_claude_event(st: TurnState, ev: dict) -> None:
    etype = ev.get("type")
    if etype == "system" and ev.get("session_id"):
        st.session_id = ev["session_id"]
    elif etype == "rate_limit_event":
        try:
            lim_entry = models.set_engine_limits("claude", models.limits_from_claude_event(ev.get("rate_limit_info") or {}), "claude-stream")
            if lim_entry:
                st.emit("limits", lim_entry)
        except Exception:
            pass
    elif etype == "stream_event":
        _handle_claude_stream_event(st, ev.get("event", {}))
    elif etype == "assistant":
        for blk in (ev.get("message") or {}).get("content") or []:
            if isinstance(blk, dict) and blk.get("type") == "tool_use":
                tid = blk.get("id") or f"c-{len(st.tools_used)}"
                icon, lbl = format_tool_activity(blk.get("name", "tool"), blk.get("input") or {})
                st.activity(tid, icon, lbl, "active")
    elif etype == "user":
        for blk in (ev.get("message") or {}).get("content") or []:
            if not (isinstance(blk, dict) and blk.get("type") == "tool_result"):
                continue
            tid = blk.get("tool_use_id") or ""
            if tid not in st.tools_by_id:
                continue
            is_err = bool(blk.get("is_error"))
            raw_c = blk.get("content")
            if isinstance(raw_c, list):
                raw_c = " ".join(str(x.get("text", "")) for x in raw_c if isinstance(x, dict))
            if is_err and is_denial_text(raw_c):
                mark_denied(st, tid, _first_line(raw_c, 80))
            else:
                st.activity(tid, "", "", "error" if is_err else "done", _first_line(raw_c, 80) if is_err else "")
    elif etype == "result":
        if ev.get("session_id"):
            st.session_id = ev["session_id"]
        for den in ev.get("permission_denials") or []:
            if not isinstance(den, dict):
                continue
            tid = den.get("tool_use_id") or f"deny-{len(st.tools_used)}"
            if tid not in st.tools_by_id:
                icon, lbl = format_tool_activity(den.get("tool_name", "tool"), den.get("tool_input") or {})
                st.activity(tid, icon, lbl, "denied", "denied")
            elif st.tools_by_id[tid].get("state") != "denied":
                mark_denied(st, tid)
        if ev.get("is_error"):
            st.api_error = (ev.get("result") or "").strip() or "Claude API error"
        elif ev.get("result"):
            st.final_result_text = ev["result"]


def _handle_claude_stream_event(st: TurnState, inner: dict) -> None:
    itype = inner.get("type")
    if itype == "content_block_start":
        blk = inner.get("content_block", {})
        btype = blk.get("type")
        if btype == "tool_use":
            tid = blk.get("id") or f"c-{len(st.tools_used)}"
            tname = blk.get("name", "tool")
            st.claude_cur_tool = {"id": tid, "name": tname}
            st.claude_tool_json = []
            icon, lbl = format_tool_activity(tname, blk.get("input") or {})
            st.activity(tid, icon, lbl, "active")
        elif btype == "thinking":
            st.activity(f"think-{len(st.tools_used)}", "💭", "Thinking…", "active")
        elif btype == "text" and st.text_chunks and not st.text_chunks[-1].endswith("\n"):
            st.add_text("\n\n")
    elif itype == "content_block_delta":
        d = inner.get("delta", {})
        dtype = d.get("type")
        if dtype == "text_delta" and d.get("text"):
            st.add_text(d["text"])
        elif dtype == "input_json_delta" and st.claude_cur_tool is not None:
            st.claude_tool_json.append(d.get("partial_json") or "")
    elif itype == "content_block_stop":
        if st.claude_cur_tool is not None:
            try:
                parsed_in = json.loads("".join(st.claude_tool_json) or "{}")
            except Exception:
                parsed_in = {}
            icon, lbl = format_tool_activity(st.claude_cur_tool["name"], parsed_in)
            st.activity(st.claude_cur_tool["id"], icon, lbl, "active")
            st.claude_cur_tool = None
            st.claude_tool_json = []
        else:
            for entry in reversed(st.tools_used):
                if entry["id"].startswith("think-") and entry["state"] == "active":
                    st.activity(entry["id"], "💭", entry["label"], "done")
                    break


def handle_gemini_event(st: TurnState, ev: dict) -> None:
    ename = ev.get("event")
    if ename == "init" and ev.get("conversation_id"):
        st.session_id = ev["conversation_id"]
    elif ename == "step_update":
        su = ev.get("step_update", {})
        if su.get("conversation_id"):
            st.session_id = su["conversation_id"]
        stype = su.get("step_type", "")
        sstate = su.get("state", "")
        aid = f"g-{su.get('step_index', len(st.tools_used))}"
        dur = su.get("duration_seconds")
        dur_txt = f"{dur:.1f}s" if isinstance(dur, (int, float)) and dur > 0 else ""
        if stype == "agent_response":
            if su.get("text_delta"):
                st.add_text(su["text_delta"])
        elif stype == "thinking":
            st.activity(aid, "💭", "Thinking…", "done" if sstate == "DONE" else "active", dur_txt)
        elif stype and stype not in ("user_input", "planner_response", "system_message"):
            tinfo = su.get("tool_info") or {}
            tname = su.get("tool_name") or tinfo.get("name") or stype
            params = tinfo.get("parameters") if isinstance(tinfo.get("parameters"), dict) else {}
            icon, lbl = format_tool_activity(tname, params)
            det = " · ".join(p for p in (dur_txt, _first_line(tinfo.get("output"), 70)) if p)
            if sstate == "DONE":
                err = tinfo.get("error")
                if err and (is_denial_text(err) or is_denial_text(tinfo.get("output"))):
                    st.activity(aid, icon, lbl, "denied", ("denied · " + _first_line(err, 80))[:110])
                else:
                    st.activity(aid, icon, lbl, "error" if err else "done", det)
            elif sstate == "ACTIVE":
                st.activity(aid, icon, lbl, "active", det)
    elif ename == "result":
        res = ev.get("result", {})
        if res.get("conversation_id"):
            st.session_id = res["conversation_id"]
        if res.get("status") not in (None, "SUCCESS"):
            st.api_error = res.get("error") or res.get("response") or f"agy status: {res.get('status')}"
        elif res.get("response"):
            st.final_result_text = res["response"]


def _codex_file_change_label(item: dict) -> str:
    paths = ", ".join(_short_path(c.get("path", "")) for c in (item.get("changes") or []) if isinstance(c, dict))
    return f"Edit {paths}"[:110] if paths else "Edit files"


def handle_codex_event(st: TurnState, ev: dict) -> None:
    etype = ev.get("type")
    if etype == "thread.started" and ev.get("thread_id"):
        st.session_id = ev["thread_id"]
    elif etype == "turn.started" and models.codex_sandbox_status() == "broken":
        # Without this hint the user only sees Codex saying its commands failed.
        st.activity(
            "codex-sandbox", "⚠️", "Codex sandbox blocked by AppArmor: shell commands will fail",
            "error", f"Fix once: {models.codex_sandbox_fix_cmd()}",
        )
    elif etype == "item.started":
        item = ev.get("item", {})
        itype = item.get("type", "")
        iid = item.get("id") or f"x-{len(st.tools_used)}"
        if itype == "command_execution":
            icon, lbl = format_tool_activity("command_execution", {"command": item.get("command") or ""})
            st.activity(iid, icon, lbl, "active")
        elif itype == "file_change":
            st.activity(iid, "✏️", _codex_file_change_label(item), "active")
        elif itype in ("mcp_tool_call", "web_search"):
            icon, lbl = format_tool_activity(itype, item)
            st.activity(iid, icon, lbl, "active")
        elif itype == "reasoning":
            st.activity(iid, "💭", "Thinking…", "active")
    elif etype == "item.completed":
        item = ev.get("item", {})
        itype = item.get("type", "")
        iid = item.get("id") or ""
        if itype == "agent_message" and item.get("text"):
            st.add_text(("\n\n" if st.text_chunks else "") + item["text"])
        elif itype == "command_execution":
            ec = item.get("exit_code")
            icon, lbl = format_tool_activity("command_execution", {"command": item.get("command") or ""})
            failed = bool(ec) and ec != 0
            out_txt = item.get("aggregated_output") or ""
            if (failed or item.get("status") == "declined") and (is_denial_text(out_txt) or item.get("status") == "declined"):
                st.activity(iid or f"x-{len(st.tools_used)}", icon, lbl, "denied", "denied by sandbox")
            else:
                st.activity(iid or f"x-{len(st.tools_used)}", icon, lbl, "error" if failed else "done", f"exit {ec}" if failed else "")
        elif itype == "file_change":
            st.activity(iid or f"x-{len(st.tools_used)}", "✏️", _codex_file_change_label(item), "done")
        elif iid and iid in st.tools_by_id:
            st.activity(iid, "", "", "done")
    elif etype == "error":
        msg = ev.get("message") or str(ev)
        if msg.startswith("Reconnecting"):
            st.activity("reconnect", "↻", msg[:110], "running")
        else:
            st.api_error = msg


ENGINE_EVENT_HANDLERS = {
    "claude": handle_claude_event,
    "gemini": handle_gemini_event,
    "codex": handle_codex_event,
    "local": handle_codex_event,
}


class VaultChangeWatcher:
    """Volgt tijdens een beurt welke workspace-bestanden ontstaan of wijzigen en pusht ze live als artifact."""

    def __init__(self, emit, is_agent_file=None):
        self.emit = emit
        # Zonder filter (BYOM) telt elke wijziging; met filter alleen wat de agent zelf aanraakte,
        # zodat watchscripts en Syncthing het paneel niet overnemen.
        self.is_agent_file = is_agent_file or (lambda rel: True)
        self.seen = dict(vault.snapshot_vault_md())
        self.changed: dict[str, str] = {}  # rel_path -> "created" | "modified"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(1.0):
            self.scan()

    def scan(self) -> None:
        cur = vault.snapshot_vault_md()
        updates = []
        for rel, sig in cur.items():
            prev = self.seen.get(rel)
            if prev == sig:
                continue
            # Niet door de agent aangeraakt: baseline laten staan, zodat het bij een volgende scan
            # opnieuw beoordeeld wordt (het tool-event kan later binnenkomen dan de schrijfactie).
            if not self.is_agent_file(rel):
                continue
            if prev is None:
                self.changed[rel] = "created"
            else:
                self.changed.setdefault(rel, "modified")
            updates.append((rel, self.changed[rel]))
            self.seen[rel] = sig
        # Snippet-bestanden eerst (stap-voor-stap-plannen live tonen)
        updates.sort(key=lambda x: (0 if state.is_snippet_path(x[0]) else 1, x[0]))
        for rel, action in updates:
            try:
                fdict = vault.read_vault_file_dict(rel)
                fdict["action"] = action
                self.emit("artifact", fdict)
            except Exception:
                pass

    def stop(self) -> list[dict]:
        """Stopt de watcher, doet een laatste scan en geeft de gewijzigde bestanden terug."""
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self.scan()
        return [
            {"path": rel, "name": Path(rel).name, "action": act}
            for rel, act in sorted(self.changed.items(), key=lambda x: (0 if state.is_snippet_path(x[0]) else 1, x[0]))
        ]


def _tool_input_text(ev: dict) -> str:
    """Haalt de tool-invoer (niet de uitvoer) uit één stream-event, voor elk engine-formaat."""
    try:
        etype = ev.get("type", "")
        if etype == "assistant":  # Claude: volledige tool_use-blokken
            return " ".join(
                json.dumps(b.get("input") or {}, ensure_ascii=False)
                for b in (ev.get("message") or {}).get("content") or []
                if isinstance(b, dict) and b.get("type") == "tool_use"
            )
        if etype in ("user", "result", "system", "stream_event", "rate_limit_event"):
            return ""
        if etype.startswith("item."):  # Codex: commando's en file_changes
            item = dict(ev.get("item") or {})
            if item.get("type") in ("agent_message", "reasoning"):
                return ""
            item.pop("aggregated_output", None)
            item.pop("output", None)
            return json.dumps(item, ensure_ascii=False)
        if "tool" in etype and "result" not in etype:  # Gemini e.a.
            return json.dumps(ev, ensure_ascii=False)
    except Exception:
        pass
    return ""


def _run_cli_turn(cmd: list[str], conv_id: str, handle_event, st: TurnState) -> tuple[int, list[str]]:
    """Start de CLI, voert elke JSON-regel van stdout aan de engine-parser en ruimt het proces altijd op.
    Geeft (returncode, stderr-regels) terug."""
    proc = subprocess.Popen(cmd, cwd=str(state.VAULT_DIR), env=db.cli_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with state.ACTIVE_LOCK:
        state.ACTIVE_PROCS[conv_id] = proc
        if conv_id in state.RETRACTED:
            proc.terminate()

    stderr_lines: list[str] = []

    def read_stderr():
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.decode(errors="replace").strip()
            if line:
                stderr_lines.append(line)

    t_err = threading.Thread(target=read_stderr, daemon=True)
    t_err.start()
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode(errors="replace").strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            tin = _tool_input_text(ev)
            if tin:
                st.tool_input_chunks.append(tin)
            handle_event(st, ev)
        proc.wait()
        t_err.join(timeout=2)
        st.close_open_activities()
    finally:
        with state.ACTIVE_LOCK:
            if state.ACTIVE_PROCS.get(conv_id) is proc:
                state.ACTIVE_PROCS.pop(conv_id, None)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass
    return proc.returncode, stderr_lines


def stream_turn(
    conv: dict,
    prompt: str,
    attachments: list[dict],
    emit,
    perm_override: str | None = None,
    verbosity_override: str | None = None,
    context_files: list[str] | None = None,
    stop_event: threading.Event | None = None,
    retract_path: Path | None = None,
    byom_resp_ref: list | None = None,
    playbook: dict | None = None,
    snapshot_out: dict | None = None,
):
    """Runs one turn on Claude, Gemini (agy), Codex, or a BYOM model with live artifact detection.
    Returns (full_text, new_session_id, tools_used, changed_files).
    If `snapshot_out` is a dict and the turn may write, it receives {"before", "after", "prefix"}
    workspace tree snapshots for "undo this turn".
    """
    verbosity = (
        verbosity_override
        if verbosity_override in state.VALID_VERBOSITY_MODES
        else (db.get_settings().get("verbosity") or "concise")
    )
    engine = conv["engine"]
    if engine.startswith("byom-"):
        byom = db.get_byom_by_id(engine)
        if not byom:
            raise ValueError(f"BYOM model '{engine}' not found or disabled")
        return stream_byom_turn(
            conv, byom, prompt, attachments, emit,
            verbosity=verbosity,
            context_files=context_files,
            stop_event=stop_event,
            retract_path=retract_path,
            byom_resp_ref=byom_resp_ref,
            playbook=playbook,
        )
    handle_event = ENGINE_EVENT_HANDLERS.get(engine)
    if handle_event is None:
        raise ValueError(f"Unknown engine: {engine}")

    session_id = conv.get("engine_session_id") or ""
    perm_mode = perm_override or db.get_settings().get("permission_mode") or "workspace"
    full_prompt = (
        db.build_handoff_block(conv)
        + state.VERBOSITY_PREFIXES.get(verbosity, "")
        + playbooks.format_playbook_block(playbook)
        + prompts.build_prompt_with_attachments(prompt, attachments, conv, context_files=context_files)
    )
    if perm_mode == "guarded":
        full_prompt = state.GUARDED_PLAN_PREFIX + full_prompt
    if engine == "gemini" and not session_id and state.GEMINI_FIRST_TURN_PREFIX:
        full_prompt = state.GEMINI_FIRST_TURN_PREFIX + full_prompt
    cmd = build_engine_command(
        engine, full_prompt, perm_mode,
        model=(conv.get("model") or "").strip(), session_id=session_id, attachments=attachments,
    )

    take_snapshot = snapshot_out is not None and perm_mode not in ("readonly", "guarded")
    before = vault.snapshot_workspace() if take_snapshot else {}
    st = TurnState(emit, session_id)
    watcher = VaultChangeWatcher(emit, st.touched_by_agent)
    watcher.start()
    try:
        returncode, stderr_lines = _run_cli_turn(cmd, conv["id"], handle_event, st)
    finally:
        changed_files = watcher.stop()  # laatste pass zodat geen enkele bewerking gemist wordt
        if before:
            after = vault.snapshot_workspace()
            if after and after["tree"] != before["tree"]:
                snapshot_out.update({"before": before["tree"], "after": after["tree"], "prefix": before["prefix"]})

    full_text = st.full_text()
    if st.api_error:
        raise RuntimeError(st.api_error)
    if returncode not in (0, -15, -9) and not full_text:
        raise RuntimeError("\n".join(stderr_lines[-8:]).strip() or f"{engine} exited with code {returncode}")
    return full_text or "(stopped without a reply)", st.session_id, st.tools_used, changed_files
