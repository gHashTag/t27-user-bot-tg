#!/usr/bin/env python3
"""ub_runner.py -- userbot dispatcher for live-path bot testing.

Reads scenarios (JSON), validates them against an explicit target allowlist,
produces a deterministic plan (--plan, default fail-closed mode), and only
connects to Telegram when explicitly invoked with --apply. Every outgoing
action is appended to evidence/outgoing-audit.jsonl.

Safety:
  - separate test account only (TEST_ACCOUNT_REQUIRED)
  - own bots and test data only (OWN_BOTS_ONLY, explicit allowlist)
  - two-step confirmation: --plan -> --apply [--confirm-plan <id>]
  - append-only outgoing audit log (no secrets recorded)
  - calm pace: <= MAX_MSGS_PER_MIN messages per minute
  - honour FLOOD_WAIT (sleep up to FLOOD_WAIT_CAP_S), never bypass
  - no broadcasts

Secrets come from the environment (EnvironmentFile, mode 600):
  TG_API_ID, TG_API_HASH, TG_SESSION, TG_PHONE (optional)

Optional guard configuration:
  UB_ALLOWED_TARGETS  comma-separated @username or numeric chat IDs (no '*')
  TG_TEST_MODE=1      marks run as targeting Telegram test server

Usage:
  python ub_runner.py --list
  python ub_runner.py --scenario start-t27ai-bot --plan
  python ub_runner.py --scenario start-t27ai-bot --apply --confirm-plan <id>
  python ub_runner.py --all --apply
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from telethon import TelegramClient
    from telethon.errors import FloodWaitError
    from telethon.tl.custom.message import Message
except ImportError:  # pragma: no cover - exercised only without deps
    TelegramClient = None  # type: ignore
    FloodWaitError = None  # type: ignore
    Message = Any  # type: ignore

ROOT = Path(__file__).resolve().parent
SCENARIOS_PATH = ROOT / "scenarios.json"
EVIDENCE_DIR = ROOT.parent / "evidence"
AUDIT_LOG_PATH = EVIDENCE_DIR / "outgoing-audit.jsonl"

MAX_MSGS_PER_MIN = 10
PACING_WINDOW_S = 60.0
FLOOD_WAIT_CAP_S = 120

DEFAULT_ALLOWED_TARGETS = frozenset({
    "@t27ai_bot",
    "@hermes_agent_t27_bot",
    "@goodtimeagency_bot",
})
_TARGET_RE = re.compile(r"^(@[a-z0-9_]{3,64}|-?[0-9]+)$")


@dataclass
class Scenario:
    id: str
    name: str
    bot: str
    transport: str
    send: str
    expect: str
    timeout_ms: int
    test_only: bool = True
    cancel_after: bool = False
    no_real_payments: bool = True
    check_logs: bool = False


@dataclass
class StepResult:
    scenario_id: str
    sent: bool
    answered: bool
    expected_found: bool
    within_timeout: bool
    elapsed_ms: int
    reply_text: str = ""
    verdict: str = "FAIL"
    error: str = ""
    evidence_path: str = ""


def load_scenarios(path: Path = SCENARIOS_PATH) -> dict[str, Scenario]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, Scenario] = {}
    for item in raw["scenarios"]:
        sc = Scenario(**item)
        out[sc.id] = sc
    return out


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_test_mode() -> bool:
    return os.environ.get("TG_TEST_MODE", "").strip() == "1"


def normalize_target(target: str) -> str:
    return target.strip().lower()


def load_allowlist(env_value: str | None = None) -> frozenset[str]:
    """Return normalized allowlist of permitted targets (fail-closed)."""
    raw = os.environ.get("UB_ALLOWED_TARGETS") if env_value is None else env_value
    if raw is None or not raw.strip():
        return DEFAULT_ALLOWED_TARGETS
    targets: set[str] = set()
    for part in raw.split(","):
        tok = normalize_target(part)
        if not tok:
            continue
        if "*" in tok:
            raise ValueError("wildcard '*' is forbidden in UB_ALLOWED_TARGETS")
        if not _TARGET_RE.match(tok):
            raise ValueError(f"invalid target in UB_ALLOWED_TARGETS: {part!r}")
        targets.add(tok)
    if not targets:
        raise ValueError("UB_ALLOWED_TARGETS resolved to empty set")
    return frozenset(targets)


def is_target_allowed(target: str, allowlist: frozenset[str]) -> bool:
    return normalize_target(target) in allowlist


def msg_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def build_plan(
    selected: list[Scenario],
    allowlist: frozenset[str],
    test_mode: bool = False,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    has_blocked = False
    for sc in selected:
        allowed = is_target_allowed(sc.bot, allowlist)
        if not sc.test_only or not allowed:
            status = "BLOCKED"
            has_blocked = True
            reason = (
                "scenario is not marked test-only"
                if not sc.test_only
                else f"target {sc.bot} is not in allowlist"
            )
        elif sc.transport != "mtproto":
            status = "SKIP"
            reason = f"transport {sc.transport} is not handled by this runner yet"
        else:
            status = "READY"
            reason = ""
        items.append({
            "scenario": sc.id,
            "target": sc.bot,
            "transport": sc.transport,
            "send_sha256": msg_sha256(sc.send),
            "send_len": len(sc.send),
            "expect": sc.expect,
            "timeout_ms": sc.timeout_ms,
            "allowlisted": allowed,
            "test_only": sc.test_only,
            "status": status,
            "reason": reason,
        })
    canonical = json.dumps(
        {"test_mode": test_mode, "items": items},
        sort_keys=True,
        ensure_ascii=False,
    )
    plan_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return {
        "mode": "plan",
        "plan_id": plan_id,
        "test_mode": test_mode,
        "allowlist": sorted(allowlist),
        "has_blocked": has_blocked,
        "items": items,
        "at": now_utc(),
    }


def append_audit(entry: dict[str, Any], path: Path | None = None) -> str:
    target = AUDIT_LOG_PATH if path is None else path
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {"at": now_utc(), **entry}
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return str(target)


class Pacer:
    """Token-bucket-ish pacer: no more than MAX_MSGS_PER_MIN per minute."""

    def __init__(self, max_per_min: int = MAX_MSGS_PER_MIN) -> None:
        self.max_per_min = max_per_min
        self._sent: list[float] = []

    async def wait(self) -> None:
        now = time.monotonic()
        self._sent = [t for t in self._sent if now - t < PACING_WINDOW_S]
        if len(self._sent) >= self.max_per_min:
            sleep_for = PACING_WINDOW_S - (now - self._sent[0])
            if sleep_for > 0:
                await asyncio.sleep(sleep_for)
            self._sent = [t for t in self._sent if time.monotonic() - t < PACING_WINDOW_S]
        self._sent.append(time.monotonic())


def verdict_of(sent: bool, answered: bool, expected_found: bool, within_timeout: bool) -> str:
    if sent and answered and expected_found and within_timeout:
        return "PASS"
    return "FAIL"


def make_client() -> TelegramClient:
    api_id = os.environ.get("TG_API_ID")
    api_hash = os.environ.get("TG_API_HASH")
    session = os.environ.get("TG_SESSION", str(ROOT / "ub.session"))
    if not api_id or not api_hash:
        raise SystemExit("TG_API_ID / TG_API_HASH are not set (EnvironmentFile, mode 600)")
    if TelegramClient is None:
        raise SystemExit("telethon is not installed: pip install -r requirements.txt")
    return TelegramClient(session, int(api_id), api_hash)


async def run_scenario(
    client: TelegramClient,
    sc: Scenario,
    pacer: Pacer,
    allowlist: frozenset[str] = DEFAULT_ALLOWED_TARGETS,
    plan_id: str = "",
    audit_path: Path | None = None,
    test_mode: bool = False,
) -> StepResult:
    if sc.transport != "mtproto":
        result = StepResult(
            scenario_id=sc.id, sent=False, answered=False, expected_found=False,
            within_timeout=False, elapsed_ms=0, verdict="SKIP",
            error=f"transport {sc.transport} is not handled by this runner yet",
        )
        append_audit({
            "action": "skip",
            "plan_id": plan_id,
            "scenario": sc.id,
            "target": sc.bot,
            "transport": sc.transport,
            "msg_sha256": msg_sha256(sc.send),
            "test_mode": test_mode,
            "verdict": result.verdict,
            "error": result.error,
        }, path=audit_path)
        return result

    if not sc.test_only:
        result = StepResult(
            scenario_id=sc.id, sent=False, answered=False, expected_found=False,
            within_timeout=False, elapsed_ms=0, verdict="BLOCKED",
            error="scenario is not marked test-only; refusing to run",
        )
        append_audit({
            "action": "blocked",
            "plan_id": plan_id,
            "scenario": sc.id,
            "target": sc.bot,
            "transport": sc.transport,
            "msg_sha256": msg_sha256(sc.send),
            "test_mode": test_mode,
            "verdict": result.verdict,
            "error": result.error,
        }, path=audit_path)
        return result

    if not is_target_allowed(sc.bot, allowlist):
        result = StepResult(
            scenario_id=sc.id, sent=False, answered=False, expected_found=False,
            within_timeout=False, elapsed_ms=0, verdict="BLOCKED",
            error=f"target {sc.bot} is not in allowlist; refusing to send",
        )
        append_audit({
            "action": "blocked",
            "plan_id": plan_id,
            "scenario": sc.id,
            "target": sc.bot,
            "transport": sc.transport,
            "msg_sha256": msg_sha256(sc.send),
            "test_mode": test_mode,
            "verdict": result.verdict,
            "error": result.error,
        }, path=audit_path)
        return result

    await pacer.wait()
    append_audit({
        "action": "send",
        "plan_id": plan_id,
        "scenario": sc.id,
        "target": sc.bot,
        "transport": sc.transport,
        "msg_sha256": msg_sha256(sc.send),
        "test_mode": test_mode,
        "verdict": "PENDING",
        "error": "",
    }, path=audit_path)

    started = time.monotonic()
    sent = answered = expected_found = within_timeout = False
    reply_text = ""
    error = ""
    try:
        async with client.conversation(sc.bot, timeout=sc.timeout_ms / 1000) as conv:
            await conv.send_message(sc.send)
            sent = True
            reply: Message = await conv.get_response()
            answered = True
            reply_text = (reply.raw_text or "")[:2000]
            expected_found = sc.expect.lower() in reply_text.lower()
            within_timeout = True  # conversation timeout already enforced
    except FloodWaitError as exc:  # honour the wait, never bypass
        error = f"FLOOD_WAIT {exc.seconds}s"
        if exc.seconds <= FLOOD_WAIT_CAP_S:
            await asyncio.sleep(exc.seconds)
        else:
            error += f" (not waiting: above {FLOOD_WAIT_CAP_S}s cap)"
    except Exception as exc:  # noqa: BLE001 - report, do not crash the batch
        error = f"{type(exc).__name__}: {exc}"

    elapsed_ms = int((time.monotonic() - started) * 1000)
    if sent and answered and elapsed_ms > sc.timeout_ms:
        within_timeout = False

    result = StepResult(
        scenario_id=sc.id, sent=sent, answered=answered, expected_found=expected_found,
        within_timeout=within_timeout, elapsed_ms=elapsed_ms, reply_text=reply_text,
        verdict=verdict_of(sent, answered, expected_found, within_timeout), error=error,
    )
    result.evidence_path = write_evidence(sc, result, test_mode=test_mode, plan_id=plan_id)
    append_audit({
        "action": "result",
        "plan_id": plan_id,
        "scenario": sc.id,
        "target": sc.bot,
        "transport": sc.transport,
        "msg_sha256": msg_sha256(sc.send),
        "test_mode": test_mode,
        "elapsed_ms": result.elapsed_ms,
        "verdict": result.verdict,
        "error": result.error,
        "evidence": result.evidence_path,
    }, path=audit_path)
    return result


def write_evidence(
    sc: Scenario,
    result: StepResult,
    test_mode: bool = False,
    plan_id: str = "",
) -> str:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = EVIDENCE_DIR / f"{stamp}-{sc.id}.json"
    payload = {
        "scenario": sc.id,
        "name": sc.name,
        "bot": sc.bot,
        "transport": sc.transport,
        "sent_text": sc.send,
        "expected": sc.expect,
        "timeout_ms": sc.timeout_ms,
        "plan_id": plan_id,
        "test_mode": test_mode,
        "verdict": result.verdict,
        "elapsed_ms": result.elapsed_ms,
        "sent": result.sent,
        "answered": result.answered,
        "expected_found": result.expected_found,
        "within_timeout": result.within_timeout,
        "reply_text": result.reply_text,
        "error": result.error,
        "at": now_utc(),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(path)


def print_result(result: StepResult) -> None:
    print(json.dumps({
        "scenario": result.scenario_id,
        "verdict": result.verdict,
        "elapsed_ms": result.elapsed_ms,
        "sent": result.sent,
        "answered": result.answered,
        "expected_found": result.expected_found,
        "within_timeout": result.within_timeout,
        "error": result.error,
        "reply": result.reply_text[:200],
        "evidence": result.evidence_path,
    }, ensure_ascii=False))


async def main_async(args: argparse.Namespace) -> int:
    scenarios = load_scenarios()
    if args.list:
        for sc in scenarios.values():
            print(f"{sc.id}\t{sc.bot}\t{sc.transport}\t{sc.name}")
        return 0

    if args.scenario:
        if args.scenario not in scenarios:
            print(f"unknown scenario: {args.scenario}", file=sys.stderr)
            return 2
        selected = [scenarios[args.scenario]]
    elif args.all:
        selected = list(scenarios.values())
    else:
        print("pass --scenario <id> or --all", file=sys.stderr)
        return 2

    try:
        allowlist = load_allowlist()
    except ValueError as exc:
        print(f"invalid allowlist: {exc}", file=sys.stderr)
        return 3

    test_mode = is_test_mode()
    plan = build_plan(selected, allowlist, test_mode=test_mode)

    # Fail-closed default: plan only unless --apply is passed explicitly.
    if not args.apply or args.plan:
        for item in plan["items"]:
            append_audit({
                "action": "plan",
                "plan_id": plan["plan_id"],
                "scenario": item["scenario"],
                "target": item["target"],
                "transport": item["transport"],
                "msg_sha256": item["send_sha256"],
                "test_mode": test_mode,
                "verdict": item["status"],
                "error": item["reason"],
            })
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 3 if plan["has_blocked"] else 0

    if args.confirm_plan and args.confirm_plan != plan["plan_id"]:
        print(
            f"plan_id mismatch: expected {plan['plan_id']}, got {args.confirm_plan}",
            file=sys.stderr,
        )
        return 3

    client = make_client()
    pacer = Pacer()
    results: list[StepResult] = []
    await client.start()
    try:
        for sc in selected:
            result = await run_scenario(
                client,
                sc,
                pacer,
                allowlist=allowlist,
                plan_id=plan["plan_id"],
                test_mode=test_mode,
            )
            results.append(result)
            print_result(result)
    finally:
        await client.disconnect()

    failed = [r for r in results if r.verdict == "FAIL"]
    blocked = [r for r in results if r.verdict == "BLOCKED"]
    if failed:
        return 1
    if blocked:
        return 3
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="userbot dispatcher for live-path bot testing")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--scenario", help="scenario id to run")
    group.add_argument("--all", action="store_true", help="run every scenario")
    group.add_argument("--list", action="store_true", help="list scenarios")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--plan",
        action="store_true",
        help="build and audit plan without sending (default fail-closed mode)",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="connect to Telegram and execute allowed scenarios",
    )
    parser.add_argument(
        "--confirm-plan",
        default="",
        help="require exact plan_id produced by --plan before sending",
    )
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
