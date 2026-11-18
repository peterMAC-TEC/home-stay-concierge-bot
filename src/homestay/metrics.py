"""In-memory latency / cost / cache accounting, plus a printable summary."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("homestay.llm")


@dataclass
class CallRecord:
    purpose: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    latency_ms: float
    cost_usd: float
    attempts: int = 1
    stub: bool = False


@dataclass
class EnquiryRecord:
    path: str  # fast | model | template | handoff
    latency_ms: float
    cost_usd: float
    calls: int
    handoff: str | None = None


def percentile(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    k = (len(s) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


@dataclass
class Metrics:
    calls: list[CallRecord] = field(default_factory=list)
    enquiries: list[EnquiryRecord] = field(default_factory=list)
    log_file: Path | None = None

    def add_call(self, rec: CallRecord, **extra: object) -> None:
        self.calls.append(rec)
        line = {"ts": time.strftime("%H:%M:%S"), **rec.__dict__, **extra}
        log.info("llm_call %s", json.dumps(line, ensure_ascii=False, default=str))
        if self.log_file:
            try:
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                with self.log_file.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
            except OSError:
                pass

    def add_enquiry(self, rec: EnquiryRecord) -> None:
        self.enquiries.append(rec)

    def summary(self) -> str:
        out = ["", "=== latency / cost summary ==="]
        paths: dict[str, list[EnquiryRecord]] = {}
        for e in self.enquiries:
            paths.setdefault(e.path, []).append(e)
        for name in ("fast", "template", "model", "handoff"):
            rs = paths.get(name)
            if not rs:
                continue
            lat = [r.latency_ms for r in rs]
            out.append(f"{name:<9} n={len(rs):<3} p50={percentile(lat, 50):8.1f} ms  "
                       f"p95={percentile(lat, 95):8.1f} ms  max={max(lat):8.1f} ms")  # fmt: skip
        n = len(self.enquiries)
        total = sum(e.cost_usd for e in self.enquiries)
        out.append(f"enquiries={n}  model calls={len(self.calls)}  total cost=${total:.5f}  "
                   f"avg per enquiry=${(total / n) if n else 0:.5f}")  # fmt: skip
        model_rs = paths.get("model", [])
        if model_rs:
            avg = sum(r.cost_usd for r in model_rs) / len(model_rs)
            out.append(f"avg cost per MODEL-path enquiry=${avg:.5f}")
        real = [c for c in self.calls if not c.stub]
        if real:
            reads = sum(c.cache_read_tokens for c in real)
            writes = sum(c.cache_write_tokens for c in real)
            ins = sum(c.input_tokens for c in real)
            denom = reads + writes + ins
            out.append(f"cache: read={reads} write={writes} uncached_in={ins} tokens  "
                       f"hit rate={(reads / denom * 100) if denom else 0:.1f}% of input tokens")  # fmt: skip
            by_model: dict[str, list[CallRecord]] = {}
            for c in real:
                by_model.setdefault(c.model, []).append(c)
            out.append("calls by model: " + ", ".join(
                f"{m} x{len(cs)} (p50 {percentile([c.latency_ms for c in cs], 50):.0f} ms, "
                f"${sum(c.cost_usd for c in cs):.4f})" for m, cs in by_model.items()))  # fmt: skip
            for purpose in ("extract", "reply"):
                lat = [c.latency_ms for c in real if c.purpose == purpose]
                if lat:
                    out.append(f"  {purpose} call latency p50={percentile(lat, 50):.0f} ms "
                               f"p95={percentile(lat, 95):.0f} ms")  # fmt: skip
        elif self.calls:
            out.append("model calls were STUBBED (dry-run): no real latency, cost or cache data")
        return "\n".join(out)
