"""Build public data and render it as a static, offline-readable site."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from statistics import median
from urllib.parse import quote

from . import config, store


STALE_AFTER = timedelta(hours=config.STALE_WARN_HOURS)
LOOKAHEAD = timedelta(days=14)
LANE_LIMIT = 12
REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
FILE_KEY = re.compile(r"[A-Za-z0-9_-]+\Z")
CLASS_LABELS = {
    "early": "Early", "ambiguous": "Ambiguous", "late": "Late",
    "unclassifiable": "Timing unknown", "pending": "No Trending sighting",
}


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _json(path: Path, value: dict) -> None:
    _write(path, json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")


def _time(stamp: str | None) -> datetime | None:
    if not stamp:
        return None
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _github_url(name: str) -> str | None:
    if REPO_NAME.fullmatch(name) and all(part not in {".", ".."} for part in name.split("/")):
        return f"https://github.com/{name}"
    return None


def _repo_key(node_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", node_id)


def _profile_terms(profile: Path | None) -> list[str]:
    if profile is None:
        return []
    if profile.is_dir():
        profile /= "interests.md"
    if not profile.is_file():
        return []
    return list(dict.fromkeys(
        line[2:].strip() for line in profile.read_text(encoding="utf-8").splitlines()
        if line.startswith(("- ", "* ")) and 2 <= len(line[2:].strip()) <= 80
    ))[:50]


def _trending(data_dir: Path, runs: list[dict]) -> tuple[dict, list, dict]:
    """Keep old sightings for context; time claims use instrumented polls."""
    rows_by_run = defaultdict(list)
    for path in sorted((data_dir / "trending").glob("*.jsonl")):
        for row in store.read_jsonl(path):
            rows_by_run[row.get("ts")].append(row)

    first_sighting = {}
    first_timed = {}
    complete_polls = []
    for run in sorted(runs, key=lambda row: row.get("started_at", "")):
        stamp = run.get("started_at")
        rows = rows_by_run.get(stamp, [])
        started = run.get("trending_started_at")
        finished = run.get("trending_finished_at")
        begin, end = _time(started), _time(finished)
        if run.get("trending_ok") is False or any(
            error.startswith("trending:") for error in run.get("errors", [])
        ):
            continue
        timed = run.get("trending_ok") is True and begin and end and begin <= end
        if timed and rows and len(rows) == run.get("trending_rows") and all(row.get("id") for row in rows):
            complete_polls.append((started, finished))
        for row in rows:
            node_id = row.get("id")
            if not node_id:
                continue
            first_sighting.setdefault(node_id, row)
            if timed and first_sighting[node_id]["ts"] == stamp:
                first_timed.setdefault(node_id, (started, finished))

    return first_sighting, sorted(complete_polls), first_timed


def _live_alert(flag: dict, sighting: dict | None, timed: tuple | None,
                complete_polls: list, as_of: datetime) -> dict:
    issued = _time(flag.get("issued_at"))
    alert = flag | {"classification": "pending", "outcome_14d": "pending"}
    if sighting:
        alert["trending_seen"] = sighting["ts"]
        alert["classification"] = "unclassifiable"
    if timed and issued:
        found_start, found_end = map(_time, timed)
        alert.update(trending_started_at=timed[0], trending_finished_at=timed[1])
        previous = next((poll for poll in reversed(complete_polls) if poll[1] < timed[0]), None)
        if previous:
            alert["last_absent_at"] = previous[0]
        if issued > found_end:
            alert["classification"] = "late"
        elif previous is None:
            alert["classification"] = "unclassifiable"
        elif issued <= _time(previous[0]):
            alert["classification"] = "early"
            alert["lead_hours_min"] = (_time(previous[0]) - issued).total_seconds() / 3600
            alert["lead_hours_max"] = (found_end - issued).total_seconds() / 3600
        else:
            alert["classification"] = "ambiguous"

    if issued and as_of - issued >= LOOKAHEAD:
        cutoff = issued + LOOKAHEAD
        alert["outcome_14d"] = "unknown"
        if timed and issued <= _time(timed[0]) and _time(timed[1]) <= cutoff:
            alert["outcome_14d"] = "observed"
        elif timed and _time(timed[1]) < issued:
            alert["outcome_14d"] = "already_seen"
        elif complete_polls and _time(complete_polls[-1][1]) >= cutoff:
            if not sighting or (timed and _time(timed[0]) > cutoff):
                alert["outcome_14d"] = "not_observed"
    return alert


def _scoreboard(data_dir: Path, runs: list[dict], registry: dict, current: dict,
                newest: Path | None, as_of: datetime) -> dict:
    first_sighting, complete_polls, first_timed = _trending(data_dir, runs)
    state = _read(data_dir / "detect" / "state.json")
    live_started = state.get("live_started_at")
    version = state.get("detector_version")
    coverage_started = min((row["started_at"] for row in runs if row.get("established_ok") is True),
                           default=None)
    # Misses only count from when the current detector went live; earlier ones it could not have caught.
    if coverage_started and live_started:
        coverage_started = max(coverage_started, live_started)
    live = []
    alert_ids = set()
    for flag in store.read_jsonl(data_dir / "detect" / "flags.jsonl"):
        node_id = flag.get("id")
        if not node_id or not _time(flag.get("issued_at")) or flag.get("detector_version") != version:
            continue
        alert = _live_alert(flag, first_sighting.get(node_id), first_timed.get(node_id),
                            complete_polls, as_of)
        if node_id in current:
            alert["excluded_reason"] = current[node_id].get("excluded_reason")
        live.append(alert)
        alert_ids.add(node_id)

    cohort = []
    if coverage_started:
        for node_id, row in first_sighting.items():
            if node_id not in first_timed or row["ts"] <= coverage_started:
                continue
            first_seen = registry.get(node_id, {}).get("first_seen")
            cohort.append(row | {"watched_before": bool(first_seen and first_seen < row["ts"])})

    misses = [row for row in cohort if row["id"] not in alert_ids]
    if newest and alert_ids:
        stars_now = {row["id"]: row["stars"] for row in store.read_jsonl(newest) if row.get("id") in alert_ids}
        for alert in live:
            alert["current_stars"] = stars_now.get(alert["id"])
    replay_path = data_dir / "detect" / "replay" / "flags.jsonl"
    replays = list(store.read_jsonl(replay_path))
    return {
        "live_started_at": live_started, "coverage_started_at": coverage_started,
        "alerts": sorted(live, key=lambda row: row["issued_at"], reverse=True),
        "coverage_watched": sum(row["watched_before"] for row in cohort),
        "coverage_total": len(cohort), "misses": misses,
        "replay_count": len(replays),
        "replays": sorted(replays, key=lambda row: row.get("acceleration") or 0, reverse=True)[:6],
    }


def _load_xrays(data_dir: Path, out: Path) -> tuple[dict, dict]:
    by_name = {}
    by_id = {}
    for path in sorted((data_dir / "xray").glob("*/*/graph.json")):
        graph = _read(path)
        name, commit = graph.get("repo", ""), graph.get("commit", "")
        if _github_url(name) is None or not re.fullmatch(r"[0-9a-f]{40}", commit):
            continue
        meta = _read(path.with_name("meta.json"))
        timestamp = meta.get("generated_at") or meta.get("finished_at") or ""
        previous = by_name.get(name.casefold())
        key = name.replace("/", "__").replace(".", "_") + "--" + commit[:12]
        if not previous or previous[0] <= timestamp:
            by_name[name.casefold()] = (timestamp, key)
        node_id = meta.get("id") or meta.get("node_id")
        if node_id and by_id.get(node_id, ("", ""))[0] <= timestamp:
            by_id[node_id] = (timestamp, key)
        _json(out / "xray" / f"{key}.json", graph)
    return ({name: key for name, (_, key) in by_name.items()},
            {node_id: key for node_id, (_, key) in by_id.items()})


def build_data(data_dir: Path, out: Path, profile: Path | None = None) -> None:
    """Collect the render inputs from the data branch without changing it."""
    registry = store.load_registry(data_dir)
    runs = list(store.read_jsonl(data_dir / store.RUNS))
    snapshots = store.list_snapshots(data_dir)
    newest = store.snapshot_time(snapshots[-1]) if snapshots else None
    now = datetime.now(timezone.utc)
    latest = _read(data_dir / "detect" / "latest.json")
    xrays, xrays_by_id = _load_xrays(data_dir, out)
    from .judge import config_fingerprint

    # Only judgements made with the current profile, prompt and model are ranked.
    fingerprint = config_fingerprint(profile)
    judge_runs = list(store.read_jsonl(data_dir / "judge" / "runs.jsonl"))
    judge_stop = judge_runs[-1].get("stopped") if judge_runs else None
    judgements = {}
    for path in sorted((data_dir / "judge").glob("*.json")):
        try:
            record = _read(path)
        except (OSError, ValueError):
            continue
        if (record.get("id") and not record.get("error") and record.get("summary")
                and record.get("config_sha256") == fingerprint):
            judgements[record["id"]] = {key: record.get(key) for key in (
                "summary", "category", "substance", "novelty", "fit", "fit_reason",
                "injection_suspected", "model", "judged_at")}
    terms = [(term, re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE))
             for term in _profile_terms(profile)]
    cards = {}
    cluster_sizes = Counter()
    keys = set()
    for row in latest.get("repos", []):
        node_id = row.get("id")
        if not node_id:
            continue
        item = registry.get(node_id, {}) | row
        name = item.get("name", "")
        key = _repo_key(node_id)
        if _github_url(name) is None or not key or key.casefold() in keys:
            continue
        keys.add(key.casefold())
        corpus = f"{name} {item.get('description') or ''} {item.get('language') or ''}"
        matches = [term for term, pattern in terms if pattern.search(corpus)]
        item.update(key=key, matches=matches, xray=xrays_by_id.get(node_id), judge=judgements.get(node_id))
        item["fork_ratio"] = round(item["forks"] / item["stars"], 2) if item["stars"] else None
        if len(item.get("series", [])) >= 2:
            signature = (name.split("/")[1].casefold(), tuple(tuple(point) for point in item["series"]))
            cluster_sizes[signature] += 1
            item["_cluster"] = signature
        cards[node_id] = item

    excluded = []
    for item in cards.values():
        cluster_size = cluster_sizes[item.pop("_cluster", None)]
        if cluster_size >= 3:
            item["excluded_reason"] = f"{cluster_size} same-name repositories have identical star histories."
            excluded.append(item)
        _json(out / "repos" / f"{item['key']}.json", item)

    visible = [item for item in cards.values() if not item.get("excluded_reason")]
    breaking = [item for item in visible if item.get("breakout")]
    eligible = [item for item in visible if (item.get("gain_24h") or 0) >= config.FOR_YOU_MIN_GAIN_24H]
    judged = [item for item in eligible if item.get("judge")]
    if judged:
        for_you_mode = "ai"
        matched = sorted((item for item in judged if item["judge"]["fit"] >= config.FOR_YOU_MIN_FIT),
                         key=lambda item: (-item["judge"]["fit"], -(item.get("acceleration") or 0)))
    else:
        for_you_mode = "keywords"
        matched = sorted((item for item in visible if item["matches"]),
                         key=lambda item: (-len(item["matches"]), -(item.get("acceleration") or 0)))
    health = {
        "snapshot_at": store.iso(newest) if newest else None,
        "built_at": store.iso(now), "watchlist": len(registry) - len(registry.keys() & store.load_gone(data_dir)),
        "stale": newest is None or not timedelta(0) <= now - newest <= STALE_AFTER,
        "collector_ok": runs[-1].get("ok") if runs else None,
    }
    _json(out / "health.json", health)
    _json(out / "scoreboard.json", _scoreboard(data_dir, runs, registry, cards,
                                                snapshots[-1] if snapshots else None, now))
    _json(out / "radar.json", {
        "breaking": breaking[:LANE_LIMIT], "breaking_count": len(breaking),
        "matched": matched[:LANE_LIMIT], "has_profile": bool(terms), "excluded": excluded,
        "for_you_mode": for_you_mode, "judged_count": len(judged), "eligible_count": len(eligible),
        "judge_stopped": judge_stop,
        "history_hours": latest.get("history_hours"), "xrays": xrays,
        "repo_keys": [item["key"] for item in cards.values()],
    })


STYLE = """
:root{color-scheme:light dark;--bg:#edf3f1;--panel:#fff;--ink:#172725;--muted:#4a625e;
--line:#c6d6d2;--accent:#116d56;--wash:#dceee8;--warn:#7f460b;--warn-bg:#f8e9d3;
--hero:#14342e;--hero-ink:#f2fffa;--hero-muted:#b2d8ca;--shadow:0 12px 30px #233f2a0a;
font:16px/1.5 'Segoe UI',system-ui,sans-serif}
@media(prefers-color-scheme:dark){:root{--bg:#111d1a;--panel:#182923;--ink:#e7f2ee;
--muted:#b0c9bf;--line:#39554c;--accent:#86ddba;--wash:#26483d;--warn:#ffd29b;
--warn-bg:#4a321d;--hero:#1d4437;--hero-ink:#effff8;--hero-muted:#c4e7db}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink)}
a{color:var(--accent);text-underline-offset:.2em}a:focus-visible{outline:2px solid currentColor;outline-offset:4px}
.shell{width:min(1200px,100% - 2.5rem);margin:auto}.top,.bottom{border-block-end:1px solid var(--line);background:var(--panel)}
.top .shell,.bottom .shell{display:flex;align-items:center;justify-content:space-between;gap:1rem;flex-wrap:wrap;padding:1rem 0}
.bottom{margin-top:3rem;border-block-start:1px solid var(--line);border-block-end:0;color:var(--muted);font-size:.875rem}
.wordmark{display:flex;align-items:center;gap:.65rem;color:var(--ink);font-weight:760;text-decoration:none}
.mark{width:24px;height:24px;border:1.75px solid currentColor;border-radius:50%;position:relative;color:var(--accent)}
.mark::before{content:'';position:absolute;inset:5px;border:1.5px solid;border-radius:50%}
.mark::after{content:'';position:absolute;width:13px;height:2px;background:currentColor;top:10px;left:10px;transform:rotate(-40deg);transform-origin:left}
nav{display:flex;gap:1.1rem;align-items:center}nav a{font-size:.92rem;color:var(--muted);text-decoration:none}
nav a:hover,nav a[aria-current=page]{color:var(--ink);text-decoration:underline}
.hero{background:var(--hero);color:var(--hero-ink);padding:clamp(1.25rem,4vw,3rem);margin:1.5rem 0;
border-radius:1rem;background-image:repeating-radial-gradient(circle at 100% 20%,transparent 0 32px,#b6f0dc18 33px,transparent 34px 65px)}
.hero p{color:var(--hero-muted);max-width:62ch}.hero a{color:var(--hero-ink)}
h1,h2,h3,p{margin:0}h1{font-size:clamp(1.8rem,4.7vw,3.55rem);line-height:1.1;letter-spacing:-.052em;overflow-wrap:anywhere}
h2{font-size:1.2rem;line-height:1.3;letter-spacing:-.02em}h3{font-size:1rem;line-height:1.3;overflow-wrap:anywhere}
p+p,.hero h1+p,.panel h2+p,.lane h2+p{margin-top:.55rem}.muted{color:var(--muted)}
.stats,.lanes,.details{display:grid;gap:1rem}.stats{grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr));margin-bottom:1.6rem}
.lanes{grid-template-columns:repeat(auto-fit,minmax(min(360px,100%),1fr));align-items:start}.lane{display:grid;gap:.85rem}
.details{grid-template-columns:minmax(0,2fr) minmax(0,1fr);align-items:start}
.metric,.panel,.card{border:1px solid var(--line);background:var(--panel);border-radius:.7rem;box-shadow:var(--shadow)}
.metric{padding:1rem;font-size:.86rem;color:var(--muted)}.metric strong{display:block;color:var(--ink);font:700 clamp(1.15rem,2.8vw,2rem)/1.2 ui-monospace,monospace;margin:.27rem 0}
.card,.panel{padding:clamp(1rem,2.7vw,1.4rem)}.card{display:grid;gap:.65rem;overflow-wrap:anywhere}
.stack{display:grid;gap:.85rem}.row{display:flex;align-items:center;gap:.65rem;flex-wrap:wrap}.spread{justify-content:space-between}
.badge{font-size:.75rem;font-weight:650;border-radius:999px;padding:.13rem .5rem;background:var(--wash);color:var(--accent)}
.warn{background:var(--warn-bg);color:var(--warn)}.soft{font-size:.875rem;color:var(--muted)}.number{font-variant-numeric:tabular-nums}
.card h3 a{color:var(--ink);text-decoration:none}.card h3 a:hover{text-decoration:underline}
.chart{position:relative;height:48px;min-width:110px;flex:1;background:repeating-linear-gradient(0deg,var(--line) 0 1px,transparent 1px 25%)}
.chart.large{height:185px;margin:1.2rem 0 .45rem}.area{position:absolute;inset:0;background:linear-gradient(to top,var(--wash),var(--accent))}
.marker{position:absolute;inset-block:0;width:1px;background:var(--ink);border-inline-start:1px dashed var(--panel)}
.pace{font:650 1.15rem/1.2 ui-monospace,monospace;color:var(--accent)}
.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;font-size:.9rem}
th,td{text-align:left;padding:.6rem .5rem;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}
th{color:var(--muted);font-size:.8rem}td time{white-space:nowrap}code{overflow-wrap:anywhere}
.panel ul{padding-left:1.2rem;margin:.75rem 0 .15rem}.section{margin-top:1.15rem}
summary{cursor:pointer;font-weight:650}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap;border:0}
@media(max-width:650px){.shell{width:calc(100% - 1.25rem)}.details{grid-template-columns:1fr}.top .shell{gap:.65rem}.top nav{gap:.65rem}.hero{margin:1rem 0}}
""".lstrip()


def _text(value: object) -> str:
    return escape(str(value)) if value is not None else ""


def _number(value: float | None, decimals: int = 0) -> str:
    return "—" if value is None else f"{value:,.{decimals}f}"


def _timestamp(value: str | None) -> str:
    dt = _time(value)
    if dt is None:
        return "—"
    return f'<time datetime="{_text(value)}">{dt:%d %b %Y, %H:%M} UTC</time>'


def _shell(title: str, body: str, health: dict, prefix: str = "", active: str = "") -> str:
    nav = [("Radar", "index.html"), ("Scoreboard", "scoreboard.html"), ("How it works", "how.html")]
    links = []
    for label, path in nav:
        current = ' aria-current="page"' if active == path else ""
        links.append(f'<a href="{prefix}{path}"{current}>{label}</a>')
    status = ""
    if health.get("snapshot_at") is None:
        status = '<span class="badge warn">Waiting for first snapshot</span>'
    elif health.get("stale"):
        status = '<span class="badge warn">Snapshot was stale at build time</span>'
    elif health.get("collector_ok") is False:
        status = '<span class="badge warn">Latest collection had errors</span>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_text(title)} | Repo Radar</title><link rel="stylesheet" href="{prefix}radar.css"></head><body>
<header class="top"><div class="shell"><a class="wordmark" href="{prefix}index.html">
<span class="mark" aria-hidden="true"></span>Repo Radar</a><nav aria-label="Main">{''.join(links)}</nav></div></header>
<main class="shell">{body}</main><footer class="bottom"><div class="shell">
<span>Snapshot {_timestamp(health.get('snapshot_at'))} · {_number(health.get('watchlist'))} watched repositories</span>{status}
</div></footer></body></html>
"""


