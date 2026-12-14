import json
import os
import contextlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
import governloop_session as gl


def make_git_repo(dirpath, origin_url=None, branch="main"):
    os.makedirs(dirpath, exist_ok=True)
    subprocess.run(["git", "-C", dirpath, "init", "-q", "-b", branch], check=True,
                   capture_output=True)
    # initial commit so HEAD resolves (also exercises real-repo behavior)
    open(os.path.join(dirpath, "README.md"), "w").write("# repo\n")
    subprocess.run(["git", "-C", dirpath, "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", dirpath, "commit", "-q", "-m", "init"], check=True,
                   capture_output=True)
    if origin_url:
        subprocess.run(["git", "-C", dirpath, "remote", "add", "origin", origin_url],
                       check=True, capture_output=True)
    return dirpath


class TestRepoDetection(unittest.TestCase):
    def test_remote_url_to_slug_https(self):
        self.assertEqual(gl.remote_url_to_slug("https://github.com/owner/repo.git"),
                         "owner/repo")
        self.assertEqual(gl.remote_url_to_slug("https://github.com/owner/repo"),
                         "owner/repo")

    def test_remote_url_to_slug_ssh(self):
        self.assertEqual(gl.remote_url_to_slug("git@github.com:owner/repo.git"),
                         "owner/repo")
        self.assertEqual(gl.remote_url_to_slug("ssh://git@github.com/owner/repo.git"),
                         "owner/repo")

    def test_detect_repo_from_origin(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, origin_url="https://github.com/acme/widget.git")
            self.assertEqual(gl.detect_repo(td), "acme/widget")

    def test_detect_repo_falls_back_to_dir_name(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td)  # no origin
            self.assertEqual(gl.detect_repo(td), os.path.basename(td))


class TestTaskDetection(unittest.TestCase):
    def test_env_issue_id_wins_over_branch_and_title(self):
        with tempfile.TemporaryDirectory() as td:
            make_git_repo(td, branch="docs/whatever-123")
            env = {"LINEAR_ISSUE_ID": "LEA-42"}
            task, src = gl.detect_task(cwd=td, title="Some Title", env=env)
            self.assertEqual(task, "LEA-42")
            self.assertEqual(src, "env:LINEAR_ISSUE_ID")

    def test_branch_wins_over_title(self):
        with tempfile.TemporaryDirectory() as td:
            make_git_repo(td, branch="feature/issue-128-cursor-pull")
            task, src = gl.detect_task(cwd=td, title="My Title", env={})
            self.assertEqual(task, "ISSUE-128")
            self.assertEqual(src, "branch")

    def test_branch_issue_token(self):
        with tempfile.TemporaryDirectory() as td:
            make_git_repo(td, branch="docs/LEA-91-acceptance")
            task, src = gl.detect_task(cwd=td, title="ignored", env={})
            self.assertEqual(task, "LEA-91")
            self.assertEqual(src, "branch")

    def test_title_falls_back_to_slug(self):
        with tempfile.TemporaryDirectory() as td:
            make_git_repo(td, branch="main")
            task, src = gl.detect_task(cwd=td, title="Fix Login Flow", env={})
            self.assertEqual(task, "FIX-LOGIN-FLOW")
            self.assertEqual(src, "title")

    def test_slug_when_nothing_available(self):
        with tempfile.TemporaryDirectory() as td:
            make_git_repo(td, branch="main")
            task, src = gl.detect_task(cwd=td, title=None, env={})
            self.assertTrue(task.startswith("TASK-"))
            self.assertEqual(src, "slug")


