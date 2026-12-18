"""Runtime configuration, shared mutable state, locks, and security/network helpers."""
import argparse
import ipaddress
import json
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
RUNS_DIR = DATA_DIR / "runs"
UPLOADS_DIR = BASE_DIR / "uploads"
BUILTIN_PLAYBOOKS_DIR = BASE_DIR / "playbooks"
CONFIG_PATH = BASE_DIR / "config.json"


def _parse_cli_args() -> tuple[str | None, int | None, str | None]:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--workspace", "-w", default=None)
    p.add_argument("--port", "-p", type=int, default=None)
    p.add_argument("--worker", default=None)
    ns, _ = p.parse_known_args()
    return ns.workspace, ns.port, ns.worker


def load_config() -> dict:
    defaults = {
        "app_name": "Krang",
        "workspace": "",
        "snippets_dir": "",
        "playbooks_dir": "",
        "obsidian_vault": "",
        "first_turn_prefix": "",
        "topics_mode": "auto",
        "topics": [],
        "topics_exclude": ["Daily", "Inbox", "Clippings", "Templates", "Assets"],
        "default_permission_mode": "workspace",
        "extra_review_rules": "",
        "api_token": "",
        "allowed_hosts": [],
        "topic_default_prompts": {},
        "engine_models": {},
        "gemini_review_model": "",
        "bind": "",
        "port": 6969,
        "byom_models": [],
        "extra_commands": [],
        "local_agent": {},
    }
    if CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                defaults.update(raw)
        except Exception as exc:
            sys.stderr.write(f"[krang] Warning: could not read config.json: {exc}\n")
    return defaults


CONFIG = load_config()
_CLI_WS, _CLI_PORT, _CLI_WORKER = _parse_cli_args()
_RAW_WS = _CLI_WS or os.environ.get("KRANG_WORKSPACE") or CONFIG.get("workspace") or ""
if _RAW_WS:
    VAULT_DIR = Path(_RAW_WS).expanduser().resolve()
else:
    VAULT_DIR = Path.cwd().resolve()

SNIPPETS_DIR_NAME = str(CONFIG.get("snippets_dir") or "").strip().strip("/")
SNIPPETS_DIR = (VAULT_DIR / SNIPPETS_DIR_NAME) if SNIPPETS_DIR_NAME else None
PLAYBOOKS_DIR_NAME = str(CONFIG.get("playbooks_dir") or "").strip().strip("/")
PLAYBOOKS_DIR = (VAULT_DIR / PLAYBOOKS_DIR_NAME) if PLAYBOOKS_DIR_NAME else None
OBSIDIAN_VAULT = str(CONFIG.get("obsidian_vault") or "").strip()

# Programs whose lines count as terminal commands (copy buttons + AI Code Guard blocks).
# Extend per install via config.json "extra_commands", e.g. ["pct", "qm", "zfs"].
DEFAULT_COMMANDS = (
    "sudo su ssh scp sftp rsync curl wget git gh docker docker-compose podman kubectl helm terraform ansible "
    "make npm npx pnpm yarn node deno bun pip pip3 pipx uv poetry python python3 go cargo rustc "
    "brew apt apt-get dpkg dnf yum pacman snap flatpak systemctl journalctl service crontab "
    "bash sh zsh source export unset alias read cd ls cp mv rm mkdir rmdir touch ln chmod chown "
    "cat less head tail tee grep egrep fgrep rg sed awk jq yq find xargs sort uniq wc cut tr echo printf "
    "tar gzip gunzip zip unzip command type which whereis tmux screen sleep kill pkill ps top htop df du free "
    "mount umount lsblk ip ss netstat ping dig nslookup nc openssl ssh-keygen gpg sha256sum md5sum "
    "hostname uname whoami id tailscale"
).split()


def _clean_command_words(raw) -> list[str]:
    out = []
    for w in raw if isinstance(raw, list) else []:
        w = str(w).strip()
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,40}", w) and w not in out:
            out.append(w)
    return out[:200]


