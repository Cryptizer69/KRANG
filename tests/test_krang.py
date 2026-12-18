import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

_TMP_BOOT = tempfile.TemporaryDirectory(prefix="krang-test-boot-")
os.environ.setdefault("KRANG_WORKSPACE", _TMP_BOOT.name)

import server  # noqa: E402
from krang import db, http_handler, models, playbooks, prompts, review, state, turns, vault, worker  # noqa: E402


class KrangBaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_obj = tempfile.TemporaryDirectory(prefix="krang-tests-")
        cls.tmp = Path(cls.tmp_obj.name)
        cls.vault = cls.tmp / "vault"
        cls.data = cls.tmp / "data"
        cls.runs = cls.data / "runs"
        cls.uploads = cls.tmp / "uploads"
        for d in (cls.vault, cls.data, cls.runs, cls.uploads):
            d.mkdir(parents=True, exist_ok=True)

        (cls.vault / "general").mkdir()
        (cls.vault / "general" / "note.md").write_text("# Hello\n\n```bash\necho hi\n```\n", encoding="utf-8")
        (cls.vault / "snippets").mkdir()
        (cls.vault / "snippets" / "step.md").write_text("# Step\n\nls -la\n", encoding="utf-8")
        (cls.vault / "icon.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', encoding="utf-8")
        (cls.vault / ".git").mkdir()
        (cls.vault / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (cls.vault / "node_modules").mkdir()
        (cls.vault / "node_modules" / "pkg.js").write_text("module.exports = {};\n", encoding="utf-8")

        cls.outside = cls.tmp / "outside.txt"
        cls.outside.write_text("secret", encoding="utf-8")
        os.symlink(cls.outside, cls.vault / "escape_link.txt")

        cls._orig = {
            "VAULT_DIR": state.VAULT_DIR,
            "DATA_DIR": state.DATA_DIR,
            "RUNS_DIR": state.RUNS_DIR,
            "UPLOADS_DIR": state.UPLOADS_DIR,
            "DB_PATH": state.DB_PATH,
            "LIMITS_FILE": state.LIMITS_FILE,
            "CONFIG_PATH": state.CONFIG_PATH,
            "CONFIG": dict(state.CONFIG),
            "API_TOKEN": state.API_TOKEN,
            "ALLOWED_HOSTS": set(state.ALLOWED_HOSTS),
            "SNIPPETS_DIR_NAME": state.SNIPPETS_DIR_NAME,
            "SNIPPETS_DIR": state.SNIPPETS_DIR,
            "PLAYBOOKS_DIR_NAME": state.PLAYBOOKS_DIR_NAME,
            "PLAYBOOKS_DIR": state.PLAYBOOKS_DIR,
            "_LIMITS": dict(state._LIMITS),
            "_LIMITS_MTIME": state._LIMITS_MTIME,
        }

        state.VAULT_DIR = cls.vault.resolve()
        state.DATA_DIR = cls.data
        state.RUNS_DIR = cls.runs
        state.UPLOADS_DIR = cls.uploads
        state.DB_PATH = cls.data / "test.db"
        state.LIMITS_FILE = cls.data / "limits.json"
        state.CONFIG_PATH = cls.tmp / "config.json"
        state.API_TOKEN = ""
        state.SNIPPETS_DIR_NAME = "snippets"
        state.SNIPPETS_DIR = cls.vault / "snippets"
        state.PLAYBOOKS_DIR_NAME = ""
        state.PLAYBOOKS_DIR = None
        state._LIMITS = {}
        state._LIMITS_MTIME = 0
        db.init_db()

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._orig.items():
            setattr(state, k, v)
        cls.tmp_obj.cleanup()
        _TMP_BOOT.cleanup()


class UnitTests(KrangBaseTest):
    def test_safe_vault_path_allows_valid_and_blocks_escapes(self):
        p = vault.safe_vault_path("general/note.md")
        self.assertEqual(p, (self.vault / "general" / "note.md").resolve())

        for bad in ("", "../outside.txt", "general/../../outside.txt", "escape_link.txt", ".git/config", "node_modules/pkg.js"):
            with self.assertRaises(ValueError, msg=f"Expected rejection for {bad!r}"):
                vault.safe_vault_path(bad)

    def test_sanitize_attachments_blocks_paths_outside_uploads(self):
        good = self.uploads / "shot.png"
        good.write_bytes(b"\x89PNG\r\n\x1a\n")
        cleaned = vault._sanitize_attachments([
            {"name": "shot.png", "path": str(good)},
            {"name": "passwd", "path": "/etc/passwd"},
            {"name": "escape", "path": str(self.uploads / ".." / "outside.txt")},
            "not-a-dict",
        ])
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0]["path"], str(good.resolve()))

    def test_local_engine_uses_codex_harness_with_local_provider(self):
        cmd = turns.build_engine_command("local", "hi", "workspace", model="qwen2.5-coder:14b")
        self.assertEqual(cmd[1], "exec")
        self.assertIn('model_provider="%s"' % state.LOCAL_PROVIDER, cmd)
        self.assertIn('sandbox_mode="workspace-write"', cmd)
        self.assertEqual(cmd[cmd.index("-m") + 1], "qwen2.5-coder:14b")
        resumed = turns.build_engine_command("local", "hi", "readonly", model="m", session_id="sid")
        self.assertEqual(resumed[1:3], ["exec", "resume"])
        self.assertIn('sandbox_mode="read-only"', resumed)
        self.assertIn('model_provider="%s"' % state.LOCAL_PROVIDER, resumed)

    def test_extra_commands_are_cleaned_and_recognised(self):
        self.assertEqual(state._clean_command_words(["zfs", "zfs", "bad word", "rm;x", 5, "immich-go"]), ["zfs", "5", "immich-go"])
        self.assertEqual(state._clean_command_words("zfs"), [])
        self.assertTrue(vault.looks_like_command("kubectl get pods") if hasattr(vault, "looks_like_command") else vault.CMD_LINE_RE.match("kubectl get pods"))
        self.assertIsNone(vault.CMD_LINE_RE.match("gewone zin zonder commando"))

    def test_same_origin_host(self):
        self.assertTrue(state._same_origin_host("http://127.0.0.1:8788", "127.0.0.1:8788"))
        self.assertTrue(state._same_origin_host("http://localhost:8788", "127.0.0.1:8788"))
        self.assertTrue(state._same_origin_host("https://krang.tail.ts.net:8443", "krang.tail.ts.net:8443"))
        self.assertFalse(state._same_origin_host("https://evil.example", "127.0.0.1:8788"))
        self.assertFalse(state._same_origin_host("null", "127.0.0.1:8788"))

    def test_snippet_extraction_hashing_and_reviews(self):
        md = "Text\n```bash\necho one\n```\n\n```python\nprint(2)\n```\n"
        snips = vault.extract_copy_snippets(md, detect_commands=False)
        self.assertEqual(snips, ["echo one", "print(2)"])

        parsed = review.parse_block_verdicts("BLOCK 1: OK - safe\nBLOCK 2: CAUTION - check input\n")
        self.assertEqual(parsed[1]["verdict"], "OK")
        self.assertEqual(parsed[2]["verdict"], "CAUTION")
        self.assertEqual(review.strictest_verdict(["OK", "DO NOT RUN", "CAUTION"], "OK"), "DO NOT RUN")

        rev = {
            "verdict": "CAUTION",
            "reviewer": "Codex (GPT)",
            "reviewer_engine": "codex",
            "reviewer_engines": ["codex"],
            "reviewer_count": 1,
            "text": "Review summary",
            "block_verdicts": parsed,
        }
        saved = review.save_snippet_reviews(snips, rev, main_engine="claude")
        h1, h2 = vault.snippet_hash("echo one"), vault.snippet_hash("print(2)")
        self.assertEqual(saved[h1]["verdict"], "OK")
        self.assertEqual(saved[h2]["verdict"], "CAUTION")

        fetched = vault.lookup_snippet_reviews(snips)
        self.assertEqual(fetched[h1]["verdict"], "OK")
        self.assertEqual(fetched[h2]["verdict"], "CAUTION")

    def test_parse_multipart_form(self):
        boundary = "----KrangBoundary123"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="text"\r\n\r\n'
            "hello world\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="pic.png"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode("utf-8") + b"\x89PNG\r\n\x1a\n" + f"\r\n--{boundary}--\r\n".encode("utf-8")
        fields, files = vault._parse_multipart_form(f"multipart/form-data; boundary={boundary}", body)
        self.assertEqual(fields["text"], "hello world")
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0][0], "pic.png")
        self.assertTrue(files[0][1].startswith(b"\x89PNG"))

    def test_pid_alive_and_limits_reload(self):
        self.assertTrue(worker._pid_alive(os.getpid()))
        self.assertFalse(worker._pid_alive(-1))
        self.assertFalse(worker._pid_alive(9999999))

        models.set_engine_limits("claude", [{"key": "5h", "used_pct": 12.5, "resets_at": 2000000000, "note": ""}], "test")
        self.assertTrue(state.LIMITS_FILE.is_file())
        # Simulate external worker updating limits.json on disk
        ext_data = {"claude": {"windows": [{"key": "5h", "used_pct": 42.0, "resets_at": 2000000000, "note": ""}], "updated_at": 123, "source": "worker"}}
        state._LIMITS = {}
        state._LIMITS_MTIME = 0
        state.LIMITS_FILE.write_text(json.dumps(ext_data), encoding="utf-8")
        lim = models.get_limits(force=False)
        self.assertEqual(lim["engines"]["claude"]["windows"][0]["used_pct"], 42.0)

    def test_parse_agy_models_output(self):
        raw = (
            "Fetching available models...\n"
            "\n"
            "gemini-4-neon-high\tGemini 4 Neon (High)\n"
            "gemini-4-neon-medium\tGemini 4 Neon (Medium)\n"
            "gemini-4-neon-high\tDuplicate Should Ignore\n"
            "invalid-line-without-tab\n"
        )
        parsed = models._parse_agy_models_output(raw)
        self.assertEqual(parsed, [
            {"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)"},
            {"id": "gemini-4-neon-medium", "label": "Gemini 4 Neon (Medium)"},
        ])

    def test_build_claude_catalog(self):
        cat_models = [
            {"id": "claude-opus-5-5", "name": "Opus 5.5", "section": "main"},
            {"id": "claude-fable-5-2", "name": "Fable 5.2", "section": "main", "billing": "usage_credits"},
            {"id": "claude-new-9", "name": "New 9", "section": "main", "min_claude_code_version": "3.0.0"},
            {"id": "claude-opus-4-8", "name": "Opus 4.8", "section": "overflow"},
        ]
        no_extra = {m["id"]: m for m in models._build_claude_catalog(cat_models, (2, 1, 340), False)}
        self.assertTrue(no_extra[""]["available"])
        self.assertTrue(no_extra["claude-opus-5-5"]["available"])
        self.assertFalse(no_extra["claude-fable-5-2"]["available"])
        self.assertIn("usage credits", no_extra["claude-fable-5-2"]["label"])
        self.assertFalse(no_extra["claude-new-9"]["available"])
        self.assertEqual(no_extra["claude-opus-4-8"]["group"], "Older models")
        extra = {m["id"]: m for m in models._build_claude_catalog(cat_models, (2, 1, 340), True)}
        self.assertTrue(extra["claude-fable-5-2"]["available"])

    def test_parse_codex_models(self):
        data = {"models": [
            {"slug": "gpt-hidden", "display_name": "Hidden", "visibility": "hide", "priority": 1},
            {"slug": "gpt-b", "display_name": "GPT B", "visibility": "list", "priority": 3},
            {"slug": "gpt-a", "display_name": "GPT A", "visibility": "list", "priority": 2},
            {"slug": "gpt-old", "display_name": "GPT Old", "visibility": "list", "priority": 4,
             "upgrade": {"model": "gpt-a", "retirement_at": "2026-12-23T20:00:00Z"}},
        ]}
        parsed = models._parse_codex_models(data, "gpt-b")
        self.assertEqual([m["id"] for m in parsed], ["", "gpt-a", "gpt-b", "gpt-old"])
        self.assertEqual(parsed[0]["label"], "Default (CLI) · GPT B")
        self.assertIn("retires 2026-12-23", parsed[3]["label"])
        self.assertEqual(models._parse_codex_models({"models": "junk"}), [])

    def test_engine_models_map_uses_live_codex_list(self):
        live = [{"id": "", "label": "Default (CLI)"}, {"id": "gpt-x", "label": "GPT X"}]
        old_cache = dict(models._DYNAMIC_MODELS_CACHE)
        old_custom = state.CONFIG.get("engine_models")
        try:
            models._DYNAMIC_MODELS_CACHE.update(models={"codex": live}, at=time.time(), loading=False)
            state.CONFIG["engine_models"] = {}
            self.assertEqual(models.get_engine_models_map()["codex"], live)
            state.CONFIG["engine_models"] = {"codex": [{"id": "gpt-pinned", "label": "Pinned"}]}
            self.assertEqual(models.get_engine_models_map()["codex"], [{"id": "gpt-pinned", "label": "Pinned"}])
        finally:
            models._DYNAMIC_MODELS_CACHE.clear()
            models._DYNAMIC_MODELS_CACHE.update(old_cache)
            state.CONFIG["engine_models"] = old_custom

    def test_extract_host_without_port(self):
        self.assertEqual(state.extract_host_without_port("127.0.0.1:8788"), "127.0.0.1")
        self.assertEqual(state.extract_host_without_port("[::1]:8788"), "::1")
        self.assertEqual(state.extract_host_without_port("Myhost.example-tailnet.ts.net.:8443"), "myhost.example-tailnet.ts.net")
        for bad in ("", "   ", "user@127.0.0.1", "127.0.0.1/path", "127.0.0.1?q=1", "127.0.0.1#frag", "bad host"):
            self.assertEqual(state.extract_host_without_port(bad), "", f"Expected empty for {bad!r}")

    def test_auto_token_and_config_permissions(self):
        cfg_file = self.tmp / "sec-config.json"
        orig_cfg_path = state.CONFIG_PATH
        orig_tok = state.API_TOKEN
        orig_cfg = dict(state.CONFIG)
        try:
            state.CONFIG_PATH = cfg_file
            state.API_TOKEN = ""
            state.CONFIG = dict(orig_cfg, api_token="")

            cfg_file.write_text('{"port": 8788}\n', encoding="utf-8")
            cfg_file.chmod(0o644)
            state.tighten_config_permissions()
            self.assertEqual(cfg_file.stat().st_mode & 0o777, 0o600)

            tok_local, gen_local = state.ensure_api_token_for_bind(["127.0.0.1", "::1"])
            self.assertEqual((tok_local, gen_local), ("", False))
            self.assertEqual(state.API_TOKEN, "")

            # Tailscale/mesh bind (100.64.0.0/10) forceert geen token (netwerklaag autenticeert al)
            tok_ts, gen_ts = state.ensure_api_token_for_bind(["127.0.0.1", "100.101.102.103"])
            self.assertEqual((tok_ts, gen_ts), ("", False))
            self.assertEqual(state.API_TOKEN, "")

            # Open LAN / 0.0.0.0 bind verplicht wél automatisch een token
            tok, gen = state.ensure_api_token_for_bind(["127.0.0.1", "192.168.1.50"])
            self.assertTrue(gen)
            self.assertTrue(len(tok) >= 32)
            self.assertEqual(state.API_TOKEN, tok)
            self.assertEqual(cfg_file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(cfg_file.read_text(encoding="utf-8"))["api_token"], tok)

            # Reuses existing persisted token when API_TOKEN is reset before boot
            state.API_TOKEN = ""
            tok2, gen2 = state.ensure_api_token_for_bind(["0.0.0.0"])
            self.assertFalse(gen2)
            self.assertEqual(tok2, tok)

            # save_config_patch preserves api_token
            db.save_config_patch({"obsidian_vault": "vault-keep-token"})
            self.assertEqual(json.loads(cfg_file.read_text(encoding="utf-8"))["api_token"], tok)
        finally:
            state.CONFIG_PATH = orig_cfg_path
            state.API_TOKEN = orig_tok
            state.CONFIG = orig_cfg
            if cfg_file.exists():
                cfg_file.unlink()

    def test_validate_workspace_path_restrictions(self):
        self.assertEqual(state.validate_workspace_path(str(self.vault), allowed_root=self.tmp), self.vault.resolve())
        hidden_dir = self.tmp / ".ssh"
        hidden_dir.mkdir(exist_ok=True)
        nested_hidden = self.tmp / "vault" / ".hidden"
        nested_hidden.mkdir(exist_ok=True)
        outside_dir = Path("/tmp")
        link_escape = self.tmp / "escape_dir_link"
        if not link_escape.exists():
            os.symlink(outside_dir, link_escape)
        for bad in ("", "/", str(self.tmp), str(hidden_dir), str(nested_hidden), str(link_escape)):
            with self.assertRaises(ValueError, msg=f"Expected rejection for {bad!r}"):
                state.validate_workspace_path(bad, allowed_root=self.tmp)

    def test_byom_api_key_env_restriction(self):
        orig_settings = db.get_settings(include_secrets=True)
        try:
            for bad_env in ("GH_TOKEN", "KRANG_TOKEN", "HOME", "OPENAI_SECRET"):
                with self.assertRaises(ValueError, msg=f"Expected rejection for {bad_env!r}"):
                    db.save_settings({
                        "byom_models": [{"id": "byom-t", "label": "T", "base_url": "http://127.0.0.1:11434/v1", "model": "m", "api_key_env": bad_env}],
                    })

            cleaned = db._clean_byom_list(
                [{"id": "byom-t", "label": "T", "base_url": "http://127.0.0.1:11434/v1", "model": "m", "api_key_env": "GH_TOKEN"}],
                strict_env=False,
            )
            self.assertEqual(cleaned[0]["api_key_env"], "")

            saved = db.save_settings({
                "byom_models": [
                    {"id": "byom-ok", "label": "OK", "base_url": "http://127.0.0.1:11434/v1", "model": "m", "api_key_env": "OPENAI_API_KEY"},
                    {"id": "byom-none", "label": "None", "base_url": "http://127.0.0.1:11434/v1", "model": "m", "api_key_env": ""},
                ],
            })
            self.assertEqual(saved["byom_models"][0]["api_key_env"], "OPENAI_API_KEY")
            self.assertEqual(saved["byom_models"][1]["api_key_env"], "")

            with self.assertRaises(ValueError):
                turns._byom_request(
                    {"base_url": "http://127.0.0.1:1", "model": "m", "api_key_env": "GH_TOKEN"},
                    [{"role": "user", "content": "hi"}],
                )
        finally:
            db.save_settings({"byom_models": orig_settings.get("byom_models", [])})

    def test_playbooks_builtin_override_and_traversal_guard(self):
        builtins = playbooks.list_playbooks()
        ids = {p["id"] for p in builtins}
        self.assertTrue({"security-audit", "code-review", "red-team", "researcher"}.issubset(ids))
        sec = playbooks.get_playbook("security-audit")
        self.assertEqual(sec["permission_mode"], "readonly")
        self.assertEqual(sec["verbosity"], "detailed")
        self.assertEqual(sec["source"], "builtin")

        pb_dir = self.vault / "playbooks"
        pb_dir.mkdir(exist_ok=True)
        (pb_dir / "security-audit.md").write_text(
            "---\nname: Custom Security\nicon: 🔐\npermission_mode: guarded\nverbosity: concise\n---\nCustom audit steps.\n",
            encoding="utf-8",
        )
        (pb_dir / "custom-plan.md").write_text(
            "---\nname: Custom Plan\n---\nAnalyze carefully.\n",
            encoding="utf-8",
        )
        cfg_file = self.tmp / "pb-config.json"
        orig_cfg_path = state.CONFIG_PATH
        orig_pb_name = state.PLAYBOOKS_DIR_NAME
        orig_pb_dir = state.PLAYBOOKS_DIR
        try:
            state.CONFIG_PATH = cfg_file
            with self.assertRaises(ValueError):
                db.save_config_patch({"playbooks_dir": "../outside"})
            db.save_config_patch({"playbooks_dir": "playbooks"})
            self.assertEqual(state.PLAYBOOKS_DIR_NAME, "playbooks")
            listed = playbooks.list_playbooks()
            by_id = {p["id"]: p for p in listed}
            self.assertEqual(by_id["security-audit"]["name"], "Custom Security")
            self.assertEqual(by_id["security-audit"]["source"], "workspace")
            self.assertEqual(by_id["security-audit"]["permission_mode"], "guarded")
            self.assertEqual(by_id["security-audit"]["rel_path"], "playbooks/security-audit.md")
            self.assertEqual(by_id["custom-plan"]["name"], "Custom Plan")
            self.assertEqual(by_id["custom-plan"]["permission_mode"], "")
        finally:
            state.CONFIG_PATH = orig_cfg_path
            state.PLAYBOOKS_DIR_NAME = orig_pb_name
            state.PLAYBOOKS_DIR = orig_pb_dir
            if cfg_file.exists():
                cfg_file.unlink()