def _hero(heading: str, intro: str) -> str:
    return f'<section class="hero"><h1>{_text(heading)}</h1>{intro}</section>'


def _metric(label: str, value: str, detail: str = "") -> str:
    return f'<div class="metric">{_text(label)}<strong>{_text(value)}</strong>{_text(detail)}</div>'


def _chart(row: dict, large: bool = False) -> str:
    points = [(_time(stamp), stars) for stamp, stars in row.get("series", [])]
    points = sorted(point for point in points if point[0] is not None)
    if len(points) < 2 or points[0][0] == points[-1][0]:
        return '<p class="soft">Waiting for more star observations.</p>'
    start, finish = points[0][0], points[-1][0]
    top, bottom = max(stars for _, stars in points), min(stars for _, stars in points)
    duration = (finish - start).total_seconds()
    span = max(top - bottom, 1)
    coords = [f"{(dt-start).total_seconds()/duration*100:.3f}% {90-(stars-bottom)/span*80:.3f}%"
              for dt, stars in points]
    area = f'<div class="area" style="clip-path:polygon(0 100%,{",".join(coords)},100% 100%)"></div>'
    markers = []
    if large:
        for key, title in [("first_flagged_at", "First alert"), ("trending_first_seen", "Trending first observed")]:
            instant = _time(row.get(key))
            if instant and start <= instant <= finish:
                position = (instant - start).total_seconds() / duration * 100
                markers.append(f'<div class="marker" title="{title}" style="left:{position:.3f}%"></div>')
    label = f"Stars from {points[0][1]:,} to {points[-1][1]:,}. Observed range {bottom:,} to {top:,}."
    classes = "chart large" if large else "chart"
    return f'<div class="{classes}" role="img" aria-label="{_text(label)}">{area}{"".join(markers)}</div>'


