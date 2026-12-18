"""SQLite persistence, settings, config patching, BYOM registry, and engine handoff."""
import contextlib
import json
import os
import re
import sqlite3
from pathlib import Path

from . import state


@contextlib.contextmanager
def get_db():
    conn = sqlite3.connect(state.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                title_locked INTEGER DEFAULT 0,
                engine TEXT NOT NULL,
                engine_session_id TEXT DEFAULT '',
                topic TEXT DEFAULT 'los',
                pinned INTEGER DEFAULT 0,
                model TEXT DEFAULT '',
                active_artifact TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conv_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                attachments_json TEXT DEFAULT '[]',
                tools_json TEXT DEFAULT '[]',
                changed_files_json TEXT DEFAULT '[]',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS prompt_stats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL DEFAULT 'los',
                prompt TEXT NOT NULL,
                norm_prompt TEXT NOT NULL,
                prev_kind TEXT NOT NULL DEFAULT 'general',
                uses INTEGER NOT NULL DEFAULT 1,
                last_used INTEGER NOT NULL,
                UNIQUE(topic, norm_prompt, prev_kind)
            );
            CREATE TABLE IF NOT EXISTS code_reviews (
                code_hash TEXT PRIMARY KEY,
                verdict TEXT NOT NULL,
                reviewer TEXT NOT NULL,
                reviewer_count INTEGER DEFAULT 1,
                main_engine TEXT NOT NULL,
                summary TEXT DEFAULT '',
                reviewed_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conv_id, id);
            CREATE INDEX IF NOT EXISTS idx_prompt_stats_topic ON prompt_stats(topic, uses DESC, last_used DESC);
            """
        )
        # Veilige migratie van v0.1-databases
        conv_cols = {r[1] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
        for col, ddl in [
            ("topic", "TEXT DEFAULT 'los'"),
            ("pinned", "INTEGER DEFAULT 0"),
            ("model", "TEXT DEFAULT ''"),
            ("active_artifact", "TEXT DEFAULT ''"),
            ("title_locked", "INTEGER DEFAULT 0"),
            ("archived", "INTEGER DEFAULT 0"),
            ("suggestions_json", "TEXT DEFAULT '[]'"),
            ("sessions_json", "TEXT DEFAULT '{}'"),
        ]:
            if col not in conv_cols:
                conn.execute(f"ALTER TABLE conversations ADD COLUMN {col} {ddl}")

        msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "changed_files_json" not in msg_cols:
            conn.execute("ALTER TABLE messages ADD COLUMN changed_files_json TEXT DEFAULT '[]'")
        if "review_json" not in msg_cols:
            conn.execute("ALTER TABLE messages ADD COLUMN review_json TEXT DEFAULT ''")
        if "snapshot_json" not in msg_cols:
            conn.execute("ALTER TABLE messages ADD COLUMN snapshot_json TEXT DEFAULT ''")

        cr_cols = {r[1] for r in conn.execute("PRAGMA table_info(code_reviews)").fetchall()}
        if "reviewer_count" not in cr_cols:
            conn.execute("ALTER TABLE code_reviews ADD COLUMN reviewer_count INTEGER DEFAULT 1")
    try:
        if state.DB_PATH.is_file():
            os.chmod(state.DB_PATH, 0o600)
    except OSError:
        pass


def _clean_byom_list(raw_list, existing_list=None, strict_env: bool = False) -> list[dict]:
    existing_by_id = {m["id"]: m for m in (existing_list or []) if isinstance(m, dict) and m.get("id")}
    cleaned: list[dict] = []
    seen: set[str] = set()
    for item in (raw_list or []):
        if not isinstance(item, dict):
            continue
        raw_id = re.sub(r"[^a-z0-9_-]+", "-", str(item.get("id") or "").lower()).strip("-")
        if not raw_id:
            raw_id = "byom-" + re.sub(r"[^a-z0-9]+", "-", str(item.get("label") or "custom").lower()).strip("-")[:18]
        if not raw_id.startswith("byom-"):
            raw_id = "byom-" + raw_id
        if raw_id in seen:
            continue
        base_url = str(item.get("base_url") or "").strip().rstrip("/")
        model = str(item.get("model") or "").strip()[:120]
        label = str(item.get("label") or model or raw_id).strip()[:40]
        if not base_url or not re.match(r"^https?://", base_url, re.I) or not model:
            continue
        prev = existing_by_id.get(raw_id, {})
        api_key = str(item.get("api_key") if item.get("api_key") is not None else prev.get("api_key", "")).strip()
        if api_key == "********":
            api_key = str(prev.get("api_key") or "")
        raw_env = str(item.get("api_key_env") or "").strip()
        if raw_env:
            if not state.is_allowed_api_key_env(raw_env):
                if strict_env:
                    raise ValueError(f"api_key_env '{raw_env}' must end with _API_KEY")
                api_key_env = ""
            else:
                api_key_env = raw_env
        else:
            api_key_env = ""
        cleaned.append({
            "id": raw_id[:32],
            "label": label,
            "base_url": base_url[:240],
            "model": model,
            "api_key": api_key[:240],
            "api_key_env": api_key_env,
            "enabled": bool(item.get("enabled", True)),
        })
        seen.add(raw_id)
    return cleaned


def _public_byom_list(models: list[dict]) -> list[dict]:
    return [
        {
            "id": m["id"],
            "label": m["label"],
            "base_url": m["base_url"],
            "model": m["model"],
            "api_key_env": m.get("api_key_env") or "",
            "has_api_key": bool(
                m.get("api_key")
                or (
                    m.get("api_key_env")
                    and state.is_allowed_api_key_env(m["api_key_env"])
                    and os.environ.get(m["api_key_env"])
                )
            ),
            "enabled": bool(m.get("enabled", True)),
        }
        for m in models
    ]


def get_byom_models(include_secrets: bool = False) -> list[dict]:
    raw = list(state.CONFIG.get("byom_models") or [])
    with get_db() as conn:
        row = conn.execute("SELECT value_json FROM app_settings WHERE key='byom_models'").fetchone()
    if row:
        try:
            raw = json.loads(row["value_json"])
        except Exception:
            pass
    cleaned = _clean_byom_list(raw)
    return cleaned if include_secrets else _public_byom_list(cleaned)


def get_byom_by_id(engine_id: str) -> dict | None:
    for m in get_byom_models(include_secrets=True):
        if m["id"] == engine_id and m.get("enabled", True):
            return m
    return None


_LOCAL_UP_CACHE = {"at": 0.0, "up": False}


def local_provider_up() -> bool:
    """Is the local model server (Ollama / LM Studio) listening? Cached for 20 s, 0.3 s connect timeout."""
    import socket
    import time
    import urllib.parse
    now = time.time()
    if now - _LOCAL_UP_CACHE["at"] < 20:
        return _LOCAL_UP_CACHE["up"]
    u = urllib.parse.urlsplit(state.LOCAL_PROVIDERS[state.LOCAL_PROVIDER])
    try:
        with socket.create_connection((u.hostname, u.port), timeout=0.3):
            up = True
    except OSError:
        up = False
    _LOCAL_UP_CACHE.update(at=now, up=up)
    return up


def get_all_engines() -> list[dict]:
    engines = [
        {"id": "claude", "label": "Claude", "available": Path(state.CLAUDE_BIN).exists(), "kind": "cli"},
        {"id": "gemini", "label": "Gemini", "available": Path(state.AGY_BIN).exists(), "kind": "cli"},
        {"id": "codex", "label": "Codex", "available": Path(state.CODEX_BIN).exists(), "kind": "cli"},
        {"id": "local", "label": "Local", "available": Path(state.CODEX_BIN).exists() and local_provider_up(), "kind": "cli"},
    ]
    for m in get_byom_models(include_secrets=False):
        if m.get("enabled", True):
            engines.append({"id": m["id"], "label": m["label"], "available": True, "kind": "byom", "model": m["model"]})
    return engines


def get_settings(include_secrets: bool = False) -> dict:
    byom_all = get_byom_models(include_secrets=True)
    valid_review_ids = set(state.VALID_REVIEW_MODELS) | {m["id"] for m in byom_all if m.get("enabled", True)}
    perm_default = state.DEFAULT_SETTINGS["permission_mode"]
    out = {
        "review_auto": state.DEFAULT_SETTINGS["review_auto"],
        "review_models": list(state.DEFAULT_SETTINGS["review_models"]),
        "permission_mode": perm_default if perm_default in state.VALID_PERMISSION_MODES else "workspace",
        "verbosity": state.DEFAULT_SETTINGS["verbosity"],
        "suggestions_enabled": state.DEFAULT_SETTINGS["suggestions_enabled"],
        "byom_models": byom_all if include_secrets else _public_byom_list(byom_all),
        "theme": {"preset": "kinky_pink", "colors": {}},
    }
    with get_db() as conn:
        rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
    for r in rows:
        try:
            val = json.loads(r["value_json"])
        except Exception:
            continue
        k = r["key"]
        if k == "review_auto":
            out["review_auto"] = bool(val)
        elif k == "permission_mode" and val in state.VALID_PERMISSION_MODES:
            out["permission_mode"] = str(val)
        elif k == "verbosity" and val in state.VALID_VERBOSITY_MODES:
            out["verbosity"] = str(val)
        elif k == "suggestions_enabled":
            out["suggestions_enabled"] = bool(val)
        elif k == "review_models" and isinstance(val, list):
            clean = [m for m in val if m in valid_review_ids]
            if clean:
                out["review_models"] = list(dict.fromkeys(clean))
        elif k == "theme" and isinstance(val, dict):
            preset = str(val.get("preset") or "midnight")[:30]
            raw_colors = val.get("colors") if isinstance(val.get("colors"), dict) else {}
            colors = {
                str(ck): str(cv)
                for ck, cv in raw_colors.items()
                if re.fullmatch(r"--[a-z0-9-]+", str(ck)) and re.fullmatch(r"#[0-9a-fA-F]{6}", str(cv))
            }
            out["theme"] = {"preset": preset, "colors": colors}
    return out


def save_settings(patch: dict) -> dict:
    cur = get_settings(include_secrets=True)
    to_save: dict[str, object] = {}
    if "byom_models" in patch and isinstance(patch["byom_models"], list):
        cleaned_byom = _clean_byom_list(patch["byom_models"], existing_list=cur["byom_models"], strict_env=True)
        cur["byom_models"] = cleaned_byom
        to_save["byom_models"] = cleaned_byom
    valid_review_ids = set(state.VALID_REVIEW_MODELS) | {m["id"] for m in cur["byom_models"] if m.get("enabled", True)}
    if "review_auto" in patch:
        cur["review_auto"] = bool(patch["review_auto"])
        to_save["review_auto"] = cur["review_auto"]
    if "permission_mode" in patch and patch["permission_mode"] in state.VALID_PERMISSION_MODES:
        cur["permission_mode"] = str(patch["permission_mode"])
        to_save["permission_mode"] = cur["permission_mode"]
    if "verbosity" in patch and patch["verbosity"] in state.VALID_VERBOSITY_MODES:
        cur["verbosity"] = str(patch["verbosity"])
        to_save["verbosity"] = cur["verbosity"]
    if "suggestions_enabled" in patch:
        cur["suggestions_enabled"] = bool(patch["suggestions_enabled"])
        to_save["suggestions_enabled"] = cur["suggestions_enabled"]
    if "review_models" in patch and isinstance(patch["review_models"], list):
        clean = list(dict.fromkeys(m for m in patch["review_models"] if m in valid_review_ids))
        if clean:
            cur["review_models"] = clean
            to_save["review_models"] = clean
    if "theme" in patch and isinstance(patch["theme"], dict):
        preset = str(patch["theme"].get("preset") or "midnight")[:30]
        raw_colors = patch["theme"].get("colors") if isinstance(patch["theme"].get("colors"), dict) else {}
        colors = {
            str(ck): str(cv)
            for ck, cv in raw_colors.items()
            if re.fullmatch(r"--[a-z0-9-]+", str(ck)) and re.fullmatch(r"#[0-9a-fA-F]{6}", str(cv))
        }
        cur["theme"] = {"preset": preset, "colors": colors}
        to_save["theme"] = cur["theme"]
    if to_save:
        with get_db() as conn:
            conn.executemany(
                "INSERT INTO app_settings(key, value_json) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                [(k, json.dumps(v, ensure_ascii=False)) for k, v in to_save.items()],
            )
    return get_settings(include_secrets=False)


def _public_config() -> dict:
    return {
        "app_name": state.CONFIG.get("app_name") or "Krang",
        "obsidian_vault": state.OBSIDIAN_VAULT,
        "snippets_dir": state.SNIPPETS_DIR_NAME,
        "playbooks_dir": state.PLAYBOOKS_DIR_NAME,
        "workspace_name": state.VAULT_DIR.name,
        "workspace": str(state.CONFIG.get("workspace") or state._display_path(state.VAULT_DIR)),
        "workspace_abs": str(state.VAULT_DIR),
        "port": state.PORT,
        "auth_enabled": bool(state.API_TOKEN),
        "needs_onboarding": not state.CONFIG_PATH.is_file(),
        "command_words": state.COMMAND_WORDS,
    }


def save_config_patch(patch: dict) -> dict:
    """Validates and saves safe settings (workspace, snippets_dir, obsidian_vault) in config.json."""
    if not isinstance(patch, dict):
        raise ValueError("Invalid payload")
    if state.CONFIG_PATH.is_file():
        try:
            disk_cfg = json.loads(state.CONFIG_PATH.read_text(encoding="utf-8"))
            if not isinstance(disk_cfg, dict):
                disk_cfg = dict(state.CONFIG)
        except Exception:
            disk_cfg = dict(state.CONFIG)
    else:
        disk_cfg = dict(state.CONFIG)

    if "workspace" in patch:
        raw_ws = str(patch.get("workspace") or "").strip()
        resolved = state.validate_workspace_path(raw_ws)
        disk_cfg["workspace"] = raw_ws
        state.CONFIG["workspace"] = raw_ws
        state.VAULT_DIR = resolved

    if "snippets_dir" in patch:
        raw_sn = str(patch.get("snippets_dir") or "").strip().strip("/").replace("\\", "/")
        if ".." in Path(raw_sn).parts or raw_sn.startswith("/"):
            raise ValueError("Invalid snippets folder")
        disk_cfg["snippets_dir"] = raw_sn
        state.CONFIG["snippets_dir"] = raw_sn
        state.SNIPPETS_DIR_NAME = raw_sn

    state.SNIPPETS_DIR = (state.VAULT_DIR / state.SNIPPETS_DIR_NAME) if state.SNIPPETS_DIR_NAME else None

    if "playbooks_dir" in patch:
        raw_pb = str(patch.get("playbooks_dir") or "").strip().strip("/").replace("\\", "/")
        if ".." in Path(raw_pb).parts or raw_pb.startswith("/"):
            raise ValueError("Invalid playbooks folder")
        disk_cfg["playbooks_dir"] = raw_pb
        state.CONFIG["playbooks_dir"] = raw_pb
        state.PLAYBOOKS_DIR_NAME = raw_pb

    state.PLAYBOOKS_DIR = (state.VAULT_DIR / state.PLAYBOOKS_DIR_NAME) if state.PLAYBOOKS_DIR_NAME else None

    if "obsidian_vault" in patch:
        raw_obs = str(patch.get("obsidian_vault") or "").strip()[:120]
        disk_cfg["obsidian_vault"] = raw_obs
        state.CONFIG["obsidian_vault"] = raw_obs
        state.OBSIDIAN_VAULT = raw_obs

    if "default_permission_mode" in patch:
        pm = str(patch.get("default_permission_mode") or "").strip()
        if pm not in state.VALID_PERMISSION_MODES:
            raise ValueError(f"Invalid permission mode: {pm}")
        disk_cfg["default_permission_mode"] = pm
        state.CONFIG["default_permission_mode"] = pm
        state.DEFAULT_SETTINGS["permission_mode"] = pm
        save_settings({"permission_mode": pm})

    state.write_config_file(disk_cfg)

    state._INTEGRATIONS_CACHE["at"] = 0.0
    return _public_config()


def get_topics() -> list[dict]:
    """Bouwt topics op uit config.json en (in auto-modus) top-level submappen van de workspace."""
    pinned = [
        {"id": str(t["id"]).strip(), "label": str(t.get("label") or t["id"]).strip()}
        for t in (state.CONFIG.get("topics") or [])
        if isinstance(t, dict) and t.get("id")
    ]
    if str(state.CONFIG.get("topics_mode") or "auto").lower() == "manual" and pinned:
        out = list(pinned)
        if not any(t["id"] in ("los", "general") for t in out):
            out.append({"id": "general", "label": "General"})
        return out

    excludes = {str(x).lower() for x in (state.CONFIG.get("topics_exclude") or [])}
    excludes |= {d.lower() for d in state.SKIP_DIRS}
    if state.SNIPPETS_DIR_NAME:
        excludes.add(state.SNIPPETS_DIR_NAME.lower())
    if state.PLAYBOOKS_DIR_NAME:
        excludes.add(state.PLAYBOOKS_DIR_NAME.lower())

    out: list[dict] = list(pinned)
    seen = {t["id"].lower() for t in out}
    try:
        for child in sorted(state.VAULT_DIR.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir():
                continue
            name = child.name
            if name.startswith((".", "!")) or name.lower() in excludes or name.lower() in seen:
                continue
            # Alleen mappen met minstens één .md-bestand of een README/CLAUDE.md
            has_content = (child / "CLAUDE.md").is_file() or (child / "README.md").is_file() or any(
                f.suffix.lower() in (".md", ".txt", ".py", ".ts", ".js") for f in list(child.iterdir())[:25]
            )
            if not has_content:
                continue
            label = name.replace("-", " ").replace("_", " ").strip().title()
            out.append({"id": name, "label": label})
            seen.add(name.lower())
            if len(out) >= 14:
                break
    except OSError:
        pass

    if "general" not in seen and "los" not in seen:
        out.append({"id": "general", "label": "General"})
    return out


def cli_env() -> dict[str, str]:
    env = os.environ.copy()
    # De Krang-token hoort niet bij de agents: wie hem heeft, kan Krang zelf aansturen.
    env.pop("KRANG_TOKEN", None)
    env.pop("BRAINUI_TOKEN", None)
    extra = [
        str(Path.home() / ".local/bin"),
        str(Path.home() / ".npm-global/bin"),
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    cur = env.get("PATH", "")
    env["PATH"] = ":".join(extra + ([cur] if cur else []))
    env["TERM"] = "dumb"
    return env


# --- Engine-overdracht: elk lab kan een gesprek van een ander overnemen ----------------
HANDOFF_MAX_MESSAGES = 12
HANDOFF_RECENT_COUNT = 4
HANDOFF_RECENT_CHARS = 2200
HANDOFF_OLDER_CHARS = 900


def conv_sessions(conv: dict) -> dict:
    """Per engine: {"sid": sessie-ID, "seen": laatste bericht-ID dat deze engine kent, "model": modelkeuze}."""
    try:
        data = json.loads(conv.get("sessions_json") or "{}")
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    eng = conv.get("engine") or ""
    # Oude gesprekken (van vóór de overdracht): de huidige engine is per definitie bij
    if eng and eng not in data and conv.get("engine_session_id"):
        data[eng] = {"sid": conv["engine_session_id"], "seen": None, "model": conv.get("model") or ""}
    return data


def record_engine_turn(conn, conv: dict, new_sid: str, assistant_id: int) -> None:
    """Na een geslaagde beurt: sessie-ID bewaren en vastleggen dat deze engine alles t/m assistant_id kent."""
    sessions = conv_sessions(conv)
    eng = conv["engine"]
    sessions[eng] = {"sid": new_sid or "", "seen": assistant_id, "model": conv.get("model") or ""}
    sessions["_last"] = eng
    conn.execute(
        "UPDATE conversations SET sessions_json=? WHERE id=?",
        (json.dumps(sessions), conv["id"]),
    )


def switch_conv_engine(conn, cid: str, new_engine: str) -> None:
    """Switches the conversation engine while keeping each engine's session and model intact."""
    row = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
    if not row:
        raise ValueError("Conversation not found")
    conv = dict(row)
    if conv["engine"] == new_engine:
        return
    sessions = conv_sessions(conv)
    cur = sessions.get(conv["engine"]) or {}
    cur["sid"] = conv.get("engine_session_id") or cur.get("sid") or ""
    cur["model"] = conv.get("model") or ""
    if cur.get("seen") is None:
        # Oud gesprek: de vertrekkende engine kende alles tot nu toe
        last = conn.execute("SELECT MAX(id) FROM messages WHERE conv_id=?", (cid,)).fetchone()[0]
        cur["seen"] = int(last or 0)
    sessions[conv["engine"]] = cur
    sessions["_last"] = conv["engine"]
    target = sessions.get(new_engine) or {}
    conn.execute(
        "UPDATE conversations SET engine=?, engine_session_id=?, model=?, sessions_json=? WHERE id=?",
        (new_engine, target.get("sid") or "", target.get("model") or "", json.dumps(sessions), cid),
    )