class TestSessionIdentity(unittest.TestCase):
    def test_session_id_auto_generated_no_manual_session(self):
        # user never has to invent a SESSION ID
        sid = gl.session_id_for("Widget", "LEA-42", date="2026-08-21")
        self.assertEqual(sid, "WIDGET-LEA-42-2026-08-21")
        self.assertIn("2026-08-21", sid)

    def test_same_session_reuse(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, origin_url="https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state1, created1, _ = gl.new_session(td, cwd=repo)
            state2, created2, _ = gl.new_session(td, cwd=repo)
            self.assertEqual(state1["session_id"], state2["session_id"])
            self.assertFalse(created1)  # first = NEW
            self.assertTrue(created2)   # second = REUSE
            files = [f for f in os.listdir(td) if f.startswith("governloop-session-")]
            self.assertEqual(len(files), 1)  # no duplicate state

    def test_cross_repo_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            r1 = make_git_repo(os.path.join(td, "a"), "https://github.com/acme/alpha.git",
                               branch="feature/LEA-1")
            r2 = make_git_repo(os.path.join(td, "b"), "https://github.com/acme/beta.git",
                               branch="feature/LEA-1")
            s1, _, _ = gl.new_session(td, cwd=r1)
            s2, _, _ = gl.new_session(td, cwd=r2)
            self.assertNotEqual(s1["session_id"], s2["session_id"])

    def test_ambiguous_same_repo_sessions_prefer_latest_active(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-1")
            s1, _, _ = gl.new_session(td, cwd=repo, env={"GOVERLOOP_TASK": "TASK-A"})
            s2, _, _ = gl.new_session(td, cwd=repo, env={"GOVERLOOP_TASK": "TASK-B"})
            found = gl.find_session_for_repo(td, "acme/widget")
            self.assertEqual(found["session_id"], s2["session_id"])  # latest ACTIVE wins

    def test_new_session_does_not_inherit_prior_url(self):
        with tempfile.TemporaryDirectory() as td:
            r1 = make_git_repo(os.path.join(td, "a"), "https://github.com/acme/alpha.git",
                               branch="feature/LEA-1")
            r2 = make_git_repo(os.path.join(td, "b"), "https://github.com/acme/beta.git",
                               branch="feature/LEA-1")
            s1, _, _ = gl.new_session(td, cwd=r1)
            gl.bind_url(td, s1["session_id"], "https://chatgpt.com/c/abc-123")
            s2, _, _ = gl.new_session(td, cwd=r2)
            self.assertIsNone(s2.get("conversation_url"))  # isolated


class TestBindAndRequirement(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.repo = make_git_repo(self.td.name, "https://github.com/acme/widget.git",
                                  branch="feature/LEA-42")

    def tearDown(self):
        self.td.cleanup()

    def test_missing_url_returns_user_conversation_selection_required(self):
        state, created, _ = gl.new_session(self.td.name, cwd=self.repo)
        self.assertIsNone(state.get("conversation_url"))
        # checkpoint without bind -> USER_CONVERSATION_SELECTION_REQUIRED (exit 3)
        ok, text, code = gl.run_checkpoint(self.td.name, cwd=self.repo, ctype="REVIEW_REQUIRED",
                                           state=state)
        self.assertFalse(ok)
        self.assertEqual(code, 3)
        self.assertIn(gl.USER_CONVERSATION_SELECTION_REQUIRED, text)

    def test_bind_stores_url_in_temp_state_only(self):
        state, _, _ = gl.new_session(self.td.name, cwd=self.repo)
        url = "https://chatgpt.com/c/6a82b993-f1e0-83ec-9cba-b77ec91e572f"
        state2, msg = gl.bind_url(self.td.name, state["session_id"], url)
        self.assertEqual(state2["conversation_url"], url)
        self.assertIn("canonical config untouched", msg)
        # canonical config must never be modified by the skill
        if os.path.exists(gl.CANONICAL_CONFIG):
            d = json.load(open(gl.CANONICAL_CONFIG, encoding="utf-8"))
            route = d.get("routes", {}).get("acme/widget", {})
            self.assertIsNone(route.get("conversation_url", None))

    def test_bind_rejects_non_conversation_url(self):
        state, _, _ = gl.new_session(self.td.name, cwd=self.repo)
        s, msg = gl.bind_url(self.td.name, state["session_id"], "https://example.com/not-chat")
        self.assertIsNone(s)
        self.assertIn("not a valid ChatGPT conversation URL", msg)

    def test_session_cleanup_removes_temp_state(self):
        state, _, _ = gl.new_session(self.td.name, cwd=self.repo)
        p = gl.state_path(self.td.name, state["session_id"])
        self.assertTrue(os.path.exists(p))
        ok, text, code = gl.end_session(self.td.name, state["session_id"], send_final=False)
        self.assertTrue(ok)
        self.assertFalse(os.path.exists(p))
        self.assertIn("canonical config untouched", text)


class TestCheckpointDelivery(unittest.TestCase):
    def _stub_relay(self, td):
        """A stub relay that records argv and writes a canned response.

        It advertises --attachment support via --help so the session manager
        uses the real attachment path (see relay_supports_attachment probe).
        """
        stub = os.path.join(td, "stub_relay.py")
        argv_out = os.path.join(td, "stub-argv.json")
        with open(stub, "w") as f:
            f.write(
                "import json, sys\n"
                "if '--help' in sys.argv:\n"
                "    print('usage: stub_relay.py --request-file R --output-file O '\n"
                "          '--config-file C [--attachment A]')\n"
                "    sys.exit(0)\n"
                "args = sys.argv[1:]\n"
                f"open({argv_out!r},'w').write(json.dumps(args))\n"
                "out = args[args.index('--output-file')+1]\n"
                "open(out,'w').write('DECISION: PROCEED\\nBLOCKER: NONE\\n')\n"
                "print('Success: Wrote response to ' + out)\n"
            )
        return stub, argv_out

    def test_old_checkpoint_and_status_cannot_target_same_id_replacement(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            old, _, _ = gl.new_session(td, cwd=repo, date="2026-12-14")
            gl.bind_url(td, old["session_id"], "https://chatgpt.com/c/old-thread")
            old = gl.load_state(td, old["session_id"])
            self.assertTrue(gl.end_session(td, old["session_id"])[0])

            replacement, _, _ = gl.new_session(td, cwd=repo, date="2026-12-14")
            gl.bind_url(td, replacement["session_id"], "https://chatgpt.com/c/new-thread")
            replacement = gl.load_state(td, replacement["session_id"])
            before = json.loads(json.dumps(replacement))

            checkpoint = gl.run_checkpoint(
                td, cwd=repo, ctype="REVIEW_REQUIRED", state=old,
                relay_path=self._stub_relay(td)[0],
            )
            self.assertFalse(checkpoint[0])
            self.assertIn("STALE_SESSION", checkpoint[1])
            self.assertEqual(gl.load_state(td, replacement["session_id"]), before)

            status = gl.status_text(old, td)
            self.assertIn("SESSION_STALE", status)
            self.assertEqual(gl.load_state(td, replacement["session_id"]), before)

    def test_ordinary_end_cannot_remove_recreated_same_id_session(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo, date="2026-12-14")
            sid = state["session_id"]
            real_lock = gl.session_lock
            first_exit = threading.Event()
            continue_end = threading.Event()
            outcome = []

            @contextlib.contextmanager
            def interleaving_lock(state_dir, lock_sid):
                with real_lock(state_dir, lock_sid):
                    yield
                if threading.current_thread().name == "old-end":
                    first_exit.set()
                    if not continue_end.wait(timeout=5):
                        raise AssertionError("test did not release the old end operation")

            gl.session_lock = interleaving_lock
            worker = threading.Thread(
                name="old-end",
                target=lambda: outcome.append(gl.end_session(td, sid)),
            )
            worker.start()
            try:
                self.assertTrue(first_exit.wait(timeout=5), "end did not reach lock boundary")
                # Simulate another process ending/recreating the session in the
                # old two-lock gap. The current implementation has already
                # atomically removed the old state before this point.
                gl.end_session(td, sid)
                replacement, _, _ = gl.new_session(td, cwd=repo, date="2026-12-14")
                replacement["created_at"] = "replacement-session-instance"
                gl.save_state(td, replacement)
            finally:
                continue_end.set()
                worker.join(timeout=5)
                gl.session_lock = real_lock
            self.assertFalse(worker.is_alive(), "old end operation did not finish")
            current = gl.load_state(td, sid)
            self.assertIsNotNone(current)
            self.assertEqual(current["created_at"], "replacement-session-instance")

    def test_end_final_refuses_to_delete_replacement_session(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo, date="2026-12-14")
            sid = state["session_id"]
            gl.bind_url(td, sid, "https://chatgpt.com/c/original-thread")
            original_run_checkpoint = gl.run_checkpoint

            def replace_during_final(state_dir, **kwargs):
                self.assertTrue(gl.end_session(state_dir, sid)[0])
                replacement, _, _ = gl.new_session(
                    state_dir, cwd=repo, date="2026-12-14",
                )
                replacement["created_at"] = "replacement-session-instance"
                gl.save_state(state_dir, replacement)
                return True, "simulated final response", 0

            gl.run_checkpoint = replace_during_final
            try:
                result = gl.end_session(td, sid, send_final=True)
            finally:
                gl.run_checkpoint = original_run_checkpoint
            self.assertFalse(result[0])
            self.assertIn("STALE_SESSION", result[1])
            current = gl.load_state(td, sid)
            self.assertIsNotNone(current)
            self.assertEqual(current["created_at"], "replacement-session-instance")

    def test_status_with_deleted_session_does_not_resurrect_stale_state(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo)
            path = gl.state_path(td, state["session_id"])
            os.remove(path)
            status = gl.status_text(state, td)
            self.assertIn("SESSION_ENDED", status)
            self.assertFalse(os.path.exists(path))

    def test_cdp_relay_holds_session_lock_against_end(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo)
            gl.bind_url(td, state["session_id"], "https://chatgpt.com/c/abc-123")
            marker = os.path.join(td, "relay-started")
            relay = os.path.join(td, "slow_relay.py")
            with open(relay, "w", encoding="utf-8") as f:
                f.write(
                    "import sys,time\n"
                    f"open({marker!r},'w').write('started')\n"
                    "time.sleep(0.35)\n"
                    "args=sys.argv[1:]\n"
                    "out=args[args.index('--output-file')+1]\n"
                    "open(out,'w').write('DECISION: PROCEED\\n')\n"
                    "print('Success: Wrote response to '+out)\n"
                )
            outcome = []
            worker = threading.Thread(target=lambda: outcome.append(gl.run_checkpoint(
                td, cwd=repo, ctype="REVIEW_REQUIRED", state=state, relay_path=relay,
            )))
            worker.start()
            deadline = time.time() + 5
            while not os.path.exists(marker) and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(os.path.exists(marker), "relay did not start")
            ended = gl.end_session(td, state["session_id"])
            worker.join(timeout=5)
            self.assertFalse(worker.is_alive(), "checkpoint relay did not finish")
            self.assertTrue(outcome[0][0], outcome[0][1])
            self.assertTrue(ended[0], ended[1])
            self.assertFalse(os.path.exists(gl.state_path(td, state["session_id"])))

    def test_checkpoint_sends_text_and_attachments_to_same_session(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo)
            gl.bind_url(td, state["session_id"], "https://chatgpt.com/c/abc-123")
            ev = os.path.join(td, "evidence.md")
            with open(ev, "w") as f:
                f.write("# evidence\nNO P0/P1\n")
            stub, argv_out = self._stub_relay(td)
            ok, text, code = gl.run_checkpoint(
                td, cwd=repo, ctype="BEFORE_DESTRUCTIVE_ACTION",
                message="about to retire", attach=[ev], relay_path=stub,
            )
            self.assertTrue(ok, text)
            self.assertEqual(code, 0)
            self.assertIn("TEXT_RELAY: PASS", text)
            self.assertIn("ATTACHMENTS: 1 delivered", text)
            # relay was called with the request file + attachment + temp config
            argv = json.load(open(argv_out))
            self.assertIn("--attachment", argv)
            self.assertIn(ev, argv)
            self.assertIn("--config-file", argv)
            # request file contains required relay routing fields
            req = argv[argv.index("--request-file") + 1]
            body = open(req).read()
            self.assertIn("REVIEW_REQUEST_ID:", body)
            self.assertIn("REPO: acme/widget", body)
            self.assertIn("CHECKPOINT: BEFORE_DESTRUCTIVE_ACTION", body)
            self.assertIn("SESSION: " + state["session_id"], body)
            # state recorded the checkpoint (reload from disk — run_checkpoint
            # updates the persisted session state)
            persisted = gl.load_state(td, state["session_id"])
            self.assertEqual(len(persisted["checkpoints"]), 1)
            self.assertEqual(persisted["checkpoints"][0]["type"],
                             "BEFORE_DESTRUCTIVE_ACTION")

    def test_checkpoint_secret_attachment_refused_no_relay(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo)
            gl.bind_url(td, state["session_id"], "https://chatgpt.com/c/abc-123")
            leak = os.path.join(td, "leak.md")
            with open(leak, "w") as f:
                f.write("token: ghp_1234567890abcdefghijklmnop\n")
            stub, argv_out = self._stub_relay(td)
            ok, text, code = gl.run_checkpoint(
                td, cwd=repo, ctype="REVIEW_REQUIRED", attach=[leak], relay_path=stub,
            )
            self.assertFalse(ok)
            self.assertEqual(code, 1)
            self.assertIn("CHECKPOINT_DELIVERY_INCOMPLETE", text)
            self.assertIn("redacted", text)
            self.assertFalse(os.path.exists(argv_out))  # relay never called

    def test_checkpoint_missing_attachment_refused(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo)
            gl.bind_url(td, state["session_id"], "https://chatgpt.com/c/abc-123")
            ok, text, code = gl.run_checkpoint(
                td, cwd=repo, ctype="FINAL_VERIFICATION", attach=["/no/such/file.md"],
                relay_path=self._stub_relay(td)[0],
            )
            self.assertFalse(ok)
            self.assertIn("missing", text)

    def test_final_verification_requires_state_and_sends(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo)
            gl.bind_url(td, state["session_id"], "https://chatgpt.com/c/abc-123")
            stub, argv_out = self._stub_relay(td)
            ok, text, code = gl.end_session(
                td, state["session_id"], send_final=True, relay_path=stub,
            )
            self.assertTrue(ok)
            self.assertIn("ENDED", text)
            self.assertFalse(os.path.exists(gl.state_path(td, state["session_id"])))
            argv = json.load(open(argv_out))
            req = open(argv[argv.index("--request-file") + 1]).read()
            self.assertIn("CHECKPOINT: FINAL_VERIFICATION", req)

    def test_attachment_inlined_when_relay_lacks_support(self):
        """Legacy relays without --attachment get evidence inlined (honest degrade)."""
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo)
            gl.bind_url(td, state["session_id"], "https://chatgpt.com/c/abc-123")
            ev = os.path.join(td, "evidence.md")
            with open(ev, "w") as f:
                f.write("# evidence\nno secrets\n")
            # legacy relay: --help does not advertise --attachment
            legacy = os.path.join(td, "legacy_relay.py")
            argv_out = os.path.join(td, "legacy-argv.json")
            with open(legacy, "w") as f:
                f.write(
                    "import json, sys\n"
                    "if '--help' in sys.argv:\n"
                    "    print('usage: relay.py --request-file R --output-file O '\n"
                    "          '--config-file C')\n"
                    "    sys.exit(0)\n"
                    "args = sys.argv[1:]\n"
                    f"open({argv_out!r},'w').write(json.dumps(args))\n"
                    "out = args[args.index('--output-file')+1]\n"
                    "open(out,'w').write('DECISION: PROCEED\\n')\n"
                    "print('Success: Wrote response to ' + out)\n"
                )
            ok, text, code = gl.run_checkpoint(
                td, cwd=repo, ctype="REVIEW_REQUIRED",
                message="needs review", attach=[ev], relay_path=legacy,
            )
            self.assertTrue(ok, text)
            self.assertEqual(code, 0)
            self.assertIn("TEXT_RELAY: PASS", text)
            self.assertIn("0 delivered (1 inlined", text)
            # relay was NOT passed --attachment
            argv = json.load(open(argv_out))
            self.assertNotIn("--attachment", argv)
            # attachment content is in the request text (real delivery via body)
            req = argv[argv.index("--request-file") + 1]
            body = open(req).read()
            self.assertIn("[ATTACHMENT INLINE:", body)
            self.assertIn("# evidence", body)
            self.assertIn("END ATTACHMENT", body)

    def test_oversized_attachment_refused_for_inline(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            state, _, _ = gl.new_session(td, cwd=repo)
            gl.bind_url(td, state["session_id"], "https://chatgpt.com/c/abc-123")
            big = os.path.join(td, "big.md")
            with open(big, "w") as f:
                f.write("x" * (gl.INLINE_ATTACHMENT_MAX_CHARS + 10))
            legacy = os.path.join(td, "legacy_relay.py")
            with open(legacy, "w") as f:
                f.write("import sys\nif '--help' in sys.argv:\n"
                        "    print('usage: relay.py --request-file R --output-file O')\n"
                        "    sys.exit(0)\n")
            ok, text, code = gl.run_checkpoint(
                td, cwd=repo, ctype="REVIEW_REQUIRED", attach=[big], relay_path=legacy,
            )
            self.assertFalse(ok)
            self.assertEqual(code, 1)
            self.assertIn("CHECKPOINT_DELIVERY_INCOMPLETE", text)
            self.assertIn("exceeds inline limit", text)


class TestCodexBrowserHandoff(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.repo = make_git_repo(self.td.name, "https://github.com/acme/widget.git",
                                  branch="feature/LEA-42")
        state, _, _ = gl.new_session(self.td.name, cwd=self.repo)
        self.state, _ = gl.bind_url(
            self.td.name, state["session_id"], "https://chatgpt.com/c/abc-123",
            browser_provider="codex", browser_id="iab-test-1",
        )

    def tearDown(self):
        self.td.cleanup()

    def test_codex_browser_binding_requires_browser_id(self):
        state, _, _ = gl.new_session(self.td.name, cwd=self.repo)
        bound, message = gl.bind_url(
            self.td.name, state["session_id"], "https://chatgpt.com/c/abc-123",
            browser_provider="codex",
        )
        self.assertIsNone(bound)
        self.assertIn("requires the selected Codex browser id", message)

    def test_codex_managed_chrome_uses_same_handoff_contract(self):
        state = gl.load_state(self.td.name, self.state["session_id"])
        self.state, _ = gl.bind_url(
            self.td.name, state["session_id"], "https://chatgpt.com/c/abc-123",
            browser_provider="chrome", browser_id="chrome-test-1",
        )
        self.stage()
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest["transport"], "codex-chrome-browser")
        self.assertEqual(manifest["browser_id"], "chrome-test-1")

    def stage(self, attach=None, ctype="REVIEW_REQUIRED"):
        self.state = gl.load_state(self.td.name, self.state["session_id"])
        ok, text, code = gl.run_checkpoint(
            self.td.name, cwd=self.repo, ctype=ctype,
            message="Review this checkpoint", attach=attach or [], state=self.state,
        )
        self.assertFalse(ok)
        self.assertEqual(code, 4, text)
        self.state = gl.load_state(self.td.name, self.state["session_id"])
        return text

    def handoff_path(self, ctype="REVIEW_REQUIRED", sequence=1):
        return gl._handoff_path(self.td.name, self.state["session_id"], ctype, sequence)

    def prepare_receipt(self, manifest, **changes):
        response = "DECISION: PROCEED\nBLOCKER: NONE\n"
        with open(manifest["response_file"], "w", encoding="utf-8") as f:
            f.write(response)
        receipt = {
            "request_id": manifest["request_id"],
            "session_id": manifest["session_id"],
            "sequence": manifest["sequence"],
            "browser_id": manifest["browser_id"],
            "conversation_url": manifest["conversation_url"],
            "transport": manifest["transport"],
            "request_sha256": manifest["request_sha256"],
            "send_confirmed": True,
            "assistant_complete": True,
            "response_complete": True,
            "response_sha256": gl.hashlib.sha256(response.encode()).hexdigest(),
            "attachments": [
                {"name": a["name"], "size": a["size"], "sha256": a["sha256"],
                 "upload_confirmed": True}
                for a in manifest["attachments"]
            ],
        }
        receipt.update(changes)
        path = os.path.join(self.td.name, "receipt.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(receipt, f)
        return path

    def complete(self, manifest, receipt_path):
        return gl.complete_codex_checkpoint(
            self.td.name, self.state["session_id"], manifest["checkpoint_type"],
            manifest["sequence"], manifest["response_file"], receipt_path,
        )

    def test_stage_records_session_pending_and_attachment_digest(self):
        attachment = os.path.join(self.td.name, "evidence.md")
        with open(attachment, "w", encoding="utf-8") as f:
            f.write("evidence\n")
        self.stage(attach=[attachment])
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(self.state["pending_handoff"]["sequence"], 1)
        self.assertEqual(manifest["attachments"][0]["size"], os.path.getsize(attachment))
        self.assertEqual(manifest["attachments"][0]["sha256"], gl.sha256_file(attachment))
        self.assertIn("pending handoff: REVIEW_REQUIRED #1", gl.status_text(self.state, self.td.name))

    def test_one_pending_handoff_and_end_protection(self):
        self.stage()
        other = gl.run_checkpoint(
            self.td.name, cwd=self.repo, ctype="NEW_BLOCKER", state=self.state,
        )
        self.assertEqual(other[2], 4)
        self.assertIn("PENDING_TYPE: REVIEW_REQUIRED", other[1])
        ended = gl.end_session(self.td.name, self.state["session_id"])
        self.assertFalse(ended[0])
        self.assertIn("PENDING_HANDOFF", ended[1])
        ended_final = gl.end_session(self.td.name, self.state["session_id"], send_final=True)
        self.assertFalse(ended_final[0])
        self.assertIsNotNone(gl.load_state(self.td.name, self.state["session_id"]))

    def test_resume_returns_existing_handoff_without_resending(self):
        self.stage()
        ok, text, code = gl.resume_handoff(self.td.name, self.state["session_id"])
        self.assertFalse(ok)
        self.assertEqual(code, 4)
        self.assertIn(self.handoff_path(), text)
        self.assertEqual(len([n for n in os.listdir(self.td.name)
                              if n.startswith("governloop-handoff-")]), 1)

    def test_complete_requires_request_send_and_readback_evidence(self):
        self.stage()
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        bad_receipt = self.prepare_receipt(manifest, request_id="wrong", send_confirmed=False)
        result = self.complete(manifest, bad_receipt)
        self.assertFalse(result[0])
        self.assertIn("request_id", result[1])
        self.assertEqual(gl.load_state(self.td.name, self.state["session_id"])["checkpoints"], [])
        receipt_path = self.prepare_receipt(manifest, send_confirmed=False)
        result = self.complete(manifest, receipt_path)
        self.assertFalse(result[0])
        self.assertIn("send_confirmed", result[1])

    def test_complete_rejects_wrong_session(self):
        self.stage()
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        receipt = self.prepare_receipt(manifest)
        result = gl.complete_codex_checkpoint(
            self.td.name, "other-session", manifest["checkpoint_type"],
            manifest["sequence"], manifest["response_file"], receipt,
        )
        self.assertFalse(result[0])
        self.assertIn("response file does not match handoff", result[1])

    def test_complete_rejects_wrong_browser_incomplete_readback_and_empty_response(self):
        self.stage()
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        receipt_path = self.prepare_receipt(manifest, browser_id="another-browser")
        result = self.complete(manifest, receipt_path)
        self.assertFalse(result[0])
        self.assertIn("browser_id", result[1])
        receipt_path = self.prepare_receipt(manifest, response_complete=False)
        result = self.complete(manifest, receipt_path)
        self.assertFalse(result[0])
        self.assertIn("response_complete", result[1])
        with open(manifest["response_file"], "w", encoding="utf-8") as f:
            f.write("\n")
        result = self.complete(manifest, receipt_path)
        self.assertFalse(result[0])
        self.assertIn("empty assistant readback", result[1])

    def test_complete_checks_attachment_upload_and_digest(self):
        attachment = os.path.join(self.td.name, "proof.txt")
        with open(attachment, "w", encoding="utf-8") as f:
            f.write("proof\n")
        self.stage(attach=[attachment])
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        receipt_path = self.prepare_receipt(
            manifest, attachments=[{"name": "proof.txt", "size": 6,
                                    "sha256": manifest["attachments"][0]["sha256"],
                                    "upload_confirmed": False}],
        )
        result = self.complete(manifest, receipt_path)
        self.assertFalse(result[0])
        self.assertIn("upload confirmation", result[1])
        receipt_path = self.prepare_receipt(manifest)
        with open(attachment, "a", encoding="utf-8") as f:
            f.write("changed\n")
        result = self.complete(manifest, receipt_path)
        self.assertFalse(result[0])
        self.assertIn("changed after handoff", result[1])

    def test_complete_rejects_request_file_mutation(self):
        self.stage()
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        receipt_path = self.prepare_receipt(manifest)
        with open(manifest["request_file"], "a", encoding="utf-8") as f:
            f.write("tampered\n")
        result = self.complete(manifest, receipt_path)
        self.assertFalse(result[0])
        self.assertIn("request changed", result[1])

    def test_complete_is_idempotent_and_recovers_committing_state(self):
        self.stage()
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        receipt_path = self.prepare_receipt(manifest)
        with open(receipt_path, encoding="utf-8") as f:
            manifest["receipt"] = json.load(f)
        manifest["status"] = "COMMITTING"
        gl.atomic_write_json(self.handoff_path(), manifest)
        pending = self.state["pending_handoff"]
        pending.update({"status": "COMMITTING", "receipt": manifest["receipt"],
                        "manifest": manifest})
        gl.save_state(self.td.name, self.state)
        resumed = gl.resume_handoff(self.td.name, self.state["session_id"])
        self.assertTrue(resumed[0], resumed[1])
        duplicate = self.complete(manifest, receipt_path)
        self.assertTrue(duplicate[0], duplicate[1])
        state = gl.load_state(self.td.name, self.state["session_id"])
        self.assertEqual(len(state["checkpoints"]), 1)
        self.assertIsNone(state["pending_handoff"])

    def test_old_complete_receipt_cannot_be_replayed_into_recreated_session(self):
        self.stage()
        sid = self.state["session_id"]
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        receipt_path = self.prepare_receipt(manifest)
        completed = self.complete(manifest, receipt_path)
        self.assertTrue(completed[0], completed[1])
        ended = gl.end_session(self.td.name, sid)
        self.assertTrue(ended[0], ended[1])

        recreated, _, _ = gl.new_session(self.td.name, cwd=self.repo, date=sid[-10:])
        self.assertEqual(recreated["session_id"], sid)
        gl.bind_url(
            self.td.name, sid, "https://chatgpt.com/c/abc-123",
            browser_provider="codex", browser_id="iab-test-1",
        )
        replay = gl.complete_codex_checkpoint(
            self.td.name, sid, manifest["checkpoint_type"], manifest["sequence"],
            manifest["response_file"], receipt_path,
        )
        self.assertFalse(replay[0])
        self.assertIn("stale COMPLETE handoff", replay[1])
        self.assertEqual(gl.load_state(self.td.name, sid)["checkpoints"], [])

    def test_resume_reconciles_checkpoint_saved_before_manifest_complete(self):
        self.stage()
        with open(self.handoff_path(), encoding="utf-8") as f:
            manifest = json.load(f)
        receipt_path = self.prepare_receipt(manifest)
        with open(receipt_path, encoding="utf-8") as f:
            manifest["receipt"] = json.load(f)
        manifest["status"] = "COMMITTING"
        gl.atomic_write_json(self.handoff_path(), manifest)
        checkpoint = {
            "type": manifest["checkpoint_type"],
            "request_id": manifest["request_id"],
            "request": manifest["request_file"],
            "response": manifest["response_file"],
            "transport": manifest["transport"],
        }
        recovered_state = gl.load_state(self.td.name, self.state["session_id"])
        recovered_state["checkpoints"].append(checkpoint)
        recovered_state["pending_handoff"] = None
        gl.save_state(self.td.name, recovered_state)
        resumed = gl.resume_handoff(self.td.name, self.state["session_id"])
        self.assertTrue(resumed[0], resumed[1])
        with open(self.handoff_path(), encoding="utf-8") as f:
            complete_manifest = json.load(f)
        self.assertEqual(complete_manifest["status"], "COMPLETE")
        final_state = gl.load_state(self.td.name, self.state["session_id"])
        self.assertEqual(len(final_state["checkpoints"]), 1)

    def test_abort_requires_verified_not_sent_and_uses_next_sequence(self):
        self.stage()
        session_id = self.state["session_id"]
        denied = gl.abort_handoff(self.td.name, session_id, "REVIEW_REQUIRED", 1)
        self.assertFalse(denied[0])
        allowed = gl.abort_handoff(
            self.td.name, session_id, "REVIEW_REQUIRED", 1, confirmed_not_sent=True,
        )
        self.assertTrue(allowed[0], allowed[1])
        self.stage(ctype="NEW_BLOCKER")
        self.assertTrue(os.path.exists(self.handoff_path("NEW_BLOCKER", 2)))

    def test_recovery_reads_and_writes_are_under_session_lock(self):
        original_lock = gl.session_lock
        original_find = gl.find_pending_handoff
        locked = set()

        @contextlib.contextmanager
        def tracking_lock(state_dir, session_id):
            with original_lock(state_dir, session_id):
                locked.add(session_id)
                try:
                    yield
                finally:
                    locked.remove(session_id)

        def checked_find(state_dir, state, *args, **kwargs):
            self.assertIn(state["session_id"], locked,
                          "pending recovery must run while holding the session lock")
            return original_find(state_dir, state, *args, **kwargs)

        gl.session_lock = tracking_lock
        gl.find_pending_handoff = checked_find
        try:
            self.stage()
            result = gl.resume_handoff(self.td.name, self.state["session_id"])
            self.assertEqual(result[2], 4, result[1])
        finally:
            gl.session_lock = original_lock
            gl.find_pending_handoff = original_find

    def test_sequence_shared_with_cdp_and_survives_same_day_recreation(self):
        self.stage()
        sid = self.state["session_id"]
        aborted = gl.abort_handoff(
            self.td.name, sid, "REVIEW_REQUIRED", 1, confirmed_not_sent=True,
        )
        self.assertTrue(aborted[0], aborted[1])
        state, _ = gl.bind_url(
            self.td.name, sid, "https://chatgpt.com/c/abc-123",
            browser_provider="chrome-cdp",
        )
        relay = os.path.join(self.td.name, "relay.py")
        with open(relay, "w", encoding="utf-8") as f:
            f.write(
                "import sys\n"
                "args=sys.argv[1:]\n"
                "out=args[args.index('--output-file')+1]\n"
                "open(out,'w').write('DECISION: PROCEED\\n')\n"
                "print('Success: Wrote response to '+out)\n"
            )
        first = gl.run_checkpoint(
            self.td.name, cwd=self.repo, ctype="REVIEW_REQUIRED", state=state,
            relay_path=relay,
        )
        self.assertTrue(first[0], first[1])
        persisted = gl.load_state(self.td.name, sid)
        self.assertEqual(persisted["checkpoints"][-1]["sequence"], 2)
        self.assertTrue(os.path.exists(os.path.join(
            self.td.name, f"governloop-request-{sid}-REVIEW_REQUIRED-2.txt")))

        ended = gl.end_session(self.td.name, sid)
        self.assertTrue(ended[0], ended[1])
        recreated, created, _ = gl.new_session(
            self.td.name, cwd=self.repo, date=sid[-10:],
        )
        self.assertFalse(created)
        self.assertEqual(recreated["session_id"], sid)
        self.assertEqual(gl.next_checkpoint_sequence(self.td.name, recreated), 3)


class TestCLIWorkflow(unittest.TestCase):
    """End-to-end CLI: new -> status -> bind -> end (no real relay/CDP)."""

    def test_cli_new_status_bind_end(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_git_repo(td, "https://github.com/acme/widget.git",
                                 branch="feature/LEA-42")
            env = dict(os.environ)
            env["GOVERLOOP_STATE_DIR"] = td
            script = os.path.abspath(os.path.join(os.path.dirname(__file__),
                                                  "governloop_session.py"))
            # new -> asks for conversation URL once (exit 3)
            r = subprocess.run([sys.executable, script, "new"], cwd=repo,
                               capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual(r.returncode, 3)
            self.assertIn(gl.USER_CONVERSATION_SELECTION_REQUIRED, r.stdout)
            # status shows detected repo + session
            r = subprocess.run([sys.executable, script, "status"], cwd=repo,
                               capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertIn("acme/widget", r.stdout)
            self.assertIn("bound: no", r.stdout)
            # bind once
            r = subprocess.run([sys.executable, script, "bind",
                                "https://chatgpt.com/c/abc-123"],
                               cwd=repo, capture_output=True, text=True, env=env,
                               timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertIn("BOUND", r.stdout)
            # end -> cleanup, canonical config untouched
            r = subprocess.run([sys.executable, script, "end"], cwd=repo,
                               capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertIn("ENDED", r.stdout)
            leftover = [f for f in os.listdir(td) if f.startswith("governloop-session-")]
            self.assertEqual(leftover, [])  # temp state removed
            if os.path.exists(gl.CANONICAL_CONFIG):
                d = json.load(open(gl.CANONICAL_CONFIG, encoding="utf-8"))
                route = d.get("routes", {}).get("acme/widget", {})
                self.assertIsNone(route.get("conversation_url", None))


if __name__ == "__main__":
    unittest.main()
