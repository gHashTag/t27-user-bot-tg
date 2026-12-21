"""Unit tests for runner/ub_runner.py guardrails (no network, no telethon)."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ub_runner as ub  # noqa: E402


class AllowlistTests(unittest.TestCase):
    def test_default_allowlist_contains_own_bots_only(self) -> None:
        al = ub.load_allowlist("")
        self.assertTrue(ub.is_target_allowed("@t27ai_bot", al))
        self.assertTrue(ub.is_target_allowed("@GoodTimeAgency_bot", al))
        self.assertFalse(ub.is_target_allowed("@stranger_bot", al))

    def test_custom_allowlist_normalizes_and_accepts_numeric_id(self) -> None:
        al = ub.load_allowlist(" @Test_Bot , -100123456 ")
        self.assertTrue(ub.is_target_allowed("@test_bot", al))
        self.assertTrue(ub.is_target_allowed("-100123456", al))
        self.assertFalse(ub.is_target_allowed("@t27ai_bot", al))

    def test_wildcard_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ub.load_allowlist("*")

    def test_invalid_token_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ub.load_allowlist("not_a_handle")


class PlanAndAuditTests(unittest.TestCase):
    def test_plan_is_deterministic_and_blocks_unlisted_target(self) -> None:
        sc_ok = ub.Scenario(
            id="s1", name="ok", bot="@t27ai_bot", transport="mtproto",
            send="/start", expect="hi", timeout_ms=30000,
        )
        sc_bad = ub.Scenario(
            id="s2", name="bad", bot="@unlisted_bot", transport="mtproto",
            send="/start", expect="hi", timeout_ms=30000,
        )
        p1 = ub.build_plan([sc_ok], ub.DEFAULT_ALLOWED_TARGETS, test_mode=True)
        p2 = ub.build_plan([sc_ok], ub.DEFAULT_ALLOWED_TARGETS, test_mode=True)
        self.assertEqual(p1["plan_id"], p2["plan_id"])
        self.assertFalse(p1["has_blocked"])
        self.assertEqual(p1["items"][0]["status"], "READY")

        p_bad = ub.build_plan([sc_bad], ub.DEFAULT_ALLOWED_TARGETS, test_mode=True)
        self.assertTrue(p_bad["has_blocked"])
        self.assertEqual(p_bad["items"][0]["status"], "BLOCKED")

    def test_run_scenario_blocks_unlisted_and_writes_audit(self) -> None:
        sc = ub.Scenario(
            id="blocked-test", name="blocked", bot="@stranger_bot",
            transport="mtproto", send="/start", expect="hi", timeout_ms=30000,
        )
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp) / "outgoing-audit.jsonl"
            res = asyncio.run(
                ub.run_scenario(
                    client=None,  # must never be touched
                    sc=sc,
                    pacer=ub.Pacer(),
                    allowlist=ub.DEFAULT_ALLOWED_TARGETS,
                    plan_id="deadbeefcafebabe",
                    audit_path=audit,
                    test_mode=True,
                )
            )
            self.assertEqual(res.verdict, "BLOCKED")
            lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["action"], "blocked")
            self.assertEqual(lines[0]["plan_id"], "deadbeefcafebabe")
            self.assertTrue(lines[0]["test_mode"])

    def test_cli_defaults_to_plan_and_blocks_mismatched_confirm_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp) / "outgoing-audit.jsonl"
            with mock.patch.object(ub, "AUDIT_LOG_PATH", audit):
                with mock.patch("sys.argv", ["ub_runner.py", "--scenario", "start-t27ai-bot"]):
                    rc = ub.main()
                    self.assertEqual(rc, 0)
                with mock.patch(
                    "sys.argv",
                    [
                        "ub_runner.py",
                        "--scenario", "start-t27ai-bot",
                        "--apply",
                        "--confirm-plan", "wrongplanid00000",
                    ],
                ):
                    rc_bad = ub.main()
                    self.assertEqual(rc_bad, 3)


if __name__ == "__main__":
    unittest.main()
