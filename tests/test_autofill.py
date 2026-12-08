from __future__ import annotations

import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout

from clipagent.cli import main as cli_main
from clipagent.companion_ipc import CompanionIPCServer, build_copy_nudge_event
from clipagent.gatekeeper import Gatekeeper
from clipagent.local_memory import LocalMemoryStore
from clipagent.memory_client import MemoryClient
from clipagent.models import ClipboardSnapshot
from clipagent.router import IntentRouter, RuleBasedRouterBackend
from clipagent.settings import load_user_settings, save_user_settings
from clipagent.autofill import (
    AutofillIPCDispatcher,
    AutofillStore,
    extract_url_host,
    is_sensitive_field,
    is_sensitive_value,
    resolve_canonical_field_key,
    run_smart_autofill,
)


class AutofillSettingsAndVaultTests(unittest.TestCase):
    def test_settings_persists_autofill_flags_and_separate_muted_apps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            defaults = load_user_settings(state_dir)
            self.assertTrue(defaults["autofill_enabled"])
            self.assertTrue(defaults["autofill_learn_prompts"])
            self.assertEqual(defaults["autofill_muted_apps"], [])
            self.assertEqual(defaults["ignored_apps"], [])

            updated = save_user_settings(
                state_dir,
                autofill_enabled=False,
                autofill_learn_prompts=False,
                mute_autofill_app="Slack",
            )
            self.assertFalse(updated["autofill_enabled"])
            self.assertFalse(updated["autofill_learn_prompts"])
            self.assertEqual(updated["autofill_muted_apps"], ["Slack"])
            self.assertEqual(updated["ignored_apps"], [])

            save_user_settings(state_dir, mute_autofill_app="Notion", ignore_app="Terminal")
            reloaded = load_user_settings(state_dir)
            self.assertEqual(reloaded["autofill_muted_apps"], ["Notion", "Slack"])
            self.assertEqual(reloaded["ignored_apps"], ["Terminal"])

            save_user_settings(state_dir, unmute_autofill_app="slack")
            reloaded = load_user_settings(state_dir)
            self.assertEqual(reloaded["autofill_muted_apps"], ["Notion"])
            self.assertEqual(reloaded["ignored_apps"], ["Terminal"])

            save_user_settings(state_dir, clear_autofill_muted_apps=True)
            reloaded = load_user_settings(state_dir)
            self.assertEqual(reloaded["autofill_muted_apps"], [])
            self.assertEqual(reloaded["ignored_apps"], ["Terminal"])

    def test_vault_crud_multi_value_and_domain_lru(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            store = AutofillStore(db_path=db_path)

            personal = store.add_or_update(
                "email",
                "pawan@personal.dev",
                label="Email",
                profile="personal",
            )
            work = store.add_or_update(
                "email",
                "pawan@work.io",
                label="Work Email",
                profile="work",
                domain_hints=["work.io"],
            )
            self.assertNotEqual(personal["id"], work["id"])

            # Re-adding the same (field_key, profile, normalized_value) updates in place.
            updated_personal = store.add_or_update(
                "email",
                "PAWAN@personal.dev",
                label="Personal Email",
                aliases=["primary email"],
                profile="personal",
            )
            self.assertEqual(updated_personal["id"], personal["id"])
            all_rows = store.list_entries()
            self.assertEqual(len(all_rows), 2)

            # Domain LRU caps at 12 and skips private windows.
            for idx in range(15):
                ok = store.record_use(personal["id"], domain_hint=f"site{idx}.example.com", is_private=False)
                self.assertTrue(ok)
            store.record_use(personal["id"], domain_hint="secret.incognito.com", is_private=True)

            refreshed = [r for r in store.list_entries() if r["id"] == personal["id"]][0]
            self.assertEqual(refreshed["use_count"], 16)
            self.assertEqual(len(refreshed["domain_hints"]), 12)
            self.assertNotIn("secret.incognito.com", refreshed["domain_hints"])
            self.assertIn("site14.example.com", refreshed["domain_hints"])
            self.assertNotIn("site0.example.com", refreshed["domain_hints"])

            self.assertTrue(store.delete_entry(work["id"]))
            self.assertEqual(len(store.list_entries()), 1)
            removed_count = store.delete_by_key("email", profile="personal")
            self.assertEqual(removed_count, 1)
            self.assertEqual(store.list_entries(), [])

    def test_matcher_canonical_unicode_punctuation_and_domain_ranking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            store.add_or_update("email", "pawan@personal.dev", label="Email", profile="personal")
            store.add_or_update(
                "email",
                "pawan@work.io",
                label="Email",
                profile="work",
                domain_hints=["work.io"],
            )
            store.add_or_update(
                "custom_hindi_city",
                "मुम्बई",
                label="शहर (Primary)",
                aliases=["घर का पता", "Work (Primary)* OR NOT"],
                profile="personal",
            )

            # Domain matching floats work email to #1 and returns both profiles.
            matches = store.match_field(
                {
                    "placeholder": "Enter your email address",
                    "dom_id": "user_email",
                    "url": "https://app.work.io/signup?token=abc",
                    "app": "Safari",
                }
            )
            self.assertEqual(extract_url_host("https://app.work.io/signup?token=abc"), "app.work.io")
            self.assertEqual(len(matches), 2)
            self.assertEqual(matches[0]["value"], "pawan@work.io")
            self.assertEqual(matches[0]["profile"], "work")
            self.assertEqual(matches[1]["value"], "pawan@personal.dev")
            self.assertEqual(matches[1]["profile"], "personal")

            # Unicode + FTS5-hostile punctuation matches safely without SQL errors.
            hindi_matches = store.match_field(
                {
                    "linked_label": 'शहर "Work (Primary)* OR NOT"',
                    "app": "Google Chrome",
                }
            )
            self.assertTrue(hindi_matches)
            self.assertEqual(hindi_matches[0]["value"], "मुम्बई")

            # Blank field signals return no suggestions.
            self.assertEqual(store.match_field({"app": "Safari", "role": "AXTextField"}), [])

    def test_security_rejects_passwords_otps_luhn_cards_and_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            store.add_or_update("email", "pawan@personal.dev", label="Email")

            sensitive_contexts = [
                {"role": "AXSecureTextField", "placeholder": "Email"},
                {"subrole": "AXSecureTextField", "title": "Account"},
                {"placeholder": "Enter Password", "dom_id": "pwd"},
                {"linked_label": "6-digit OTP verification code"},
                {"placeholder": "Card CVV"},
                {"dom_id": "cc-number", "placeholder": "Card Number"},
                {"title": "Social Security Number (SSN)"},
                {"placeholder": "OpenAI API Key"},
                {"window_title": "Signup - Private Browsing", "placeholder": "Email"},
                {"window_title": "Checkout - Incognito", "placeholder": "Email"},
            ]
            for ctx in sensitive_contexts:
                self.assertTrue(is_sensitive_field(ctx), f"Expected sensitive: {ctx}")
                self.assertEqual(store.match_field(ctx), [], f"Should never suggest for {ctx}")
                self.assertIsNone(store.evaluate_blur_learning(ctx, "pawan@new.dev"))

            sensitive_values = [
                "4532-0151-1283-0366",  # Valid Luhn 16-digit Visa test number
                "sk-proj-abcdefghijklmnopqrstuvwxyz123456",
                "ghp_abcdefghijklmnopqrstuvwxyz123456",
                "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
            ]
            for secret in sensitive_values:
                self.assertTrue(is_sensitive_value(secret), f"Expected sensitive value: {secret}")
                with self.assertRaises(ValueError):
                    store.add_or_update("email", secret)
                self.assertIsNone(
                    store.evaluate_blur_learning({"placeholder": "Email"}, secret)
                )

    def test_blur_learning_canonical_only_and_dismissals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            self.assertEqual(resolve_canonical_field_key({"placeholder": "GitHub profile URL"}), "github_url")
            self.assertEqual(resolve_canonical_field_key({"placeholder": "Email Subject"}), "")
            self.assertEqual(resolve_canonical_field_key({"linked_label": "Issue Title"}), "")

            # Non-canonical fields never trigger blur learning.
            self.assertIsNone(
                store.evaluate_blur_learning({"placeholder": "Email Subject"}, "Quarterly roadmap update")
            )
            self.assertIsNone(
                store.evaluate_blur_learning({"linked_label": "Issue Title"}, "Fix autofill race condition")
            )
            # Multiline fields never trigger blur learning.
            self.assertIsNone(
                store.evaluate_blur_learning(
                    {"placeholder": "Bio", "is_multiline": True},
                    "I build macOS AI tools.",
                )
            )

            # Canonical unseen field triggers a learn prompt.
            prompt = store.evaluate_blur_learning(
                {"placeholder": "GitHub profile URL", "url": "https://apply.yc.com/form"},
                "https://github.com/Jackpkn",
            )
            self.assertIsNotNone(prompt)
            assert prompt is not None
            self.assertEqual(prompt["field_key"], "github_url")
            self.assertEqual(prompt["value"], "https://github.com/Jackpkn")

            # Session-suppressed candidate returns None without writing dismissal DB.
            suppressed: set[tuple[str, str]] = {("github_url", "https://github.com/jackpkn")}
            self.assertIsNone(
                store.evaluate_blur_learning(
                    {"placeholder": "GitHub profile URL"},
                    "https://github.com/Jackpkn",
                    session_suppressed=suppressed,
                )
            )
            self.assertFalse(store.is_dismissed("github_url", "https://github.com/Jackpkn"))

            # Permanent dismissal persists across calls.
            store.dismiss_candidate("github_url", "https://github.com/Jackpkn")
            self.assertTrue(store.is_dismissed("github_url", "https://github.com/Jackpkn"))
            self.assertIsNone(
                store.evaluate_blur_learning(
                    {"placeholder": "GitHub profile URL"},
                    "https://github.com/Jackpkn",
                )
            )

            # Saving an entry stops future learn prompts for that value.
            store.add_or_update("email", "pawan@personal.dev")
            self.assertIsNone(
                store.evaluate_blur_learning({"placeholder": "Work Email"}, "pawan@personal.dev")
            )


class _StubLLMBackend:
    name = "gemini"

    def __init__(self, response_text: str) -> None:
        self.response_text = response_text
        self.calls: list[tuple[str, str]] = []

    def classify(self, event):  # pragma: no cover - unused in smart autofill tests
        raise NotImplementedError

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> str:
        self.calls.append((system_prompt, user_prompt))
        return self.response_text


class SmartAutofillTests(unittest.TestCase):
    def test_smart_autofill_offline_rules_backend_runs_local_first_single_and_multi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            store.add_or_update("email", "pawan@personal.dev", label="Email")
            store.add_or_update("github_url", "https://github.com/Jackpkn", label="GitHub")
            router = IntentRouter(backend=RuleBasedRouterBackend())

            res = run_smart_autofill(
                store,
                {
                    "request_id": "req-1",
                    "app": "Safari",
                    "url": "https://apply.example.com/form",
                    "placeholder": "Email Address",
                    "is_empty": True,
                    "surrounding_fields": [
                        {"field_index": 1, "placeholder": "GitHub URL", "is_empty": True},
                        {"field_index": 2, "placeholder": "Why do you want to join?", "is_empty": True, "is_multiline": True},
                    ],
                },
                router=router,
            )
            self.assertEqual(res["request_id"], "req-1")
            self.assertEqual(res["mode"], "multi")
            self.assertEqual(len(res["fills"]), 2)
            self.assertEqual(res["fills"][0]["field_index"], 0)
            self.assertEqual(res["fills"][0]["value"], "pawan@personal.dev")
            self.assertEqual(res["fills"][0]["source"], "local")
            self.assertEqual(res["fills"][1]["field_index"], 1)
            self.assertEqual(res["fills"][1]["value"], "https://github.com/Jackpkn")
            self.assertEqual(res["fills"][1]["source"], "local")

            # Unmatched field on offline rules backend returns graceful notice.
            empty_res = run_smart_autofill(
                store,
                {
                    "request_id": "req-2",
                    "app": "Safari",
                    "placeholder": "Tell us your story",
                    "is_empty": True,
                    "is_multiline": True,
                },
                router=router,
            )
            self.assertEqual(empty_res["mode"], "none")
            self.assertEqual(empty_res["fills"], [])
            self.assertTrue(empty_res["notice"])

    def test_smart_autofill_llm_fills_unmatched_and_scrubs_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            store = AutofillStore(db_path=db_path)
            mem = LocalMemoryStore(db_path=db_path)
            store.add_or_update("email", "pawan@personal.dev", label="Email")
            mem.save_memory("Pawan built Tori, a local-first macOS AI assistant.", tags=["project"])

            stub = _StubLLMBackend(
                '```json\n{"fills": ['
                '{"field_index": 1, "label": "Short Pitch", "value": "Built Tori, a local-first macOS AI assistant.", "confidence": 0.91},'
                '{"field_index": 2, "label": "Secret Field", "value": "sk-proj-abcdefghijklmnopqrstuvwxyz123456", "confidence": 0.95},'
                '{"field_index": 3, "label": "Password", "value": "hunter2", "confidence": 0.99}'
                ']}\n```'
            )
            router = IntentRouter(backend=stub)
            res = run_smart_autofill(
                store,
                {
                    "request_id": "req-3",
                    "app": "Google Chrome",
                    "url": "https://apply.yc.com/form?secret=dropme",
                    "placeholder": "Email",
                    "is_empty": True,
                    "surrounding_fields": [
                        {"field_index": 1, "placeholder": "Describe what you are building", "is_empty": True, "is_multiline": True},
                        {"field_index": 2, "placeholder": "Notes", "is_empty": True},
                        {"field_index": 3, "placeholder": "Password", "role": "AXSecureTextField", "is_empty": True},
                    ],
                },
                router=router,
                memory_store=mem,
            )
            self.assertEqual(len(stub.calls), 1)
            # URL query string and password field must never be sent to LLM prompt; memory must be included.
            self.assertNotIn("dropme", stub.calls[0][1])
            self.assertNotIn("Password", stub.calls[0][1])
            self.assertIn("Pawan built Tori", stub.calls[0][1])

            self.assertEqual(res["mode"], "multi")
            self.assertEqual([f["field_index"] for f in res["fills"]], [0, 1])
            self.assertEqual(res["fills"][0]["source"], "local")
            self.assertEqual(res["fills"][1]["source"], "ai")
            self.assertEqual(res["fills"][1]["value"], "Built Tori, a local-first macOS AI assistant.")

    def test_smart_autofill_respects_cancel_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            stub = _StubLLMBackend('{"fills": [{"field_index": 0, "label": "Pitch", "value": "Hi", "confidence": 0.9}]}')
            router = IntentRouter(backend=stub)
            cancel = threading.Event()
            cancel.set()
            res = run_smart_autofill(
                store,
                {"request_id": "req-4", "app": "Safari", "placeholder": "Tell us more", "is_empty": True},
                router=router,
                cancel_event=cancel,
            )
            self.assertEqual(stub.calls, [])
            self.assertEqual(res["fills"], [])


class _DelayedLLMBackend:
    name = "gemini"

    def __init__(self, delay_sec: float, value: str) -> None:
        self.delay_sec = delay_sec
        self.value = value

    def classify(self, event):  # pragma: no cover
        raise NotImplementedError

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> str:
        end = time.monotonic() + self.delay_sec
        while time.monotonic() < end:
            if cancel_event is not None and cancel_event.is_set():
                return ""
            time.sleep(0.01)
        return json.dumps(
            {"fills": [{"field_index": 0, "label": "Pitch", "value": self.value, "confidence": 0.9}]}
        )


def _read_ipc_event(sock: socket.socket, *, timeout: float = 2.0) -> dict:
    sock.settimeout(timeout)
    buf = b""
    while b"\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    line = buf.split(b"\n", 1)[0].decode("utf-8")
    return json.loads(line)


class AutofillIPCAndCLITests(unittest.TestCase):
    def test_ipc_dispatcher_low_latency_query_save_dismiss_mute_and_ai_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            sock_path = state_dir / "companion.sock"
            store = AutofillStore(db_path=state_dir / "memory.db")
            router = IntentRouter(backend=_DelayedLLMBackend(0.12, "Delayed AI Answer"))
            status_broadcasts: list[dict] = []

            dispatcher_holder: list[AutofillIPCDispatcher] = []

            def _on_cmd(msg: dict) -> None:
                dispatcher_holder[0].handle_message(msg)

            ipc = CompanionIPCServer(sock_path, on_command=_on_cmd)
            srv_end, client = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                def _on_status(cfg: dict) -> None:
                    evt = {
                        "type": "status",
                        "paused": bool(cfg["paused"]),
                        "muted_apps": list(cfg["ignored_apps"]),
                        "autofill_enabled": bool(cfg["autofill_enabled"]),
                        "autofill_learn_prompts": bool(cfg["autofill_learn_prompts"]),
                        "autofill_muted_apps": list(cfg["autofill_muted_apps"]),
                    }
                    status_broadcasts.append(evt)
                    ipc.broadcast(evt)

                dispatcher = AutofillIPCDispatcher(
                    store=store,
                    state_dir=state_dir,
                    ipc=ipc,
                    get_router=lambda: router,
                    get_memory_store=lambda: None,
                    on_status_change=_on_status,
                )
                dispatcher_holder.append(dispatcher)
                ipc.attach_socket(srv_end)
                try:
                    def send(obj: dict) -> None:
                        client.sendall((json.dumps(obj) + "\n").encode("utf-8"))

                    # 1. Save entry -> receives updated autofill_entries list.
                    send(
                        {
                            "type": "autofill_save",
                            "field_key": "email",
                            "label": "Email",
                            "value": "pawan@personal.dev",
                            "profile": "personal",
                        }
                    )
                    ev = _read_ipc_event(client)
                    self.assertEqual(ev["type"], "autofill_entries")
                    self.assertEqual(len(ev["entries"]), 1)

                    # 2. Low-latency query -> <100ms response with matching request_id.
                    t0 = time.monotonic()
                    send(
                        {
                            "type": "autofill_query",
                            "request_id": "q-42",
                            "placeholder": "Email address",
                            "app": "Safari",
                        }
                    )
                    ev = _read_ipc_event(client)
                    elapsed_ms = (time.monotonic() - t0) * 1000.0
                    self.assertLess(elapsed_ms, 100.0)
                    self.assertEqual(ev["type"], "autofill_suggestions")
                    self.assertEqual(ev["request_id"], "q-42")
                    self.assertEqual(ev["suggestions"][0]["value"], "pawan@personal.dev")

                    # 3. Blur learning prompt -> dismiss suppresses repeat prompt.
                    send(
                        {
                            "type": "autofill_observe_blur",
                            "placeholder": "GitHub URL",
                            "typed_value": "https://github.com/Jackpkn",
                            "app": "Safari",
                            "frame": {"x": 100, "y": 200, "width": 300, "height": 32},
                        }
                    )
                    ev = _read_ipc_event(client)
                    self.assertEqual(ev["type"], "autofill_learn_prompt")
                    self.assertEqual(ev["field_key"], "github_url")

                    send(
                        {
                            "type": "autofill_dismiss",
                            "field_key": "github_url",
                            "value": "https://github.com/Jackpkn",
                        }
                    )
                    time.sleep(0.05)
                    self.assertTrue(store.is_dismissed("github_url", "https://github.com/Jackpkn"))

                    # 4. Mute app updates autofill_muted_apps without touching muted_apps.
                    send({"type": "autofill_mute_app", "app": "Slack"})
                    ev = _read_ipc_event(client)
                    self.assertEqual(ev["type"], "status")
                    self.assertEqual(ev["autofill_muted_apps"], ["Slack"])
                    self.assertEqual(ev["muted_apps"], [])

                    # 5. Back-to-back autofill_ai_fill drops stale first request.
                    send(
                        {
                            "type": "autofill_ai_fill",
                            "request_id": "ai-old",
                            "placeholder": "Tell us your story",
                            "app": "Safari",
                        }
                    )
                    time.sleep(0.02)
                    send(
                        {
                            "type": "autofill_ai_fill",
                            "request_id": "ai-new",
                            "placeholder": "Tell us your story",
                            "app": "Safari",
                        }
                    )
                    ev = _read_ipc_event(client, timeout=2.0)
                    self.assertEqual(ev["type"], "autofill_ai_result")
                    self.assertEqual(ev["request_id"], "ai-new")
                    self.assertEqual(ev["fills"][0]["value"], "Delayed AI Answer")
                finally:
                    client.close()
            finally:
                ipc.close()

    def test_cli_autofill_add_list_remove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    [
                        "autofill",
                        "add",
                        "email",
                        "pawan@personal.dev",
                        "--label",
                        "Personal Email",
                        "--aliases",
                        "mail,primary",
                        "--profile",
                        "personal",
                        "--domains",
                        "github.com,vercel.com",
                        "--state-dir",
                        tmp,
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            added = json.loads(buf.getvalue())
            self.assertEqual(added["field_key"], "email")
            self.assertEqual(added["domain_hints"], ["github.com", "vercel.com"])

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main(["autofill", "list", "--state-dir", tmp, "--json"])
            self.assertEqual(rc2, 0)
            listed = json.loads(buf2.getvalue())
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["value"], "pawan@personal.dev")

            # Add second work email then delete only personal by ID and work by key+profile.
            cli_main(
                [
                    "autofill",
                    "add",
                    "email",
                    "pawan@work.io",
                    "--profile",
                    "work",
                    "--state-dir",
                    tmp,
                ]
            )
            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                rc3 = cli_main(["autofill", "remove", str(added["id"]), "--state-dir", tmp])
            self.assertEqual(rc3, 0)

            buf4 = io.StringIO()
            with redirect_stdout(buf4):
                rc4 = cli_main(
                    ["autofill", "remove", "email", "--profile", "work", "--state-dir", tmp]
                )
            self.assertEqual(rc4, 0)

            buf5 = io.StringIO()
            with redirect_stdout(buf5):
                cli_main(["autofill", "list", "--state-dir", tmp, "--json"])
            self.assertEqual(json.loads(buf5.getvalue()), [])


class FinalReviewRegressionTests(unittest.TestCase):
    def test_c1_clipboard_restore_suppression_blocks_copy_nudge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = AutofillStore(db_path=state_dir / "memory.db")
            gk = Gatekeeper()

            # 1. Self-marked pasteboard must be blocked by Gatekeeper directly.
            self_snap = ClipboardSnapshot(
                change_count=10,
                text="pawan@personal.dev",
                types=("public.utf8-plain-text", "app.tori.self-copy"),
                frontmost_app="Safari",
            )
            self.assertFalse(gk.evaluate(self_snap).allowed)

            # 2. IPC autofill_suppress_clipboard activates cooldown so restored clipboard
            #    (without self-copy marker) never fires a false copy-nudge popup.
            ipc = CompanionIPCServer(state_dir / "companion.sock")
            dispatcher = AutofillIPCDispatcher(
                store=store,
                state_dir=state_dir,
                ipc=ipc,
                get_router=lambda: None,
                get_memory_store=lambda: None,
                on_suppress_clipboard=gk.suppress_for,
            )
            self.assertTrue(
                dispatcher.handle_message({"type": "autofill_suppress_clipboard", "duration_sec": 0.5})
            )
            restored_snap = ClipboardSnapshot(
                change_count=11,
                text="User's prior clipboard text",
                types=("public.utf8-plain-text",),
                frontmost_app="Safari",
            )
            self.assertFalse(gk.evaluate(restored_snap, allow_duplicate=True).allowed)
            self.assertIsNone(build_copy_nudge_event(restored_snap, gatekeeper=gk))

    def test_c3_smart_autofill_reads_real_memory_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            LocalMemoryStore(db_path=db_path).save_memory(
                "Pawan built Tori, a local-first macOS AI assistant.",
                tags=["project"],
            )
            mem_client = MemoryClient(
                base_url="http://127.0.0.1:1",
                connect_timeout=0.05,
                read_timeout=0.05,
                local_db_path=db_path,
            )
            store = AutofillStore(db_path=db_path)
            stub = _StubLLMBackend(
                '{"fills": [{"field_index": 0, "label": "Pitch", "value": "Tori macOS AI", "confidence": 0.9}]}'
            )
            router = IntentRouter(backend=stub)
            res = run_smart_autofill(
                store,
                {"request_id": "mc-1", "app": "Safari", "placeholder": "What are you building?", "is_empty": True},
                router=router,
                memory_store=mem_client,
            )
            self.assertEqual(len(stub.calls), 1)
            self.assertIn("Pawan built Tori", stub.calls[0][1])
            self.assertEqual(res["fills"][0]["value"], "Tori macOS AI")

    def test_i4_sensitive_regex_handles_underscore_camelcase_and_pin_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            for ctx in (
                {"dom_id": "user_password"},
                {"dom_id": "email_otp"},
                {"dom_id": "card_cvv"},
                {"dom_id": "auth_token"},
                {"dom_id": "confirmPassword"},
                {"placeholder": "Enter your PIN code"},
                {"linked_label": "Bank PIN code"},
            ):
                self.assertTrue(is_sensitive_field(ctx), f"Expected sensitive: {ctx}")
                self.assertEqual(resolve_canonical_field_key(ctx), "")

            # Postal PIN code / Pincode remains eligible as postal_code.
            self.assertFalse(is_sensitive_field({"placeholder": "Postal PIN Code"}))
            self.assertEqual(resolve_canonical_field_key({"placeholder": "Postal PIN Code"}), "postal_code")
            self.assertFalse(is_sensitive_field({"placeholder": "Pincode"}))
            self.assertEqual(resolve_canonical_field_key({"placeholder": "Pincode"}), "postal_code")

            with self.assertRaises(ValueError):
                store.add_or_update("user_password", "not-a-secret-value")

    def test_i5_autofill_cancel_ai_cancels_inflight_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = AutofillStore(db_path=state_dir / "memory.db")
            router = IntentRouter(backend=_DelayedLLMBackend(0.15, "Should Not Arrive"))
            broadcasted: list[dict] = []

            class _FakeIPC:
                def broadcast(self, ev: dict) -> None:
                    broadcasted.append(ev)

            dispatcher = AutofillIPCDispatcher(
                store=store,
                state_dir=state_dir,
                ipc=_FakeIPC(),
                get_router=lambda: router,
                get_memory_store=lambda: None,
            )
            dispatcher.handle_message(
                {
                    "type": "autofill_ai_fill",
                    "request_id": "ai-cancel-me",
                    "placeholder": "Tell us about yourself",
                    "app": "Safari",
                }
            )
            time.sleep(0.02)
            self.assertTrue(dispatcher.handle_message({"type": "autofill_cancel_ai"}))
            time.sleep(0.22)
            self.assertEqual(broadcasted, [])

    def test_i6_matcher_does_not_spam_unrelated_single_token_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AutofillStore(db_path=Path(tmp) / "memory.db")
            store.add_or_update("full_name", "Pawan Kumar", label="Full Name")
            store.add_or_update("email", "pawan@personal.dev", label="Email")
            store.add_or_update("street_address", "221B Baker Street", label="Street Address")

            for unrelated in (
                {"placeholder": "Repository name", "app": "Safari"},
                {"placeholder": "Email Subject", "app": "Mail"},
                {"placeholder": "IP Address", "app": "Terminal"},
                {"placeholder": "Search with Google or enter address", "app": "Firefox"},
            ):
                self.assertEqual(store.match_field(unrelated), [], f"Unexpected spam match for {unrelated}")

            # Genuine profile fields still match strongly.
            self.assertEqual(store.match_field({"placeholder": "Your Full Name"})[0]["value"], "Pawan Kumar")
            self.assertEqual(store.match_field({"placeholder": "Email Address"})[0]["value"], "pawan@personal.dev")
            self.assertEqual(store.match_field({"placeholder": "Street Address"})[0]["value"], "221B Baker Street")

    def test_i7_site_footer_anchors_exist_on_page(self) -> None:
        import re

        repo_root = Path(__file__).resolve().parents[1]
        sections_dir = repo_root / "website" / "src" / "components" / "sections"
        footer_src = (sections_dir / "site-footer.tsx").read_text(encoding="utf-8")
        footer_anchors = set(re.findall(r'href:\s*"#([a-z0-9\-]+)"', footer_src))
        self.assertTrue(footer_anchors)

        defined_ids: set[str] = set()
        for tsx in sections_dir.glob("*.tsx"):
            defined_ids.update(re.findall(r'id="([a-z0-9\-]+)"', tsx.read_text(encoding="utf-8")))
        missing = footer_anchors - defined_ids
        self.assertEqual(missing, set(), f"Dead footer anchors: {missing}")

    def test_i8_settings_concurrent_save_and_load_is_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            errors: list[Exception] = []

            def writer_ignored() -> None:
                try:
                    for i in range(25):
                        save_user_settings(state_dir, ignore_app=f"IgnoredApp{i}")
                except Exception as exc:
                    errors.append(exc)

            def writer_autofill() -> None:
                try:
                    for i in range(25):
                        save_user_settings(state_dir, mute_autofill_app=f"MutedApp{i}")
                except Exception as exc:
                    errors.append(exc)

            def reader() -> None:
                try:
                    for _ in range(50):
                        cfg = load_user_settings(state_dir)
                        self.assertIsInstance(cfg["ignored_apps"], list)
                        self.assertIsInstance(cfg["autofill_muted_apps"], list)
                except Exception as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=writer_ignored),
                threading.Thread(target=writer_autofill),
                threading.Thread(target=reader),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            final = load_user_settings(state_dir)
            self.assertEqual(len(final["ignored_apps"]), 25)
            self.assertEqual(len(final["autofill_muted_apps"]), 25)


