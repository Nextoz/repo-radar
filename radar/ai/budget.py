"""Spending guard for model calls.

Every judge run spends from an allowance granted before it starts: in Actions
by a keyless job that commits it to the data branch, locally by the run itself. The allowance stays charged at its
full amount until the run's real cost is saved, so a crash or a lost artifact
can never hide spend. Inside a run, every call reserves its worst-case cost
before it is made and settles its real cost after.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .. import config, store

ALLOWANCES = Path("judge") / "allowances.jsonl"
RUNS = Path("judge") / "runs.jsonl"
CALLS = Path("judge") / "calls.jsonl"
REQUEST_OVERHEAD_TOKENS = 1000  # message framing and the output schema's grammar


def prices(model: str) -> tuple[float, float]:
    per_million = config.MODEL_PRICES.get(model)
    if per_million is None:
        raise ValueError(f"No price configured for {model}")
    return per_million[0] / 1e6, per_million[1] / 1e6


def cost(model: str, usage: dict) -> float:
    price_in, price_out = prices(model)
    return (usage.get("input_tokens", 0) * price_in
            + usage.get("cache_creation_input_tokens", 0) * price_in * config.CACHE_WRITE_FACTOR
            + usage.get("cache_read_input_tokens", 0) * price_in * config.CACHE_READ_FACTOR
            + usage.get("output_tokens", 0) * price_out)


def max_input_tokens(*texts: str) -> int:
    # A token covers at least one byte of UTF-8, so the byte count is an upper bound.
    return sum(len(text.encode("utf-8")) for text in texts) + REQUEST_OVERHEAD_TOKENS


def charged(data_dir: Path, day: str) -> float:
    """Money charged to one UTC day: real cost for settled runs, the full grant otherwise."""
    settled = {}
    for row in store.read_jsonl(data_dir / RUNS):
        if row.get("run"):
            settled.setdefault(row["run"], row.get("cost_usd", 0.0))  # the first summary settles a grant
    return sum(settled.get(grant["run"], grant.get("granted_usd", 0.0))
               for grant in store.read_jsonl(data_dir / ALLOWANCES)
               if str(grant.get("at", "")).startswith(day))


def grant(data_dir: Path, run_id: str, now: datetime) -> float:
    """Reserve part of today's allowance for one judge run, before that run starts."""
    if any(row.get("run") == run_id for row in store.read_jsonl(data_dir / ALLOWANCES)):
        raise ValueError(f"an allowance already exists for run {run_id}")
    left = config.AI_DAILY_BUDGET_USD - charged(data_dir, now.date().isoformat())
    amount = round(max(0.0, min(left, config.JUDGE_RUN_ALLOWANCE_USD)), 6)
    store.append_jsonl(data_dir / ALLOWANCES, [{"run": run_id, "at": store.iso(now), "granted_usd": amount}])
    return amount


class Ledger:
    """Counts one run's spend against its limit; every reservation and settlement is written down."""

    def __init__(self, data_dir: Path, limit_usd: float, run_id: str | None):
        self.path, self.limit, self.run = data_dir / CALLS, limit_usd, run_id
        self.used = 0.0
        self.count = 0

    def reserve(self, model: str, input_tokens: int, max_tokens: int, at: str) -> dict | None:
        price_in, price_out = prices(model)
        worst = input_tokens * price_in * config.CACHE_WRITE_FACTOR + max_tokens * price_out
        if self.used + worst > self.limit:
            return None
        self.count += 1
        self.used += worst
        reservation = {"at": at, "run": self.run, "reservation": self.count, "reserved_usd": worst}
        store.append_jsonl(self.path, [reservation])
        return reservation

    def settle(self, reservation: dict, row: dict) -> None:
        # An error keeps its reservation charged: the request may have been billed.
        spent = row.get("cost_usd", reservation["reserved_usd"])
        self.used += spent - reservation["reserved_usd"]
        store.append_jsonl(self.path, [{"at": reservation["at"], "run": self.run,
                                        "reservation": reservation["reservation"]} | row | {"cost_usd": spent}])
