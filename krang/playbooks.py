"""Task-oriented Markdown playbooks / presets (built-in + optional workspace folder)."""
import re
from pathlib import Path

from . import state

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.S)


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1].strip()
    return s


def parse_playbook_file(path: Path, source: str, rel_path: str = "") -> dict | None:
    """Parses a Markdown playbook file with optional YAML-style frontmatter."""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    except OSError:
        return None
    meta: dict[str, str] = {}
    body = raw
    m = _FRONTMATTER_RE.match(raw)
    if m:
        fm_block, body = m.group(1), m.group(2)
        for line in fm_block.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            k, v = stripped.split(":", 1)
            key = k.strip().lower()
            if key:
                meta[key] = _strip_quotes(v)

    instructions = body.strip()[:8000]
    raw_id = (meta.get("id") or path.stem).strip().lower()
    pb_id = re.sub(r"[^a-z0-9_-]+", "-", raw_id).strip("-")[:60]
    if not instructions or not pb_id:
        return None

    name = (meta.get("name") or path.stem.replace("-", " ").replace("_", " ").title()).strip()[:80]
    icon = (meta.get("icon") or "📋").strip()[:8] or "📋"
    description = (meta.get("description") or "").strip()[:180]
    placeholder = (meta.get("placeholder") or "").strip()[:160]
    perm = (meta.get("permission_mode") or "").strip().lower()
    if perm not in state.VALID_PERMISSION_MODES:
        perm = ""
    verb = (meta.get("verbosity") or "").strip().lower()
    if verb not in state.VALID_VERBOSITY_MODES:
        verb = ""

    return {
        "id": pb_id,
        "name": name or pb_id,
        "icon": icon,
        "description": description,
        "placeholder": placeholder,
        "permission_mode": perm,
        "verbosity": verb,
        "source": source,
        "rel_path": rel_path,
        "instructions": instructions,
    }


def load_all_playbooks() -> list[dict]:
    """Loads built-in playbooks and optional workspace playbooks (workspace overrides by id)."""
    by_id: dict[str, dict] = {}
    if state.BUILTIN_PLAYBOOKS_DIR.is_dir():
        for p in sorted(state.BUILTIN_PLAYBOOKS_DIR.glob("*.md"), key=lambda x: x.name.lower()):
            pb = parse_playbook_file(p, source="builtin", rel_path="")
            if pb:
                by_id[pb["id"]] = pb
    if state.PLAYBOOKS_DIR and state.PLAYBOOKS_DIR.is_dir():
        for p in sorted(state.PLAYBOOKS_DIR.glob("*.md"), key=lambda x: x.name.lower()):
            rel = f"{state.PLAYBOOKS_DIR_NAME}/{p.name}" if state.PLAYBOOKS_DIR_NAME else p.name
            pb = parse_playbook_file(p, source="workspace", rel_path=rel)
            if pb:
                by_id[pb["id"]] = pb
    items = list(by_id.values())
    items.sort(key=lambda x: (0 if x["source"] == "workspace" else 1, x["name"].lower()))
    return items


def _public_playbook(pb: dict) -> dict:
    return {
        "id": pb["id"],
        "name": pb["name"],
        "icon": pb["icon"],
        "description": pb["description"],
        "placeholder": pb.get("placeholder") or "",
        "permission_mode": pb["permission_mode"],
        "verbosity": pb["verbosity"],
        "source": pb["source"],
        "rel_path": pb["rel_path"],
    }


def list_playbooks() -> list[dict]:
    return [_public_playbook(pb) for pb in load_all_playbooks()]


def get_playbook(playbook_id: str) -> dict | None:
    pid = (playbook_id or "").strip().lower()
    if not pid:
        return None
    for pb in load_all_playbooks():
        if pb["id"] == pid:
            return pb
    return None


def format_playbook_block(pb: dict | None) -> str:
    if not pb or not pb.get("instructions"):
        return ""
    name = pb.get("name") or pb.get("id") or "Playbook"
    return f"[Krang Playbook: {name}]\n{pb['instructions'].strip()}\n[End Playbook — user request below]\n\n"
