"""Rank observed star growth, track its hold, and record first alerts."""

from __future__ import annotations

import json
import os
import sys
from bisect import bisect_left
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import config, groups, store

# 2 (8 Dec): the lifetime baseline is used only for young repos. On real data it
# flagged 314 repo-snapshots of older repos whose 7-day pace showed normal growth.
DETECTOR_VERSION = 2
HOUR = timedelta(hours=1)
WINDOWS = {
    3: (1.5, 6),
    24: (config.MIN_WINDOW_HOURS, config.MAX_WINDOW_HOURS),
    72: (54, 90),
    168: (135, 201),
    192: (156, 228),
}


def _read_state(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".tmp")
    partial.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    os.replace(partial, path)


class Snapshots:
    def __init__(self, data_dir: Path):
        self.paths = store.list_snapshots(data_dir)
        self.times = [store.snapshot_time(path) for path in self.paths]
        self.names = [path.relative_to(data_dir).as_posix() for path in self.paths]
        self.failed = {
            run.get("snapshot_file") for run in store.read_jsonl(data_dir / store.RUNS)
            if not run.get("ok")
        }
        self.cache: OrderedDict[int, dict[str, tuple[int, int]]] = OrderedDict()

    def read(self, index: int) -> dict[str, tuple[int, int]]:
        if index not in self.cache:
            self.cache[index] = {
                sys.intern(row["id"]): (row["stars"], row["forks"])
                for row in store.read_jsonl(self.paths[index])
                if isinstance(row.get("id"), str) and isinstance(row.get("stars"), int)
                and isinstance(row.get("forks"), int)
            }
            if len(self.cache) > 24:
                self.cache.popitem(last=False)
        self.cache.move_to_end(index)
        return self.cache[index]

    def anchor(self, index: int, hours: int) -> int | None:
        current = self.times[index]
        target = current - hours * HOUR
        nearest = bisect_left(self.times, target, hi=index)
        lower, upper = WINDOWS[hours]
        candidates = []
        for start, step in ((nearest - 1, -1), (nearest, 1)):
            candidate = start
            while 0 <= candidate < index:
                elapsed = (current - self.times[candidate]) / HOUR
                if (step == -1 and elapsed > upper) or (step == 1 and elapsed < lower):
                    break
                if lower <= elapsed <= upper and self.names[candidate] not in self.failed:
                    candidates.append(candidate)
                    break
                candidate += step
        return min(candidates, key=lambda match: (abs(self.times[match] - target), match), default=None)


def _rate(stars: int, before: tuple[int, int] | None, hours: float) -> float | None:
    return (stars - before[0]) * 24 / hours if before is not None else None


def _stage(stars: int) -> str:
    if stars < config.STAGE_SPARK_MAX:
        return "spark"
    return "rising" if stars < config.STAGE_RISING_MAX else "large"


def _rank(snapshots: Snapshots, index: int, registry: dict, created: dict) -> list[dict]:
    current_time = snapshots.times[index]
    previous = snapshots.anchor(index, 24)
    if previous is None or current_time - snapshots.times[0] < 24 * HOUR:
        return []
    window = (current_time - snapshots.times[previous]) / HOUR
    previous_data = snapshots.read(previous)
    baseline = snapshots.anchor(index, 192)
    baseline_data = snapshots.read(baseline) if baseline is not None else {}
    baseline_hours = (snapshots.times[previous] - snapshots.times[baseline]) / HOUR if baseline is not None else 0
    short = snapshots.anchor(index, 72)
    if short is not None and short >= previous:
        short = None
    short_data = snapshots.read(short) if short is not None else {}
    short_hours = (snapshots.times[previous] - snapshots.times[short]) / HOUR if short is not None else 0
    results = []
    for repo_id, (stars, forks) in snapshots.read(index).items():
        prior = previous_data.get(repo_id)
        metadata = registry.get(repo_id)
        if prior is None or metadata is None or repo_id not in created:
            continue
        gain = _rate(stars, prior, window)
        if gain < config.FOR_YOU_MIN_GAIN_24H:
            continue
        baseline_rate = _rate(prior[0], baseline_data.get(repo_id), baseline_hours)
        source = "7d"
        if baseline_rate is None:
            baseline_rate = _rate(prior[0], short_data.get(repo_id), short_hours)
            source = "72h"
        if baseline_rate is None:
            lifetime = (snapshots.times[previous] - created[repo_id]) / HOUR
            age_now = (snapshots.times[index] - created[repo_id]) / HOUR
            # A lifetime average says little about an older repo's current pace (8 Dec
            # data: most such "breakouts" grew at their usual 7-day rate), so it is
            # used only while the repo is young at this observation. Older repos wait
            # for 72 h of their own history.
            if lifetime <= 0 or age_now > config.LIFETIME_BASELINE_MAX_DAYS * 24:
                continue
            baseline_rate = prior[0] * 24 / lifetime
            source = "lifetime"
        results.append({
            "id": repo_id, "name": metadata["name"], "stars": stars, "forks": forks,
            "gain_24h": gain, "window_hours": window, "baseline": baseline_rate,
            "baseline_source": source, "acceleration": gain / (max(baseline_rate, 0) + config.BASELINE_K),
            "stage": _stage(stars),
        })
    return results