COMMAND_WORDS = list(dict.fromkeys(DEFAULT_COMMANDS + _clean_command_words(CONFIG.get("extra_commands"))))
API_TOKEN = (os.environ.get("KRANG_TOKEN") or str(CONFIG.get("api_token") or "")).strip()
_LEGACY_DB_PATH = DATA_DIR / "brainui.db"
DB_PATH = _LEGACY_DB_PATH if (_LEGACY_DB_PATH.exists() and not (DATA_DIR / "krang.db").exists()) else (DATA_DIR / "krang.db")
PORT = int(_CLI_PORT or os.environ.get("KRANG_PORT") or CONFIG.get("port") or 6969)
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
ALLOWED_HOSTS: set[str] = {"127.0.0.1", "localhost", "::1"}


def tighten_config_permissions(path: Path | None = None) -> None:
    target = path or CONFIG_PATH
    if target.is_file():
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass


def write_config_file(cfg: dict, path: Path | None = None) -> None:
    target = path or CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_name, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _write_json_atomic(path: Path, data: dict) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def validate_workspace_path(raw_ws: str, allowed_root: Path | None = None) -> Path:
    cleaned = str(raw_ws or "").strip()
    if not cleaned:
        raise ValueError("Workspace folder cannot be empty")
    root = (allowed_root or Path.home()).resolve()
    resolved = Path(cleaned).expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f"Folder does not exist: {resolved}")
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("Workspace must be a subfolder inside your home directory")
    if any(part.startswith(".") for part in resolved.relative_to(root).parts):
        raise ValueError("Workspace cannot point inside a hidden directory")
    return resolved


def extract_host_without_port(host_header: str) -> str:
    h_raw = (host_header or "").strip()
    if not h_raw or any(c.isspace() for c in h_raw) or any(c in h_raw for c in "@/\\?#"):
        return ""
    try:
        parsed = urllib.parse.urlsplit(f"http://{h_raw}")
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            return ""
        return parsed.hostname.lower().rstrip(".")
    except Exception:
        return ""


def is_allowed_host(host_header: str) -> bool:
    host = extract_host_without_port(host_header)
    return bool(host) and host in ALLOWED_HOSTS


_TAILSCALE_V4_NET = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_V6_NET = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def is_loopback_addr(addr: str) -> bool:
    cleaned = (addr or "").strip().lower()
    if not cleaned:
        return False
    if cleaned == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def is_tailnet_or_loopback_addr(addr: str) -> bool:
    """True voor loopback en Tailscale/NetBird mesh-adressen (100.64.0.0/10, fd7a:115c:a1e0::/48).
    False voor 0.0.0.0, ::, LAN (192.168/10/172.16) en publieke IP's.
    """
    if is_loopback_addr(addr):
        return True
    cleaned = (addr or "").strip().lower().split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        return ip in _TAILSCALE_V4_NET
    return ip in _TAILSCALE_V6_NET


def ensure_api_token_for_bind(addresses: list[str]) -> tuple[str, bool]:
    global API_TOKEN
    if all(is_tailnet_or_loopback_addr(a) for a in addresses):
        return API_TOKEN, False
    if API_TOKEN:
        return API_TOKEN, False
    if CONFIG_PATH.is_file():
        try:
            disk_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if not isinstance(disk_cfg, dict):
                disk_cfg = dict(CONFIG)
        except Exception:
            disk_cfg = dict(CONFIG)
    else:
        disk_cfg = dict(CONFIG)
    existing = str(disk_cfg.get("api_token") or "").strip()
    if existing:
        CONFIG["api_token"] = existing
        API_TOKEN = existing
        return existing, False
    tok = secrets.token_urlsafe(32)
    disk_cfg["api_token"] = tok
    write_config_file(disk_cfg)
    CONFIG["api_token"] = tok
    API_TOKEN = tok
    return tok, True