def _repo_link(row: dict, path: str = "repos/", cards: dict | None = None) -> str:
    name = _text(row.get("name")) or "Unnamed repository"
    key = row.get("key")
    if key and FILE_KEY.fullmatch(key):
        return f'<a href="{path}{key}.html">{name}</a>'
    if cards and row.get("id") in cards:
        return _repo_link(cards[row["id"]], path)
    url = _github_url(row.get("name") or "")
    return f'<a href="{_text(url)}">{name}</a>' if url else name


def _ai_summary(judge: dict | None) -> str:
    if not judge:
        return ""
    return (f'<p class="soft"><span class="badge">AI summary</span> {_text(judge["summary"])} '
            f'<span class="soft">({_text(judge["substance"])})</span></p>')


def _card(row: dict, show_match: bool) -> str:
    caption = f'{_text(row.get("language") or "Language unspecified")} · {_number(row.get("stars"))} stars'
    notes = []
    if (row.get("fork_ratio") or 0) >= .3:
        notes.append(f'<span class="badge warn">Many forks · {row["fork_ratio"]:.0%} of star count</span>')
    if row.get("trending_first_seen"):
        notes.append('<span class="badge">Seen on Trending</span>')
    if row.get("first_flagged_at"):
        notes.append(f'First flagged {_timestamp(row["first_flagged_at"])}')
    judge = row.get("judge")
    if show_match and judge:
        notes.append(f'AI-estimated fit {judge["fit"]}: {_text(judge["fit_reason"])}')
    elif show_match:
        notes.append(f'Matched {_text(", ".join(row["matches"]))}')
    if judge and judge.get("injection_suspected"):
        notes.append('<span class="badge warn">Possible instruction-like text</span>')
    stage = _text(row.get("stage") or "")
    gain = row.get("gain_24h")
    growth = f'{gain:+,.0f} stars / 24 h' if gain is not None else '24 h change unavailable'
    return f"""<article class="card"><div class="row spread"><h3>{_repo_link(row)}</h3><span class="badge">{stage}</span></div>
<p>{_text(row.get('description') or 'No description provided.')}</p>{_ai_summary(judge)}<div class="row">
{_chart(row)}<div><div class="pace">{_number(row.get('acceleration'), 1)}×</div><div class="soft">usual pace</div></div></div>
<div class="row spread soft"><span>{caption}</span><strong>{growth}</strong></div>
<div class="row soft">{' '.join(notes)}</div></article>"""


