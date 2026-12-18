#!/usr/bin/env bash
# Make the Codex CLI sandbox work on Linux distros that restrict unprivileged
# user namespaces via AppArmor (Ubuntu 23.10+, 24.04 LTS and derivatives).
#
# Codex runs every shell command inside bubblewrap (bwrap). With
# kernel.apparmor_restrict_unprivileged_userns=1, bwrap cannot configure its
# network namespace and every command fails with:
#   bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted
#
# The fix is the one Ubuntu itself uses for browsers and Flatpak: an AppArmor
# profile that grants `userns` to bwrap. The profile attaches to the system
# bwrap and to the copy bundled with Codex (any install path), so it survives
# Codex updates and reboots.
#
# Usage:
#   scripts/codex-sandbox.sh check   exit 0 = sandbox works or fix not needed,
#                                    1 = sandbox broken, 2 = cannot test
#   scripts/codex-sandbox.sh fix     install/refresh the profile (idempotent,
#                                    uses sudo), then re-check
set -euo pipefail

PROFILE_NAME="krang-codex-bwrap"
PROFILE_PATH="/etc/apparmor.d/$PROFILE_NAME"
SYSCTL_KEY="/proc/sys/kernel/apparmor_restrict_unprivileged_userns"

read -r -d '' PROFILE_BODY << 'EOF' || true
# Managed by Krang (scripts/codex-sandbox.sh). Lets bubblewrap create user
# namespaces so the Codex CLI sandbox works under Ubuntu's userns restriction.
abi <abi/4.0>,
include <tunables/global>

profile krang-codex-bwrap /{usr/bin/bwrap,usr/local/bin/bwrap,**/codex-resources/bwrap} flags=(unconfined) {
  userns,
  include if exists <local/krang-codex-bwrap>
}
EOF

codex_bin() { command -v codex 2>/dev/null || true; }

restricted() {
  [[ -r "$SYSCTL_KEY" ]] && [[ "$(cat "$SYSCTL_KEY")" == "1" ]]
}

probe() {
  # Runs a no-op inside the real Codex sandbox, from a neutral directory.
  local bin; bin="$(codex_bin)"
  [[ -n "$bin" ]] || return 2
  local out
  # Current CLI: `codex sandbox -- CMD`; older releases: `codex sandbox linux --full-auto -- CMD`.
  out="$(cd /tmp && timeout 30 "$bin" sandbox -- true </dev/null 2>&1)" && return 0
  if grep -q "^Usage: codex sandbox" <<<"$out"; then
    out="$(cd /tmp && timeout 30 "$bin" sandbox linux --full-auto -- true </dev/null 2>&1)" && return 0
  fi
  if grep -qE "RTM_NEWADDR|setting up uid map|Permission denied|Operation not permitted" <<<"$out"; then
    return 1
  fi
  echo "$out" >&2
  return 2
}

cmd_check() {
  if [[ "$(uname -s)" != "Linux" ]]; then echo "ok: not Linux, nothing to do"; return 0; fi
  if [[ -z "$(codex_bin)" ]]; then echo "skip: codex not installed"; return 2; fi
  local rc=0; probe || rc=$?
  case $rc in
    0) echo "ok: Codex sandbox works" ;;
    1) echo "broken: Codex sandbox blocked (AppArmor userns restriction). Fix: $0 fix" ;;
    *) echo "unknown: could not test the Codex sandbox" ;;
  esac
  return $rc
}

cmd_fix() {
  if [[ "$(uname -s)" != "Linux" ]]; then echo "ok: not Linux, nothing to do"; return 0; fi
  if ! restricted; then
    echo "ok: unprivileged user namespaces are not restricted; no profile needed"
    cmd_check
    return $?
  fi
  if [[ -n "$(codex_bin)" ]] && probe 2>/dev/null; then
    echo "ok: Codex sandbox already works; nothing to change"
    return 0
  fi
  if ! command -v apparmor_parser >/dev/null 2>&1; then
    echo "error: apparmor_parser not found" >&2; return 1
  fi
  local SUDO=""; [[ $EUID -eq 0 ]] || SUDO="sudo"
  if [[ -f "$PROFILE_PATH" ]] && [[ "$(cat "$PROFILE_PATH")" == "$PROFILE_BODY" ]]; then
    echo "profile $PROFILE_PATH already up to date"
  else
    printf '%s\n' "$PROFILE_BODY" | $SUDO tee "$PROFILE_PATH" >/dev/null
    echo "wrote $PROFILE_PATH"
  fi
  $SUDO apparmor_parser -r "$PROFILE_PATH"
  cmd_check
}

case "${1:-check}" in
  check) cmd_check ;;
  fix) cmd_fix ;;
  *) echo "usage: $0 check|fix" >&2; exit 64 ;;
esac