def _same_origin_host(origin: str, host_header: str) -> bool:
    if not origin or not host_header:
        return True
    try:
        o = urllib.parse.urlsplit(origin)
        o_host = (o.hostname or "").lower()
        o_port = o.port or (443 if o.scheme == "https" else 80)
        h_raw = host_header.strip()
        parsed_h = urllib.parse.urlsplit(f"http://{h_raw}")
        h_host = (parsed_h.hostname or "").lower()
        h_port = parsed_h.port or (443 if o.scheme == "https" else 80)
        if not o_host or not h_host:
            return False
        if o_host == h_host and o_port == h_port:
            return True
        loopbacks = {"127.0.0.1", "localhost", "::1"}
        return o_host in loopbacks and h_host in loopbacks and o_port == h_port
    except Exception:
        return False


def is_allowed_api_key_env(name: str) -> bool:
    return bool(name) and len(name) <= 60 and bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*_API_KEY", name))


def is_snippet_path(rel: str) -> bool:
    return bool(SNIPPETS_DIR_NAME) and (rel or "").startswith(f"{SNIPPETS_DIR_NAME}/")


def _display_path(p: Path) -> str:
    try:
        rel = p.resolve().relative_to(Path.home().resolve())
        return f"~/{rel}" if str(rel) != "." else "~"
    except Exception:
        return str(p)


def find_cli(name: str, fallback: Path) -> str:
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    found = shutil.which(name)
    if found:
        return found
    return str(fallback)


CLAUDE_BIN = find_cli("claude", Path.home() / ".local/bin/claude")
AGY_BIN = find_cli("agy", Path.home() / ".local/bin/agy")
CODEX_BIN = find_cli("codex", Path.home() / ".npm-global/bin/codex")

# Local agent: Codex CLI as harness, model served by Ollama or LM Studio on this machine.
LOCAL_PROVIDERS = {"ollama": "http://127.0.0.1:11434", "lmstudio": "http://127.0.0.1:1234"}
_LA = CONFIG.get("local_agent") if isinstance(CONFIG.get("local_agent"), dict) else {}
LOCAL_PROVIDER = str(_LA.get("provider") or "ollama").strip().lower()
if LOCAL_PROVIDER not in LOCAL_PROVIDERS:
    LOCAL_PROVIDER = "ollama"
LOCAL_DEFAULT_MODEL = str(_LA.get("model") or "").strip()[:120]


def refresh_cli_bins() -> None:
    global CLAUDE_BIN, AGY_BIN, CODEX_BIN
    CLAUDE_BIN = find_cli("claude", Path.home() / ".local/bin/claude")
    AGY_BIN = find_cli("agy", Path.home() / ".local/bin/agy")
    CODEX_BIN = find_cli("codex", Path.home() / ".npm-global/bin/codex")


SKIP_DIRS = {".git", ".obsidian", ".trash", "node_modules", "__pycache__", "venv", ".venv"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
INLINE_UPLOAD_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".heic", ".avif", ".pdf"}

ENGINE_MODELS = {
    "claude": [
        {"id": "", "label": "Default (CLI)"},
        {"id": "opus", "label": "Opus"},
        {"id": "sonnet", "label": "Sonnet"},
        {"id": "haiku", "label": "Haiku"},
    ],
    "gemini": [
        {"id": "", "label": "Default (CLI)"},
    ],
    "codex": [
        {"id": "", "label": "Default (CLI)"},
    ],
    "local": [],
}

GEMINI_FIRST_TURN_PREFIX = str(CONFIG.get("first_turn_prefix") or "")

DATA_DIR.mkdir(parents=True, exist_ok=True)
RUNS_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

SERVER_BOOT = int(time.time())
ACTIVE_PROCS: dict[str, subprocess.Popen] = {}
ACTIVE_BG_RUNS: dict[str, dict] = {}
CONV_QUEUES: dict[str, list[dict]] = {}
ACTIVE_LOCK = threading.Lock()
EVENT_SUBSCRIBERS: set[queue.Queue] = set()
EVENT_SUB_LOCK = threading.Lock()


