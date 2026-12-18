# Configuration

Start with `config.example.json`. Copy it to `config.json` in the Krang checkout and change the fields you need. `config.json`, `data/` and `uploads/` are local and gitignored. Many settings are also available in the web interface.

## Workspace and interface

| Field | Purpose |
| --- | --- |
| `workspace` | Existing folder containing your notes or project. Also accepts `--workspace` or `KRANG_WORKSPACE`. |
| `snippets_dir` | Optional workspace subfolder for copy-paste runbooks. Leave empty to disable. |
| `playbooks_dir` | Optional workspace subfolder of Markdown task presets. Presets with matching IDs override the built-in ones. |
| `obsidian_vault` | Optional vault name for **Open in Obsidian** links. |
| `topics_mode` | Discover workspace folders with `auto`, or supply topics with `manual`. |
| `default_permission_mode` | `readonly`, `guarded` or `workspace`. The UI calls these Read-only, Plan first and Autonomous. |
| `extra_commands` | Extra program names to recognize in copyable command snippets. |
| `extra_review_rules` | Additional rules for AI Code Guard. |
| `topic_default_prompts` | Optional starter prompts by topic. |
| `port` | Server port; defaults to `6969`. Also accepts `KRANG_PORT`. |

The web configuration editor accepts non-hidden workspace subdirectories under your home folder. Workspace file APIs reject path traversal and symlinks that escape the workspace.

## Agents and models

CLI agents use the tools and account authentication installed on the host: `claude`, `codex` and `agy` for Gemini. Krang reads their model catalogs where available. `engine_models` can override the list for an engine. **Re-check** in Integrations refreshes detected tools and models.

The **Local** engine uses the Codex CLI as its tool-running harness with Ollama or LM Studio as the model provider. Install Codex and run the local model server. Merge the following fields into `config.json`, using a model installed on that server.

**Edit in: `config.json` inside the Krang checkout on the host machine**
```json
{
  "local_agent": {
    "provider": "ollama",
    "model": "your-tool-capable-model"
  }
}
```

Use `lmstudio` for LM Studio. The provider defaults point to local servers. Local-model tool use varies by model and is not guaranteed by Krang.

**Bring Your Own Model (BYOM)** connects to an OpenAI-compatible `/chat/completions` endpoint. BYOM can chat and read workspace context attached with `@file`; it does not edit files or run commands. Configure it under **Settings → Bring Your Own Model**, or in `byom_models`. Prefer `api_key_env` references over plaintext credentials; accepted variable names must end in `_API_KEY`.

## Execution modes

Krang runs CLI agents headless. These are the boundaries it requests from each engine:

| Mode | Claude | Codex / Local | Gemini (`agy`) |
| --- | --- | --- | --- |
| Read-only (`readonly`) | `--permission-mode plan` | `sandbox_mode="read-only"` | `--mode plan` |
| Plan first (`guarded`) | Planning mode | Read-only sandbox | Planning mode |
| Autonomous (`workspace`) | `--permission-mode auto` | `approval_policy="never"`, `sandbox_mode="workspace-write"` | `--dangerously-skip-permissions --sandbox` |

Plan first adds an AI Code Guard review and a user approval step before execution. Autonomous has no per-action approval step. Claude's auto-mode behavior depends on your Claude Code settings; Codex uses its filesystem sandbox; Gemini's sandbox needs Docker or Podman. Check the installed CLI's requirements on your host.

The former `auto` configuration mode has been removed. Existing values fall back to `workspace`.

In Git workspaces, snapshots before and after writing turns support **Undo turn**. Krang uses its own index, leaves the user's Git index and HEAD alone, and skips files edited since the turn. Git may prune the unreferenced snapshot objects; these are a temporary recovery tool, not a backup.

## Codex sandbox troubleshooting

On hosts where AppArmor blocks bubblewrap, Codex commands can fail with `bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted`. The installer offers a targeted fix, and Integrations reports the check result.

**Run in: a terminal inside the Krang checkout on the host machine**
```bash
scripts/codex-sandbox.sh check
```

If the check reports the AppArmor problem, the helper can install the `krang-codex-bwrap` profile. This step requires sudo. It grants user-namespace support to the system and bundled bubblewrap binaries; Krang checks whether the profile needs updating.

**Run in: a terminal inside the Krang checkout on the host machine**
```bash
scripts/codex-sandbox.sh fix
```

## Private access and phone sharing

Krang normally binds to loopback and detected private overlay addresses. `bind` or `KRANG_BIND` can override binding. Keep the host accessible only to trusted users: Krang is a single-user application.

Loopback and Krang's trusted mesh address ranges do not require a token by default. For other bind addresses the app generates an access token. Set `api_token` or `KRANG_TOKEN` explicitly if you want authentication on the private network as well. See [the security model](../SECURITY.md).

For HTTPS over a private Tailscale connection:

**Run in: a terminal on the machine hosting Krang, with Tailscale installed**
```bash
tailscale serve --bg --https=8443 http://127.0.0.1:6969
```

Use **Settings → Integrations → Network** for the current address, web-app installation instructions and the phone-sharing URL. `POST /api/share` accepts text, links and attachments. `share_engines` chooses the order of available engines; `share_models` selects a model per engine; `share_prompt` adds a standing instruction for incoming shares.

## Running as a service

The installer provides a systemd user service. Keep `KillMode=process` so detached turn workers survive a web-server restart. The server reattaches to running workers on startup.

**Run in: a terminal on the Krang host, as the user who installed the service**
```bash
systemctl --user status krang
```
