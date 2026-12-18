<p align="center">
  <img src="static/krang-logo.svg" width="80" alt="Krang logo" />
</p>

<h1 align="center">KRANG</h1>
<p align="center"><strong>Your agents, in one local workspace.</strong></p>
<p align="center">Claude · Codex · Gemini · Local models</p>

Krang is a self-hosted web interface for AI agents that work in your own files: an Obsidian vault, a folder of Markdown notes or a Git repository. The agents write straight into that workspace, and you watch the result appear beside the chat. Every change stays visible in Git and can be undone. Keep conversations, file changes and a second model's review in one place, and pick up the same session from your desktop or phone.

<p align="center"><a href="#get-started">Get started</a> · <a href="#choose-how-agents-work">Execution modes</a> · <a href="docs/configuration.md">Configuration</a> · <a href="SECURITY.md">Security</a></p>

![Krang showing a conversation, a Codex review and a Markdown checklist beside the chat](docs/images/krang-desktop.png)

*The real interface with a fictional demo workspace. Chats, review results and usage indicators are sample data.*

## Built for your notes and repos

Most chat tools keep their output inside the chat. Krang turns that around: the workspace is the product and the chat is how you work on it.

- **Your vault is the workspace.** Point Krang at an Obsidian vault, a notes folder or a repository. Agents run inside that folder, so they read and write your real files and follow the instruction files their CLI already supports there, such as `CLAUDE.md` or `AGENTS.md`.
- **See edits as they happen.** When an agent creates or changes a Markdown file, it opens in the side pane during the turn, fully rendered.
- **Obsidian-style Markdown.** `[[wikilinks]]` and embedded images (`![[image.png]]`) resolve within the workspace, and task-list checkboxes can be ticked directly in the pane.
- **Files remember their conversations.** Each file shows which chats worked on it, so you can jump back to the reasoning behind a change.
- **Open in Obsidian.** Set your vault name and every file gets a button that opens it in Obsidian.
- **Git as the safety net.** In a Git workspace the sidebar shows uncommitted changes. Inspect the diff of any file, revert a file to its last commit, or **Undo turn** to roll back everything a single agent turn wrote. Committing and pushing (to GitHub or anywhere else) stays in your hands.

## What you can do

- **Choose the agent for the task.** Use Claude, Codex or Gemini through their CLI tools. Hand a conversation to another engine with recent conversation context carried over.
- **Work alongside your files.** Browse and search the workspace, attach `@files` and pin context that travels with every message in a chat.
- **Get a second opinion on commands.** AI Code Guard asks other configured models to review code blocks. Findings appear beside the code, with actions to request a fix.
- **Use local models.** Connect Ollama or LM Studio through the Local engine, using the Codex CLI as the agent harness. Other OpenAI-compatible endpoints can join as BYOM chat models.
- **Keep several tasks moving.** Organize chats by topic, queue a follow-up and switch engines when a provider hits its limit.
- **Continue on your phone.** Open the same workspace over a private connection, install the web app and share links, documents or screenshots into a conversation.

Krang's backend uses the **Python standard library**. The frontend is **plain HTML, CSS and JavaScript**. There is no npm build step or Python package installation for the app itself. Install and authenticate the agent tools or model endpoints you want to use separately.

## Get started

You need **Python 3.10+**, Git and access to this repository. Have at least one supported CLI agent installed and signed in, or configure a model endpoint during setup. Choose an existing folder for your workspace.

**Run in: a terminal on the machine that will host Krang**
```bash
git clone https://github.com/Cryptizer69/krang.git
cd krang
python3 server.py --workspace ~/my-notes
```

Replace `~/my-notes` with your workspace folder. Open **http://127.0.0.1:6969**. The first-run wizard helps you choose the workspace and available engines.

To run Krang as a Linux systemd user service:

**Run in: a terminal inside the Krang checkout on the host machine**
```bash
./install.sh --systemd --workspace ~/my-notes
```

Already using an AI coding assistant? Ask it to read [`AGENTS.md`](AGENTS.md) and install Krang for your workspace.

## Choose how agents work

**Humans in control** means choosing the execution mode, seeing tool activity and having a way to undo file changes.

| Mode | What happens |
| --- | --- |
| **Read-only** | The agent runs in its planning or read-only mode to inspect and advise. |
| **Plan first** | The agent proposes a plan, AI Code Guard reviews it, and you choose **Approve & execute** before execution. |
| **Autonomous** | The agent works immediately within its engine's permission system. There are no per-action approval prompts. This is the default. |

Permission boundaries differ by engine. Codex uses a filesystem sandbox; Gemini uses its sandbox; Claude uses Claude Code's auto-mode checks and your own settings. Blocked tool calls are marked in the activity log. [See the exact modes and prerequisites](docs/configuration.md#execution-modes).

In a Git workspace, **Undo turn** can restore files changed during a writing turn. It skips files changed since that turn. Snapshots are temporary and can expire when Git garbage-collects them.

Treat AI Code Guard as an additional review. Inspect commands yourself, especially when they affect data or systems outside the workspace.

## Desktop and phone

<p align="center"><img src="docs/images/krang-mobile.png" width="280" alt="Krang's responsive chat view on a phone, using the same fictional demo conversation" /></p>

Use a private connection such as Tailscale or NetBird to reach your host. HTTPS enables the browser features needed for the mobile web app. **Settings → Integrations → Network** includes installation and phone-sharing instructions.

The workspace stays on the host machine. Cloud agents and remote model endpoints receive the prompts and file context you send them. The Local engine uses a model served on your own machine; its tool use depends on the selected model.

## Configuration and development

- [Configuration](docs/configuration.md): workspace options, model connections, permissions, networking and sandbox troubleshooting.
- [Security](SECURITY.md): the single-user trust model and reporting vulnerabilities.
- [Contributing](CONTRIBUTING.md): development principles and checks.
- [Documentation screenshots](docs/screenshots.md): reproduce these images with fictional data and no live account access.

Krang is an early project under active development.

## License

[MIT](LICENSE).