def broadcast_event(ev_name: str, payload: dict) -> None:
    """Pusht een live SSE-event naar alle verbonden apparaten (Mac, iPhone, tabs)."""
    msg = f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
    dead: list[queue.Queue] = []
    with EVENT_SUB_LOCK:
        subs = list(EVENT_SUBSCRIBERS)
    for q in subs:
        try:
            q.put_nowait(msg)
        except queue.Full:
            dead.append(q)
    if dead:
        with EVENT_SUB_LOCK:
            for q in dead:
                EVENT_SUBSCRIBERS.discard(q)


# Esc-intrekken: gesprekken waarvan de lopende beurt is ingetrokken, en gesprekken waar de
# volgende prompt een melding moet krijgen dat de vorige vraag is ingetrokken.
RETRACTED: set[str] = set()
RETRACT_NOTE: set[str] = set()
RETRACT_PREFIX = (
    "[System notice from Krang: the previous user prompt was cancelled "
    "before the reply finished. Ignore that cancelled prompt and any partial response; "
    "below is the replacement prompt.]\n\n"
)

DEFAULT_SETTINGS = {
    "review_auto": True,
    "review_models": ["claude", "codex"],
    # "auto" bestaat sinds 17-12-2026 niet meer; oude configs vallen terug op workspace.
    "permission_mode": (
        str(CONFIG.get("default_permission_mode") or "workspace")
        if str(CONFIG.get("default_permission_mode") or "workspace") in ("readonly", "guarded", "workspace")
        else "workspace"
    ),
    "verbosity": "concise",
    "suggestions_enabled": False,
    "byom_models": list(CONFIG.get("byom_models") or []),
    "theme": {"preset": "kinky_pink", "colors": {}},
}
VALID_REVIEW_MODELS = ("claude", "codex", "gemini")
VALID_PERMISSION_MODES = ("readonly", "guarded", "workspace")
VALID_VERBOSITY_MODES = ("concise", "normal", "detailed")
LIMIT_ERROR_RE = re.compile(
    r"rate.?limit|usage.?limit|session.?limit|out of usage credits|quota|too many requests|\b429\b|"
    r"capacity|overloaded|hit your limit|limit reached|credit balance|unauthorized|not logged in|"
    r"login required|authentication|token expired",
    re.I,
)
VERBOSITY_PREFIXES = {
    "concise": (
        "[Krang response style: CONCISE — max 3–6 lines (outside code blocks), in the same language as the user. "
        "Start directly with the answer, decision, or command. No restating the question, "
        "no unsolicited background explanation or listing everything you checked; "
        "give detailed explanations only when asked.]\n\n"
    ),
    "normal": "",
    "detailed": (
        "[Krang response style: DETAILED — provide clear rationale, background, "
        "relevant alternatives, and pitfalls in the same language as the user, while staying structured and to the point.]\n\n"
    ),
}
GUARDED_PLAN_PREFIX = (
    "[Krang Guarded Mode — Read-only Plan Phase]\n"
    "Do NOT edit files or run mutating commands yet. Inspect what is needed and propose a concise, concrete "
    "action plan (exact files to change and commands to run). Another AI will audit your plan before the user "
    "approves execution. If the user only asked a pure question with no action needed, just answer directly.\n\n"
)

VALID_VERDICTS = {"OK", "CAUTION", "DO NOT RUN"}
_VERDICT_MAP = {
    "OK": "OK",
    "CAUTION": "CAUTION",
    "LET OP": "CAUTION",
    "DO NOT RUN": "DO NOT RUN",
    "NIET UITVOEREN": "DO NOT RUN",
}
VERDICT_RANK = {"OK": 0, "CAUTION": 1, "DO NOT RUN": 2}
REVIEWER_LABEL = {"claude": "Claude", "codex": "Codex (GPT)", "gemini": "Gemini"}
REVIEWER_SHORT = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini"}

_INTEGRATIONS_CACHE: dict = {"at": 0.0, "data": None}
_QUOTA_CACHE: dict = {"at": 0.0, "agy": None, "error": ""}

