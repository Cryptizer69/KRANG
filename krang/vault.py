"""Workspace vault operations, uploads, git diff/revert, snippets, and conversation export."""
from collections import deque
from datetime import datetime
from email.parser import BytesParser
from email.policy import default as email_default_policy
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import time
import urllib.parse
import uuid
from pathlib import Path

from . import db, state

CMD_LINE_RE = re.compile(
    r"^(?:"
    r"(?:" + "|".join(re.escape(w) for w in sorted(state.COMMAND_WORDS, key=len, reverse=True)) + r")(?=$|[\s;|>&(])"
    r"|(?:for\s+\w+\s+in\b|while\s+|if\s+(?:\[|!|test\b|grep\b|command\b))"
    r"|[A-Za-z_][A-Za-z0-9_]*=(?:\S|$)"
    r"|\[[\s\[]"
    r"|\./|/(?:usr|opt|bin|sbin|etc|var|mnt|srv|home)/"
    r")"
)
HEREDOC_RE = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
CONT_END_RE = re.compile(r"(?:\\|\||&&|\|\|)\s*$")


def normalize_verdict(v: str) -> str:
    return state._VERDICT_MAP.get((v or "").strip().upper(), (v or "").strip().upper())


def snippet_hash(text: str, prefix: str = "") -> str:
    norm = (text or "").replace("\r\n", "\n").strip()
    return prefix + hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


def looks_like_shell_line(line: str) -> bool:
    t = (line or "").strip()
    return len(t) >= 2 and bool(CMD_LINE_RE.match(t))


def extract_copy_snippets(md_text: str, detect_commands: bool = False) -> list[str]:
    """Extracts copyable code blocks (plus grouped shell commands/heredocs in snippet folders)."""
    snippets: list[str] = []
    if not md_text:
        return snippets
    lines = md_text.replace("\r\n", "\n").split("\n")
    i = 0
    in_fence = False
    fence_buf: list[str] = []
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            if not in_fence:
                in_fence = True
                fence_buf = []
            else:
                in_fence = False
                body = "\n".join(fence_buf).strip()
                if body:
                    snippets.append(body)
            i += 1
            continue
        if in_fence:
            fence_buf.append(line)
            i += 1
            continue
        if detect_commands and looks_like_shell_line(line):
            buf = [line]
            m = HEREDOC_RE.search(line)
            delim = m.group(1) if m else None
            i += 1
            while i < len(lines):
                cur = lines[i]
                if delim:
                    buf.append(cur)
                    i += 1
                    if cur.strip() == delim:
                        delim = None
                    continue
                if not cur.strip():
                    break
                prev = buf[-1]
                if (looks_like_shell_line(cur) or CONT_END_RE.search(prev)
                        or cur.lstrip().startswith("#") or cur.startswith(("  ", "\t"))):
                    buf.append(cur)
                    m2 = HEREDOC_RE.search(cur)
                    if m2:
                        delim = m2.group(1)
                    i += 1
                else:
                    break
            body = "\n".join(buf).strip()
            if body:
                snippets.append(body)
            continue
        i += 1
    if in_fence:
        body = "\n".join(fence_buf).strip()
        if body:
            snippets.append(body)
    return snippets


def lookup_snippet_reviews(items: list[str]) -> dict[str, dict]:
    """Zoekt opgeslagen tweede-model-oordelen op voor een lijst ruwe snippets of voorgehashte keys."""
    hashes = []
    for item in items:
        if not item:
            continue
        h = item if item.startswith("file:") else snippet_hash(item)
        hashes.append(h)
    hashes = list(dict.fromkeys(hashes))
    if not hashes:
        return {}
    placeholders = ",".join("?" * len(hashes))
    out: dict[str, dict] = {}
    with db.get_db() as conn:
        rows = conn.execute(
            f"SELECT code_hash, verdict, reviewer, reviewer_count, main_engine, summary, reviewed_at "
            f"FROM code_reviews WHERE code_hash IN ({placeholders})",
            hashes,
        ).fetchall()
    for r in rows:
        label = r["reviewer"]
        short = label.replace(" (GPT)", "")
        out[r["code_hash"]] = {
            "verdict": normalize_verdict(r["verdict"]),
            "reviewer": label,
            "reviewer_short": state.REVIEWER_SHORT.get(label, short),
            "reviewer_count": int(r["reviewer_count"] or 1),
            "main_engine": r["main_engine"],
            "summary": r["summary"],
            "at": r["reviewed_at"],
        }
    return out


