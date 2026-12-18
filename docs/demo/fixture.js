// Fictional content for documentation screenshots. No live workspace or account data.
window.fetch = async () => { throw new Error("The documentation demo is offline."); };
window.addEventListener("error", (event) => {
  document.documentElement.dataset.demoError = event.message;
});
window.addEventListener("unhandledrejection", (event) => {
  document.documentElement.dataset.demoError = String(event.reason);
});

document.addEventListener("DOMContentLoaded", async () => {
  try {
    const now = Math.floor(Date.now() / 1000);
    state.config = { app_name: "Krang", workspace_name: "demo-workspace", snippets_dir: "", obsidian_vault: "" };
    state.engines = [
      { id: "claude", label: "Claude", available: true },
      { id: "codex", label: "Codex", available: true },
      { id: "gemini", label: "Gemini", available: true },
      { id: "local", label: "Local", available: true },
    ];
    state.topics = [
      { id: "product", label: "Product" },
      { id: "engineering", label: "Engineering" },
      { id: "research", label: "Research" },
    ];
    state.models = { claude: [{ id: "", label: "Default (CLI)" }] };
    state.conversations = [
      { id: "launch", title: "Ship a smaller first release", engine: "claude", topic: "product", pinned: true, updated_at: now },
      { id: "onboarding", title: "Review the onboarding flow", engine: "codex", topic: "engineering", updated_at: now - 900 },
      { id: "models", title: "Compare local models", engine: "gemini", topic: "research", updated_at: now - 3600 },
      { id: "release", title: "Draft the release notes", engine: "claude", topic: "product", updated_at: now - 86400 },
      { id: "api", title: "Map the API endpoints", engine: "codex", topic: "engineering", updated_at: now - 90000 },
      { id: "notes", title: "Organize research notes", engine: "local", topic: "research", updated_at: now - 180000 },
    ];
    state.activeId = "launch";
    state.activeConv = state.conversations[0];
    state.engine = "claude";
    state.vaultIsGit = true;
    state.limits = { claude: { updated_at: now, windows: [
      { key: "5h", used_pct: 18 }, { key: "week", used_pct: 34 },
    ] } };
    state.pinnedContext.launch = ["projects/notes.md"];
    applySettings({ review_auto: true, review_models: ["claude", "codex"], permission_mode: "workspace", verbosity: "concise", suggestions_enabled: false });
    renderEnginePills();
    renderTopicBar();
    renderSidebar();
    syncTopbarControls(state.activeConv);
    renderPinnedContextBar();

    const command = "python3 -m unittest discover -s tests -v";
    const reviews = { [snippetHash(command)]: {
      verdict: "OK", reviewer: "Codex", reviewer_short: "Codex", reviewer_count: 1,
      main_engine: "claude", summary: "Runs the project's test suite. Review test code before executing it.",
    } };
    const messages = [
      { id: 1, role: "user", content: "Turn @projects/notes.md into a small release checklist. Keep the scope tight and flag the next decision." },
      { id: 2, role: "assistant", content: [
        "Saved **launch-plan.md** with a focused first release.",
        "### Keep the first release small",
        "- One clear onboarding flow.\n- A working export before more integrations.\n- A short checklist with a named next step.",
        "Run the smoke tests before sharing the build:",
        "```bash\n" + command + "\n```",
        "**Next decision:** invite a small test group, or finish the export first?",
      ].join("\n\n"),
        tools: [
          { icon: "📄", label: "Read", detail: "projects/notes.md", state: "done" },
          { icon: "✎", label: "Write", detail: "projects/launch-plan.md", state: "done" },
        ],
        changed_files: [{ path: "projects/launch-plan.md", action: "created" }],
        can_undo: true, snippet_reviews: reviews,
        review: { verdict: "OK", reviewer: "Codex", text: "The command runs the local test suite. Check the test code before running it.", snippet_reviews: reviews },
      },
    ];
    state.activeMessages = messages;
    for (const message of messages) appendMessageEl(message, { skipScroll: true });

    showArtifact({ path: "projects/launch-plan.md", name: "launch-plan.md", mtime: now,
      related_chats: [], content: [
        "# Launch plan",
        "A small release with a clear next step.",
        "## First release",
        "- [x] Define the core workflow\n- [x] Write the onboarding copy\n- [ ] Run the smoke tests\n- [ ] Verify Markdown export",
        "## Deliberately later",
        "Team accounts, billing and extra integrations can wait until the core workflow feels useful.",
        "## Next decision",
        "**Finish export before inviting testers.** Keep the first test group small and collect feedback in one place.",
        "## Done means",
        "Someone new can open a workspace, complete one task and take the result with them.",
      ].join("\n\n"),
    });
    if (window.innerWidth <= 980) setArtifactPaneOpen(false);
    $("#vault-status").textContent = "git: 1 change";
    $("#app-meta").textContent = "Demo workspace";
    $("#input").placeholder = "Ask a follow-up or add another @file…";
    // Headless virtual time can stall fonts.ready and requestAnimationFrame; never wait on them unbounded.
    await Promise.race([document.fonts.ready, new Promise((resolve) => setTimeout(resolve, 1000))]);
    await new Promise((resolve) => setTimeout(resolve, 100));
    $("#messages").scrollTop = 0;
    $("#art-body").scrollTop = 0;
    document.documentElement.dataset.demoReady = "true";
  } catch (error) {
    document.documentElement.dataset.demoError = String(error.stack || error);
  }
});
