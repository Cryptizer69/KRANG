#!/usr/bin/env bash
set -euo pipefail

# Krang one-command installer (zero external Python/Node dependencies)

REPO_URL="${KRANG_REPO_URL:-https://github.com/Cryptizer69/krang.git}"
KRANG_DIR="${KRANG_DIR:-$HOME/krang}"
WITH_SYSTEMD=0
WITH_TS_HTTPS=0
WORKSPACE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --systemd) WITH_SYSTEMD=1; shift ;;
    --tailscale-https) WITH_TS_HTTPS=1; shift ;;
    --workspace|-w) WORKSPACE="${2:-}"; shift 2 ;;
    --dir) KRANG_DIR="${2:-}"; shift 2 ;;
    --help|-h)
      cat << 'USAGE'
Usage: install.sh [--systemd] [--tailscale-https] [--workspace PATH] [--dir PATH]
  --systemd          Install & start user systemd service (~/.config/systemd/user/krang.service)
  --tailscale-https  Expose Krang over private Tailscale HTTPS (:8443) for PWA/mobile
  --workspace PATH   Optional workspace directory to write into config.json
  --dir PATH         Install directory (default: ~/krang; skipped if run inside a Krang checkout)
USAGE
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 (3.10+) is required." >&2
  exit 1
fi

PY_VER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PY_OK=$(python3 -c 'import sys; print(int(sys.version_info >= (3, 10)))')
if [[ "$PY_OK" != "1" ]]; then
  echo "Error: Python 3.10+ required (found $PY_VER)." >&2
  exit 1
fi

# Determine install dir (use current repo if already inside it)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$SCRIPT_DIR/server.py" && -d "$SCRIPT_DIR/static" ]]; then
  KRANG_DIR="$SCRIPT_DIR"
  echo "Using existing Krang checkout at $KRANG_DIR"
else
  if ! command -v git >/dev/null 2>&1; then
    echo "Error: git is required to clone Krang." >&2
    exit 1
  fi
  if [[ "$REPO_URL" == *"<your-username>"* ]]; then
    echo "Error: set KRANG_REPO_URL or run install.sh from inside a cloned Krang directory." >&2
    exit 1
  fi
  if [[ -d "$KRANG_DIR/.git" ]]; then
    echo "Updating Krang in $KRANG_DIR..."
    git -C "$KRANG_DIR" pull --ff-only
  else
    echo "Cloning Krang into $KRANG_DIR..."
    git clone "$REPO_URL" "$KRANG_DIR"
  fi
fi