def safe_filename(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(name).name).strip("._")
    return (clean or "attachment")[:80]


def _sanitize_attachments(raw_atts) -> list[dict]:
    """Filters attachments so any local file path resolves strictly inside UPLOADS_DIR."""
    if not isinstance(raw_atts, list):
        return []
    uploads_root = state.UPLOADS_DIR.resolve()
    cleaned: list[dict] = []
    for att in raw_atts:
        if not isinstance(att, dict):
            continue
        raw_p = att.get("path")
        if raw_p:
            try:
                resolved = Path(str(raw_p)).resolve()
                resolved.relative_to(uploads_root)
            except (ValueError, OSError):
                continue
            item = dict(att)
            item["path"] = str(resolved)
            cleaned.append(item)
        else:
            cleaned.append(dict(att))
    return cleaned


def is_image_name(name: str) -> bool:
    return Path(name).suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".bmp"}


def _infer_ext(blob: bytes, content_type: str = "") -> str:
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if blob.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if blob.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return ".webp"
    if blob.startswith(b"%PDF-"):
        return ".pdf"
    if len(blob) >= 12 and blob[4:8] == b"ftyp" and any(t in blob[8:16] for t in (b"heic", b"heix", b"mif1", b"hevc")):
        return ".heic"
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct:
        ext = mimetypes.guess_extension(ct)
        if ext:
            return ".jpg" if ext == ".jpe" else ext
    return ""


def _save_upload_bytes(raw_name: str, blob: bytes, content_type: str = "") -> dict:
    if len(blob) > state.MAX_UPLOAD_BYTES:
        raise ValueError("File too large (max 25 MB)")
    cleaned = safe_filename(raw_name or "share")
    if not Path(cleaned).suffix:
        ext = _infer_ext(blob, content_type)
        if ext:
            cleaned = f"{cleaned}{ext}"
    fname = f"{int(time.time())}-{uuid.uuid4().hex[:6]}-{cleaned}"
    dest = state.UPLOADS_DIR / fname
    dest.write_bytes(blob)
    return {
        "name": raw_name or cleaned,
        "filename": fname,
        "path": str(dest),
        "url": f"/uploads/{urllib.parse.quote(fname)}",
        "is_image": is_image_name(fname),
        "size": len(blob),
    }


def _parse_multipart_form(content_type: str, raw_body: bytes) -> tuple[dict[str, str], list[tuple[str, bytes, str]]]:
    """Parse multipart/form-data met Python stdlib (geen cgi-dependency)."""
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    msg = BytesParser(policy=email_default_policy).parsebytes(header + raw_body)
    fields: dict[str, str] = {}
    files: list[tuple[str, bytes, str]] = []
    if not msg.is_multipart():
        return fields, files
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition") or ""
        filename = part.get_param("filename", header="content-disposition")
        part_ct = part.get_content_type() or ""
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        is_binary_part = bool(filename) or (
            part_ct and not part_ct.startswith("text/") and part_ct != "application/x-www-form-urlencoded"
        )
        if is_binary_part:
            if payload:
                files.append((str(filename or name or "share"), payload, part_ct))
        elif name:
            val = payload.decode("utf-8", errors="replace").strip()
            if val:
                fields[name] = (fields[name] + "\n" + val) if name in fields else val
    return fields, files


