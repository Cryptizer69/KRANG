"""Prompt assembly, starter/follow-up suggestions, autocomplete, and AI conversation titles."""
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import db, state

DEFAULT_TOPIC_PROMPTS = [
    "Summarize the current status and top 3 next actions",
    "Review recent changes in this folder",
]
_CFG_TOPIC_PROMPTS = state.CONFIG.get("topic_default_prompts") if isinstance(state.CONFIG.get("topic_default_prompts"), dict) else {}

SUGGESTIONS_PROMPT = """Suggest up to 3 short, directly actionable follow-up buttons for the user based on the last reply in this conversation.
Rules:
- Output 0 to 3 lines, one suggestion per line. No numbering, no bullets, no quotes, no intro or explanation.
- Write in the language of the conversation, concise and concrete: max 45 characters per button.
- Each button must be a realistic follow-up action tied to the last reply.
- If the assistant offered concrete options, create one clear button per option (never vague like "Option 1").
- If the assistant is waiting for terminal output or a screenshot from the user, output at most 1-2 helpful buttons or nothing at all.
- Never invent generic filler.

Conversation (recent messages):
"""

TITLE_PROMPT = """Write one short, descriptive title for this chat conversation in a personal workspace/knowledge base, in the same language as the conversation.
Rules:
- 2 to 6 words, maximum 48 characters.
- Summarize the core topic or goal (do not literally repeat a vague opening question).
- Return ONLY the title: no quotes, no intro, no emoji, no trailing punctuation.

Conversation:
"""


def build_prompt_with_attachments(
    text: str,
    attachments: list[dict],
    conv: dict,
    context_files: list[str] | None = None,
) -> str:
    parts = []
    if not conv.get("engine_session_id"):
        topic = conv.get("topic") or "los"
        if topic != "los":
            parts.append(f"[Krang context: this chat is under topic/folder '{topic}'.]")
    if context_files:
        ctx_lines = ["The user pinned these active workspace files as context for this turn:"]
        for cf in context_files[:5]:
            ctx_lines.append(f"- {cf}")
        ctx_lines.append("Read them before answering if relevant.")
        parts.append("\n".join(ctx_lines))
    if attachments:
        lines = ["The user attached files (saved locally on the host):"]
        for att in attachments:
            lines.append(f"- {att['path']} ({att['name']})")
        lines.append("Inspect attached images/files with your Read/read_file tool before replying.")
        parts.append("\n".join(lines))
    if text.strip():
        parts.append(text.strip())
    elif attachments:
        parts.append("Inspect this attachment and describe what you see / what the next step is.")
    return "\n\n".join(parts)


def classify_reply_kind(text: str, changed_files: list[dict]) -> str:
    if any(state.is_snippet_path(f.get("path", "")) for f in (changed_files or [])):
        return "snippet"
    if changed_files:
        return "edited"
    t = text or ""
    if re.search(r"(?:^|\n)\s*(?:1\.|A\.|- \*\*1\b|- \*\*A\b)", t) and re.search(
        r"(?:^|\n)\s*(?:2\.|B\.|- \*\*2\b|- \*\*B\b)", t
    ):
        return "choices"
    if t.rstrip().endswith("?"):
        return "question"
    return "general"


def record_prompt_usage(topic: str, prompt: str, prev_kind: str) -> None:
    clean = re.sub(r"\s+", " ", (prompt or "").strip())
    if len(clean) < 3 or len(clean) > 180:
        return
    norm = clean.lower()
    now = int(time.time())
    with db.get_db() as conn:
        conn.execute(
            """
            INSERT INTO prompt_stats(topic, prompt, norm_prompt, prev_kind, uses, last_used)
            VALUES(?, ?, ?, ?, 1, ?)
            ON CONFLICT(topic, norm_prompt, prev_kind)
            DO UPDATE SET uses = uses + 1, prompt = excluded.prompt, last_used = excluded.last_used
            """,
            (topic or "los", clean, norm, prev_kind or "general", now),
        )


