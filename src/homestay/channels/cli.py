"""Terminal channel. `python -m homestay.channels.cli [--dry-run]`; reads messages from stdin."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import date

from homestay import config
from homestay.engine.data import DataError, DataStore
from homestay.flow.conversation import Bot
from homestay.llm.client import LLMClient
from homestay.llm.stub import StubClient
from homestay.metrics import Metrics
from homestay.models import Message


class CliChannel:
    name = "cli"

    def __init__(self, show_timing: bool = True) -> None:
        self.show_timing = show_timing

    async def send(self, guest_id: str, text: str) -> None:
        return None  # printing is done by the loop so it can show timing

    async def send_typing(self, guest_id: str) -> None:
        return None  # stub: a real channel would show "typing..." here


def setup_logging() -> None:
    config.SETTINGS.log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=config.SETTINGS.log_dir / "bot.log", level=logging.INFO, encoding="utf-8",
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )  # fmt: skip


async def amain(args: argparse.Namespace) -> int:
    if args.today:
        os.environ["HOMESTAY_TODAY"] = args.today
    try:
        store = DataStore(config.SETTINGS.data_dir)
    except DataError as e:
        print(e, file=sys.stderr)
        return 2
    metrics = Metrics(log_file=config.SETTINGS.log_dir / "calls.jsonl")
    try:
        client = StubClient(metrics) if args.dry_run else LLMClient(metrics)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    await client.warm()
    bot = Bot(client, store, CliChannel(), metrics, today=config.today)
    mode = "DRY-RUN (stubbed model)" if args.dry_run else "LIVE"
    print(f"Coorg Homestay Concierge [{mode}] today={config.today()}  - type a guest message, Ctrl+Z/Ctrl+D to quit")

    loop = asyncio.get_running_loop()
    while True:
        try:
            line = await loop.run_in_executor(None, sys.stdin.readline)
        except KeyboardInterrupt:
            break
        if not line:
            break
        line = line.rstrip("\n")
        if line.strip().lower() in {"/quit", "/exit"}:
            break
        r = await bot.handle(Message(channel="cli", guest_id=args.guest, text=line))
        print(f"> {line}")
        print(f"bot: {r.text}")
        tag = r.path + (f" / {r.handoff}" if r.handoff else "")
        print(f"     [{tag}  {r.latency_ms:.1f} ms  ${r.cost_usd:.5f}  calls={r.calls}]\n")
    print(metrics.summary())
    return 0


def main() -> None:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    p = argparse.ArgumentParser(description="Coorg Homestay Concierge (CLI)")
    p.add_argument("--dry-run", action="store_true", help="stubbed model, no API key or network")
    p.add_argument("--guest", default="cli-guest", help="guest id (separate conversation state)")
    p.add_argument("--today", help="pin today's date YYYY-MM-DD (repeatable demos)")
    args = p.parse_args()
    if args.today:
        date.fromisoformat(args.today)
    setup_logging()
    raise SystemExit(asyncio.run(amain(args)))


if __name__ == "__main__":
    main()