class AutofillAgentSyncAndPDFTests(unittest.TestCase):
    def test_agent_loop_exposes_autofill_tools_and_syncs_memory_save(self) -> None:
        from clipagent.actions import ActionExecutor
        from clipagent.agent_loop import AGENT_SYSTEM_PROMPT, TOOL_DECLARATIONS, ToriAgentLoop

        tool_names = {t["name"] for t in TOOL_DECLARATIONS}
        self.assertIn("autofill_save", tool_names)
        self.assertIn("autofill_list", tool_names)
        self.assertIn("autofill_delete", tool_names)
        self.assertIn("autofill_save", AGENT_SYSTEM_PROMPT)

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            db_path = state_dir / "memory.db"
            mem = MemoryClient(
                base_url="http://127.0.0.1:1",
                connect_timeout=0.05,
                read_timeout=0.05,
                local_db_path=db_path,
            )
            exe = ActionExecutor(state_dir=state_dir, macos_integrations=False, dry_run=True)
            loop = ToriAgentLoop(
                memory_client=mem,
                executor=exe,
                state_dir=state_dir,
            )

            # 1. Explicit autofill_save + autofill_list works directly in Tori chat.
            res_save, _ = loop._dispatch_tool(
                "autofill_save",
                {
                    "field_key": "github_url",
                    "value": "https://github.com/Jackpkn",
                    "label": "GitHub",
                    "profile": "personal",
                },
                user_instruction="add my github to autofill",
                source_app="Dia",
                pause_on_sensitive=False,
            )
            self.assertTrue(res_save["ok"])

            res_list, _ = loop._dispatch_tool(
                "autofill_list",
                {},
                user_instruction="what is in my autofill?",
                source_app="Dia",
                pause_on_sensitive=False,
            )
            self.assertTrue(res_list["ok"])
            self.assertEqual(len(res_list["entries"]), 1)
            self.assertEqual(res_list["entries"][0]["value"], "https://github.com/Jackpkn")

            # 2. memory_save of a canonical profile fact auto-syncs into autofill_entries.
            res_mem, _ = loop._dispatch_tool(
                "memory_save",
                {
                    "fact": "User's LinkedIn profile URL",
                    "detail": "https://www.linkedin.com/in/pawan-software-developer/",
                    "category": "profile",
                },
                user_instruction="remember my linkedin",
                source_app="Dia",
                pause_on_sensitive=False,
            )
            self.assertTrue(res_mem["ok"])
            store = AutofillStore(db_path=db_path)
            li_matches = store.match_field({"placeholder": "LinkedIn Profile URL", "app": "Dia"})
            self.assertTrue(li_matches, "memory_save profile LinkedIn should be searchable in autofill")
            self.assertEqual(
                li_matches[0]["value"],
                "https://www.linkedin.com/in/pawan-software-developer/",
            )

            # 3. autofill_delete removes entry cleanly.
            res_del, _ = loop._dispatch_tool(
                "autofill_delete",
                {"target": "github_url"},
                user_instruction="remove github from autofill",
                source_app="Dia",
                pause_on_sensitive=False,
            )
            self.assertTrue(res_del["ok"])
            self.assertEqual(res_del["removed"], 1)

    def test_autofill_store_syncs_existing_profile_memories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            LocalMemoryStore(db_path=db_path).save_memory(
                "User's LinkedIn profile URL",
                detail="https://www.linkedin.com/in/pawan-software-developer/",
                plane="profile",
            )
            LocalMemoryStore(db_path=db_path).save_memory(
                "My email is pawan@example.dev",
                plane="profile",
            )
            store = AutofillStore(db_path=db_path)
            synced = store.sync_from_memories()
            self.assertGreaterEqual(synced, 2)

            li = store.match_field({"placeholder": "LinkedIn URL", "app": "Dia"})
            self.assertEqual(li[0]["value"], "https://www.linkedin.com/in/pawan-software-developer/")
            em = store.match_field({"placeholder": "Email address", "app": "Dia"})
            self.assertEqual(em[0]["value"], "pawan@example.dev")

    def test_read_file_extracts_pdf_natively_without_binary_garbage(self) -> None:
        from clipagent.file_tools import tool_read_file

        # Build a valid single-page PDF with exact xref byte offsets for Apple PDFKit.
        stream = b"BT /F1 12 Tf 10 100 Td (LinkedIn https://linkedin.com/in/pawan-test) Tj ET\n"
        objs = [
            b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
            b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
            f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"endstream endobj\n",
            b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        ]
        pdf = bytearray(b"%PDF-1.4\n")
        offsets: list[int] = []
        for obj in objs:
            offsets.append(len(pdf))
            pdf.extend(obj)
        xref_pos = len(pdf)
        pdf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
        for off in offsets:
            pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        pdf.extend(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "resume.pdf"
            pdf_path.write_bytes(bytes(pdf))
            res = tool_read_file(str(pdf_path))
            self.assertTrue(res["ok"], f"tool_read_file failed: {res}")
            self.assertEqual(res.get("format"), "pdf")
            self.assertIn("pawan-test", res["content"])


if __name__ == "__main__":
    unittest.main()
