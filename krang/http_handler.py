"""HTTP request handler (KrangHandler) and server bootstrap (main)."""
import base64
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import queue
import re
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

from . import db, models, playbooks, prompts, review, state, vault, worker

DEFAULT_SHARE_ENGINES = ["claude", "codex", "local", "gemini"]


def _engine_at_limit(engine: str) -> bool:
    """True when Krang's last known usage for this engine has a window at (nearly) 100%."""
    with state._LIMITS_LOCK:
        entry = dict(state._LIMITS.get(engine) or {})
    for w in entry.get("windows") or []:
        try:
            if float(w.get("used_pct") or 0) >= 99:
                rst = int(w.get("resets_at") or 0)
                if rst > 10**12:  # milliseconds
                    rst //= 1000
                if not rst or rst > time.time():
                    return True
        except (TypeError, ValueError):
            continue
    return False


def pick_share_engine(valid_engines: set, all_engines: list[dict]) -> str:
    """Engine for phone shares: config `share_engines` order (default claude, codex, local, gemini),
    skipping engines that are unavailable or at their usage limit."""
    order = state.CONFIG.get("share_engines")
    order = [str(e) for e in order] if isinstance(order, list) and order else DEFAULT_SHARE_ENGINES
    candidates = [e for e in order if e in valid_engines] + [e["id"] for e in all_engines if e["id"] not in order]
    try:
        models.get_limits()  # fresh Codex/Gemini usage before deciding (Claude reports live during turns)
    except Exception:
        pass
    for eng in candidates:
        if not _engine_at_limit(eng):
            return eng
    return candidates[0] if candidates else "claude"


class KrangHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        try:
            self.connection.settimeout(60)
        except OSError:
            pass

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[krang] {self.address_string()} - {fmt % args}\n")

    def _cookie_header(self, token: str) -> str:
        cookie = f"krang_token={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"
        if (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https":
            cookie += "; Secure"
        return cookie

    def _send_security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")

    def _check_host_header(self) -> bool:
        if not state.is_allowed_host(self.headers.get("Host") or ""):
            self._send_json({"error": "Invalid Host header"}, 421)
            return False
        return True

    def _has_valid_token(self, qs: dict | None = None) -> bool:
        if not state.API_TOKEN:
            return True
        auth = (self.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            if hmac.compare_digest(auth[7:].strip(), state.API_TOKEN):
                return True
        hdr = (self.headers.get("X-Krang-Token") or "").strip()
        if hdr and hmac.compare_digest(hdr, state.API_TOKEN):
            return True
        if qs and "token" in qs:
            qt = (qs.get("token") or [""])[0].strip()
            if qt and hmac.compare_digest(qt, state.API_TOKEN):
                return True
        raw_cookie = self.headers.get("Cookie") or ""
        if raw_cookie:
            try:
                c = SimpleCookie()
                c.load(raw_cookie)
                morsel = c.get("krang_token")
                if morsel and hmac.compare_digest(morsel.value, state.API_TOKEN):
                    return True
            except Exception:
                pass
        return False

    def _check_request_security(self, mutate: bool = False, qs: dict | None = None, skip_token: bool = False) -> bool:
        if not self._check_host_header():
            return False
        token_ok = self._has_valid_token(qs)
        if not skip_token and state.API_TOKEN and not token_ok:
            self._send_json({"error": "Unauthorized"}, 401)
            return False
        if mutate:
            origin = (self.headers.get("Origin") or "").strip()
            host = (self.headers.get("Host") or "").strip()
            if origin and not state._same_origin_host(origin, host):
                self._send_json({"error": "Cross-origin request blocked"}, 403)
                return False
            sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sfs == "cross-site" and not (state.API_TOKEN and token_ok):
                self._send_json({"error": "Cross-site request blocked"}, 403)
                return False
        return True

    def _send_json(self, obj, status=200, extra_headers: list[tuple[str, str]] | None = None):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if status >= 400:
            self.close_connection = True
            self.send_header("Connection", "close")
        self._send_security_headers()
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(
        self,
        path: Path,
        cache: str = "no-store, no-cache, must-revalidate",
        extra_headers: list[tuple[str, str]] | None = None,
        sandbox_active: bool = False,
        force_download: bool = False,
    ):
        if not path.is_file():
            self.send_error(404)
            return
        ctype, _ = mimetypes.guess_type(str(path))
        if path.suffix.lower() == ".svg":
            ctype = "image/svg+xml"
        elif path.suffix.lower() == ".json":
            ctype = "application/manifest+json"
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        if "no-store" in cache:
            self.send_header("Pragma", "no-cache")
        self._send_security_headers()
        if sandbox_active:
            self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        if force_download:
            self.send_header("Content-Disposition", f'attachment; filename="{vault.safe_filename(path.name)}"')
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > state.MAX_UPLOAD_BYTES * 2:
            raise ValueError("Invalid body size")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    _GET_EXACT = {
        "/api/status": "_get_status",
        "/api/integrations": "_get_integrations",
        "/api/settings": "_get_settings",
        "/api/limits": "_get_limits",
        "/api/quota": "_get_quota",
        "/api/events": "_get_events",
        "/api/sync": "_get_sync",
        "/api/snippets": "_get_snippets",
        "/api/playbooks": "_get_playbooks",
        "/api/vault/file": "_get_vault_file",
        "/api/vault/diff": "_get_vault_diff",
        "/api/vault/tree": "_get_vault_tree",
        "/api/vault/raw": "_get_vault_raw",
        "/api/vault/resolve": "_get_vault_resolve",
        "/api/vault/search": "_get_vault_search",
        "/api/suggestions": "_get_suggestions",
        "/api/autocomplete": "_get_autocomplete",
        "/api/conversations": "_get_conversations",
    }
    _GET_PATTERNS = [
        (re.compile(r"/api/conversations/([a-f0-9-]+)/export"), "_get_conv_export"),
        (re.compile(r"/api/conversations/([a-f0-9-]+)"), "_get_conv_detail"),
    ]

    def do_GET(self):
        if not self._check_host_header():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            extra = []
            if state.API_TOKEN and "token" in qs and self._has_valid_token(qs):
                extra.append(("Set-Cookie", self._cookie_header(state.API_TOKEN)))
            return self._send_file(state.STATIC_DIR / "index.html", extra_headers=extra)
        if path == "/manifest.json":
            return self._send_file(state.STATIC_DIR / "manifest.json")
        if path == "/favicon.ico":
            return self._send_file(state.STATIC_DIR / "favicon-32.png", cache="public, max-age=86400")
        if path.startswith("/static/"):
            raw_rel = urllib.parse.unquote(path[len("/static/"):]).lstrip("/")
            if not raw_rel or ".." in Path(raw_rel).parts:
                return self.send_error(404)
            static_root = state.STATIC_DIR.resolve()
            try:
                target = (static_root / raw_rel).resolve()
                if not target.is_relative_to(static_root) or not target.is_file():
                    return self.send_error(404)
            except (ValueError, OSError):
                return self.send_error(404)
            is_img = target.suffix.lower() in state.IMAGE_SUFFIXES
            cache = "public, max-age=86400" if is_img else "no-store, no-cache, must-revalidate"
            return self._send_file(target, cache=cache)
        if path.startswith("/api/") or path.startswith("/uploads/"):
            if not self._check_request_security(mutate=False, qs=qs):
                return
        if path.startswith("/uploads/"):
            rel = Path(urllib.parse.unquote(path[len("/uploads/"):])).name
            target = state.UPLOADS_DIR / rel
            force_dl = target.suffix.lower() not in state.INLINE_UPLOAD_SUFFIXES
            return self._send_file(target, cache="private, max-age=3600", sandbox_active=True, force_download=force_dl)

        handler = self._GET_EXACT.get(path)
        if handler is not None:
            return getattr(self, handler)(path, qs)
        for rx, handler in self._GET_PATTERNS:
            m = rx.fullmatch(path)
            if m:
                return getattr(self, handler)(path, qs, m)
        self.send_error(404)

    def _get_status(self, path: str, qs: dict):
        return self._send_json({
            "ok": True,
            "ui_version": vault.ui_version(),
            "config": db._public_config(),
            "settings": db.get_settings(),
            "vault": vault.vault_status(),
            "topics": db.get_topics(),
            "models": models.get_engine_models_map(),
            "snippets": vault.list_snippets(),
            "playbooks": playbooks.list_playbooks(),
            "engines": db.get_all_engines(),
            "integrations": models.get_integrations(),
        })

    def _get_integrations(self, path: str, qs: dict):
        force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
        return self._send_json({
            "integrations": models.get_integrations(force=force),
            "engines": db.get_all_engines(),
            "topics": db.get_topics(),
            "config": db._public_config(),
        })

    def _get_settings(self, path: str, qs: dict):
        return self._send_json({"settings": db.get_settings()})

    def _get_limits(self, path: str, qs: dict):
        force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
        return self._send_json(models.get_limits(force=force))

    def _get_quota(self, path: str, qs: dict):
        force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
        return self._send_json(models.get_quota_summary(force=force))

    def _get_events(self, path: str, qs: dict):
        self._start_sse(connection="keep-alive")
        q: queue.Queue = queue.Queue(maxsize=256)
        with state.EVENT_SUB_LOCK:
            state.EVENT_SUBSCRIBERS.add(q)
        try:
            with state.ACTIVE_LOCK:
                running_cids = sorted(state.ACTIVE_BG_RUNS.keys())
            hello = json.dumps({"running_cids": running_cids, "ui_version": vault.ui_version()}, ensure_ascii=False)
            self.wfile.write(f"event: hello\ndata: {hello}\n\n".encode("utf-8"))
            self.wfile.flush()
            while True:
                try:
                    chunk = q.get(timeout=25)
                    self.wfile.write(chunk)
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with state.EVENT_SUB_LOCK:
                state.EVENT_SUBSCRIBERS.discard(q)

    def _get_sync(self, path: str, qs: dict):
        with db.get_db() as conn:
            crow = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(MAX(updated_at), 0) AS max_upd FROM conversations"
            ).fetchone()
            mrow = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_mid FROM messages").fetchone()
        with state.ACTIVE_LOCK:
            running_cids = sorted(state.ACTIVE_BG_RUNS.keys())
        return self._send_json({
            "conv_count": crow["cnt"] if crow else 0,
            "max_updated": crow["max_upd"] if crow else 0,
            "max_msg_id": mrow["max_mid"] if mrow else 0,
            "running_cids": running_cids,
        })

    def _get_snippets(self, path: str, qs: dict):
        return self._send_json({"files": vault.list_snippets()})

    def _get_playbooks(self, path: str, qs: dict):
        return self._send_json({"playbooks": playbooks.list_playbooks()})

    def _get_vault_file(self, path: str, qs: dict):
        rel = (qs.get("path") or [""])[0]
        try:
            return self._send_json(vault.read_vault_file_dict(rel))
        except FileNotFoundError:
            return self._send_json({"error": "File not found"}, 404)
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 400)

    def _get_vault_diff(self, path: str, qs: dict):
        rel = (qs.get("path") or [""])[0]
        try:
            return self._send_json(vault.get_vault_file_diff(rel))
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 400)

    def _get_vault_tree(self, path: str, qs: dict):
        tree, total, truncated = vault.build_vault_tree()
        return self._send_json({"workspace": state.VAULT_DIR.name, "tree": tree, "total": total, "truncated": truncated})

    def _get_vault_raw(self, path: str, qs: dict):
        # Only serve workspace images (for ![[...]] embeds in the artifact pane)
        rel = (qs.get("path") or [""])[0]
        try:
            target = vault.safe_vault_path(rel)
            if not target.is_file():
                found = vault.resolve_wikilink(rel)
                if not found:
                    import os
                    name = Path(rel).name
                    for root, dirs, files in os.walk(state.VAULT_DIR):
                        dirs[:] = [d for d in dirs if d not in state.SKIP_DIRS]
                        if name in files:
                            found = str((Path(root) / name).relative_to(state.VAULT_DIR))
                            break
                if not found:
                    return self._send_json({"error": "Not found"}, 404)
                target = vault.safe_vault_path(found)
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 400)
        if target.suffix.lower() not in state.IMAGE_SUFFIXES:
            return self._send_json({"error": "Images only"}, 400)
        return self._send_file(target, cache="private, max-age=60", sandbox_active=True)

    def _get_vault_resolve(self, path: str, qs: dict):
        name = (qs.get("name") or [""])[0]
        rel = vault.resolve_wikilink(name)
        if not rel:
            return self._send_json({"error": "Not found"}, 404)
        return self._send_json(vault.read_vault_file_dict(rel))

    def _get_vault_search(self, path: str, qs: dict):
        q = (qs.get("q") or [""])[0]
        return self._send_json({"files": vault.search_vault(q)})

    def _get_suggestions(self, path: str, qs: dict):
        cid = (qs.get("conv_id") or [""])[0]
        topic = (qs.get("topic") or ["los"])[0]
        if cid:
            with db.get_db() as conn:
                crow = conn.execute("SELECT topic FROM conversations WHERE id=?", (cid,)).fetchone()
                if crow:
                    topic = crow["topic"] or topic
        return self._send_json({"suggestions": prompts.build_suggestions(topic, conv_id=cid)})

    def _get_autocomplete(self, path: str, qs: dict):
        q = (qs.get("q") or [""])[0]
        topic = (qs.get("topic") or ["los"])[0]
        return self._send_json({"matches": prompts.autocomplete_prompts(q, topic)})

    def _get_conversations(self, path: str, qs: dict):
        with db.get_db() as conn:
            rows = conn.execute(
                """
                SELECT id, title, title_locked, engine, topic, pinned, archived, model, active_artifact, created_at, updated_at
                FROM conversations
                ORDER BY archived ASC, pinned DESC, updated_at DESC
                LIMIT 250
                """
            ).fetchall()
        return self._send_json({"conversations": [dict(r) for r in rows]})

    def _get_conv_export(self, path: str, qs: dict, m):
        try:
            fname, md_text = vault.export_conversation_markdown(m.group(1))
        except FileNotFoundError:
            return self._send_json({"error": "Conversation not found"}, 404)
        raw = md_text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(raw)

    def _get_conv_detail(self, path: str, qs: dict, m):
        cid = m.group(1)
        with db.get_db() as conn:
            conv = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
            if not conv:
                return self._send_json({"error": "Not found"}, 404)
            msgs = conn.execute(
                """
                SELECT id, role, content, attachments_json, tools_json, changed_files_json, review_json,
                       snapshot_json, created_at
                FROM messages WHERE conv_id=? ORDER BY id ASC
                """,
                (cid,),
            ).fetchall()
        msg_snips_list: list[list[str]] = []
        all_snips: list[str] = []
        for r in msgs:
            snips = vault.extract_copy_snippets(r["content"] or "", detect_commands=False) if r["role"] == "assistant" else []
            msg_snips_list.append(snips)
            all_snips.extend(snips)
        all_reviews = vault.lookup_snippet_reviews(all_snips) if all_snips else {}
        out_msgs = []
        for r, msg_snips in zip(msgs, msg_snips_list):
            s_revs = {}
            for s in msg_snips:
                h = vault.snippet_hash(s)
                if h in all_reviews:
                    s_revs[h] = all_reviews[h]
            out_msgs.append({
                "id": r["id"],
                "role": r["role"],
                "content": r["content"],
                "attachments": json.loads(r["attachments_json"] or "[]"),
                "tools": json.loads(r["tools_json"] or "[]"),
                "changed_files": json.loads(r["changed_files_json"] or "[]"),
                "can_undo": bool(r["snapshot_json"]),
                "review": json.loads(r["review_json"]) if r["review_json"] else None,
                "snippet_reviews": s_revs,
                "created_at": r["created_at"],
            })
        with state.ACTIVE_LOCK:
            bg_raw = state.ACTIVE_BG_RUNS.get(cid)
            bg_snap = {
                "running": True,
                "text": bg_raw["text"],
                "tools": list(bg_raw["tools"]),
                "activities": list(bg_raw.get("activities") or []),
                "started_at": bg_raw["started_at"],
            } if bg_raw else None
            q_snap = list(state.CONV_QUEUES.get(cid) or [])
        return self._send_json({"conversation": dict(conv), "messages": out_msgs, "bg_run": bg_snap, "queue": q_snap})

    def do_PUT(self):
        if not self._check_request_security(mutate=True):
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/settings":
            try:
                body = self._read_json_body()
                saved_s = db.save_settings(body)
                state.broadcast_event("settings", {})
                return self._send_json({"settings": saved_s})
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 400)
        if parsed.path == "/api/config":
            try:
                body = self._read_json_body()
                saved_cfg = db.save_config_patch(body)
                state.broadcast_event("settings", {})
                state.broadcast_event("vault_updated", {"path": ""})
                return self._send_json({
                    "ok": True,
                    "config": saved_cfg,
                    "integrations": models.get_integrations(force=True),
                    "topics": db.get_topics(),
                    "snippets": vault.list_snippets(),
                    "playbooks": playbooks.list_playbooks(),
                })
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 400)
        if parsed.path == "/api/vault/file":
            try:
                body = self._read_json_body()
                rel = body.get("path") or ""
                content = body.get("content")
                if content is None:
                    return self._send_json({"error": "No content"}, 400)
                target = vault.safe_vault_path(rel)
                if not target.is_file():
                    return self._send_json({"error": "File does not exist"}, 404)
                if target.suffix.lower() in state.IMAGE_SUFFIXES:
                    return self._send_json({"error": "Cannot edit images here"}, 400)
                target.write_text(content, encoding="utf-8")
                return self._send_json(vault.read_vault_file_dict(rel))
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 400)
        self.send_error(404)

    _POST_EXACT = {
        "/api/auth/login": "_post_auth_login",
        "/api/vault/revert": "_post_vault_revert",
        "/api/vault/toggle-checkbox": "_post_vault_toggle_checkbox",
        "/api/conversations": "_post_create_conversation",
        "/api/upload": "_post_upload",
        "/api/share": "_post_share",
        "/api/vault/review": "_post_vault_review",
    }
    _POST_PATTERNS = [
        (re.compile(r"/api/conversations/([a-f0-9-]+)/stop"), "_post_conv_stop"),
        (re.compile(r"/api/messages/(\d+)/review"), "_post_message_review"),
        (re.compile(r"/api/conversations/([a-f0-9-]+)/retract"), "_post_conv_retract"),
        (re.compile(r"/api/messages/(\d+)/undo"), "_post_message_undo"),
        (re.compile(r"/api/conversations/([a-f0-9-]+)/autotitle"), "_post_conv_autotitle"),
        (re.compile(r"/api/conversations/([a-f0-9-]+)/queue"), "_post_conv_queue"),
        (re.compile(r"/api/conversations/([a-f0-9-]+)/chat"), "_post_conv_chat"),
    ]

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        path = parsed.path
        if not self._check_request_security(mutate=True, qs=qs, skip_token=(path == "/api/auth/login")):
            return

        handler = self._POST_EXACT.get(path)
        if handler is not None:
            return getattr(self, handler)(path, qs)
        for rx, handler in self._POST_PATTERNS:
            m = rx.fullmatch(path)
            if m:
                return getattr(self, handler)(path, qs, m)
        self.send_error(404)

    def _post_auth_login(self, path: str, qs: dict, m=None):
        if not state.API_TOKEN:
            return self._send_json({"ok": True})
        try:
            body = self._read_json_body()
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 400)
        tok = str(body.get("token") or "").strip()
        if not tok or not hmac.compare_digest(tok, state.API_TOKEN):
            return self._send_json({"error": "Invalid access token"}, 401)
        return self._send_json(
            {"ok": True},
            200,
            extra_headers=[("Set-Cookie", self._cookie_header(state.API_TOKEN))],
        )

    def _post_vault_revert(self, path: str, qs: dict, m=None):
        try:
            body = self._read_json_body()
            return self._send_json(vault.revert_vault_file(body.get("path") or ""))
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 400)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 500)

    def _post_vault_toggle_checkbox(self, path: str, qs: dict, m=None):
        try:
            body = self._read_json_body()
            res = vault.toggle_checkbox_in_file(
                body.get("path") or "",
                int(body.get("index", -1)),
                bool(body.get("checked")),
            )
            return self._send_json(res)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 400)

    def _post_create_conversation(self, path: str, qs: dict, m=None):
        try:
            body = self._read_json_body()
        except Exception:
            body = {}
        engine = body.get("engine", "claude")
        valid_engines = {e["id"] for e in db.get_all_engines() if e.get("available")}
        if engine not in valid_engines:
            return self._send_json({"error": "Invalid or unavailable engine"}, 400)
        topics_now = db.get_topics()
        valid_topics = {t["id"] for t in topics_now}
        default_topic = "los" if "los" in valid_topics else (topics_now[-1]["id"] if topics_now else "general")
        topic = body.get("topic", default_topic)
        if topic not in valid_topics:
            topic = default_topic
        model = (body.get("model") or "").strip()[:60]
        now = int(time.time())
        cid = str(uuid.uuid4())
        title = (body.get("title") or "New chat").strip()[:80]
        with db.get_db() as conn:
            conn.execute(
                """
                INSERT INTO conversations(id, title, engine, engine_session_id, topic, pinned, model, active_artifact, created_at, updated_at)
                VALUES(?,?,?,?,?,0,?,?,?,?)
                """,
                (cid, title, engine, "", topic, model, "", now, now),
            )
        state.broadcast_event("conversations", {"conv_id": cid})
        return self._send_json({
            "conversation": {
                "id": cid, "title": title, "title_locked": 0, "engine": engine, "topic": topic,
                "pinned": 0, "archived": 0, "model": model, "active_artifact": "",
                "created_at": now, "updated_at": now,
            }
        }, 201)

    def _post_upload(self, path: str, qs: dict, m=None):
        try:
            body = self._read_json_body()
            raw_name = body.get("name") or "screenshot.png"
            b64 = body.get("data") or ""
            if "," in b64:
                b64 = b64.split(",", 1)[1]
            blob = base64.b64decode(b64)
            return self._send_json(vault._save_upload_bytes(raw_name, blob), 201)
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 413)
        except Exception as exc:
            return self._send_json({"error": f"Upload failed: {exc}"}, 400)

    def _post_share(self, path: str, qs: dict, m=None):
        try:
            qget = lambda k, default="": (qs.get(k) or [default])[0]
            length = int(self.headers.get("Content-Length", "0"))
            if length > state.MAX_UPLOAD_BYTES + 2 * 1024 * 1024:
                return self._send_json({"error": "Payload too large (max 25 MB)"}, 413)
            raw_body = self.rfile.read(length) if length > 0 else b""
            ctype = self.headers.get("Content-Type") or ""
            ctype_main = ctype.split(";", 1)[0].strip().lower()

            fields: dict[str, str] = {}
            attachments: list[dict] = []

            if ctype_main == "multipart/form-data":
                fields, raw_files = vault._parse_multipart_form(ctype, raw_body)
                for fname, blob, part_ct in raw_files:
                    attachments.append(vault._save_upload_bytes(fname, blob, part_ct))
            elif ctype_main == "application/json":
                data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                for k in ("text", "prompt", "message", "url", "engine", "topic", "title", "conv_id", "auto_send", "wait"):
                    if k in data and data[k] is not None:
                        fields[k] = str(data[k])
                if data.get("data") or data.get("content_base64"):
                    b64 = str(data.get("data") or data.get("content_base64") or "")
                    if "," in b64:
                        b64 = b64.split(",", 1)[1]
                    blob = base64.b64decode(b64)
                    attachments.append(vault._save_upload_bytes(data.get("filename") or data.get("name") or "share", blob))
                for item in (data.get("files") or []):
                    if isinstance(item, dict) and (item.get("data") or item.get("content_base64")):
                        b64 = str(item.get("data") or item.get("content_base64") or "")
                        if "," in b64:
                            b64 = b64.split(",", 1)[1]
                        attachments.append(vault._save_upload_bytes(item.get("name") or item.get("filename") or "share", base64.b64decode(b64)))
            elif ctype_main == "application/x-www-form-urlencoded":
                form = urllib.parse.parse_qs(raw_body.decode("utf-8", errors="replace"))
                for k, vals in form.items():
                    if vals:
                        fields[k] = vals[0]
            elif ctype_main.startswith("text/"):
                fields["text"] = raw_body.decode("utf-8", errors="replace").strip()
            elif raw_body:
                # Raw image/PDF upload (e.g. Apple Shortcut "Request Body: File")
                raw_name = qget("filename") or self.headers.get("X-Filename") or "iphone-share"
                attachments.append(vault._save_upload_bytes(raw_name, raw_body, ctype_main))

            text = (fields.get("text") or fields.get("prompt") or fields.get("message") or qget("text") or qget("prompt") or "").strip()
            shared_url = (fields.get("url") or qget("url") or "").strip()
            if shared_url and shared_url not in text:
                text = f"{text}\n{shared_url}".strip() if text else shared_url
            if not text and not attachments:
                return self._send_json({"error": "No text or attachment received"}, 400)
            orig_text = text
            share_prompt = str(state.CONFIG.get("share_prompt") or "").strip()
            if share_prompt:
                # Configured standing instruction (e.g. "file this in the workspace"); shared text/URL follows it.
                text = f"{share_prompt}\n\n{text}".strip()
            elif not text and attachments:
                text = "Inspect this attachment from mobile and briefly explain what you see and logical next steps."

            all_engines = [e for e in db.get_all_engines() if e.get("available")]
            valid_engines = {e["id"] for e in all_engines}
            req_engine = (fields.get("engine") or qget("engine") or "").strip()
            if req_engine not in valid_engines:
                req_engine = pick_share_engine(valid_engines, all_engines)
            share_models = state.CONFIG.get("share_models") if isinstance(state.CONFIG.get("share_models"), dict) else {}
            share_model = str(share_models.get(req_engine) or "").strip()[:120]

            topics_now = db.get_topics()
            valid_topics = {t["id"] for t in topics_now}
            default_topic = "los" if "los" in valid_topics else (topics_now[-1]["id"] if topics_now else "general")
            topic = (fields.get("topic") or qget("topic") or default_topic).strip()
            if topic not in valid_topics:
                topic = default_topic

            auto_send_raw = (fields.get("auto_send") or qget("auto_send") or "1").strip().lower()
            auto_send = auto_send_raw not in ("0", "false", "no", "off")
            wait_raw = (fields.get("wait") or qget("wait") or "0").strip().lower()
            wait_reply = wait_raw in ("1", "true", "yes", "on")

            req_cid = (fields.get("conv_id") or qget("conv_id") or "").strip()
            now = int(time.time())
            with db.get_db() as conn:
                existing = conn.execute("SELECT id FROM conversations WHERE id=?", (req_cid,)).fetchone() if req_cid else None
                if existing:
                    cid = existing["id"]
                else:
                    cid = str(uuid.uuid4())
                    raw_title = (fields.get("title") or qget("title") or "").strip()
                    if not raw_title:
                        if attachments and not (fields.get("text") or fields.get("prompt") or qget("text")):
                            raw_title = f"📱 {attachments[0]['name']}"
                        else:
                            raw_title = f"📱 {(orig_text or text).splitlines()[0][:55]}"
                    conn.execute(
                        """
                        INSERT INTO conversations(id, title, engine, engine_session_id, topic, pinned, model, active_artifact, created_at, updated_at)
                        VALUES(?,?,?,?,?,0,?,'',?,?)
                        """,
                        (cid, raw_title[:80], req_engine, "", topic, share_model, now, now),
                    )
                conn.execute(
                    "INSERT INTO messages(conv_id, role, content, attachments_json, created_at) VALUES(?, 'user', ?, ?, ?)",
                    (cid, text, json.dumps(attachments, ensure_ascii=False), now),
                )
                conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, cid))

            host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or f"127.0.0.1:{state.PORT}"
            proto = self.headers.get("X-Forwarded-Proto") or ("https" if host.endswith(":8443") or host.endswith(":443") else "http")
            conv_url = f"{proto}://{host}/?conv={cid}"

            result_box: dict = {}
            state.broadcast_event("conversations", {"conv_id": cid})
            if auto_send:
                state.broadcast_event("run_start", {"conv_id": cid})
                done_ev = threading.Event() if wait_reply else None
                th = threading.Thread(
                    target=worker._run_share_turn_bg,
                    args=(cid, text, attachments, done_ev, result_box if wait_reply else None),
                    daemon=True,
                )
                th.start()
                if done_ev is not None:
                    done_ev.wait(timeout=180)

            resp = {
                "ok": True,
                "conv_id": cid,
                "url": conv_url,
                "engine": req_engine,
                "attachments": attachments,
                "running": auto_send and not wait_reply,
            }
            if wait_reply:
                resp["reply"] = result_box.get("reply", "")
                if result_box.get("error"):
                    resp["error"] = result_box["error"]
            return self._send_json(resp, 201)
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 413)
        except Exception as exc:
            return self._send_json({"error": f"Share failed: {exc}"}, 400)

    def _post_conv_stop(self, path: str, qs: dict, m=None):
        cid = m.group(1)
        stopped = worker._terminate_conv_worker(cid, retract=False)
        return self._send_json({"stopped": bool(stopped)})

    def _post_vault_review(self, path: str, qs: dict, m=None):
        try:
            body = self._read_json_body()
            rel = body.get("path") or ""
            main_engine = (body.get("main_engine") or "claude").strip()
            target = vault.safe_vault_path(rel)
            if not target.is_file():
                return self._send_json({"error": "File not found"}, 404)
            content = target.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 400)
        is_snippet = state.is_snippet_path(rel)
        snippets = vault.extract_copy_snippets(content, detect_commands=is_snippet)
        if not snippets:
            return self._send_json({"error": "No code or commands in this file"}, 400)
        unique_snips, numbered = review.format_numbered_snippets(snippets)
        material = f"--- File {rel} ---\n{content[:30000]}"
        if numbered:
            material = f"{material}\n\n{numbered}"
        rev = review.run_review(material, main_engine)
        file_hash = vault.snippet_hash(content, prefix="file:")
        file_map = {file_hash: (rel, [vault.snippet_hash(s) for s in unique_snips])}
        saved = review.save_snippet_reviews(unique_snips, rev, main_engine, extra_hashes=[file_hash], file_map=file_map)
        file_review = saved.pop(file_hash, None)
        return self._send_json({
            "path": rel,
            **rev,
            "snippet_reviews": saved,
            "file_review": file_review,
        })

    def _post_message_undo(self, path: str, qs: dict, m=None):
        """Undo this turn: restore the workspace files the turn changed. {"dry_run": true} previews."""
        try:
            body = self._read_json_body()
        except ValueError:
            body = {}
        with db.get_db() as conn:
            row = conn.execute(
                "SELECT conv_id, snapshot_json FROM messages WHERE id=? AND role='assistant'", (int(m.group(1)),)
            ).fetchone()
        if not row or not row["snapshot_json"]:
            return self._send_json({"error": "No snapshot for this turn"}, 404)
        with state.ACTIVE_LOCK:
            busy = row["conv_id"] in state.ACTIVE_BG_RUNS
        dry = bool(body.get("dry_run"))
        if busy and not dry:
            return self._send_json({"error": "Wait until the running turn in this chat has finished"}, 409)
        try:
            return self._send_json(vault.undo_turn(json.loads(row["snapshot_json"]), dry_run=dry))
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 500)

    def _post_message_review(self, path: str, qs: dict, m=None):
        mid = int(m.group(1))
        with db.get_db() as conn:
            row = conn.execute(
                "SELECT m.content, m.changed_files_json, c.engine FROM messages m "
                "JOIN conversations c ON c.id = m.conv_id WHERE m.id=? AND m.role='assistant'", (mid,),
            ).fetchone()
        if not row:
            return self._send_json({"error": "Message not found"}, 404)
        material, snippets, extra_hashes, file_map = review.collect_review_bundle(
            row["content"], json.loads(row["changed_files_json"] or "[]")
        )
        if not material:
            return self._send_json({"error": "No code or snippet file in this reply"}, 400)
        rev = review.run_review(material, row["engine"])
        saved = review.save_snippet_reviews(snippets, rev, row["engine"], extra_hashes=extra_hashes, file_map=file_map)
        snippet_reviews = {k: v for k, v in saved.items() if not k.startswith("file:")}
        file_reviews = {rel_p: saved[fh] for fh, (rel_p, _) in file_map.items() if fh in saved}
        with db.get_db() as conn:
            conn.execute("UPDATE messages SET review_json=? WHERE id=?", (json.dumps(rev, ensure_ascii=False), mid))
        return self._send_json({"msg_id": mid, **rev, "snippet_reviews": snippet_reviews, "file_reviews": file_reviews})

    def _post_conv_retract(self, path: str, qs: dict, m=None):
        cid = m.group(1)
        worker._terminate_conv_worker(cid, retract=True)
        return self._send_json({"retracted": True})

    def _post_conv_autotitle(self, path: str, qs: dict, m=None):
        cid = m.group(1)
        with db.get_db() as conn:
            conv = conn.execute("SELECT id FROM conversations WHERE id=?", (cid,)).fetchone()
            if not conv:
                return self._send_json({"error": "Conversation not found"}, 404)
            has_msgs = conn.execute(
                "SELECT 1 FROM messages WHERE conv_id=? AND role IN ('user', 'assistant') LIMIT 1",
                (cid,),
            ).fetchone()
        if not has_msgs:
            return self._send_json({"error": "No messages yet to generate a title from"}, 400)
        new_title = prompts.generate_ai_title(cid, force=True)
        if not new_title:
            return self._send_json({"error": "Failed to generate AI title"}, 500)
        with db.get_db() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        return self._send_json({"ok": True, "title": new_title, "conversation": dict(row) if row else None})

    def _post_conv_queue(self, path: str, qs: dict, m=None):
        cid = m.group(1)
        try:
            body = self._read_json_body()
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 400)
        q_text = (body.get("text") or "").strip()
        q_atts = vault._sanitize_attachments(body.get("attachments") or [])
        q_v = body.get("verbosity_override")
        raw_pb = body.get("playbook_id")
        pb = playbooks.get_playbook(raw_pb) if isinstance(raw_pb, str) and raw_pb.strip() else None
        if not q_text and not q_atts:
            return self._send_json({"error": "Empty queue item"}, 400)
        item = {
            "id": uuid.uuid4().hex[:10],
            "text": q_text,
            "attachments": q_atts,
            "verbosity_override": q_v if q_v in state.VALID_VERBOSITY_MODES else None,
            "playbook_id": pb["id"] if pb else None,
            "created_at": int(time.time()),
        }
        with state.ACTIVE_LOCK:
            q_list = state.CONV_QUEUES.setdefault(cid, [])
            q_list.append(item)
            snap = list(q_list)
            is_running = cid in state.ACTIVE_BG_RUNS
        state.broadcast_event("queue_updated", {"conv_id": cid, "queue": snap})
        started = False
        if not is_running:
            started = worker._drain_queue_if_needed(cid)
            if started:
                snap = []
        return self._send_json({"ok": True, "item": item, "queue": snap, "started": started}, 201)

    def _start_sse(self, connection: str = "close") -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", connection)
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _relay_turn_events(self, cid: str, sub_q: queue.Queue) -> None:
        """Stuurt de events van een lopende beurt als SSE door tot de worker klaar is of de client wegvalt."""
        try:
            while True:
                try:
                    item = sub_q.get(timeout=20)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    break
                ev_name, payload = item
                msg = f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                self.wfile.write(msg.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with state.ACTIVE_LOCK:
                st = state.ACTIVE_BG_RUNS.get(cid)
                if st and isinstance(st.get("subscribers"), list):
                    try:
                        st["subscribers"].remove(sub_q)
                    except ValueError:
                        pass

    def _post_conv_chat(self, path: str, qs: dict, m=None):
        cid = m.group(1)
        try:
            req = worker.parse_chat_request(self._read_json_body())
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 400)
        if not req["text"].strip() and not req["attachments"]:
            return self._send_json({"error": "Empty message"}, 400)

        with state.ACTIVE_LOCK:
            if cid in state.ACTIVE_BG_RUNS:
                return self._send_json({
                    "error": "This conversation is already running on another device.",
                    "busy": True,
                }, 409)
            state.ACTIVE_BG_RUNS[cid] = {
                "running": True,
                "text": "",
                "tools": [],
                "activities": [],
                "started_at": int(time.time() * 1000),
                "error": "",
            }
            state.RETRACTED.discard(cid)

        tailer_started = False
        try:
            recorded = worker.record_user_turn(cid, req)
            if recorded is None:
                return self._send_json({"error": "Conversation not found"}, 404)
            conv, user_msg_id, new_title = recorded
            state.broadcast_event("run_start", {"conv_id": cid, "msg_id": user_msg_id, "title": new_title})

            sub_q: queue.Queue = queue.Queue()
            active_info = worker.spawn_turn_worker(worker.build_chat_job(cid, conv, req, user_msg_id, new_title))
            worker._attach_worker_tailer(active_info, sub_queue=sub_q, replay_existing=False)
            tailer_started = True
            self._start_sse()
            self._relay_turn_events(cid, sub_q)
        finally:
            if not tailer_started:
                with state.ACTIVE_LOCK:
                    state.ACTIVE_BG_RUNS.pop(cid, None)
        return

    def do_PATCH(self):
        if not self._check_request_security(mutate=True):
            return
        parsed = urllib.parse.urlsplit(self.path)
        m = re.fullmatch(r"/api/conversations/([a-f0-9-]+)", parsed.path)
        if not m:
            self.send_error(404)
            return
        cid = m.group(1)
        try:
            body = self._read_json_body()
            fields = []
            vals = []
            if "title" in body:
                t = (body["title"] or "").strip()[:80]
                if t:
                    fields.append("title=?")
                    vals.append(t)
                    if "title_locked" not in body:
                        fields.append("title_locked=?")
                        vals.append(1)
            if "title_locked" in body:
                fields.append("title_locked=?")
                vals.append(1 if body["title_locked"] else 0)
            if "topic" in body and body["topic"] in {t["id"] for t in db.get_topics()}:
                fields.append("topic=?")
                vals.append(body["topic"])
            if "pinned" in body:
                fields.append("pinned=?")
                vals.append(1 if body["pinned"] else 0)
            if "archived" in body:
                arch = 1 if body["archived"] else 0
                fields.append("archived=?")
                vals.append(arch)
                if arch and "pinned" not in body:
                    fields.append("pinned=?")
                    vals.append(0)
            if "model" in body:
                fields.append("model=?")
                vals.append((body["model"] or "").strip()[:60])
            if "active_artifact" in body:
                fields.append("active_artifact=?")
                vals.append((body["active_artifact"] or "").strip()[:260])
            new_engine = (body.get("engine") or "").strip()
            if new_engine:
                if new_engine not in {e["id"] for e in db.get_all_engines() if e.get("available")}:
                    return self._send_json({"error": f"Engine '{new_engine}' is not available"}, 400)
                with state.ACTIVE_LOCK:
                    busy = bool(state.ACTIVE_BG_RUNS.get(cid, {}).get("running"))
                if busy:
                    return self._send_json({"error": "A turn is still running; switch afterwards"}, 409)
                with db.get_db() as conn:
                    db.switch_conv_engine(conn, cid, new_engine)
            if not fields and not new_engine:
                return self._send_json({"error": "No valid fields"}, 400)
            vals.append(cid)
            with db.get_db() as conn:
                if fields:
                    conn.execute(f"UPDATE conversations SET {', '.join(fields)} WHERE id=?", vals)
                row = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
            state.broadcast_event("conversations", {"conv_id": cid})
            return self._send_json({"ok": True, "conversation": dict(row) if row else None})
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 400)

    def do_DELETE(self):
        if not self._check_request_security(mutate=True):
            return
        parsed = urllib.parse.urlsplit(self.path)
        m_qdel = re.fullmatch(r"/api/conversations/([a-f0-9-]+)/queue/([a-f0-9-]+)", parsed.path)
        if m_qdel:
            cid, qid = m_qdel.group(1), m_qdel.group(2)
            with state.ACTIVE_LOCK:
                cur = state.CONV_QUEUES.get(cid) or []
                nxt = [x for x in cur if x.get("id") != qid]
                if nxt:
                    state.CONV_QUEUES[cid] = nxt
                else:
                    state.CONV_QUEUES.pop(cid, None)
                snap = list(nxt)
            state.broadcast_event("queue_updated", {"conv_id": cid, "queue": snap})
            return self._send_json({"ok": True, "queue": snap})

        m = re.fullmatch(r"/api/conversations/([a-f0-9-]+)", parsed.path)
        if not m:
            self.send_error(404)
            return
        cid = m.group(1)
        with state.ACTIVE_LOCK:
            state.CONV_QUEUES.pop(cid, None)
        worker._terminate_conv_worker(cid, retract=False)
        with db.get_db() as conn:
            conn.execute("DELETE FROM conversations WHERE id=?", (cid,))
        state.broadcast_event("conversations", {"conv_id": cid, "deleted": True})
        return self._send_json({"ok": True})


def main() -> None:
    state.tighten_config_permissions()
    db.init_db()
    worker.reattach_running_workers()
    models._refresh_dynamic_models(blocking=False)
    addresses = state.resolve_bind_addresses()
    state.refresh_allowed_hosts(addresses)
    _, generated = state.ensure_api_token_for_bind(addresses)
    if generated:
        print(
            "[krang] Generated mandatory API token in config.json (chmod 600) for non-loopback binding. "
            "Inspect config.json to view it, then sign in once via ?token=<token> or the login prompt.",
            flush=True,
        )
    servers = []
    for addr in addresses:
        srv = ThreadingHTTPServer((addr, state.PORT), KrangHandler)
        srv.daemon_threads = True
        servers.append(srv)

    for srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()

    print(
        "krang listening on " + ", ".join(f"http://{a}:{state.PORT}" for a in addresses),
        flush=True,
    )
    servers[0].serve_forever()
