"""Dynamic CLI model catalogs, integrations overview, and live rate-limit/quota tracking."""
from datetime import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from . import db, state, vault

_DYNAMIC_MODELS_CACHE: dict = {"models": {}, "at": 0.0, "loading": False}
_DYNAMIC_MODELS_LOCK = threading.Lock()

CODEX_SANDBOX_SCRIPT = state.BASE_DIR / "scripts" / "codex-sandbox.sh"
_CODEX_SANDBOX: dict = {"status": None, "at": 0.0}
_CODEX_SANDBOX_LOCK = threading.Lock()


def _probe_codex_sandbox() -> None:
    if not _CODEX_SANDBOX_LOCK.acquire(blocking=False):
        return
    try:
        env = dict(os.environ)
        env["PATH"] = f"{Path(state.CODEX_BIN).parent}:{env.get('PATH', '')}"
        r = subprocess.run(
            ["bash", str(CODEX_SANDBOX_SCRIPT), "check"],
            capture_output=True, text=True, timeout=45, env=env, stdin=subprocess.DEVNULL,
        )
        status = {0: "ok", 1: "broken"}.get(r.returncode)
    except Exception:
        status = None
    finally:
        _CODEX_SANDBOX_LOCK.release()
    _CODEX_SANDBOX.update(status=status, at=time.time())


def codex_sandbox_status(force: bool = False) -> str | None:
    """'ok', 'broken' (AppArmor blocks bubblewrap) or None (unknown / not applicable).

    Probes the real Codex sandbox via scripts/codex-sandbox.sh. Cached for an hour,
    since the result only changes with the system AppArmor config. Without a cached
    result the probe runs in the background; force=True (Re-check) runs it inline."""
    if not sys.platform.startswith("linux") or not Path(state.CODEX_BIN).exists():
        return None
    fresh = _CODEX_SANDBOX["at"] and time.time() - _CODEX_SANDBOX["at"] < 3600
    if force:
        _probe_codex_sandbox()
    elif not fresh:
        threading.Thread(target=_probe_codex_sandbox, daemon=True).start()
    return _CODEX_SANDBOX["status"]


def codex_sandbox_fix_cmd() -> str:
    return f"{CODEX_SANDBOX_SCRIPT} fix"


def _parse_agy_models_output(raw: str) -> list[dict]:
    """Parses tab-separated `<id>\\t<label>` lines from `agy models`."""
    items: list[dict] = []
    seen: set[str] = set()
    for line in (raw or "").splitlines():
        if "\t" not in line:
            continue
        mid, lbl = line.split("\t", 1)
        mid = mid.strip()[:120]
        lbl = lbl.strip()[:80]
        if not mid or mid in seen:
            continue
        seen.add(mid)
        items.append({"id": mid, "label": lbl or mid})
    return items


def _fetch_agy_models() -> list[dict]:
    if not Path(state.AGY_BIN).is_file() and not shutil.which(state.AGY_BIN):
        return []
    try:
        res = subprocess.run(
            [state.AGY_BIN, "models"],
            capture_output=True,
            text=True,
            timeout=10,
            env=db.cli_env(),
        )
        return _parse_agy_models_output(res.stdout or "")
    except Exception:
        return []


CODEX_HOME = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))


def _codex_default_model() -> str:
    """Leest het standaardmodel uit ~/.codex/config.toml (alleen de top-level sleutel `model`)."""
    try:
        text = (CODEX_HOME / "config.toml").read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            break
        m = re.match(r'^model\s*=\s*["\']([^"\']+)["\']', stripped)
        if m:
            return m.group(1).strip()[:120]
    return ""