class HttpBaseTest(KrangBaseTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.KrangHandler)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        super().tearDownClass()

    def _req(self, method: str, path: str, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
            hdrs.setdefault("Content-Length", str(len(raw)))
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        status = resp.status
        conn.close()
        return status, resp_hdrs, data



class HttpSmokeTests(HttpBaseTest):
    def test_status_and_conversation_crud_export(self):
        st, _, raw = self._req("GET", "/api/status")
        self.assertEqual(st, 200)
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        self.assertIn("config", payload)
        self.assertIn("port", payload["config"])
        self.assertEqual(payload["settings"]["theme"]["preset"], "kinky_pink")

        st, _, raw = self._req("POST", "/api/conversations", body={"engine": "claude", "topic": "general", "title": "Smoke Test"})
        if st == 400:
            # If claude CLI is not installed in CI, use an enabled BYOM engine temporarily
            db.save_settings({"byom_models": [{"id": "byom-test", "label": "Test", "base_url": "http://127.0.0.1:11434/v1", "model": "test", "enabled": True}]})
            st, _, raw = self._req("POST", "/api/conversations", body={"engine": "byom-test", "topic": "general", "title": "Smoke Test"})
        self.assertEqual(st, 201)
        cid = json.loads(raw)["conversation"]["id"]

        st, _, raw = self._req("GET", f"/api/conversations/{cid}")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["conversation"]["title"], "Smoke Test")

        st, _, raw = self._req("PATCH", f"/api/conversations/{cid}", body={"title": "Renamed Test"})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["conversation"]["title"], "Renamed Test")

        st, hdrs, md_raw = self._req("GET", f"/api/conversations/{cid}/export")
        self.assertEqual(st, 200)
        self.assertIn("# Renamed Test", md_raw.decode("utf-8"))
        self.assertIn("text/markdown", hdrs.get("content-type", ""))

        st, _, _ = self._req("DELETE", f"/api/conversations/{cid}")
        self.assertEqual(st, 200)

    def test_svg_sandbox_csp_and_no_glob_in_vault_raw(self):
        st, hdrs, _ = self._req("GET", "/api/vault/raw?path=icon.svg")
        self.assertEqual(st, 200)
        self.assertIn("image/svg+xml", hdrs.get("content-type", ""))
        self.assertIn("sandbox", hdrs.get("content-security-policy", ""))

        st, _, _ = self._req("GET", "/api/vault/raw?path=*.svg")
        self.assertEqual(st, 404)

    def test_csrf_and_token_auth(self):
        st, _, _ = self._req(
            "POST", "/api/conversations",
            body={"engine": "claude"},
            headers={"Origin": "https://evil.example", "Host": f"127.0.0.1:{self.port}"},
        )
        self.assertEqual(st, 403)

        orig_tok = state.API_TOKEN
        state.API_TOKEN = "super-secret-token"
        try:
            st, _, _ = self._req("GET", "/api/status")
            self.assertEqual(st, 401)

            st, _, _ = self._req("POST", "/api/auth/login", body={"token": "wrong"})
            self.assertEqual(st, 401)

            st, hdrs, _ = self._req("POST", "/api/auth/login", body={"token": "super-secret-token"})
            self.assertEqual(st, 200)
            sc = hdrs.get("set-cookie", "")
            self.assertIn("krang_token=super-secret-token", sc)
            self.assertIn("HttpOnly", sc)
            self.assertIn("SameSite=Strict", sc)

            st, _, _ = self._req("GET", "/api/status", headers={"Authorization": "Bearer super-secret-token"})
            self.assertEqual(st, 200)
        finally:
            state.API_TOKEN = orig_tok

    def test_host_allowlist_blocks_dns_rebinding(self):
        orig_hosts = set(state.ALLOWED_HOSTS)
        try:
            state.ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "myhost.example-tailnet.ts.net"}
            st, _, _ = self._req("GET", "/", headers={"Host": f"evil.example:{self.port}"})
            self.assertEqual(st, 421)
            st, _, _ = self._req("GET", "/api/status", headers={"Host": f"evil.example:{self.port}"})
            self.assertEqual(st, 421)
            st, _, _ = self._req(
                "PATCH", "/api/conversations/00000000-0000-0000-0000-000000000000",
                body={"title": "pwn"},
                headers={"Host": f"evil.example:{self.port}", "Origin": f"http://evil.example:{self.port}"},
            )
            self.assertEqual(st, 421)

            st, _, _ = self._req("GET", "/api/status", headers={"Host": f"127.0.0.1:{self.port}"})
            self.assertEqual(st, 200)
            st, _, _ = self._req("GET", "/api/status", headers={"Host": "myhost.example-tailnet.ts.net:8443"})
            self.assertEqual(st, 200)
        finally:
            state.ALLOWED_HOSTS = orig_hosts

    def test_uploads_xss_sandbox_and_attachment_headers(self):
        files = {
            "page.shtml": b"<!--#exec cmd=\"id\"-->",
            "doc.xht": b"<html xmlns=\"http://www.w3.org/1999/xhtml\"><script>alert(1)</script></html>",
            "pic.svg": b"<svg xmlns=\"http://www.w3.org/2000/svg\"><script>alert(1)</script></svg>",
            "feed.rdf": b"<rdf:RDF xmlns:rdf=\"http://www.w3.org/1999/02/22-rdf-syntax-ns#\"/>",
            "shot.png": b"\x89PNG\r\n\x1a\n",
            "doc.pdf": b"%PDF-1.4\n",
        }
        for name, data in files.items():
            (self.uploads / name).write_bytes(data)

        for name in files:
            st, hdrs, _ = self._req("GET", f"/uploads/{name}")
            self.assertEqual(st, 200, name)
            self.assertEqual(hdrs.get("content-security-policy"), "default-src 'none'; sandbox", name)
            disp = hdrs.get("content-disposition", "")
            if name in ("shot.png", "doc.pdf"):
                self.assertNotIn("attachment", disp, name)
            else:
                self.assertIn("attachment", disp, name)

    def test_put_config_rejects_root_workspace(self):
        st, _, raw = self._req("PUT", "/api/config", body={"workspace": "/"})
        self.assertEqual(st, 400)
        self.assertIn("home directory", json.loads(raw)["error"])

    def test_static_traversal_blocked_and_static_files_served(self):
        st, _, _ = self._req("GET", "/static/style.css")
        self.assertEqual(st, 200)
        st, _, _ = self._req("GET", "/static/js/core.js")
        self.assertEqual(st, 200)
        st, _, _ = self._req("GET", "/static/js/playbooks.js")
        self.assertEqual(st, 200)
        for bad in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/../../etc/passwd", "/static/js/../../server.py"):
            st, _, _ = self._req("GET", bad)
            self.assertEqual(st, 404, bad)

    def test_playbooks_endpoint_and_status(self):
        st, _, raw = self._req("GET", "/api/playbooks")
        self.assertEqual(st, 200)
        pbs = json.loads(raw)["playbooks"]
        self.assertTrue(any(p["id"] == "security-audit" for p in pbs))
        self.assertNotIn("instructions", pbs[0])
        sec = next(p for p in pbs if p["id"] == "security-audit")
        self.assertIn("audit", sec["placeholder"].lower())
        st2, _, raw2 = self._req("GET", "/api/status")
        self.assertEqual(st2, 200)
        self.assertTrue(any(p["id"] == "researcher" for p in json.loads(raw2)["playbooks"]))