def _lane(title: str, rows: list[dict], empty: str, subheading: str = "", show_match: bool = False) -> str:
    cards = "".join(_card(row, show_match) for row in rows) or f'<p class="panel muted">{_text(empty)}</p>'
    subtitle = f'<p class="soft">{_text(subheading)}</p>' if subheading else ""
    return f'<section class="lane"><div><h2>{_text(title)}</h2>{subtitle}</div>{cards}</section>'


def _table(labels: list[str], rows: list[list[str]], empty: str) -> str:
    if not rows:
        return f'<p class="soft">{_text(empty)}</p>'
    heads = "".join(f'<th scope="col">{_text(label)}</th>' for label in labels)
    cells = "".join(f'<tr>{"".join(f"<td>{cell}</td>" for cell in row)}</tr>' for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{heads}</tr></thead><tbody>{cells}</tbody></table></div>'


def _radar(radar: dict, score: dict, health: dict) -> str:
    breaking, matches, excluded = radar["breaking"], radar["matched"], radar["excluded"]
    early_count = sum(row["classification"] == "early" for row in score["alerts"])
    stats = "".join([
        _metric("Repositories watched", _number(health["watchlist"])),
        _metric("Breaking out", _number(radar["breaking_count"])),
        _metric("Early live alerts", _number(early_count)),
        _metric("Growth-rule exclusions", _number(len(excluded))),
    ])
    empty = "No breakouts in the latest snapshot. A rise must hold before it appears here."
    if (radar.get("history_hours") or 0) < 24:
        empty = "Waiting for at least 24 hours of snapshot history."
    lanes = _lane("Breaking out", breaking, empty, "Ranked by growth relative to each repository’s usual pace.")
    if radar["has_profile"]:
        if radar.get("for_you_mode") == "ai":
            lanes += _lane("For you", matches, "No judged candidate fits the interests profile well enough.",
                           f"Ranked by AI-estimated fit with the interests profile, not yet checked against the "
                           f"owner’s own ratings. {radar['judged_count']} of {radar['eligible_count']} candidates judged.",
                           show_match=True)
        else:
            lanes += _lane("For you", matches, "No current candidates match the profile keywords.",
                           "Keyword matches from the editable interests profile. "
                           + ("AI ranking starts once a model key is set." if radar.get("judge_stopped") == "no_key"
                              else "No current AI judgements."),
                           show_match=True)
    exclusions = _table(["Repository", "Reason"], [[_repo_link(row), _text(row["excluded_reason"])] for row in excluded],
                        "No identical same-name growth clusters in the current candidates.")
    xrays = "".join(f'<li><a href="xray/{_text(key)}.html">{_text(name)}</a></li>'
                    for name, key in sorted(radar["xrays"].items()))
    xray = f'<section class="panel section"><h2>Code X-rays</h2><ul>{xrays}</ul></section>' if xrays else ""
    return (_hero("Open source that’s taking off", "<p>Follow repositories whose GitHub stars are rising faster than usual.</p>")
            + f'<section class="stats" aria-label="Radar summary">{stats}</section><div class="lanes">{lanes}</div>'
            + f'<section class="panel section"><h2>Excluded by growth heuristics</h2>{exclusions}</section>{xray}')


def _repo(row: dict) -> str:
    name = row["name"]
    github = _github_url(name)
    stats = "".join([
        _metric("Stars", _number(row["stars"])), _metric("Stars gained per 24 h", _number(row.get("gain_24h"))),
        _metric("Usual pace multiplier", _number(row.get("acceleration"), 1) + "×"),
        _metric("Forks", _number(row.get("forks"))),
    ])
    xray = f' · <a href="../xray/{_text(row["xray"])}.html">Open code X-ray</a>' if row.get("xray") else ""
    link = f'<p><a href="{_text(github)}">View on GitHub</a>{xray}</p>'
    notes = []
    if (row.get("fork_ratio") or 0) >= .3:
        notes.append(f'Forks are {row["fork_ratio"]:.0%} of the star count.')
    if row.get("excluded_reason"):
        notes.append(row["excluded_reason"])
    facts = [["Stage", _text(row.get("stage") or "—")], ["Language", _text(row.get("language") or "—")],
             ["Baseline", _text(row.get("baseline_source") or "—")], ["First alert", _timestamp(row.get("first_flagged_at"))],
             ["First observed on Trending", _timestamp(row.get("trending_first_seen"))]]
    series = row.get("series", [])
    dates = ""
    if len(series) >= 2:
        dates = f'<div class="row spread soft">{_timestamp(series[0][0])}{_timestamp(series[-1][0])}</div>'
    judge = row.get("judge")
    if judge:
        facts += [["AI summary", _text(judge["summary"])], ["AI substance", _text(judge["substance"])],
                  ["AI category", _text(judge["category"])],
                  ["AI-estimated fit", f'{_number(judge["fit"])}: {_text(judge["fit_reason"])}'],
                  ["Judged by", f'{_text(judge["model"])} at {_timestamp(judge["judged_at"])}']]
        if judge.get("novelty"):
            facts.append(["AI on what is new", _text(judge["novelty"])])
        if judge.get("injection_suspected"):
            notes.append("The repository text contains possible instruction-like text. Treat the AI fields with care.")
    return (_hero(name, f'<p>{_text(row.get("description") or "No description provided.")}</p>{link}')
            + f'<section class="stats" aria-label="Growth summary">{stats}</section><div class="details">'
            + f'<section class="panel"><h2>Star history</h2>{_chart(row, large=True)}{dates}</section>'
            + f'<section class="panel"><h2>What the radar recorded</h2>{_table(["Signal", "Value"], facts, "")}'
            + "".join(f'<p class="soft">{_text(note)}</p>' for note in notes) + "</section></div>")


def _score(score: dict, repos: dict) -> str:
    alerts = score["alerts"]
    counts = Counter(row["classification"] for row in alerts)
    outcomes = Counter(row["outcome_14d"] for row in alerts)
    early = [row for row in alerts if row["classification"] == "early"]
    lead = "No early alerts"
    lead_detail = "A median range appears after five early alerts."
    if len(early) >= 5:
        lower = median(row["lead_hours_min"] for row in early)
        upper = median(row["lead_hours_max"] for row in early)
        lead = f"{lower:.1f}–{upper:.1f} h"
        lead_detail = f"Median range across {len(early)} early alerts."
    elif early:
        lead = f"{len(early)} early"
        lead_detail = "See individual time ranges below."
    stats = "".join([
        _metric("Trending repos watched beforehand", f"{score['coverage_watched']:,} of {score['coverage_total']:,}",
                "From the first completed established-repo sweep, excluding that run."),
        _metric("Live alerts", _number(len(alerts)), f"{counts['early']} early · {counts['ambiguous']} ambiguous · {counts['late']} late"),
        _metric("Lead time", lead, lead_detail),
        _metric("Seen within 14 days", f"{outcomes['observed']} of {outcomes['observed'] + outcomes['not_observed']}",
                f"{outcomes['pending']} pending · {outcomes['unknown']} unknown · {outcomes['already_seen']} seen before alert"),
    ])
    rows = []
    for row in alerts:
        outcome = CLASS_LABELS[row["classification"]]
        if row["classification"] == "early":
            outcome += f" · {row['lead_hours_min']:.1f}–{row['lead_hours_max']:.1f} h"
        timing = _timestamp(row.get("last_absent_at")) + " / " + _timestamp(row.get("trending_finished_at"))
        if row.get("trending_seen") and not row.get("trending_finished_at"):
            timing = "Historical sighting · " + _timestamp(row["trending_seen"])
        rows.append([_repo_link(row, cards=repos), _timestamp(row.get("issued_at")), _text(outcome), timing,
                     _text(row.get("baseline_source") or "—"),
                     f"{_number(row.get('stars'))} / {_number(row.get('current_stars'))}",
                     _text(row.get("excluded_reason") or "—")])
    live = _table(["Repository", "Alert logged", "Class", "Last absent / first seen¹", "Baseline",
                   "Stars then / now", "Current exclusion"], rows, "The detector has yet to log a live alert.")
    missing_rows = [[_repo_link(row, cards=repos), _timestamp(row.get("ts")),
                     "Watched. No live alert was logged." if row["watched_before"] else "Joined the watchlist during or after the sighting."]
                    for row in score["misses"]]
    missing = _table(["Repository", "Collector run", "Watchlist status"], missing_rows, "No misses in the current coverage cohort.")
    replay_rows = [[_repo_link(row, cards=repos), _timestamp(row.get("signal_at")),
                    _number(row.get("gain_24h")), _number(row.get("acceleration"), 1) + "×"]
                   for row in score["replays"]]
    replay = _table(["Repository", "Replayed signal", "Stars / 24 h", "Usual pace multiplier"], replay_rows,
                    "No historical replay has been saved.")
    groups = Counter((row.get("baseline_source") or "Unknown", row["classification"]) for row in alerts)
    baseline_names = sorted({key[0] for key in groups})
    baselines = _table(["Baseline", *CLASS_LABELS.values()],
                       [[_text(name), *[_number(groups[name, key]) for key in CLASS_LABELS]] for name in baseline_names],
                       "Baseline counts appear with the first live alert.")
    start = _timestamp(score.get("live_started_at"))
    return (_hero("Does the radar beat GitHub Trending?", "<p>Live detector alerts compared with observations from GitHub Trending.</p>")
            + f'<section class="stats" aria-label="Scoreboard summary">{stats}</section>'
            + f'<div class="stack"><section class="panel"><h2>Live alerts</h2><p class="soft">Live detection started {start}.</p>{live}'
            + '<p class="soft">¹ Poll bounds use the start of the previous complete fetch and the finish of the first positive fetch. The alert time is when the detector logged it. The exact Trending time and the time readers first saw the alert are unknown.</p></section>'
            + f'<section class="panel"><h2>Results by growth baseline</h2>{baselines}</section>'
            + f'<section class="panel"><h2>Trending repos without a live alert</h2>{missing}</section>'
            + f'<section class="panel"><h2>Historical replay</h2><p class="soft">{score["replay_count"]:,} flags computed from older snapshots. The examples below are excluded from the live scoreboard.</p>{replay}</section></div>')


def _source_link(root: str, commit: str, path: str, line: int | None = None) -> str:
    if not path or any(part in {"", ".", ".."} for part in path.split("/")):
        return _text(path)
    where = f"#L{line}" if isinstance(line, int) and line > 0 else ""
    return f'<a href="{_text(root)}/blob/{commit}/{quote(path, safe="/")}{where}"><code>{_text(path)}</code></a>'


def _xray(graph: dict) -> str:
    repo, commit = graph["repo"], graph["commit"]
    url = _github_url(repo)
    if url is None or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Invalid repository or commit in X-ray graph")
    files = graph.get("files", [])
    edges = graph.get("edges", [])
    unresolved = graph.get("unresolved", [])
    found = graph.get("limits", {})
    stats = "".join([_metric("Files parsed", _number(found.get("files_parsed", len(files)))),
                     _metric("Internal connections", _number(len(edges))),
                     _metric("Unresolved imports", _number(len(unresolved)))])
    edge_rows = []
    for edge in edges:
        names = []
        for symbol in edge.get("symbols", []):
            used = symbol.get("used_at", [])
            location = f" (lines {', '.join(map(str, used))})" if used else ""
            names.append(_text(symbol.get("name")) + _text(location))
        line = next(iter(edge.get("lines", [])), None)
        edge_rows.append([_source_link(url, commit, edge["from"], line), _source_link(url, commit, edge["to"]),
                          ", ".join(names) or "—"])
    imports = _table(["Importer", "Source of import", "Symbols used"], edge_rows, "No internal imports resolved.")
    file_rows = [[_source_link(url, commit, item["path"]), _number(item.get("lines")),
                  ", ".join(f"{_text(definition.get('name'))} ({_number(definition.get('line'))})"
                            for definition in item.get("defines", [])) or "—", _text(item.get("entry_point") or "—")]
                 for item in files]
    inventory = _table(["File", "Lines", "Definitions (line)", "Entry point"], file_rows, "No files parsed.")
    unresolved_rows = [[_source_link(url, commit, item["file"], item.get("line")), _text(item.get("import")),
                        _text(item.get("why"))] for item in unresolved]
    gaps = _table(["File", "Import", "Reason"], unresolved_rows, "All encountered imports were accounted for.")
    limitation = '<p class="soft">Parsing stopped at a configured limit.</p>' if found.get("truncated") else ""
    return (_hero(f"Code X-ray · {repo}", f'<p>Parser-verified facts from commit <a href="{_text(url)}/commit/{commit}"><code>{commit[:12]}</code></a>.</p>')
            + f'<section class="stats" aria-label="X-ray summary">{stats}</section><div class="stack">'
            + f'<section class="panel"><h2>How files connect</h2>{imports}</section>'
            + f'<section class="panel"><h2>Files and definitions</h2>{limitation}{inventory}</section>'
            + f'<details class="panel"><summary>Unresolved imports ({len(unresolved):,})</summary>{gaps}</details></div>')


def _how() -> str:
    return (_hero("How Repo Radar works", "<p>From star snapshots to a checkable alert.</p>") + """
<section class="panel"><h2>From collection to evidence</h2><ol>
<li>Collect GitHub star counts and poll Trending.</li>
<li>Estimate the 24-hour pace from snapshots near that window and compare it with the repository’s baseline.</li>
<li>Log an alert once growth clears the threshold and holds over multiple observations.</li>
<li>Compare the alert log with the Trending polls. Gaps between polls limit how precisely a lead can be measured.</li>
</ol><p>The dashboard publishes recent candidates. The optional profile ranks candidates by matching terms in their names, descriptions and languages.</p>
<p>Code X-rays use static Python parsing at a pinned commit. The file and import tables link back to source.</p></section>""")


def render_site(site_data: Path, out: Path) -> None:
    """Render HTML and CSS from site data using only relative internal links."""
    radar = _read(site_data / "radar.json")
    score = _read(site_data / "scoreboard.json")
    health = _read(site_data / "health.json")
    _write(out / "radar.css", STYLE)
    repos = {}
    for key in radar["repo_keys"]:
        if not FILE_KEY.fullmatch(key):
            continue
        row = _read(site_data / "repos" / f"{key}.json")
        repos[row["id"]] = row
        _write(out / "repos" / f"{key}.html", _shell(row["name"], _repo(row), health, "../"))
    xray_keys = set(radar["xrays"].values()) | {row["xray"] for row in repos.values() if row.get("xray")}
    for key in sorted(xray_keys):
        if FILE_KEY.fullmatch(key):
            graph = _read(site_data / "xray" / f"{key}.json")
            _write(out / "xray" / f"{key}.html", _shell(f'X-ray · {graph["repo"]}', _xray(graph), health, "../"))
    pages = [("index.html", "Radar", _radar(radar, score, health)),
             ("scoreboard.html", "Scoreboard", _score(score, repos)), ("how.html", "How it works", _how())]
    for path, title, body in pages:
        _write(out / path, _shell(title, body, health, active=path))