def _trending(data_dir: Path) -> dict[str, str]:
    first_seen = {}
    for file in sorted((data_dir / "trending").glob("*.jsonl")):
        for row in store.read_jsonl(file):
            if isinstance(row.get("id"), str) and isinstance(row.get("ts"), str):
                first_seen.setdefault(row["id"], row["ts"])
    return first_seen


def _series(snapshots: Snapshots, index: int, ids: set[str]) -> dict[str, list]:
    series = {repo_id: [] for repo_id in ids}
    if ids:
        for earlier in range(max(0, index - 59), index + 1):
            if snapshots.names[earlier] in snapshots.failed:
                continue
            rows = snapshots.read(earlier)
            stamp = store.iso(snapshots.times[earlier])
            for repo_id in ids & rows.keys():
                series[repo_id].append([stamp, rows[repo_id][0]])
    return series


def _latest(snapshots: Snapshots, index: int, rows: list[dict], flagged: dict,
            trending: dict, stamp: str, grouped: dict) -> dict:
    # Coordinated groups must not crowd real candidates out of the limited list. A repo
    # caught by chance returns once people fork it or it reaches Trending.
    rows = [row for row in rows if row["id"] not in grouped or row["id"] in trending
            or not groups.hardly_forked(row["stars"], row["forks"])]
    rows = sorted(rows, key=lambda row: (not row["breakout"], -row["acceleration"], row["id"]))[:config.CANDIDATE_LIMIT]
    series = _series(snapshots, index, {row["id"] for row in rows})
    for row in rows:
        repo_id = row["id"]
        row["first_flagged_at"] = flagged.get(repo_id)
        row["trending_first_seen"] = trending.get(repo_id)
        row["stage"] = "mainstream" if repo_id in trending else row["stage"]
        row["series"] = series[repo_id]
    for hours, field in ((3, "gain_3h"), (72, "gain_72h"), (168, "gain_7d")):
        anchor = snapshots.anchor(index, hours)
        previous = snapshots.read(anchor) if anchor is not None else {}
        elapsed = (snapshots.times[index] - snapshots.times[anchor]) / HOUR if anchor is not None else 0
        for row in rows:
            rate = _rate(row["stars"], previous.get(row["id"]), elapsed)
            row[field] = rate * hours / 24 if rate is not None else None
    return {
        "generated_at": stamp, "snapshot": snapshots.names[index],
        "history_hours": (snapshots.times[index] - snapshots.times[0]) / HOUR, "repos": rows,
    }