if [[ -n "$WORKSPACE" ]]; then
  WS_ABS=$(python3 -c 'import os,sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$WORKSPACE")
  if [[ ! -d "$WS_ABS" ]]; then
    echo "Error: workspace directory does not exist: $WS_ABS" >&2
    exit 1
  fi
  if [[ ! -f "$KRANG_DIR/config.json" ]]; then
    python3 - "$KRANG_DIR/config.example.json" "$KRANG_DIR/config.json" "$WORKSPACE" << 'PYEOF'
import json, sys
cfg = json.load(open(sys.argv[1], encoding="utf-8"))
cfg["workspace"] = sys.argv[3]
with open(sys.argv[2], "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, indent=2)
    fh.write("\n")
PYEOF
    echo "Created $KRANG_DIR/config.json with workspace=$WORKSPACE"
  fi
fi

echo ""
echo "Detected CLI tools (Python $PY_VER):"
for bin in claude codex agy ollama; do
  if p=$(command -v "$bin" 2>/dev/null); then
    echo "  [OK] $bin -> $p"
  else
    echo "  [  ] $bin (not found)"
  fi
done

# Codex sandbox: Ubuntu 23.10+/24.04 blocks bubblewrap via AppArmor, which makes
# every Codex shell command fail. Check it and offer the (idempotent) fix.
if command -v codex >/dev/null 2>&1 && [[ "$(uname -s)" == "Linux" ]]; then
  SBX="$KRANG_DIR/scripts/codex-sandbox.sh"
  sbx_rc=0; "$SBX" check >/dev/null 2>&1 || sbx_rc=$?
  if [[ "$sbx_rc" == "1" ]]; then
    echo ""
    echo "Codex sandbox is blocked by AppArmor (unprivileged user namespaces restricted)."
    echo "Every Codex shell command will fail until bubblewrap gets an AppArmor profile."
    if [[ -t 0 ]]; then
      read -r -p "Install the AppArmor profile for bubblewrap now (needs sudo)? [Y/n] " sbx_ans
      if [[ -z "$sbx_ans" || "${sbx_ans,,}" == "y" || "${sbx_ans,,}" == "yes" ]]; then
        "$SBX" fix || echo "Warning: fix failed; run manually: $SBX fix" >&2
      else
        echo "Skipped. Run later: $SBX fix"
      fi
    else
      echo "Run: $SBX fix"
    fi
  fi
fi

if [[ "$WITH_SYSTEMD" != "1" ]] && [[ -t 0 ]] && command -v systemctl >/dev/null 2>&1; then
  read -r -p "Install and enable user systemd service (krang.service)? [y/N] " ans
  if [[ "${ans,,}" == "y" || "${ans,,}" == "yes" ]]; then
    WITH_SYSTEMD=1
  fi
fi

if [[ "$WITH_SYSTEMD" == "1" ]]; then
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "Warning: systemctl not found; skipping systemd setup." >&2
  else
    UNIT_DIR="$HOME/.config/systemd/user"
    mkdir -p "$UNIT_DIR"
    cat > "$UNIT_DIR/krang.service" << UNIT
[Unit]
Description=Krang — local AI agent cockpit
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$KRANG_DIR
ExecStart=$(command -v python3) $KRANG_DIR/server.py
Restart=on-failure
RestartSec=3
KillMode=process

[Install]
WantedBy=default.target
UNIT
    systemctl --user daemon-reload
    systemctl --user enable --now krang.service
    echo "Installed and started systemd user service: krang.service"
  fi
fi

TS_IP=""
TS_DNS=""
TS_HTTPS_ACTIVE=0
if command -v tailscale >/dev/null 2>&1; then
  TS_IP=$(tailscale ip -4 2>/dev/null | head -n1 || true)
  TS_DNS=$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("Self",{}).get("DNSName") or "").rstrip("."))' 2>/dev/null || true)
  if tailscale serve status 2>/dev/null | grep -q ':8443'; then
    TS_HTTPS_ACTIVE=1
  fi
  if [[ -n "$TS_IP" && "$TS_HTTPS_ACTIVE" != "1" ]]; then
    if [[ "$WITH_TS_HTTPS" != "1" ]] && [[ -t 0 ]]; then
      read -r -p "Expose Krang over private Tailscale HTTPS (:8443) for desktop/mobile PWA? [y/N] " ts_ans
      if [[ "${ts_ans,,}" == "y" || "${ts_ans,,}" == "yes" ]]; then
        WITH_TS_HTTPS=1
      fi
    fi
    if [[ "$WITH_TS_HTTPS" == "1" ]]; then
      if tailscale serve --bg --https=8443 http://127.0.0.1:${KRANG_PORT:-6969} >/dev/null 2>&1; then
        TS_HTTPS_ACTIVE=1
        echo "Enabled private Tailscale HTTPS on port 8443."
      else
        echo "Note: could not run 'tailscale serve' without elevated permissions."
        echo "      Run manually: sudo tailscale serve --bg --https=8443 http://127.0.0.1:${KRANG_PORT:-6969}"
      fi
    fi
  fi
fi

echo ""
echo "Krang is ready!"
echo "  Local URL: http://127.0.0.1:${KRANG_PORT:-6969}"
if [[ -n "$TS_IP" ]]; then
  echo "  Tailscale HTTP:  http://$TS_IP:${KRANG_PORT:-6969}"
  if [[ "$TS_HTTPS_ACTIVE" == "1" && -n "$TS_DNS" ]]; then
    echo "  Tailscale HTTPS: https://$TS_DNS:8443"
  elif [[ "$TS_HTTPS_ACTIVE" == "1" ]]; then
    echo "  Tailscale HTTPS: enabled on :8443 (tailscale serve)"
  else
    echo "  Enable HTTPS (for iPhone/Brave PWA): tailscale serve --bg --https=8443 http://127.0.0.1:${KRANG_PORT:-6969}"
  fi
fi
if [[ "$WITH_SYSTEMD" != "1" ]]; then
  echo "  Start manually: python3 $KRANG_DIR/server.py"
fi
echo ""
echo "Install as a web app (PWA):"
echo "  Desktop (Chrome/Brave/Edge): open the URL -> click the Install icon in the address bar"
echo "  macOS (Safari):              open the URL -> File -> Add to Dock..."
echo "  iPhone (Safari):             open the HTTPS URL -> Share -> Add to Home Screen"
echo "  Android (Chrome/Brave):      open the URL -> Menu -> Install app"
