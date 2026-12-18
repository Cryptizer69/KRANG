# Security Policy

## Threat Model & Architecture

Krang is a **single-user local cockpit** that orchestrates local CLI coding agents (`claude`, `codex`, `agy`) and OpenAI-compatible endpoints against a local workspace.

By design:
- **Local / private overlay binding & automatic token:** Krang binds only to `127.0.0.1` and private **Tailscale** or **NetBird** overlay IPs by default. Loopback and the mesh address ranges trusted by Krang can be used without a token; access to that private network is part of the trust boundary. For other bind addresses, Krang generates and persists a mandatory `api_token` in `config.json` (`chmod 600`). Set a token explicitly when you want authentication on your private network too. Never bind Krang to `0.0.0.0` or expose it to the public internet without TLS and a token.
- **DNS-rebinding, CSRF & origin checks:** All requests validate the `Host` header against an explicit allowlist of local/overlay hostnames and IPs (returning `421` otherwise). Mutating endpoints (`POST`, `PUT`, `PATCH`, `DELETE`) verify same-origin `Origin`/`Host` headers and block `Sec-Fetch-Site: cross-site`.
- **Workspace & upload sandboxing:** File read/write/diff endpoints enforce strict path resolution inside the configured workspace and reject symlinks or path traversal outside it; `PUT /api/config` restricts workspace selection to non-hidden subdirectories inside `$HOME`. All files served from `/uploads/` (and `/api/vault/raw` images) include `Content-Security-Policy: default-src 'none'; sandbox`, and non-media/non-PDF uploads are forced to download via `Content-Disposition: attachment`. BYOM `api_key_env` references are restricted to `*_API_KEY` variable names.
- **Execution modes:** Use `readonly` or `guarded` (plan-then-approve) on untrusted prompts or repositories; use `workspace` (Autonomous) only when you intend to let the agent act without per-action approval. Claude uses its auto-mode permission checks; Codex and Gemini use their respective sandboxes.
- **AI Code Guard:** Second-model reviews run read-only with no tools or write access, helping catch destructive commands, prompt injection, or accidental exposure before you copy-paste. It is a defense-in-depth aid, not a substitute for reviewing commands yourself.

## Reporting a Vulnerability

If you discover a security issue in Krang, please do **not** open a public issue with exploit details first. Instead, contact the maintainers privately via GitHub Security Advisories (once enabled on the repository) with:
1. A clear description of the vulnerability and affected endpoint/function.
2. Minimal reproduction steps or a proof of concept.
3. Suggested mitigation, if known.