def run(data_dir: Path, *, replay: bool = False,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> dict:
    """Advance the detector, using a distinct output directory for historical replay."""
    snapshots = Snapshots(data_dir)
    target = data_dir / "detect"
    if replay:
        target /= "replay"
    state_file = target / "state.json"
    state = {} if replay else _read_state(state_file)
    valid = [index for index, name in enumerate(snapshots.names) if name not in snapshots.failed]
    if not valid:
        return {"processed": 0, "new_flags": 0}

    last_name = state.get("last_snapshot")
    initial = not state or state.get("detector_version") != DETECTOR_VERSION
    if not initial and last_name not in snapshots.names:
        raise ValueError(f"detector checkpoint is missing from data: {last_name}")
    if replay:
        start = 0
    elif initial:
        start = valid[-1]
    else:
        start = snapshots.names.index(last_name) + 1
    end = valid[-1]
    if start > end:
        return {"processed": 0, "new_flags": 0}

    registry = store.load_registry(data_dir)
    created = {}
    for repo_id, row in registry.items():
        if row.get("created_at"):
            created[repo_id] = datetime.fromisoformat(row["created_at"])
    trending = {} if replay else _trending(data_dir)
    flags_file = target / "flags.jsonl"
    flagged = {
        flag["id"]: flag["signal_at"] if replay else flag["issued_at"]
        for flag in store.read_jsonl(flags_file) if flag.get("detector_version") == DETECTOR_VERSION
    }
    grouped = {} if replay else groups.load(data_dir)
    new_grouped = []
    new_flags = []
    active = {} if initial else state.get("active", {})
    for index in range(start, end + 1):
        name, moment = snapshots.names[index], snapshots.times[index]
        if name in snapshots.failed:
            active = {}
            continue
        rows = _rank(snapshots, index, registry, created)
        if not replay:
            for repo_id, label in groups.find(snapshots.read(index), registry).items():
                if repo_id not in grouped:
                    grouped[repo_id] = label
                    new_grouped.append({"id": repo_id, "group": label, "found_at": store.iso(moment), "snapshot": name})
        # A qualification only carries forward while the repo is present and qualifies.
        held = {}
        for row in rows:
            row.update(breakout=False, held_hours=0)
            if row["gain_24h"] < config.MIN_GAIN_24H or row["acceleration"] < config.ACCELERATION_THRESHOLD:
                continue
            repo_id = row["id"]
            previous = active.get(repo_id)
            stamp = store.iso(moment)
            since, count = stamp, 1
            if previous and moment - datetime.fromisoformat(previous["last"]) <= config.MAX_HOLD_GAP_HOURS * HOUR:
                since, count = previous["since"], previous["count"] + 1
            held[repo_id] = {"since": since, "count": count, "last": stamp}
            duration = (moment - datetime.fromisoformat(since)) / HOUR
            row.update(breakout=count >= 2 and duration >= config.BREAKOUT_HOLD_HOURS, held_hours=duration)
            if row["breakout"] and repo_id not in flagged:
                issued = None if replay else store.iso(clock())
                flag = {key: row[key] for key in (
                    "id", "name", "stage", "stars", "gain_24h", "baseline", "baseline_source", "acceleration"
                )}
                if repo_id in trending and trending[repo_id] <= stamp:
                    flag["stage"] = "mainstream"
                flag.update(signal_at=stamp, issued_at=issued, detector_version=DETECTOR_VERSION,
                            snapshot=name, reason="Star growth stayed above both breakout thresholds")
                new_flags.append(flag)
                flagged[repo_id] = stamp if replay else issued
        active = held

    stamp = store.iso(snapshots.times[end]) if replay else store.iso(clock())
    latest = _latest(snapshots, end, rows, flagged, trending, stamp, grouped)
    if new_grouped:
        store.append_jsonl(data_dir / groups.GROUPS, new_grouped)
    if new_flags:
        store.append_jsonl(flags_file, new_flags)
    _write_json(target / "latest.json", latest)
    summary = {"processed": end - start + 1, "new_flags": len(new_flags), "generated_at": stamp,
               "snapshot": snapshots.names[end], "detector_version": DETECTOR_VERSION}
    if not replay:
        runs_file = target / "runs.jsonl"
        reported = any(
            run.get("snapshot") == summary["snapshot"] and run.get("detector_version") == DETECTOR_VERSION
            for run in store.read_jsonl(runs_file)
        )
        if not reported:
            store.append_jsonl(runs_file, [summary])
        # A new detector version starts a new live record: alerts are never mixed across versions.
        live_started = stamp if initial else state.get("live_started_at", stamp)
        _write_json(state_file, {"live_started_at": live_started,
                                 "last_snapshot": snapshots.names[end], "active": active,
                                 "detector_version": DETECTOR_VERSION})
    return summary