def _parse_codex_models(data, default_model: str = "") -> list[dict]:
    """Zet de Codex-modelcatalogus om in keuzelijst-items.

    Alleen modellen met visibility "list" zijn voor jouw account kiesbaar; verborgen
    modellen laten we weg. Een geplande uitfasering komt in het label."""
    models = data.get("models") if isinstance(data, dict) else data
    if not isinstance(models, list):
        return []
    rows = [m for m in models if isinstance(m, dict) and m.get("slug") and m.get("visibility") == "list"]
    rows.sort(key=lambda m: (m.get("priority") if isinstance(m.get("priority"), (int, float)) else 1e9))
    default_label = "Default (CLI)"
    labels = {str(m["slug"]): str(m.get("display_name") or m["slug"]) for m in rows}
    if default_model:
        default_label += f" · {labels.get(default_model, default_model)}"
    out: list[dict] = [{"id": "", "label": default_label[:80]}]
    seen: set[str] = set()
    for m in rows:
        mid = str(m["slug"]).strip()[:120]
        if mid in seen:
            continue
        seen.add(mid)
        label = labels[str(m["slug"])]
        upgrade = m.get("upgrade") if isinstance(m.get("upgrade"), dict) else None
        if upgrade and upgrade.get("retirement_at"):
            label += f" · retires {str(upgrade['retirement_at'])[:10]}"
        out.append({"id": mid, "label": label[:80]})
    return out