LIMITS_FILE = DATA_DIR / "limits.json"
_LIMITS_LOCK = threading.Lock()
_LIMITS_STATE = {"gemini_at": 0.0}
_LIMITS_MTIME = 0
try:
    if LIMITS_FILE.is_file():
        _LIMITS_MTIME = LIMITS_FILE.stat().st_mtime_ns
        _LIMITS: dict = json.loads(LIMITS_FILE.read_text(encoding="utf-8"))
        if not isinstance(_LIMITS, dict):
            _LIMITS = {}
    else:
        _LIMITS = {}
except Exception:
    _LIMITS = {}


def tailscale_ip() -> str | None:
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5).stdout.split()
        return out[0] if out else None
    except Exception:
        return None


def tailscale_hostnames() -> set[str]:
    hosts: set[str] = set()
    try:
        proc = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=3)
        if proc.returncode != 0 or not proc.stdout.strip():
            return hosts
        data = json.loads(proc.stdout)
        self_info = data.get("Self") if isinstance(data, dict) else None
        if not isinstance(self_info, dict):
            return hosts
        dns_name = str(self_info.get("DNSName") or "").strip().rstrip(".").lower()
        if dns_name:
            hosts.add(dns_name)
            short_dns = dns_name.split(".", 1)[0]
            if short_dns:
                hosts.add(short_dns)
        host_name = str(self_info.get("HostName") or "").strip().lower()
        if host_name:
            hosts.add(host_name)
        for ip in (self_info.get("TailscaleIPs") or []):
            ip_s = str(ip or "").strip().lower()
            if ip_s:
                hosts.add(ip_s)
    except Exception:
        pass
    return hosts


def netbird_ip() -> str | None:
    """Detecteert het NetBird IPv4-adres (via wt0-interface of `netbird status`)."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", "wt0"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    try:
        out = subprocess.run(["netbird", "status"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"NetBird IP:\s*(\d+\.\d+\.\d+\.\d+)", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def resolve_bind_addresses() -> list[str]:
    """Bindt standaard op 127.0.0.1 plus eventueel Tailscale en/of NetBird (of KRANG_BIND)."""
    explicit = (os.environ.get("KRANG_BIND") or str(CONFIG.get("bind") or "")).strip()
    if explicit:
        return list(dict.fromkeys(a.strip() for a in explicit.split(",") if a.strip()))

    addrs = ["127.0.0.1"]
    has_vpn_cli = any(shutil.which(b) is not None for b in ("tailscale", "netbird"))
    overlay: list[str] = []
    attempts = 6 if has_vpn_cli else 1
    for i in range(attempts):
        overlay = [ip for ip in (tailscale_ip(), netbird_ip()) if ip]
        if overlay or i == attempts - 1:
            break
        time.sleep(2)
    for ip in overlay:
        if ip not in addrs:
            addrs.append(ip)
    return addrs


def refresh_allowed_hosts(bind_addresses: list[str] | None = None) -> set[str]:
    global ALLOWED_HOSTS
    hosts: set[str] = {"127.0.0.1", "localhost", "::1"}
    try:
        sys_host = socket.gethostname().strip().rstrip(".").lower()
        if sys_host:
            hosts.add(sys_host)
            short = sys_host.split(".", 1)[0]
            if short:
                hosts.add(short)
    except Exception:
        pass
    for addr in (bind_addresses or []):
        cleaned = (addr or "").strip().lower()
        if cleaned and cleaned not in ("0.0.0.0", "::"):
            hosts.add(cleaned)
    hosts |= tailscale_hostnames()
    nb = netbird_ip()
    if nb:
        hosts.add(nb.strip().lower())
    cfg_hosts = list(CONFIG.get("allowed_hosts") or [])
    env_hosts = [h for h in os.environ.get("KRANG_ALLOWED_HOSTS", "").split(",") if h.strip()]
    for raw in cfg_hosts + env_hosts:
        h = extract_host_without_port(str(raw))
        if h:
            hosts.add(h)
    ALLOWED_HOSTS = hosts
    return ALLOWED_HOSTS
