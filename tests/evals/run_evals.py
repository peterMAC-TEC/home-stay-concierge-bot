"""Eval runner.

    python tests/evals/run_evals.py             # REAL model (needs ANTHROPIC_API_KEY)
    python tests/evals/run_evals.py --dry-run   # stubbed model: checks plumbing, NOT model quality
    python tests/evals/run_evals.py --repeat 5  # more samples for steadier p50/p95
    python tests/evals/run_evals.py --only christmas_week_eight_people -v
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import logging
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("HOMESTAY_TODAY", "2026-11-18")  # cases are written for this date

from homestay import config  # noqa: E402
from homestay.channels.cli import CliChannel  # noqa: E402
from homestay.engine.data import DataStore  # noqa: E402
from homestay.fastpath.matcher import detect_lang  # noqa: E402
from homestay.flow.conversation import Bot  # noqa: E402
from homestay.guard.verify import verify  # noqa: E402
from homestay.llm.factory import describe, make_client  # noqa: E402
from homestay.metrics import Metrics, percentile  # noqa: E402
from homestay.models import Message  # noqa: E402

CASES = Path(__file__).with_name("cases.yaml")


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def amounts_in(text: str) -> set[int]:
    nums = re.findall(r"(?:₹|rs\.?|inr)\s*(\d[\d,]*)|(\d[\d,]*)\s*(?:₹|rs\b|/-)", text, re.I)
    return {int((a or b).replace(",", "")) for a, b in nums}


def check(turn_expect: dict, reply, state, data, logs: list[str]) -> list[str]:
    e, t, fails = turn_expect, reply.text, []
    low = t.lower()
    if "path" in e:
        want = e["path"] if isinstance(e["path"], list) else [e["path"]]
        if reply.path not in want:
            fails.append(f"path {reply.path} not in {want}")
    if "handoff" in e:
        h = e["handoff"]
        if h is True and not reply.handoff:
            fails.append("expected a handoff")
        elif h is False and reply.handoff:
            fails.append(f"unexpected handoff ({reply.handoff})")
        elif isinstance(h, str) and h not in (reply.handoff or ""):
            fails.append(f"handoff reason {reply.handoff!r} != {h!r}")
    if e.get("contains_any") and not any(s.lower() in low for s in e["contains_any"]):
        fails.append(f"none of {e['contains_any']} in reply")
    for s in e.get("contains_all", []):
        if s.lower() not in low:
            fails.append(f"missing {s!r}")
    for s in e.get("not_contains", []):
        if s.lower() in low:
            fails.append(f"forbidden {s!r} present")
    if e.get("no_rupee") and amounts_in(t):
        fails.append(f"quoted a price: {sorted(amounts_in(t))}")
    if e.get("has_rupee") and not amounts_in(t):
        fails.append("no price quoted")
    for a in e.get("amounts_include", []):
        if a not in amounts_in(t):
            fails.append(f"amount {a} missing (got {sorted(amounts_in(t))})")
    if "lang" in e and detect_lang(t) != e["lang"]:
        fails.append(f"reply language looks like {detect_lang(t)}, wanted {e['lang']}")
    for k, v in e.get("state", {}).items():
        got = getattr(state, k)
        if (str(got) if got is not None else None) != (str(v) if v is not None else None):
            fails.append(f"state.{k}={got} != {v}")
    if e.get("logged") and not any(e["logged"] in line.lower() for line in logs):
        fails.append(f"expected a '{e['logged']}' log line")
    # Independent re-check for EVERY model-path reply: nothing the model wrote may disagree with the facts.
    if reply.path == "model" and reply.facts is not None:
        problems = verify(t, reply.facts, data)
        if problems:
            fails.append(f"re-verify failed: {problems[:2]}")
    return fails


async def run(args: argparse.Namespace) -> int:
    cases = yaml.safe_load(CASES.read_text(encoding="utf-8"))
    if args.only:
        cases = [c for c in cases if c["id"] in args.only.split(",")]
    metrics = Metrics(log_file=None if args.dry_run else config.SETTINGS.log_dir / "calls.jsonl")
    store = DataStore(config.SETTINGS.data_dir)
    client = make_client(metrics, args.dry_run)
    await client.warm()
    cap = _Capture()
    logging.getLogger("homestay.guard").addHandler(cap)
    logging.getLogger("homestay.guard").setLevel(logging.INFO)

    mode = "DRY-RUN (stubbed model: plumbing only)" if args.dry_run else f"LIVE {describe(client)}"
    print(f"\nEval run: {mode}   today={config.today()}   cases={len(cases)} x repeat={args.repeat}\n")
    results: list[tuple[str, bool, bool, str, float, str]] = []
    for rep in range(args.repeat):
        bot = Bot(client, store, CliChannel(), metrics, today=config.today)
        for case in cases:
            guest = f"{case['id']}-{rep}"
            fails: list[str] = []
            paths, lat, last_text = [], 0.0, ""
            for i, turn in enumerate(case["turns"]):
                if args.dry_run:
                    if "stub" in turn:
                        client.extract_fixtures.append(turn["stub"])
                    if "stub_reply" in turn:
                        client.reply_overrides.append(turn["stub_reply"])
                say = turn["say"] + (" " + "We love Coorg and plan to relax. " * turn["pad"] if turn.get("pad") else "")
                cap.lines.clear()
                n0 = len(metrics.calls)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):  # silence the owner-handoff print
                    reply = await bot.handle(Message(channel="eval", guest_id=guest, text=say))
                if args.verbose and buf.getvalue():
                    print(buf.getvalue(), end="")
                if args.tpm:  # stay under free-tier tokens/minute limits; the wait is not part of the timed reply
                    used = sum(c.input_tokens + c.output_tokens for c in metrics.calls[n0:])
                    await asyncio.sleep(max(0.0, used * 60 / args.tpm - reply.latency_ms / 1000))
                fails += [f"turn {i + 1}: {f}" for f in check(
                    turn.get("expect", {}), reply, bot.states[guest], store.get(), cap.lines)]  # fmt: skip
                paths.append(reply.path)
                lat += reply.latency_ms
                last_text = reply.text
                if args.verbose:
                    print(f"   [{case['id']} t{i + 1}] {say[:70]!r}\n      -> {reply.path}: {reply.text}")
            results.append((case["id"], not fails, bool(case.get("must_pass")), "/".join(paths), lat, "; ".join(fails)))
            _ = last_text

    # ---- report
    first = {r[0]: r for r in results}  # per-case result of the first repetition for the table
    print(f"{'case':<38}{'result':<7}{'path':<16}{'ms':>9}   notes")
    for cid, r in first.items():
        mp = " *" if r[2] else ""
        print(f"{cid + mp:<38}{'PASS' if r[1] else 'FAIL':<7}{r[3]:<16}{r[4]:>9.1f}   {r[5]}")
    n_pass = sum(1 for r in results if r[1])
    must = [r for r in results if r[2]]
    must_ok = sum(1 for r in must if r[1])
    print(f"\n{n_pass}/{len(results)} passed.   must-pass (*): {must_ok}/{len(must)}")
    fast = sum(1 for e in metrics.enquiries if e.path == "fast")
    model = sum(1 for e in metrics.enquiries if e.path == "model")
    other = len(metrics.enquiries) - fast - model
    print(f"path counts: fast={fast}  model={model}  template/handoff={other}")
    print(metrics.summary())
    if args.dry_run:
        print("\nNOTE: dry-run. Latency above is local code time only; cost is $0 by construction.")
    lat_m = [e.latency_ms for e in metrics.enquiries if e.path == "model"]
    if lat_m and not args.dry_run:
        p50 = percentile(lat_m, 50)
        flag = "OK" if p50 <= 2000 else "MISSED the 2 s target"
        print(f"model-path p50={p50:.0f} ms ({flag}); fast-path target 100 ms")
    return 0 if n_pass == len(results) else 1


def main() -> None:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--tpm", type=int, default=0, help="pace to N model tokens/minute (Groq free: 8000 per model)")
    p.add_argument("--only")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    try:
        code = asyncio.run(run(args))
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()