def build_suggestions(topic: str, last_text: str = "", changed_files: list[dict] | None = None, conv_id: str = "") -> list[dict]:
    """Returns AI follow-up suggestions for an ongoing chat, or starter chips for a blank chat."""
    if conv_id:
        with db.get_db() as conn:
            crow = conn.execute("SELECT suggestions_json FROM conversations WHERE id=?", (conv_id,)).fetchone()
            has_msg = conn.execute(
                "SELECT 1 FROM messages WHERE conv_id=? AND role='assistant' LIMIT 1", (conv_id,)
            ).fetchone()
        if has_msg:
            if not db.get_settings().get("suggestions_enabled", False):
                return []
            if crow and crow["suggestions_json"]:
                try:
                    saved = json.loads(crow["suggestions_json"])
                    if isinstance(saved, list):
                        return [s for s in saved if isinstance(s, dict) and s.get("text")][:3]
                except Exception:
                    pass
            return []
    if last_text:
        return []
    custom = _CFG_TOPIC_PROMPTS.get(topic or "general") or _CFG_TOPIC_PROMPTS.get("default")
    defaults = custom if isinstance(custom, list) and custom else list(DEFAULT_TOPIC_PROMPTS)
    if state.SNIPPETS_DIR_NAME:
        defaults = defaults[:2] + [f"Check what is open in {state.SNIPPETS_DIR_NAME}/"]
    return [{"text": p, "kind": "context"} for p in defaults[:3]]


def generate_ai_suggestions(conv_id: str) -> list[dict]:
    """Genereert max 3 korte contextuele vervolgsuggesties via Haiku en slaat ze op bij het gesprek."""
    with db.get_db() as conn:
        conv = conn.execute("SELECT id, topic FROM conversations WHERE id=?", (conv_id,)).fetchone()
        if not conv:
            return []
        msgs = conn.execute(
            "SELECT role, content, changed_files_json FROM messages "
            "WHERE conv_id=? AND role IN ('user', 'assistant') ORDER BY id DESC LIMIT 4",
            (conv_id,),
        ).fetchall()
    if not msgs:
        return []
    ordered = list(reversed(msgs))
    lines: list[str] = []
    topic = (conv["topic"] or "los").strip()
    if topic and topic not in ("los", "general"):
        lines.append(f"[Topic: {topic}]")
    touched: list[str] = []
    for m in ordered:
        who = "User" if m["role"] == "user" else "Assistant"
        limit = 350 if m["role"] == "user" else 900
        snippet = re.sub(r"\s+", " ", (m["content"] or "").strip())[:limit]
        if snippet:
            lines.append(f"{who}: {snippet}")
        for f in json.loads(m["changed_files_json"] or "[]"):
            p = f.get("path")
            if p and p not in touched:
                touched.append(p)
    if touched:
        lines.append(f"[Changed files: {', '.join(touched[:4])}]")
    if not lines:
        return []

    prompt = SUGGESTIONS_PROMPT + "\n".join(lines)
    tmp = tempfile.mkdtemp(prefix="krang-sug-")
    raw = ""
    try:
        if Path(state.CLAUDE_BIN).exists():
            cmd = [
                state.CLAUDE_BIN, "-p", "--model", "haiku",
                "--tools", "", "--no-session-persistence", "--strict-mcp-config",
                "--output-format", "json", "--", prompt,
            ]
            out = subprocess.run(cmd, cwd=tmp, env=db.cli_env(), capture_output=True, text=True, timeout=20)
            if out.stdout.strip():
                raw = (json.loads(out.stdout).get("result") or "").strip()
    except Exception:
        raw = ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    items: list[dict] = []
    seen: set[str] = set()
    for ln in (raw or "").splitlines():
        s = ln.strip()
        s = re.sub(r"^(?:[-*•]+|\d+[.)])\s*", "", s).strip().strip('"\'“”`')
        if not s or len(s) < 3 or len(s) > 58:
            continue
        if s.upper() in ("NIETS", "GEEN", "NONE", "N/A", "-"):
            continue
        low = s.lower()
        if low in seen:
            continue
        seen.add(low)
        items.append({"text": s, "kind": "context"})
        if len(items) >= 3:
            break

    with db.get_db() as conn:
        conn.execute(
            "UPDATE conversations SET suggestions_json=? WHERE id=?",
            (json.dumps(items, ensure_ascii=False), conv_id),
        )
    return items


