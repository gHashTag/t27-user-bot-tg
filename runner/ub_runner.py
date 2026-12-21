#!/usr/bin/env python3
"""ub_runner.py -- userbot dispatcher for live-path bot testing.

Reads scenarios (JSON), drives the bot under test as a real Telegram user
(MTProto via Telethon), asserts on replies, measures time, writes evidence.

Safety:
  - separate test account only (TEST_ACCOUNT_REQUIRED)
  - own bots and test data only (OWN_BOTS_ONLY)
  - calm pace: <= MAX_MSGS_PER_MIN messages per minute
  - honour FLOOD_WAIT, never bypass
  - no broadcasts

Secrets come from the environment (EnvironmentFile, mode 600):
  TG_API_ID, TG_API_HASH, TG_SESSION, TG_PHONE (optional)

Usage:
  python ub_runner.py --scenario start-t27ai-bot
  python ub_runner.py --all
  python ub_runner.py --list
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass, field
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

MAX_MSGS_PER_MIN = 10
PACING_WINDOW_S = 60.0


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


async def run_scenario(client: TelegramClient, sc: Scenario, pacer: Pacer) -> StepResult:
    if sc.transport != "mtproto":
        return StepResult(
            scenario_id=sc.id, sent=False, answered=False, expected_found=False,
            within_timeout=False, elapsed_ms=0, verdict="SKIP",
            error=f"transport {sc.transport} is not handled by this runner yet",
        )
    if not sc.test_only:
        return StepResult(
            scenario_id=sc.id, sent=False, answered=False, expected_found=False,
            within_timeout=False, elapsed_ms=0, verdict="BLOCKED",
            error="scenario is not marked test-only; refusing to run",
        )

    await pacer.wait()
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
        if exc.seconds <= 120:
            await asyncio.sleep(exc.seconds)
        else:
            error += " (not waiting: above 120s cap)"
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
    result.evidence_path = write_evidence(sc, result)
    return result


def write_evidence(sc: Scenario, result: StepResult) -> str:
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

    client = make_client()
    pacer = Pacer()
    results: list[StepResult] = []
    await client.start()
    try:
        for sc in selected:
            result = await run_scenario(client, sc, pacer)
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
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