def safe_vault_path(rel_path: str) -> Path:
    """Validates that a relative path stays strictly within VAULT_DIR (no traversal or symlinks)."""
    cleaned = rel_path.lstrip("/").strip()
    if not cleaned or ".." in Path(cleaned).parts:
        raise ValueError("Invalid workspace path")
    target = (state.VAULT_DIR / cleaned).resolve()
    try:
        target.relative_to(state.VAULT_DIR)
    except ValueError as exc:
        raise ValueError("Path outside workspace is not allowed") from exc
    if any(part in state.SKIP_DIRS for part in target.relative_to(state.VAULT_DIR).parts):
        raise ValueError("Hidden or system folder is not allowed")
    return target


def snapshot_vault_md() -> dict[str, tuple[int, int]]:
    """Snelle (mtime_ns, size)-snapshot van alle .md-bestanden in de workspace (<10 ms)."""
    snap: dict[str, tuple[int, int]] = {}
    for root, dirs, files in os.walk(state.VAULT_DIR):
        dirs[:] = [d for d in dirs if d not in state.SKIP_DIRS]
        for fname in files:
            if not fname.endswith(".md"):
                continue
            full = Path(root) / fname
            try:
                st = full.stat()
                rel = str(full.relative_to(state.VAULT_DIR))
                snap[rel] = (st.st_mtime_ns, st.st_size)
            except OSError:
                continue
    return snap