def autocomplete_prompts(prefix: str, topic: str, limit: int = 3) -> list[str]:
    q = re.sub(r"\s+", " ", (prefix or "").strip()).lower()
    if len(q) < 2:
        return []
    with db.get_db() as conn:
        rows = conn.execute(
            """
            SELECT prompt FROM prompt_stats
            WHERE norm_prompt LIKE ? AND norm_prompt != ?
            ORDER BY (topic = ?) DESC, uses DESC, last_used DESC
            LIMIT ?
            """,
            (f"{q}%", q, topic or "los", limit),
        ).fetchall()
    return [r["prompt"] for r in rows]


def make_title(text: str, attachments: list[dict]) -> str:
    base = re.sub(r"\s+", " ", text.strip())
    if not base and attachments:
        base = f"Attachment: {attachments[0]['name']}"
    if not base:
        return "New chat"
    return base[:56] + ("…" if len(base) > 56 else "")


def _clean_ai_title(raw: str) -> str:
    for line in (raw or "").splitlines():
        s = line.strip()
        if not s:
            continue
        s = re.sub(r"^(?:title|titel|subject|onderwerp)\s*:\s*", "", s, flags=re.I)
        s = s.strip(" \"'`“”‘’*#-_•")
        s = s.rstrip(".:;!? ")
        s = re.sub(r"\s+", " ", s).strip()
        if s:
            return s[:60]
    return ""


def generate_ai_title(conv_id: str, force: bool = False) -> str | None:
    """Uses a fast, tool-less model (Haiku or Codex fallback) to generate a concise chat title."""
    with db.get_db() as conn:
        conv = conn.execute(
            "SELECT id, title, topic, title_locked FROM conversations WHERE id=?",
            (conv_id,),
        ).fetchone()
        if not conv:
            return None
        if not force and conv["title_locked"]:
            return None
        msgs = conn.execute(
            "SELECT role, content, changed_files_json FROM messages "
            "WHERE conv_id=? AND role IN ('user', 'assistant') ORDER BY id ASC",
            (conv_id,),
        ).fetchall()
    if not msgs:
        return None

    selected = list(msgs) if len(msgs) <= 6 else list(msgs[:2]) + list(msgs[-4:])
    lines: list[str] = []
    topic = (conv["topic"] or "los").strip()
    if topic and topic not in ("los", "general"):
        lines.append(f"[Topic: {topic}]")
    touched: list[str] = []
    for m in selected:
        who = "User" if m["role"] == "user" else "Assistant"
        limit = 450 if m["role"] == "user" else 600
        snippet = re.sub(r"\s+", " ", (m["content"] or "").strip())[:limit]
        if snippet:
            lines.append(f"{who}: {snippet}")
        for f in json.loads(m["changed_files_json"] or "[]"):
            p = f.get("path")
            if p and p not in touched:
                touched.append(p)
    if touched:
        lines.append(f"[Changed files: {', '.join(touched[:5])}]")
    if not lines:
        return None

    prompt = TITLE_PROMPT + "\n".join(lines)
    tmp = tempfile.mkdtemp(prefix="krang-title-")
    raw = ""
    try:
        if Path(state.CLAUDE_BIN).exists():
            cmd = [
                state.CLAUDE_BIN, "-p", "--model", "haiku",
                "--tools", "", "--no-session-persistence", "--strict-mcp-config",
                "--output-format", "json", "--", prompt,
            ]
            out = subprocess.run(cmd, cwd=tmp, env=db.cli_env(), capture_output=True, text=True, timeout=25)
            if out.stdout.strip():
                raw = (json.loads(out.stdout).get("result") or "").strip()
        elif Path(state.CODEX_BIN).exists():
            last = Path(tmp) / "title.txt"
            cmd = [
                state.CODEX_BIN, "exec", "-s", "read-only", "--ephemeral",
                "--skip-git-repo-check", "-o", str(last), prompt,
            ]
            subprocess.run(cmd, cwd=tmp, env=db.cli_env(), capture_output=True, text=True, timeout=30)
            if last.is_file():
                raw = last.read_text(errors="replace").strip()
    except Exception:
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    title = _clean_ai_title(raw)
    if not title or len(title) < 2:
        return None

    with db.get_db() as conn:
        if force:
            conn.execute("UPDATE conversations SET title=?, title_locked=0 WHERE id=?", (title, conv_id))
            return title
        cur = conn.execute(
            "UPDATE conversations SET title=? WHERE id=? AND title_locked=0",
            (title, conv_id),
        )
        if cur.rowcount == 0:
            return None
    return title