def _fetch_codex_models() -> list[dict]:
    """Live catalogus via `codex debug models` (ververst zelf voor het ingelogde account);
    valt terug op de cache die Codex bijhoudt als de CLI faalt."""
    data = None
    if Path(state.CODEX_BIN).is_file() or shutil.which(state.CODEX_BIN):
        try:
            res = subprocess.run(
                [state.CODEX_BIN, "debug", "models"],
                capture_output=True,
                text=True,
                timeout=20,
                env=db.cli_env(),
                stdin=subprocess.DEVNULL,
            )
            if res.returncode == 0:
                data = json.loads(res.stdout or "null")
        except (OSError, subprocess.SubprocessError, ValueError):
            data = None
    if not data:
        try:
            data = json.loads((CODEX_HOME / "models_cache.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
    return _parse_codex_models(data, _codex_default_model())


# Engines waarvan Krang de modellijst live bij de CLI ophaalt. Claude staat hier niet in:
# die catalogus houdt Claude Code zelf bij (zie get_claude_catalog_models).
def _fetch_local_models() -> list[dict]:
    """Lists models installed in Ollama (/api/tags) or loaded in LM Studio (/v1/models)."""
    if not db.local_provider_up():
        return []
    base = state.LOCAL_PROVIDERS[state.LOCAL_PROVIDER]
    url = base + ("/api/tags" if state.LOCAL_PROVIDER == "ollama" else "/v1/models")
    with urllib.request.urlopen(url, timeout=3) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    names = [m.get("name") or m.get("model") for m in data.get("models", [])] if state.LOCAL_PROVIDER == "ollama" \
        else [m.get("id") for m in data.get("data", [])]
    names = [str(n) for n in names if n][:50]
    default = state.LOCAL_DEFAULT_MODEL if state.LOCAL_DEFAULT_MODEL in names else (names[0] if names else "")
    return [{"id": n, "label": n + (" (default)" if n == default else "")} for n in ([default] + [n for n in names if n != default] if default else names)]


LIVE_MODEL_SOURCES = {
    "gemini": lambda: _fetch_agy_models(),
    "codex": lambda: _fetch_codex_models(),
    "local": lambda: _fetch_local_models(),
}


def _refresh_dynamic_models(blocking: bool = False, force: bool = False) -> None:
    now = time.time()
    with _DYNAMIC_MODELS_LOCK:
        if _DYNAMIC_MODELS_CACHE["loading"]:
            return
        if not force and _DYNAMIC_MODELS_CACHE["at"] > 0 and (now - _DYNAMIC_MODELS_CACHE["at"]) < 600:
            return
        _DYNAMIC_MODELS_CACHE["loading"] = True

    def _run():
        changed = False
        try:
            for eng_id, fetch in LIVE_MODEL_SOURCES.items():
                if _has_custom_models(eng_id):
                    continue
                try:
                    models = fetch()
                except Exception as exc:
                    print(f"[models] live fetch for {eng_id} failed: {exc}", file=sys.stderr)
                    models = []
                with _DYNAMIC_MODELS_LOCK:
                    if models and models != _DYNAMIC_MODELS_CACHE["models"].get(eng_id):
                        _DYNAMIC_MODELS_CACHE["models"][eng_id] = models
                        changed = True
            with _DYNAMIC_MODELS_LOCK:
                _DYNAMIC_MODELS_CACHE["at"] = time.time()
        finally:
            with _DYNAMIC_MODELS_LOCK:
                _DYNAMIC_MODELS_CACHE["loading"] = False
        if changed and not blocking:
            state.broadcast_event("settings", {})

    if blocking:
        _run()
    else:
        threading.Thread(target=_run, daemon=True).start()


CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
_CLAUDE_CATALOG_CACHE: dict = {"key": None, "models": []}
_CLAUDE_VERSION_CACHE: dict = {"bin": None, "version": None}


def _version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


def _claude_cli_version() -> tuple:
    try:
        bin_key = (state.CLAUDE_BIN, os.path.realpath(state.CLAUDE_BIN))
    except Exception:
        bin_key = (state.CLAUDE_BIN, "")
    if _CLAUDE_VERSION_CACHE["bin"] != bin_key:
        ver: tuple = ()
        try:
            res = subprocess.run([state.CLAUDE_BIN, "--version"], capture_output=True, text=True, timeout=10)
            ver = _version_tuple(res.stdout)
        except Exception:
            pass
        _CLAUDE_VERSION_CACHE.update(bin=bin_key, version=ver)
    return _CLAUDE_VERSION_CACHE["version"] or ()


def _claude_extra_usage_enabled() -> bool:
    for p in (Path.home() / ".claude.json", CLAUDE_HOME / ".claude.json"):
        try:
            acc = json.loads(p.read_text(encoding="utf-8")).get("oauthAccount") or {}
            return bool(acc.get("hasExtraUsageEnabled"))
        except Exception:
            continue
    return False


def _build_claude_catalog(models: list, cli_version: tuple, extra_usage: bool) -> list[dict]:
    """Zet de modelcatalogus van Claude Code om in keuzelijst-items.

    Modellen die je abonnement of CLI-versie niet toelaat blijven zichtbaar,
    maar met available=False en een reden in het label."""
    out: list[dict] = [{"id": "", "label": "Default (CLI)", "group": "", "available": True}]
    for m in models:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        mid = str(m["id"])[:120]
        label = str(m.get("name") or mid)[:80]
        notes: list[str] = []
        available = True
        if m.get("billing") == "usage_credits":
            if extra_usage:
                notes.append("usage credits")
            else:
                available = False
                notes.append("needs usage credits (extra usage off)")
        min_ver = _version_tuple(str(m.get("min_claude_code_version") or ""))
        if min_ver and cli_version and cli_version < min_ver:
            available = False
            notes.append(f"needs Claude Code {m['min_claude_code_version']}+")
        if any(m.get(k) is False for k in ("available", "enabled", "selectable")) or m.get("disabled") or m.get("locked"):
            available = False
            reason = str(m.get("disabled_reason") or m.get("unavailable_reason") or "not on your plan")
            notes.append(reason[:80])
        sel_badge = (m.get("selector_badge") or {}).get("message")
        if sel_badge:
            notes.append(str(sel_badge)[:40])
        out.append({
            "id": mid,
            "label": label + (f" · {', '.join(notes)}" if notes else ""),
            "group": "Older models" if m.get("section") == "overflow" else "Current models",
            "available": available,
        })
    return out


def get_claude_catalog_models() -> list[dict]:
    """Leest de modelcatalogus die Claude Code zelf cachet (~/.claude/cache/model-catalog)."""
    try:
        files = [p for p in (CLAUDE_HOME / "cache" / "model-catalog").glob("*-cc.json")]
        newest = max(files, key=lambda p: p.stat().st_mtime) if files else None
        if newest is None:
            return []
        key = (str(newest), newest.stat().st_mtime, os.path.realpath(state.CLAUDE_BIN))
        if _CLAUDE_CATALOG_CACHE["key"] == key:
            return _CLAUDE_CATALOG_CACHE["models"]
        data = json.loads(newest.read_text(encoding="utf-8"))
        models = ((data.get("catalog") or {}).get("config") or {}).get("models") or []
    except Exception:
        return []
    built = _build_claude_catalog(models, _claude_cli_version(), _claude_extra_usage_enabled())
    _CLAUDE_CATALOG_CACHE.update(key=key, models=built)
    return built


def _has_custom_models(eng_id: str) -> bool:
    custom_map = state.CONFIG.get("engine_models")
    return isinstance(custom_map, dict) and isinstance(custom_map.get(eng_id), list) and bool(custom_map.get(eng_id))


def get_engine_models_map() -> dict:
    out = {k: list(v) for k, v in state.ENGINE_MODELS.items()}
    claude_cat = get_claude_catalog_models()
    if len(claude_cat) > 1:
        out["claude"] = claude_cat
    custom_map = state.CONFIG.get("engine_models")
    _refresh_dynamic_models(blocking=False)
    with _DYNAMIC_MODELS_LOCK:
        live = {k: list(v) for k, v in _DYNAMIC_MODELS_CACHE["models"].items()}
    for eng_id, items in live.items():
        if not items or _has_custom_models(eng_id):
            continue
        if eng_id == "codex":
            # Codex levert een volledige lijst inclusief eigen Default-regel.
            out["codex"] = items
            continue
        seen_ids = {m["id"] for m in out.get(eng_id, [])}
        for item in items:
            if item["id"] not in seen_ids:
                out.setdefault(eng_id, []).append(item)
                seen_ids.add(item["id"])
    if isinstance(custom_map, dict):
        for eng_id, entries in custom_map.items():
            if not isinstance(entries, list):
                continue
            cleaned_entries = []
            for item in entries:
                if isinstance(item, dict) and "id" in item:
                    mid = str(item.get("id") or "").strip()[:120]
                    lbl = str(item.get("label") or mid or "Default (CLI)").strip()[:80]
                    cleaned_entries.append({"id": mid, "label": lbl})
            if cleaned_entries:
                out[str(eng_id)] = cleaned_entries
    for m in db.get_byom_models(include_secrets=False):
        if m.get("enabled", True):
            out[m["id"]] = [{"id": m["model"], "label": m["model"]}]
    return out


def _detect_github_user() -> str:
    if not shutil.which("gh"):
        return ""
    try:
        res = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True, timeout=3)
        out = (res.stdout or "") + "\n" + (res.stderr or "")
        m = re.search(r"Logged in to [^\s]+ account ([^\s(]+)", out)
        if m:
            return m.group(1)
        m2 = re.search(r"Logged in to [^\s]+ as ([^\s(]+)", out)
        return m2.group(1) if m2 else ("authenticated" if res.returncode == 0 else "")
    except Exception:
        return ""


def _detect_mcp_servers() -> list[str]:
    names: list[str] = []
    candidates = [
        Path.home() / ".claude.json",
        Path.home() / ".claude" / "settings.json",
        state.VAULT_DIR / ".mcp.json",
    ]
    for p in candidates:
        if not p.is_file():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            mcp = d.get("mcpServers") if isinstance(d, dict) else None
            if isinstance(mcp, dict):
                for k in mcp.keys():
                    if isinstance(k, str) and k not in names:
                        names.append(k)
        except Exception:
            continue
    return names[:12]


def get_integrations(force: bool = False) -> list[dict]:
    """Overzicht van gekoppelde diensten (gecached 60s voor snelle /api/status)."""
    if force:
        state.refresh_cli_bins()
        _refresh_dynamic_models(blocking=False, force=True)
    now = time.time()
    cached_slow = state._INTEGRATIONS_CACHE["data"]
    if force or not cached_slow or (now - state._INTEGRATIONS_CACHE["at"]) > 60:
        ts_ip = state.tailscale_ip()
        nb_ip = state.netbird_ip()
        gh_user = _detect_github_user()
        mcp_names = _detect_mcp_servers()
        cached_slow = {"ts_ip": ts_ip, "nb_ip": nb_ip, "gh_user": gh_user, "mcp_names": mcp_names}
        state._INTEGRATIONS_CACHE["data"] = cached_slow
        state._INTEGRATIONS_CACHE["at"] = now

    vstat = vault.vault_status()
    ws_detail = state._display_path(state.VAULT_DIR)
    if vstat.get("is_git"):
        dirty = vstat.get("dirty_count", 0)
        ws_detail += f" · git ({'clean' if dirty == 0 else f'{dirty} changes'})"
    if state.SNIPPETS_DIR and state.SNIPPETS_DIR.is_dir():
        ws_detail += f" · {state.SNIPPETS_DIR.name}/"

    obs_dir = (state.VAULT_DIR / ".obsidian").is_dir()
    obs_connected = bool(state.OBSIDIAN_VAULT) or obs_dir
    obs_detail = (
        f"Vault: {state.OBSIDIAN_VAULT}"
        if state.OBSIDIAN_VAULT
        else (".obsidian detected (set obsidian_vault below for deep-links)" if obs_dir else "Not configured")
    )

    all_eng = db.get_all_engines()
    cli_ok = [e["label"] for e in all_eng if e.get("kind") != "byom" and e.get("available")]
    cli_missing = [e["label"] for e in all_eng if e.get("kind") != "byom" and not e.get("available")]
    byom_ok = [e["label"] for e in all_eng if e.get("kind") == "byom" and e.get("available")]

    net_parts = [f"Localhost :{state.PORT}"]
    if cached_slow["ts_ip"]:
        net_parts.append(f"Tailscale ({cached_slow['ts_ip']})")
    if cached_slow["nb_ip"]:
        net_parts.append(f"NetBird ({cached_slow['nb_ip']})")
    has_remote = bool(cached_slow["ts_ip"] or cached_slow["nb_ip"])
    mcp_names = cached_slow["mcp_names"] or []

    items = [
        {
            "id": "workspace",
            "icon": "📁",
            "name": "Workspace",
            "status": "connected",
            "detail": ws_detail,
            "meta": {
                "workspace": str(state.CONFIG.get("workspace") or state._display_path(state.VAULT_DIR)),
                "resolved": str(state.VAULT_DIR),
                "snippets_dir": state.SNIPPETS_DIR_NAME,
                "playbooks_dir": state.PLAYBOOKS_DIR_NAME,
            },
        },
        {
            "id": "obsidian",
            "icon": "🟣",
            "name": "Obsidian",
            "status": "connected" if obs_connected else "off",
            "detail": obs_detail,
            "meta": {
                "obsidian_vault": state.OBSIDIAN_VAULT,
                "has_obsidian_dir": obs_dir,
            },
        },
        {
            "id": "cli_agents",
            "icon": "🤖",
            "name": "CLI Agents",
            "status": "connected" if cli_ok else "off",
            "detail": (", ".join(cli_ok) if cli_ok else "None detected") + (f" · missing: {', '.join(cli_missing)}" if cli_missing else "")
            + (" · ⚠ Codex sandbox blocked" if codex_sandbox_status() == "broken" else ""),
            "meta": {
                "clis": [
                    {
                        "id": "claude",
                        "label": "Claude Code",
                        "available": Path(state.CLAUDE_BIN).exists(),
                        "path": state.CLAUDE_BIN,
                        "install": "npm install -g @anthropic-ai/claude-code && claude",
                    },
                    {
                        "id": "gemini",
                        "label": "Gemini (Antigravity CLI)",
                        "available": Path(state.AGY_BIN).exists(),
                        "path": state.AGY_BIN,
                        "install": "agy login",
                    },
                    {
                        "id": "codex",
                        "label": "Codex CLI",
                        "available": Path(state.CODEX_BIN).exists(),
                        "path": state.CODEX_BIN,
                        "install": "npm install -g @openai/codex && codex login",
                        "sandbox": codex_sandbox_status(force=force),
                        "sandbox_fix": codex_sandbox_fix_cmd(),
                    },
                ],
            },
        },
        {
            "id": "byom",
            "icon": "🔌",
            "name": "Custom Models (BYOM)",
            "status": "connected" if byom_ok else "off",
            "detail": f"{len(byom_ok)} active ({', '.join(byom_ok)})" if byom_ok else "None configured — click to add Ollama, OpenRouter or OpenAI",
            "meta": {"count": len(byom_ok), "scroll_to": "byom"},
        },
        {
            "id": "network",
            "icon": "🌐",
            "name": "Network & Remote Access",
            "status": "connected" if has_remote else "local",
            "detail": " · ".join(net_parts),
            "meta": {
                "local_url": f"http://127.0.0.1:{state.PORT}",
                "port": state.PORT,
                "tailscale_ip": cached_slow["ts_ip"] or "",
                "netbird_ip": cached_slow["nb_ip"] or "",
                "setup_cmd": f"tailscale serve --bg --https=8443 http://127.0.0.1:{state.PORT}",
            },
        },
        {
            "id": "github",
            "icon": "🐙",
            "name": "GitHub CLI (gh)",
            "status": "connected" if cached_slow["gh_user"] else "off",
            "detail": f"Signed in as {cached_slow['gh_user']}" if cached_slow["gh_user"] else "Not connected — click for setup command",
            "meta": {
                "user": cached_slow["gh_user"] or "",
                "setup_cmd": "gh auth login",
            },
        },
        {
            "id": "mobile_share",
            "icon": "📱",
            "name": "iPhone / Mobile Share",
            "status": "connected",
            "detail": "POST /api/share active (live push sync)",
            "meta": {"scroll_to": "share"},
        },
        {
            "id": "mcp",
            "icon": "🧩",
            "name": "MCP Servers",
            "status": "connected" if mcp_names else "off",
            "detail": ", ".join(mcp_names) if mcp_names else "None configured (~/.claude.json / ~/.codex/config.toml)",
            "meta": {
                "servers": mcp_names,
                "hint": "Add MCP servers in ~/.claude.json or ~/.codex/config.toml and click Re-check.",
            },
        },
    ]
    return items


def _fetch_agy_quota() -> tuple[list[dict], str]:
    """Haalt live quota-groepen op via `agy usage --json` (indien geïnstalleerd)."""
    if not Path(state.AGY_BIN).is_file() and not shutil.which(state.AGY_BIN):
        return [], ""
    try:
        res = subprocess.run(
            [state.AGY_BIN, "usage", "--json"],
            capture_output=True,
            text=True,
            timeout=12,
            env=db.cli_env(),
        )
        raw = (res.stdout or "").strip()
        if not raw:
            return [], (res.stderr or "No output from agy usage").strip()[:160]
        data = json.loads(raw)
        groups_raw = (((data.get("command") or {}).get("data") or {}).get("groups") or [])
        groups: list[dict] = []
        for g in groups_raw:
            buckets = []
            for b in (g.get("buckets") or []):
                frac = b.get("remaining_fraction")
                pct = max(0, min(100, round(float(frac) * 100))) if isinstance(frac, (int, float)) else None
                buckets.append({
                    "id": b.get("id") or "",
                    "name": b.get("name") or b.get("window") or "",
                    "window": b.get("window") or "",
                    "remaining_pct": pct,
                    "reset_time": b.get("reset_time") or "",
                    "description": b.get("description") or "",
                })
            # Zet 5h eerst, dan weekly (intuïtiever)
            buckets.sort(key=lambda x: (0 if x["window"] == "5h" else 1, x["name"]))
            groups.append({
                "name": g.get("name") or "Antigravity",
                "description": g.get("description") or "",
                "buckets": buckets,
            })
        return groups, ""
    except Exception as exc:
        return [], str(exc)[:160]


def _reload_limits_from_disk() -> None:
    try:
        if not state.LIMITS_FILE.is_file():
            return
        mt = state.LIMITS_FILE.stat().st_mtime_ns
        with state._LIMITS_LOCK:
            if mt == state._LIMITS_MTIME:
                return
            data = json.loads(state.LIMITS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                state._LIMITS = data
                state._LIMITS_MTIME = mt
    except Exception:
        pass


def _win(key: str, used_pct, resets_at, note: str = "") -> dict:
    try:
        used = max(0.0, min(100.0, float(used_pct)))
    except (TypeError, ValueError):
        used = None
    try:
        rst = int(resets_at) if resets_at else None
    except (TypeError, ValueError):
        rst = None
    return {"key": key, "used_pct": None if used is None else round(used, 1), "resets_at": rst, "note": note[:240]}


def _reload_limits_from_disk_locked() -> None:
    try:
        if not state.LIMITS_FILE.is_file():
            return
        mt = state.LIMITS_FILE.stat().st_mtime_ns
        if mt != state._LIMITS_MTIME:
            data = json.loads(state.LIMITS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                state._LIMITS = data
                state._LIMITS_MTIME = mt
    except Exception:
        pass


def set_engine_limits(engine: str, windows: list[dict], source: str) -> dict | None:
    windows = [w for w in windows if w.get("used_pct") is not None]
    if not windows:
        return None
    entry = {"windows": windows, "updated_at": int(time.time()), "source": source}
    with state._LIMITS_LOCK:
        _reload_limits_from_disk_locked()
        state._LIMITS[engine] = entry
        try:
            state._write_json_atomic(state.LIMITS_FILE, state._LIMITS)
            state._LIMITS_MTIME = state.LIMITS_FILE.stat().st_mtime_ns
        except Exception:
            pass
    payload = {"engine": engine, **entry}
    state.broadcast_event("limits", payload)
    return payload


def limits_from_claude_event(info: dict) -> list[dict]:
    uw = info.get("unifiedWindows") or {}
    names = {"five_hour": "5h", "seven_day": "week"}
    wins = [
        _win(names[k], (v.get("utilization") or 0) * 100, v.get("resetsAt"),
             "" if v.get("status") in (None, "allowed") else str(v.get("status")))
        for k, v in uw.items() if k in names and isinstance(v, dict)
    ]
    if not wins and info.get("rateLimitType") in names:
        # Older CLI without unifiedWindows: only status available
        used = 100 if info.get("status") == "rejected" else None
        if used is not None:
            wins = [_win(names[info["rateLimitType"]], used, info.get("resetsAt"), "limit reached")]
    return wins


def refresh_codex_limits(thread_id: str = "") -> dict | None:
    root = Path.home() / ".codex" / "sessions"
    if not root.is_dir():
        return None
    files = list(root.glob(f"*/*/*/rollout-*{thread_id}.jsonl")) if thread_id else []
    if not files:
        day_dirs = sorted(root.glob("*/*/*"))[-3:]
        files = [f for d in day_dirs for f in d.glob("rollout-*.jsonl")]
    if not files:
        return None
    newest = max(files, key=lambda f: f.stat().st_mtime)
    last = None
    try:
        with newest.open(encoding="utf-8") as fh:
            for line in fh:
                if '"rate_limits"' in line:
                    last = line
        if not last:
            return None
        rl = (json.loads(last).get("payload") or {}).get("rate_limits") or {}
    except Exception:
        return None
    wins = []
    for slot in ("primary", "secondary"):
        w = rl.get(slot)
        if isinstance(w, dict):
            key = "5h" if int(w.get("window_minutes") or 0) <= 300 else "week"
            wins.append(_win(key, w.get("used_percent"), w.get("resets_at")))
    return set_engine_limits("codex", wins, "codex-session")


def refresh_gemini_limits(force: bool = False) -> dict | None:
    now = time.time()
    if not force and now - state._LIMITS_STATE["gemini_at"] < 90:
        return None
    state._LIMITS_STATE["gemini_at"] = now
    groups, _err = _fetch_agy_quota()
    if not groups:
        return None
    grp = next((g for g in groups if (g.get("name") or "").lower().startswith("gemini")), groups[0])
    wins = []
    for b in grp.get("buckets") or []:
        if b.get("remaining_pct") is None:
            continue
        key = "5h" if b.get("window") == "5h" else "week"
        rst = None
        if b.get("reset_time"):
            try:
                rst = int(datetime.fromisoformat(b["reset_time"].replace("Z", "+00:00")).timestamp())
            except Exception:
                rst = None
        wins.append(_win(key, 100 - b["remaining_pct"], rst, b.get("description") or ""))
    return set_engine_limits("gemini", wins, "agy usage")


def refresh_limits_after_turn(engine: str, session_id: str) -> None:
    """Refreshes Codex and Gemini limits after a turn; Claude emits them live."""
    def _run():
        try:
            if engine == "codex":
                refresh_codex_limits(session_id or "")
            elif engine == "gemini":
                refresh_gemini_limits(force=True)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()


def get_limits(force: bool = False) -> dict:
    _reload_limits_from_disk()
    try:
        refresh_codex_limits()
    except Exception:
        pass
    try:
        refresh_gemini_limits(force=force)
    except Exception:
        pass
    with state._LIMITS_LOCK:
        _reload_limits_from_disk_locked()
        return {"ok": True, "now": int(time.time()), "engines": dict(state._LIMITS)}


def get_quota_summary(force: bool = False) -> dict:
    """Combineert live Antigravity-quota (90s cache) met Krang's eigen dagelijkse teller per AI."""
    now = time.time()
    if force or state._QUOTA_CACHE["agy"] is None or (now - state._QUOTA_CACHE["at"]) > 90:
        groups, err = _fetch_agy_quota()
        state._QUOTA_CACHE["agy"] = groups
        state._QUOTA_CACHE["error"] = err
        state._QUOTA_CACHE["at"] = now

    with db.get_db() as conn:
        rows = conn.execute(
            """
            SELECT c.engine, COUNT(m.id) AS cnt
            FROM messages m
            JOIN conversations c ON c.id = m.conv_id
            WHERE m.role = 'user' AND m.created_at >= strftime('%s', 'now', 'start of day', 'localtime')
            GROUP BY c.engine
            """
        ).fetchall()
        rev_today = conn.execute(
            "SELECT COUNT(*) FROM code_reviews WHERE reviewed_at >= strftime('%s', 'now', 'start of day', 'localtime')"
        ).fetchone()[0]
    today_turns = {r["engine"]: r["cnt"] for r in rows}
    return {
        "ok": True,
        "updated_at": int(state._QUOTA_CACHE["at"]),
        "antigravity": {
            "groups": state._QUOTA_CACHE["agy"] or [],
            "error": state._QUOTA_CACHE["error"] or "",
        },
        "today": {
            "turns_by_engine": today_turns,
            "reviews": rev_today,
        },
    }