def build_handoff_block(conv: dict) -> str:
    """Overdrachtsblok met de berichten die de huidige engine nog niet kent (max. de laatste 20).
    Leeg als de engine al bij is."""
    if (conv.get("engine") or "").startswith("byom-"):
        return ""  # BYOM bouwt zijn context elke beurt al uit de database
    sessions = conv_sessions(conv)
    entry = sessions.get(conv["engine"])
    if entry and entry.get("seen") is None:
        return ""  # oud gesprek zonder overdrachtshistorie: engine is bij
    seen = int(entry.get("seen") or 0) if entry else 0
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, role, content, changed_files_json FROM messages "
            "WHERE conv_id=? AND id>? AND role IN ('user','assistant') ORDER BY id ASC",
            (conv["id"], seen),
        ).fetchall()
    rows = list(rows)
    # Het laatste user-bericht is de vraag van nu; die gaat los mee
    if rows and rows[-1]["role"] == "user":
        rows = rows[:-1]
    if not rows:
        return ""
    skipped = max(0, len(rows) - HANDOFF_MAX_MESSAGES)
    rows = rows[-HANDOFF_MAX_MESSAGES:]
    prev = sessions.get("_last") or "another AI"
    prev_label = state.REVIEWER_LABEL.get(prev, prev) if isinstance(prev, str) else "another AI"
    lines = [
        f"[Krang handoff: this conversation previously ran (in part) via {prev_label}. "
        f"Below are the messages you have not seen yet"
        + (f" (last {len(rows)}; {skipped} older omitted)" if skipped else "")
        + ". Continue the conversation seamlessly. Tool outputs from the previous AI are not included: "
        "re-read files yourself if needed.]",
        "",
    ]
    total_rows = len(rows)
    for idx, r in enumerate(rows):
        who = "USER" if r["role"] == "user" else "ASSISTANT"
        body = (r["content"] or "").strip()
        if "<<<TERMINAL-LOG" in body and len(body) > 700:
            body = body[:350] + "\n[…terminal log truncated in handoff…]\n" + body[-250:]
        char_limit = HANDOFF_RECENT_CHARS if idx >= total_rows - HANDOFF_RECENT_COUNT else HANDOFF_OLDER_CHARS
        if len(body) > char_limit:
            body = body[:char_limit] + " […truncated]"
        lines.append(f"--- {who} ---\n{body}")
        if r["role"] == "assistant":
            try:
                files = json.loads(r["changed_files_json"] or "[]")
            except Exception:
                files = []
            paths = [f.get("path") if isinstance(f, dict) else str(f) for f in files]
            paths = [x for x in paths if x]
            if paths:
                lines.append("(changed files: " + ", ".join(paths[:10]) + ")")
    lines.append("--- END HANDOFF; new prompt below ---")
    return "\n".join(lines) + "\n\n"