def find_related_chats(rel_path: str, limit: int = 12) -> list[dict]:
    """Finds conversations whose assistant turns modified or created this workspace file."""
    if not rel_path:
        return []
    out: list[dict] = []
    seen_cids: set[str] = set()
    try:
        with db.get_db() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT c.id, c.title, c.engine, c.updated_at, m.changed_files_json
                FROM messages m
                JOIN conversations c ON c.id = m.conv_id
                WHERE m.role = 'assistant'
                  AND m.changed_files_json LIKE ?
                ORDER BY c.updated_at DESC
                LIMIT 60
                """,
                (f"%{rel_path}%",),
            ).fetchall()
    except Exception:
        return []
    for r in rows:
        cid = r["id"]
        if cid in seen_cids:
            continue
        try:
            files = json.loads(r["changed_files_json"] or "[]")
        except Exception:
            continue
        if any((isinstance(f, dict) and f.get("path") == rel_path) or (f == rel_path) for f in files):
            seen_cids.add(cid)
            out.append({
                "id": cid,
                "title": r["title"] or "Conversation",
                "engine": r["engine"] or "",
                "updated_at": r["updated_at"] or 0,
            })
            if len(out) >= limit:
                break
    return out


def build_vault_tree(max_depth: int = 8, max_items: int = 10000) -> tuple[list[dict], int, bool]:
    """Builds the workspace folder/file tree breadth-first, excluding hidden and SKIP_DIRS entries."""
    count = 0
    truncated = False
    root_dirs: list[dict] = []
    root_files: list[dict] = []
    q: deque[tuple[Path, int, list[dict], list[dict]]] = deque([(state.VAULT_DIR, 0, root_dirs, root_files)])

    while q:
        dir_path, depth, node_dirs, node_files = q.popleft()
        if depth > max_depth:
            continue
        try:
            entries = sorted(dir_path.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if not name or name in state.SKIP_DIRS or (name.startswith(".") and name != state.SNIPPETS_DIR_NAME):
                continue
            if entry.is_symlink() and entry.is_dir():
                continue
            try:
                rel = str(entry.relative_to(state.VAULT_DIR))
            except ValueError:
                continue
            if count >= max_items:
                truncated = True
                break
            if entry.is_dir():
                count += 1
                child_dirs: list[dict] = []
                child_files: list[dict] = []
                node_dirs.append({
                    "name": name,
                    "path": rel,
                    "type": "dir",
                    "is_snippet": bool(state.SNIPPETS_DIR_NAME and name == state.SNIPPETS_DIR_NAME and depth == 0),
                    "_dirs": child_dirs,
                    "_files": child_files,
                })
                if depth + 1 <= max_depth:
                    q.append((entry, depth + 1, child_dirs, child_files))
            elif entry.is_file():
                count += 1
                node_files.append({
                    "name": name,
                    "path": rel,
                    "type": "file",
                    "is_snippet": state.is_snippet_path(rel),
                    "is_image": entry.suffix.lower() in state.IMAGE_SUFFIXES,
                })

    def finalize(d_list: list[dict], f_list: list[dict]) -> list[dict]:
        kept_dirs: list[dict] = []
        for d in d_list:
            children = finalize(d.pop("_dirs"), d.pop("_files"))
            if children:
                d["children"] = children
                kept_dirs.append(d)
        kept_dirs.sort(key=lambda d: (0 if d.get("is_snippet") else 1, d["name"].lower()))
        return kept_dirs + f_list

    return finalize(root_dirs, root_files), count, truncated


def read_vault_file_dict(rel_path: str) -> dict:
    target = safe_vault_path(rel_path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")
    st = target.stat()
    if target.suffix.lower() in state.IMAGE_SUFFIXES:
        # Afbeelding: toon als plaatje in het artefactpaneel, niet als binaire tekst
        rel = str(target.relative_to(state.VAULT_DIR))
        return {
            "path": rel,
            "name": target.name,
            "content": f"![[{rel}|{target.name}]]",
            "mtime": int(st.st_mtime),
            "is_image": True,
            "related_chats": find_related_chats(rel),
        }
    content = target.read_text(encoding="utf-8", errors="replace")
    rel = str(target.relative_to(state.VAULT_DIR))
    is_snippet = state.is_snippet_path(rel)
    snippets = extract_copy_snippets(content, detect_commands=is_snippet)
    file_hash = snippet_hash(content, prefix="file:")
    reviews = lookup_snippet_reviews(snippets + [file_hash])
    file_review = reviews.pop(file_hash, None)
    return {
        "path": rel,
        "name": target.name,
        "content": content,
        "mtime": int(st.st_mtime),
        "snippet_reviews": reviews,
        "file_review": file_review,
        "related_chats": find_related_chats(rel),
    }


def resolve_wikilink(target_name: str) -> str | None:
    """Resolves [[note]] or [[folder/note]] to a relative path inside the workspace."""
    clean = target_name.split("|", 1)[0].split("#", 1)[0].strip()
    if not clean:
        return None
    candidates = [clean, f"{clean}.md"] if not clean.endswith(".md") else [clean]
    for c in candidates:
        try:
            p = safe_vault_path(c)
            if p.is_file():
                return str(p.relative_to(state.VAULT_DIR))
        except ValueError:
            pass
    # Zoek op bestandsnaam in vault
    want = Path(clean).name
    want_md = want if want.endswith(".md") else f"{want}.md"
    for root, dirs, files in os.walk(state.VAULT_DIR):
        dirs[:] = [d for d in dirs if d not in state.SKIP_DIRS]
        if want_md in files:
            rel = str((Path(root) / want_md).relative_to(state.VAULT_DIR))
            return rel
    return None


def search_vault(query: str, limit: int = 20) -> list[dict]:
    q = query.strip().lower()
    results: list[tuple[int, dict]] = []
    for root, dirs, files in os.walk(state.VAULT_DIR):
        dirs[:] = [d for d in dirs if d not in state.SKIP_DIRS]
        for fname in files:
            if not fname.endswith(".md"):
                continue
            full = Path(root) / fname
            rel = str(full.relative_to(state.VAULT_DIR))
            rel_low = rel.lower()
            score = 0
            if not q:
                # Empty search: prioritize snippets_dir files and recently modified notes
                score = 100 if state.is_snippet_path(rel) else 10
            elif q in fname.lower():
                score = 100
            elif q in rel_low:
                score = 70
            else:
                # Lichte kopregel-/eerste 4 KB tekstzoekopdracht
                try:
                    head = full.read_text(encoding="utf-8", errors="replace")[:4096]
                    if q in head.lower():
                        score = 40
                except OSError:
                    continue
            if score > 0:
                try:
                    mtime = int(full.stat().st_mtime)
                except OSError:
                    mtime = 0
                results.append((score * 10**10 + mtime, {
                    "path": rel,
                    "name": fname,
                    "mtime": mtime,
                    "is_snippet": state.is_snippet_path(rel),
                }))
    results.sort(key=lambda x: x[0], reverse=True)
    return [r[1] for r in results[:limit]]


def toggle_checkbox_in_file(rel_path: str, index: int, checked: bool) -> dict:
    target = safe_vault_path(rel_path)
    if not target.is_file():
        raise FileNotFoundError(rel_path)
    lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
    cb_re = re.compile(r"^(\s*(?:[-*]|\d+\.)\s+\[)([ xX~])(\]\s+.*)$")
    cur = 0
    found = False
    for i, line in enumerate(lines):
        m = cb_re.match(line.rstrip("\r\n"))
        if m:
            if cur == index:
                ending = line[len(line.rstrip("\r\n")):]
                mark = "x" if checked else " "
                lines[i] = f"{m.group(1)}{mark}{m.group(3)}{ending}"
                found = True
                break
            cur += 1
    if not found:
        raise ValueError(f"Checkbox #{index} not found")
    target.write_text("".join(lines), encoding="utf-8")
    return read_vault_file_dict(rel_path)


def list_snippets() -> list[dict]:
    items = []
    if not state.SNIPPETS_DIR or not state.SNIPPETS_DIR.is_dir():
        return items
    for p in sorted(state.SNIPPETS_DIR.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            st = p.stat()
            items.append({
                "path": f"{state.SNIPPETS_DIR_NAME}/{p.name}",
                "name": p.name,
                "mtime": int(st.st_mtime),
            })
        except OSError:
            continue
    return items


def ui_version() -> str:
    """Verandert bij elke herstart én bij elke wijziging aan index.html/app.js/js/*.js/style.css."""
    sig = [str(state.SERVER_BOOT)]
    files: list[Path] = [state.STATIC_DIR / n for n in ("index.html", "app.js", "style.css")]
    js_dir = state.STATIC_DIR / "js"
    if js_dir.is_dir():
        files.extend(sorted(js_dir.glob("*.js")))
    for p in files:
        try:
            st = p.stat()
            sig.append(f"{p.name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pass
    return hashlib.sha256("|".join(sig).encode("utf-8")).hexdigest()[:12]


def vault_status() -> dict:
    if not (state.VAULT_DIR / ".git").exists():
        return {"ok": True, "is_git": False, "dirty_count": 0}
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(state.VAULT_DIR),
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.splitlines()
        changed = [l for l in out if not l.endswith(".DS_Store")]
        return {"ok": True, "is_git": True, "dirty_count": len(changed)}
    except Exception as exc:
        return {"ok": False, "is_git": False, "error": str(exc)}


def get_vault_file_diff(rel_path: str) -> dict:
    target = safe_vault_path(rel_path)
    rel = str(target.relative_to(state.VAULT_DIR))
    vstat = vault_status()
    if not vstat.get("is_git"):
        return {"path": rel, "is_git": False, "source": "none", "can_revert": False, "diff": "", "commit": ""}

    def _git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(state.VAULT_DIR), *args],
            capture_output=True, text=True, timeout=5,
        )

    res = _git("diff", "HEAD", "--", rel)
    if res.returncode == 0 and res.stdout.strip():
        return {"path": rel, "is_git": True, "source": "working", "can_revert": True, "diff": res.stdout, "commit": ""}

    st = _git("status", "--porcelain", "--", rel)
    if st.returncode == 0 and st.stdout.lstrip().startswith("??"):
        if target.is_file():
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            synth = ["--- /dev/null", f"+++ b/{rel}", f"@@ -0,0 +1,{len(lines)} @@"] + [f"+{ln}" for ln in lines[:400]]
            return {"path": rel, "is_git": True, "source": "untracked", "can_revert": False, "diff": "\n".join(synth), "commit": ""}
        return {"path": rel, "is_git": True, "source": "untracked", "can_revert": False, "diff": "", "commit": ""}

    log_res = _git("log", "-n", "1", "--pretty=format:%h %s", "-p", "--", rel)
    if log_res.returncode == 0 and log_res.stdout.strip():
        first_nl = log_res.stdout.find("\n")
        if first_nl > 0:
            commit_line = log_res.stdout[:first_nl].strip()
            diff_body = log_res.stdout[first_nl + 1:].lstrip("\n")
            if diff_body.strip():
                return {"path": rel, "is_git": True, "source": "last_commit", "can_revert": False, "diff": diff_body, "commit": commit_line}
    return {"path": rel, "is_git": True, "source": "clean", "can_revert": False, "diff": "", "commit": ""}


def revert_vault_file(rel_path: str) -> dict:
    target = safe_vault_path(rel_path)
    rel = str(target.relative_to(state.VAULT_DIR))
    if not vault_status().get("is_git"):
        raise ValueError("Workspace is not a Git repository")
    chk = subprocess.run(
        ["git", "-C", str(state.VAULT_DIR), "diff", "HEAD", "--", rel],
        capture_output=True, text=True, timeout=5,
    )
    if chk.returncode != 0 or not chk.stdout.strip():
        raise ValueError("No uncommitted changes to revert for this file")
    res = subprocess.run(
        ["git", "-C", str(state.VAULT_DIR), "checkout", "HEAD", "--", rel],
        capture_output=True, text=True, timeout=5,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or "git checkout failed").strip())
    state.broadcast_event("vault_updated", {"path": rel})
    return read_vault_file_dict(rel)


# --- Turn snapshots: "undo this turn" -------------------------------------------------
# Before and after every agent turn Krang records the full workspace state as a Git tree object,
# using its own persistent index (data/snap-*.index), so the user's index, HEAD and branches are never
# touched. Untracked files are included; .gitignore is respected. Undo restores only files that still
# match the after-turn state, so edits made since the turn are never overwritten. The tree objects are
# unreachable, so `git gc` prunes them after its prune expiry (default two weeks): undo is short-term.

def _snap_git(args: list[str], env: dict | None = None, timeout: int = 60, text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(state.VAULT_DIR), *args],
        capture_output=True, text=text, timeout=timeout, env=env,
    )


def snapshot_workspace() -> dict:
    """Returns {"tree": sha, "prefix": repo-relative workspace prefix}, or {} if the workspace isn't Git."""
    try:
        top = _snap_git(["rev-parse", "--show-toplevel", "--show-prefix"], timeout=5)
        if top.returncode != 0:
            return {}
        lines = top.stdout.splitlines()
        toplevel, prefix = lines[0].strip(), (lines[1].strip() if len(lines) > 1 else "")
        key = hashlib.sha256(f"{toplevel}\0{prefix}".encode()).hexdigest()[:16]
        index_path = state.DATA_DIR / f"snap-{key}.index"
        env = {**os.environ, "GIT_INDEX_FILE": str(index_path)}
        import fcntl
        with open(state.DATA_DIR / f"snap-{key}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            add = _snap_git(["add", "-A", "--", "."], env=env, timeout=120)
            if add.returncode != 0:
                return {}
            tree = _snap_git(["write-tree"], env=env, timeout=30)
        sha = tree.stdout.strip()
        return {"tree": sha, "prefix": prefix} if tree.returncode == 0 and sha else {}
    except Exception:
        return {}


def _turn_changes(snap: dict) -> list[dict]:
    """Paths (workspace-relative) that differ between the before- and after-turn trees."""
    before, after, prefix = snap.get("before"), snap.get("after"), snap.get("prefix", "")
    if not (before and after) or before == after:
        return []
    res = _snap_git(["diff-tree", "-r", "-z", "--no-renames", before, after], timeout=30)
    if res.returncode != 0:
        return []
    parts = res.stdout.split("\0")
    out = []
    for i in range(0, len(parts) - 1, 2):
        meta = parts[i].lstrip(":").split()
        path = parts[i + 1]
        if len(meta) < 5 or not path.startswith(prefix):
            continue
        old_mode, new_mode, old_sha, new_sha, status = meta[:5]
        out.append({
            "path": path[len(prefix):],
            "status": status[0],  # A (created), M (modified), D (deleted), T (type change)
            "old_sha": old_sha, "new_sha": new_sha,
            "symlink": "120000" in (old_mode, new_mode),
        })
    return out


def _current_blob_sha(target: Path) -> str | None:
    if target.is_symlink() or not target.exists():
        return None
    if not target.is_file():
        return ""
    res = _snap_git(["hash-object", "--", str(target)], timeout=30)
    return res.stdout.strip() if res.returncode == 0 else ""


def undo_turn(snap: dict, dry_run: bool = False) -> dict:
    """Restores the workspace files a turn changed to their pre-turn state.

    Files edited since the turn (current content differs from the after-turn content) are skipped,
    never overwritten."""
    restored, removed, skipped = [], [], []
    root = state.VAULT_DIR.resolve()
    for ch in _turn_changes(snap):
        rel = ch["path"]
        target = state.VAULT_DIR / rel
        try:
            if ".." in Path(rel).parts:
                raise ValueError
            target.parent.resolve().relative_to(root)
        except Exception:
            skipped.append({"path": rel, "reason": "outside workspace"})
            continue
        if ch["symlink"]:
            skipped.append({"path": rel, "reason": "symlink"})
            continue
        expected = None if ch["status"] == "D" else ch["new_sha"]
        if _current_blob_sha(target) != expected:
            skipped.append({"path": rel, "reason": "changed since this turn"})
            continue
        if ch["status"] == "A":
            if not dry_run:
                target.unlink()
            removed.append(rel)
            continue
        if not dry_run:
            blob = _snap_git(["cat-file", "blob", ch["old_sha"]], timeout=30, text=False)
            if blob.returncode != 0:
                skipped.append({"path": rel, "reason": "snapshot no longer available (git gc)"})
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob.stdout)
        restored.append(rel)
    if not dry_run:
        for rel in restored + removed:
            state.broadcast_event("vault_updated", {"path": rel})
    return {"restored": restored, "removed": removed, "skipped": skipped, "dry_run": dry_run}


def export_conversation_markdown(cid: str) -> tuple[str, str]:
    with db.get_db() as conn:
        conv = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if not conv:
            raise FileNotFoundError("Conversation not found")
        msgs = conn.execute(
            "SELECT role, content, changed_files_json, created_at FROM messages "
            "WHERE conv_id=? AND role IN ('user', 'assistant', 'error') ORDER BY id ASC",
            (cid,),
        ).fetchall()
    title = (conv["title"] or "Conversation").strip()
    dt_str = datetime.fromtimestamp(int(conv["created_at"] or time.time())).strftime("%Y-%m-%d %H:%M")
    model_sfx = f" ({conv['model']})" if conv["model"] else ""
    lines = [
        f"# {title}",
        "",
        f"- **Engine:** {conv['engine']}{model_sfx}",
        f"- **Topic:** {conv['topic'] or 'general'}",
        f"- **Created:** {dt_str}",
        "",
        "---",
        "",
    ]
    for m in msgs:
        role_hdr = "User" if m["role"] == "user" else ("Error" if m["role"] == "error" else "Assistant")
        lines.append(f"## {role_hdr}")
        lines.append("")
        lines.append((m["content"] or "").strip())
        if m["role"] == "assistant":
            try:
                files = json.loads(m["changed_files_json"] or "[]")
            except Exception:
                files = []
            paths = [f.get("path") if isinstance(f, dict) else str(f) for f in files]
            paths = [p for p in paths if p]
            if paths:
                lines.append("")
                lines.append(f"*Changed files: {', '.join(f'`{p}`' for p in paths)}*")
        lines.extend(["", "---", ""])
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", title.lower()).strip("-")[:50] or "conversation"
    return f"{slug}.md", "\n".join(lines)