FAKE_CLI = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_ARGV"], "w") as fh:
    json.dump(sys.argv[1:], fh)
w = os.environ.get("FAKE_WRITE")
if w:
    with open(w, "w") as fh:
        fh.write("# made by fake cli\\n")
with open(os.environ["FAKE_EVENTS"]) as fh:
    for line in fh:
        sys.stdout.write(line)
sys.stdout.flush()
sys.exit(int(os.environ.get("FAKE_EXIT") or 0))
"""


class TurnPipelineTests(KrangBaseTest):
    """Vangnet voor de beurt-keten: CLI-commando per modus, event-parsing per engine,
    gewijzigde bestanden, wachtrij en Guarded. Draait met een nep-CLI, zonder echte AI."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fake_bin = cls.tmp / "fakebin"
        cls.fake_bin.mkdir()
        cls.fake = cls.fake_bin / "fake-cli"
        cls.fake.write_text(FAKE_CLI, encoding="utf-8")
        cls.fake.chmod(0o755)
        cls._orig_bins = (state.CLAUDE_BIN, state.AGY_BIN, state.CODEX_BIN)
        state.CLAUDE_BIN = state.AGY_BIN = state.CODEX_BIN = str(cls.fake)
        cls._orig_env = {k: os.environ.get(k) for k in ("FAKE_ARGV", "FAKE_EVENTS", "FAKE_WRITE", "FAKE_EXIT")}

    @classmethod
    def tearDownClass(cls):
        state.CLAUDE_BIN, state.AGY_BIN, state.CODEX_BIN = cls._orig_bins
        for k, v in cls._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDownClass()

    def setUp(self):
        db.save_settings({"permission_mode": "workspace"})
        self.argv_file = self.tmp / "argv.json"
        self.events_file = self.tmp / "events.jsonl"
        os.environ["FAKE_ARGV"] = str(self.argv_file)
        os.environ["FAKE_EVENTS"] = str(self.events_file)
        os.environ.pop("FAKE_WRITE", None)
        os.environ.pop("FAKE_EXIT", None)

    def _conv(self, engine="claude", model="", sid=""):
        import uuid
        cid = str(uuid.uuid4())
        now = 1700000000
        with db.get_db() as conn:
            conn.execute(
                "INSERT INTO conversations(id, title, engine, engine_session_id, model, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (cid, "Test", engine, sid, model, now, now),
            )
            row = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        return dict(row)

    def _run(self, conv, events, prompt="hello", perm_override=None):
        self.events_file.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        emitted = []
        out = turns.stream_turn(conv, prompt, [], lambda n, p: emitted.append((n, p)), perm_override=perm_override)
        argv = json.loads(self.argv_file.read_text(encoding="utf-8"))
        return out, argv, emitted

    # --- Claude -----------------------------------------------------------------
    CLAUDE_EVENTS = [
        {"type": "system", "session_id": "sid-1"},
        {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "text"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hel"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "lo"}}},
        {"type": "stream_event", "event": {"type": "content_block_stop"}},
        {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use", "id": "t1", "name": "Bash"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": "{\"command\": \"ls\"}"}}},
        {"type": "stream_event", "event": {"type": "content_block_stop"}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "boom\nmore"}]}},
        {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "text"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Done"}}},
        {"type": "result", "session_id": "sid-2", "result": "ignored because streamed text exists"},
    ]

    def test_claude_workspace_cmd_and_parsing(self):
        conv = self._conv("claude", model="claude-opus-5-5", sid="old-sid")
        (text, sid, tools, changed), argv, emitted = self._run(conv, self.CLAUDE_EVENTS)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "auto")
        self.assertEqual(argv[argv.index("--model") + 1], "claude-opus-5-5")
        self.assertEqual(argv[argv.index("--resume") + 1], "old-sid")
        self.assertEqual(argv[-2], "--")
        self.assertTrue(argv[-1].endswith("hello"))
        self.assertEqual(text, "Hello\n\nDone")
        self.assertEqual(sid, "sid-2")
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0]["id"], "t1")
        self.assertEqual(tools[0]["state"], "error")
        self.assertEqual(tools[0]["detail"], "boom")
        self.assertEqual(changed, [])
        self.assertIn(("delta", {"text": "Hel"}), emitted)

    def test_claude_guarded_is_plan_mode_with_prefix(self):
        db.save_settings({"permission_mode": "guarded"})
        conv = self._conv("claude")
        _, argv, _ = self._run(conv, [{"type": "result", "result": "plan text"}])
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "plan")
        self.assertTrue(argv[-1].startswith(state.GUARDED_PLAN_PREFIX))
        self.assertNotIn("--resume", argv)
        self.assertNotIn("--model", argv)
        # Approve & execute: perm_override workspace geeft weer uitvoerrechten zonder plan-prefix
        _, argv2, _ = self._run(conv, [{"type": "result", "result": "ok"}], perm_override="workspace")
        self.assertEqual(argv2[argv2.index("--permission-mode") + 1], "auto")
        self.assertFalse(argv2[-1].startswith(state.GUARDED_PLAN_PREFIX))

    def test_claude_result_text_used_when_nothing_streamed(self):
        conv = self._conv("claude")
        (text, sid, _, _), _, _ = self._run(conv, [{"type": "result", "session_id": "s9", "result": "Only result"}])
        self.assertEqual(text, "Only result")
        self.assertEqual(sid, "s9")

    def test_claude_api_error_raises(self):
        conv = self._conv("claude")
        with self.assertRaises(RuntimeError) as ctx:
            self._run(conv, [{"type": "result", "is_error": True, "result": "rate limited"}])
        self.assertIn("rate limited", str(ctx.exception))

    def test_nonzero_exit_without_text_raises(self):
        conv = self._conv("claude")
        os.environ["FAKE_EXIT"] = "3"
        with self.assertRaises(RuntimeError):
            self._run(conv, [])

    def test_changed_files_detected(self):
        conv = self._conv("claude")
        os.environ["FAKE_WRITE"] = "general/new-note.md"
        tool = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Write", "input": {"file_path": "general/new-note.md"}}]}}
        (_, _, _, changed), _, emitted = self._run(conv, [tool, {"type": "result", "result": "wrote it"}])
        self.assertEqual(changed, [{"path": "general/new-note.md", "name": "new-note.md", "action": "created"}])
        self.assertTrue(any(n == "artifact" and p.get("path") == "general/new-note.md" for n, p in emitted))

    def test_background_write_not_shown(self):
        # Een bestand dat de agent niet aanraakte (watchscript, Syncthing) neemt het paneel niet over.
        conv = self._conv("claude")
        os.environ["FAKE_WRITE"] = "general/background.md"
        (_, _, _, changed), _, emitted = self._run(conv, [{"type": "result", "result": "nothing"}])
        self.assertEqual(changed, [])
        self.assertFalse(any(n == "artifact" for n, _ in emitted))

    # --- Gemini -----------------------------------------------------------------
    GEMINI_EVENTS = [
        {"event": "init", "conversation_id": "g-1"},
        {"event": "step_update", "step_update": {"step_type": "thinking", "state": "DONE", "step_index": 0, "duration_seconds": 1.5}},
        {"event": "step_update", "step_update": {"step_type": "run_command", "state": "DONE", "step_index": 1,
                                                  "tool_info": {"name": "run_command", "parameters": {"command": "ls"}, "output": "a\nb"}}},
        {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Hi "}},
        {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "there"}},
        {"event": "result", "result": {"status": "SUCCESS", "conversation_id": "g-2", "response": "ignored"}},
    ]

    def test_gemini_cmd_and_parsing(self):
        conv = self._conv("gemini")
        (text, sid, tools, _), argv, _ = self._run(conv, self.GEMINI_EVENTS)
        self.assertIn("--sandbox", argv)
        self.assertIn("--dangerously-skip-permissions", argv)
        self.assertNotIn("--mode", argv)
        self.assertEqual(argv[-2], "-p")
        self.assertEqual(text, "Hi there")
        self.assertEqual(sid, "g-2")
        self.assertEqual([t["id"] for t in tools], ["g-0", "g-1"])
        self.assertEqual(tools[0]["detail"], "1.5s")
        self.assertEqual(tools[1]["state"], "done")
        self.assertIn("a", tools[1]["detail"])

    def test_gemini_readonly_is_plan_sandbox(self):
        db.save_settings({"permission_mode": "readonly"})
        conv = self._conv("gemini")
        _, argv, _ = self._run(conv, [{"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}])
        self.assertEqual(argv[argv.index("--mode") + 1], "plan")
        self.assertNotIn("--dangerously-skip-permissions", argv)

    def test_gemini_failed_status_raises(self):
        conv = self._conv("gemini")
        with self.assertRaises(RuntimeError):
            self._run(conv, [{"event": "result", "result": {"status": "FAILED", "error": "quota"}}])

    # --- Codex ------------------------------------------------------------------
    CODEX_EVENTS = [
        {"type": "thread.started", "thread_id": "x-thread"},
        {"type": "item.started", "item": {"id": "i1", "type": "command_execution", "command": "false"}},
        {"type": "item.completed", "item": {"id": "i1", "type": "command_execution", "command": "false", "exit_code": 1}},
        {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "First"}},
        {"type": "item.completed", "item": {"id": "m2", "type": "agent_message", "text": "Second"}},
    ]

    def test_codex_cmd_and_parsing(self):
        conv = self._conv("codex", model="gpt-x")
        (text, sid, tools, _), argv, _ = self._run(conv, self.CODEX_EVENTS)
        self.assertEqual(argv[0], "exec")
        self.assertNotIn("resume", argv)
        self.assertIn('sandbox_mode="workspace-write"', argv)
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-x")
        self.assertEqual(text, "First\n\nSecond")
        self.assertEqual(sid, "x-thread")
        self.assertEqual(tools[0]["state"], "error")
        self.assertEqual(tools[0]["detail"], "exit 1")

    def test_codex_resume_and_readonly(self):
        db.save_settings({"permission_mode": "guarded"})
        conv = self._conv("codex", sid="x-old")
        _, argv, _ = self._run(conv, [{"type": "item.completed", "item": {"type": "agent_message", "text": "plan"}}])
        self.assertEqual(argv[:2], ["exec", "resume"])
        self.assertIn('sandbox_mode="read-only"', argv)
        self.assertEqual(argv[-2], "x-old")

    def test_auto_mode_no_longer_exists(self):
        self.assertNotIn("auto", state.VALID_PERMISSION_MODES)
        db.save_settings({"permission_mode": "auto"})
        self.assertEqual(db.get_settings()["permission_mode"], "workspace")

    # --- Wachtrij & Guarded -----------------------------------------------------
    def _capture_spawn(self):
        jobs = []
        orig = (worker.spawn_turn_worker, worker._attach_worker_tailer)

        def fake_spawn(job):
            jobs.append(job)
            return {"run_id": "r", "cid": job["cid"]}

        def fake_tailer(info, sub_queue=None, replay_existing=False):
            with state.ACTIVE_LOCK:
                state.ACTIVE_BG_RUNS.pop(info["cid"], None)
            if sub_queue is not None:
                sub_queue.put(("done", {"content": "ok"}))
                sub_queue.put(None)

        worker.spawn_turn_worker = fake_spawn
        worker._attach_worker_tailer = fake_tailer
        self.addCleanup(lambda: (setattr(worker, "spawn_turn_worker", orig[0]), setattr(worker, "_attach_worker_tailer", orig[1])))
        return jobs

    def _drain(self, cid, items):
        jobs = self._capture_spawn()
        state.CONV_QUEUES[cid] = items
        self.assertTrue(worker._drain_queue_if_needed(cid))
        for _ in range(100):
            if jobs:
                break
            import time as _t
            _t.sleep(0.02)
        self.assertEqual(len(jobs), 1)
        return jobs[0]

    def test_queue_turn_follows_guarded(self):
        db.save_settings({"permission_mode": "guarded"})
        conv = self._conv("claude")
        job = self._drain(conv["id"], [{"text": "first"}, {"text": "second"}])
        self.assertTrue(job["is_guarded_plan"])
        self.assertFalse(job["is_share"])
        self.assertIsNotNone(job["user_msg_id"])
        self.assertEqual(job["text"], "first\n\nsecond")
        with db.get_db() as conn:
            row = conn.execute("SELECT role, content FROM messages WHERE id=?", (job["user_msg_id"],)).fetchone()
        self.assertEqual((row["role"], row["content"]), ("user", "first\n\nsecond"))

    def test_queue_turn_in_workspace_is_not_guarded(self):
        conv = self._conv("claude")
        job = self._drain(conv["id"], [{"text": "go"}])
        self.assertFalse(job["is_guarded_plan"])
        self.assertFalse(job["is_share"])

    def test_share_turn_stays_share(self):
        jobs = self._capture_spawn()
        conv = self._conv("claude")
        worker._run_share_turn_bg(conv["id"], "shared", [])
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0]["is_share"])
        self.assertIsNone(jobs[0]["user_msg_id"])
        self.assertFalse(jobs[0]["is_guarded_plan"])

    def test_worker_guarded_plan_is_reviewed(self):
        """run_worker in-process: een Guarded-plan gaat altijd langs de reviewer, ook met review uit."""
        conv = self._conv("claude")
        reviewed = []
        patches = [
            (turns, "stream_turn", lambda *a, **k: ("1. Step one\n2. Step two of the plan", "sid-w", [], [])),
            (review, "pick_reviewers", lambda eng: ["codex"]),
            (review, "run_review", lambda material, eng: reviewed.append(material) or {"verdict": "OK", "summary": "fine"}),
            (review, "save_snippet_reviews", lambda *a, **k: {}),
            (prompts, "generate_ai_title", lambda cid, force=False: ""),
        ]
        origs = [(mod, attr, getattr(mod, attr)) for mod, attr, _ in patches]
        for mod, attr, fn in patches:
            setattr(mod, attr, fn)
        self.addCleanup(lambda: [setattr(mod, attr, orig) for mod, attr, orig in origs])
        events = self.runs / "events-test.jsonl"
        job_path = self.runs / "job-test.json"
        job_path.write_text(json.dumps({
            "run_id": "test", "cid": conv["id"], "user_msg_id": None, "conv": conv,
            "text": "do it", "review_auto": False, "is_guarded_plan": True,
            "events_path": str(events), "active_path": str(self.runs / "active-test.json"),
            "retract_path": str(self.runs / "retract-test"),
        }), encoding="utf-8")
        server.run_worker(job_path)
        evs = [json.loads(l) for l in events.read_text(encoding="utf-8").splitlines() if l.strip()]
        names = [e["event"] for e in evs]
        self.assertIn("done", names)
        self.assertIn("review", names)
        done = next(e["data"] for e in evs if e["event"] == "done")
        self.assertTrue(done["guarded_plan"])
        self.assertEqual(len(reviewed), 1)
        self.assertIn("Proposed plan in Guarded mode", reviewed[0])

    def test_playbook_overrides_and_cli_and_byom_injection(self):
        db.save_settings({"permission_mode": "guarded", "verbosity": "concise"})
        req = worker.parse_chat_request({"message": "audit this", "playbook_id": "security-audit"})
        self.assertEqual(req["playbook_id"], "security-audit")
        conv = self._conv("claude")
        job = worker.build_chat_job(conv["id"], conv, req, 1, "Title")
        self.assertEqual(job["perm_override"], "readonly")
        self.assertEqual(job["verbosity_override"], "detailed")
        self.assertFalse(job["is_guarded_plan"])

        self.events_file.write_text(json.dumps({"type": "result", "result": "audit ok"}) + "\n", encoding="utf-8")
        turns.stream_turn(
            conv, "audit this", [], lambda *a: None,
            perm_override=job["perm_override"],
            verbosity_override=job["verbosity_override"],
            playbook=job["playbook"],
        )
        argv_claude = json.loads(self.argv_file.read_text(encoding="utf-8"))
        self.assertEqual(argv_claude[argv_claude.index("--permission-mode") + 1], "plan")
        self.assertIn("[Krang Playbook: Security Audit]", argv_claude[-1])
        self.assertIn("DETAILED", argv_claude[-1])

        codex_conv = self._conv("codex")
        self.events_file.write_text(
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}) + "\n",
            encoding="utf-8",
        )
        turns.stream_turn(
            codex_conv, "audit this", [], lambda *a: None,
            perm_override=job["perm_override"],
            verbosity_override=job["verbosity_override"],
            playbook=job["playbook"],
        )
        argv_codex = json.loads(self.argv_file.read_text(encoding="utf-8"))
        self.assertIn('sandbox_mode="read-only"', argv_codex)
        self.assertIn("[Krang Playbook: Security Audit]", argv_codex[-1])

        # BYOM system message receives the playbook block
        captured_msgs = []
        class _FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def __iter__(self):
                yield b'data: {"choices":[{"delta":{"content":"done"}}]}\n'
                yield b"data: [DONE]\n"
        orig_req = turns._byom_request
        def fake_byom_req(byom, messages, stream=False, timeout=120):
            captured_msgs.extend(messages)
            return _FakeResp()
        turns._byom_request = fake_byom_req
        self.addCleanup(lambda: setattr(turns, "_byom_request", orig_req))
        db.save_settings({"byom_models": [{"id": "byom-testpb", "label": "T", "base_url": "http://127.0.0.1:11434/v1", "model": "m", "enabled": True}]})
        byom_conv = self._conv("byom-testpb")
        turns.stream_turn(byom_conv, "audit this", [], lambda *a: None, verbosity_override="detailed", playbook=job["playbook"])
        self.assertEqual(captured_msgs[0]["role"], "system")
        self.assertIn("[Krang Playbook: Security Audit]", captured_msgs[0]["content"])


    # --- Denied actions & undo turn ------------------------------------------------
    def test_claude_denials_marked(self):
        conv = self._conv("claude")
        events = [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "d1", "name": "Bash", "input": {"command": "git push"}},
                {"type": "tool_use", "id": "e1", "name": "Bash", "input": {"command": "false"}},
            ]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "d1", "is_error": True,
                 "content": "Permission for this action has been denied by auto mode."},
                {"type": "tool_result", "tool_use_id": "e1", "is_error": True, "content": "exit 1"},
            ]}},
            {"type": "result", "result": "ok", "permission_denials": [
                {"tool_name": "WebFetch", "tool_use_id": "d2", "tool_input": {"url": "https://example.com"}},
            ]},
        ]
        (_, _, tools, _), _, _ = self._run(conv, events)
        by_id = {t["id"]: t for t in tools}
        self.assertEqual(by_id["d1"]["state"], "denied")
        self.assertEqual(by_id["e1"]["state"], "error")
        self.assertEqual(by_id["d2"]["state"], "denied")

    def test_denial_regex_no_false_positive_on_plain_errors(self):
        self.assertFalse(turns.is_denial_text("command not found: foo"))
        self.assertFalse(turns.is_denial_text("exit 1"))
        self.assertTrue(turns.is_denial_text("Claude requested permissions to use Bash, but you haven't granted it yet."))
        self.assertTrue(turns.is_denial_text("touch: cannot touch '/etc/x': Read-only file system"))

    def test_snapshot_and_undo_turn(self):
        import subprocess
        repo = self.tmp / "gitvault"
        repo.mkdir(exist_ok=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "keep.md").write_text("original\n", encoding="utf-8")
        (repo / "edited-later.md").write_text("v1\n", encoding="utf-8")
        (repo / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        orig_vault = state.VAULT_DIR
        state.VAULT_DIR = repo.resolve()
        try:
            conv = self._conv("claude")
            self.events_file.write_text(json.dumps({"type": "result", "result": "ok"}) + "\n", encoding="utf-8")
            os.environ["FAKE_WRITE"] = str(repo / "new.md")
            # Simulate an agent that also edits two existing files and an ignored one during the turn.
            (repo / "keep.md").write_text("original\n", encoding="utf-8")
            snap: dict = {}
            before = vault.snapshot_workspace()
            self.assertTrue(before.get("tree"))
            # Stand-in for the turn: run stream_turn while the fake CLI writes new.md.
            turns_orig = turns._run_cli_turn

            def fake_run(cmd, cid, handle_event, st):
                (repo / "keep.md").write_text("changed by agent\n", encoding="utf-8")
                (repo / "edited-later.md").write_text("v2 by agent\n", encoding="utf-8")
                (repo / "new.md").write_text("new\n", encoding="utf-8")
                (repo / "ignored.txt").write_text("x\n", encoding="utf-8")
                return 0, []
            turns._run_cli_turn = fake_run
            try:
                turns.stream_turn(conv, "hi", [], lambda n, p: None, snapshot_out=snap)
            finally:
                turns._run_cli_turn = turns_orig
            self.assertEqual(set(snap), {"before", "after", "prefix"})
            # User edits one file after the turn: undo must leave it alone.
            (repo / "edited-later.md").write_text("v3 by user\n", encoding="utf-8")
            preview = vault.undo_turn(snap, dry_run=True)
            self.assertEqual(preview["restored"], ["keep.md"])
            self.assertEqual(preview["removed"], ["new.md"])
            self.assertEqual([s["path"] for s in preview["skipped"]], ["edited-later.md"])
            self.assertTrue((repo / "new.md").exists())  # dry run changed nothing
            res = vault.undo_turn(snap)
            self.assertEqual((repo / "keep.md").read_text(), "original\n")
            self.assertFalse((repo / "new.md").exists())
            self.assertEqual((repo / "edited-later.md").read_text(), "v3 by user\n")
            self.assertTrue((repo / "ignored.txt").exists())
            self.assertEqual(res["restored"], ["keep.md"])
            # Read-only and Plan first never snapshot.
            snap2: dict = {}
            turns.stream_turn(conv, "hi", [], lambda n, p: None, perm_override="readonly", snapshot_out=snap2)
            self.assertEqual(snap2, {})
        finally:
            state.VAULT_DIR = orig_vault
            os.environ.pop("FAKE_WRITE", None)


class ChatRouteTests(HttpBaseTest):
    """HTTP-routes rond een beurt: chat (Guarded/Approve), wachtrij, stop, retract, 404."""

    def setUp(self):
        db.save_settings({"permission_mode": "workspace"})
        self.jobs = []
        orig = (worker.spawn_turn_worker, worker._attach_worker_tailer, worker._terminate_conv_worker)
        self.terminated = []

        def fake_spawn(job):
            self.jobs.append(job)
            return {"run_id": "r", "cid": job["cid"]}

        def fake_tailer(info, sub_queue=None, replay_existing=False):
            with state.ACTIVE_LOCK:
                state.ACTIVE_BG_RUNS.pop(info["cid"], None)
            if sub_queue is not None:
                sub_queue.put(("done", {"content": "ok"}))
                sub_queue.put(None)

        worker.spawn_turn_worker = fake_spawn
        worker._attach_worker_tailer = fake_tailer
        worker._terminate_conv_worker = lambda cid, retract=False: self.terminated.append((cid, retract)) or True
        self.addCleanup(lambda: (
            setattr(worker, "spawn_turn_worker", orig[0]),
            setattr(worker, "_attach_worker_tailer", orig[1]),
            setattr(worker, "_terminate_conv_worker", orig[2]),
        ))

    def _new_conv(self):
        st, _, raw = self._req("POST", "/api/conversations", body={"engine": "claude"})
        self.assertEqual(st, 201, raw)
        return json.loads(raw)["conversation"]["id"]

    def test_chat_guarded_then_approve(self):
        if not Path(state.CLAUDE_BIN).exists():
            self.skipTest("claude CLI not installed")
        db.save_settings({"permission_mode": "guarded"})
        cid = self._new_conv()
        st, hdrs, raw = self._req("POST", f"/api/conversations/{cid}/chat", body={"message": "plan it"})
        self.assertEqual(st, 200)
        self.assertIn("text/event-stream", hdrs.get("content-type", ""))
        self.assertIn(b"event: done", raw)
        self.assertTrue(self.jobs[-1]["is_guarded_plan"])
        self.assertIsNone(self.jobs[-1]["perm_override"])
        self.assertIsNotNone(self.jobs[-1]["user_msg_id"])

        st, _, _ = self._req("POST", f"/api/conversations/{cid}/chat", body={"message": "go", "execute_approved": True})
        self.assertEqual(st, 200)
        self.assertFalse(self.jobs[-1]["is_guarded_plan"])
        self.assertEqual(self.jobs[-1]["perm_override"], "workspace")

        st, _, _ = self._req("POST", f"/api/conversations/{cid}/chat", body={"message": "  "})
        self.assertEqual(st, 400)

    def test_chat_busy_returns_409_and_queue_starts(self):
        if not Path(state.CLAUDE_BIN).exists():
            self.skipTest("claude CLI not installed")
        cid = self._new_conv()
        with state.ACTIVE_LOCK:
            state.ACTIVE_BG_RUNS[cid] = {"running": True}
        try:
            st, _, raw = self._req("POST", f"/api/conversations/{cid}/chat", body={"message": "hi"})
            self.assertEqual(st, 409)
            self.assertTrue(json.loads(raw)["busy"])
            st, _, raw = self._req("POST", f"/api/conversations/{cid}/queue", body={"text": "later"})
            self.assertEqual(st, 201)
            self.assertFalse(json.loads(raw)["started"])
            self.assertEqual(len(json.loads(raw)["queue"]), 1)
        finally:
            with state.ACTIVE_LOCK:
                state.ACTIVE_BG_RUNS.pop(cid, None)
            state.CONV_QUEUES.pop(cid, None)
        st, _, raw = self._req("POST", f"/api/conversations/{cid}/queue", body={"text": "now"})
        self.assertEqual(st, 201)
        self.assertTrue(json.loads(raw)["started"])
        st, _, _ = self._req("POST", f"/api/conversations/{cid}/queue", body={"text": ""})
        self.assertEqual(st, 400)

    def test_stop_retract_and_unknown_route(self):
        st, _, raw = self._req("POST", "/api/conversations/abc123/stop")
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["stopped"])
        st, _, raw = self._req("POST", "/api/conversations/abc123/retract")
        self.assertEqual(st, 200)
        self.assertEqual(self.terminated, [("abc123", False), ("abc123", True)])
        st, _, _ = self._req("POST", "/api/does-not-exist")
        self.assertEqual(st, 404)
        st, _, _ = self._req("POST", "/api/conversations/abc123/nope")
        self.assertEqual(st, 404)

    def test_chat_with_playbook_applies_overrides(self):
        if not Path(state.CLAUDE_BIN).exists():
            self.skipTest("claude CLI not installed")
        cid = self._new_conv()
        st, _, _ = self._req(
            "POST", f"/api/conversations/{cid}/chat",
            body={"message": "audit", "playbook_id": "security-audit"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(self.jobs[-1]["playbook_id"], "security-audit")
        self.assertEqual(self.jobs[-1]["perm_override"], "readonly")
        self.assertEqual(self.jobs[-1]["verbosity_override"], "detailed")


if __name__ == "__main__":
    unittest.main()
