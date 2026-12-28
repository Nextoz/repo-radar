"""Build public data and render it as a static, offline-readable site."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from urllib.parse import quote

from . import charts, config, store


STALE_AFTER = timedelta(hours=config.STALE_WARN_HOURS)
LOOKAHEAD = timedelta(days=14)
LANE_LIMIT = 12
REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
FILE_KEY = re.compile(r"[A-Za-z0-9_-]+\Z")
CLASS_LABELS = {
    "early": "Early", "ambiguous": "Ambiguous", "late": "Late",
    "unclassifiable": "Timing unknown", "pending": "Not seen on Trending",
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


def _mark_bursts(alerts: list[dict]) -> None:
    """Label large groups of alerts from one run that have nearly the same stars and gain."""
    runs = defaultdict(list)
    for alert in alerts:
        if alert.get("stars") and alert.get("gain_24h"):
            runs[alert["issued_at"]].append(alert)
    for rows in runs.values():
        if len(rows) < config.BURST_MIN_ALERTS:
            continue
        stars, gain = median(row["stars"] for row in rows), median(row["gain_24h"] for row in rows)
        alike = [row for row in rows if abs(row["stars"] / stars - 1) <= config.BURST_STAR_SPREAD
                 and abs(row["gain_24h"] / gain - 1) <= config.BURST_GAIN_SPREAD]
        if len(alike) >= config.BURST_MIN_ALERTS:
            for row in alike:
                row["burst"] = True


def _mark_twins(cards: list[dict]) -> None:
    """Label groups created minutes apart with nearly equal stars. They are shown, but never linked."""
    dated = sorted((row for row in cards if row.get("created_at") and row.get("stars")), key=lambda row: row["created_at"])
    window = timedelta(minutes=config.TWIN_CREATED_MINUTES)
    for row in dated:
        born = _time(row["created_at"])
        alike = [other for other in dated if timedelta(0) <= _time(other["created_at"]) - born <= window
                 and abs(other["stars"] / row["stars"] - 1) <= config.BURST_STAR_SPREAD]
        if len(alike) >= config.TWIN_MIN_REPOS:
            for other in alike:
                other["twin"] = True


def _site_profile(profile: Path | None) -> dict:
    """Optional owner branding. Only plain text and https links are accepted."""
    if profile is None or not profile.is_dir():
        return {}
    raw = _read(profile / "site.json")
    clean = {key: str(raw[key])[:120] for key in ("brand", "owner", "tagline") if raw.get(key)}
    clean.update({key: raw[key] for key in ("home_url", "source_url", "site_url")
                  if isinstance(raw.get(key), str) and re.fullmatch(r"https://[^\s\"'<>]+", raw[key])})
    return clean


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
        # The headline cohort: repositories that newly reached Trending while the detector was live.
        alert["in_cohort"] = bool(coverage_started and node_id in first_timed
                                  and first_sighting[node_id]["ts"] > coverage_started)
        live.append(alert)
        alert_ids.add(node_id)

    _mark_bursts(live)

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

    _mark_twins(list(cards.values()))
    scoreboard = _scoreboard(data_dir, runs, registry, cards, snapshots[-1] if snapshots else None, now)
    polled = {alert["id"]: alert["trending_finished_at"] for alert in scoreboard["alerts"] if alert.get("trending_finished_at")}
    excluded = []
    for item in cards.values():
        if item.get("trending_first_seen"):  # same clock as the scoreboard
            item["trending_first_seen"] = polled.get(item["id"], item["trending_first_seen"])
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
        "site": _site_profile(profile),
    }
    _json(out / "health.json", health)
    _json(out / "scoreboard.json", scoreboard)
    picture = profile / "og.png" if profile else None
    if picture and picture.is_file():
        (out / "og.png").write_bytes(picture.read_bytes())
    _json(out / "radar.json", {
        "breaking": breaking, "breaking_count": len(breaking),
        "matched": matched[:LANE_LIMIT], "has_profile": bool(terms), "excluded": excluded,
        "for_you_mode": for_you_mode, "judged_count": len(judged), "eligible_count": len(eligible),
        "judge_stopped": judge_stop,
        "history_hours": latest.get("history_hours"), "xrays": xrays,
        "repo_keys": [item["key"] for item in cards.values()],
    })


WEB = Path(__file__).with_name("web")
SUN = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="4"/>'
       '<path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>')
ICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%230b1020'/%3E"
        "%3Cg fill='none' stroke='%2338bdf8' stroke-width='2'%3E%3Ccircle cx='16' cy='16' r='10'/%3E%3Ccircle cx='16' cy='16' r='4'/%3E%3Cpath d='M16 16l7-7'/%3E%3C/g%3E%3C/svg%3E")
SHOWN = 8  # rows visible in each group before the visitor opens the rest

_text = charts.text


def _number(value: float | None, decimals: int = 0) -> str:
    return "—" if value is None else f"{value:,.{decimals}f}".replace("-", "−")


def _timestamp(value: str | None) -> str:
    dt = _time(value)
    if dt is None:
        return "—"
    return f'<time datetime="{_text(value)}">{dt:%d %b %Y, %H:%M} UTC</time>'


def _day(value: str) -> str:
    when = datetime.strptime(value[:10], "%Y-%m-%d")
    return f"{when.day} {when:%b}"


def _shell(title: str, body: str, health: dict, prefix: str = "", active: str = "", about: str = "") -> str:
    about = about or "Repositories gaining GitHub stars faster than usual, checked against GitHub Trending."
    owner = health.get("site") or {}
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
    parent = ""
    if owner.get("home_url"):
        parent = f'<a class="up" href="{_text(owner["home_url"])}">{_text(owner.get("brand") or "Home")}</a>'
    name = "/radar" if parent else "Repo Radar"
    credit = _text(owner.get("owner") or "")
    if credit:
        site = f'<a href="{_text(owner["home_url"])}">{credit}</a>' if owner.get("home_url") else credit
        credit = f'<span>Built by {site}{" · " + _text(owner["tagline"]) if owner.get("tagline") else ""}</span>'
    if owner.get("source_url"):
        credit += f'<a href="{_text(owner["source_url"])}">Source code</a>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_text(title)} | Repo Radar</title><meta name="description" content="{_text(about)}">{_preview(title, about, owner)}
<link rel="icon" href="{ICON}"><link rel="stylesheet" href="{prefix}radar.css"><script src="{prefix}theme.js"></script><script src="{prefix}radar.js" defer></script></head><body>
<a class="skip" href="#main">Skip to content</a><header class="top"><div class="shell"><div class="brand">{parent}<a href="{prefix}index.html" aria-label="Repo Radar, home">{name}</a><i aria-hidden="true"></i></div>
<nav aria-label="Main">{''.join(links)}<button id="theme" type="button">{SUN}</button></nav></div></header>
<main class="shell" id="main">{body}</main><footer class="bottom"><div class="shell">
<span>Snapshot {_timestamp(health.get('snapshot_at'))} · {_number(health.get('watchlist'))} watched repositories {status}</span>{credit}
</div></footer></body></html>
"""


def _preview(title: str, about: str, owner: dict) -> str:
    """Link-preview tags. They need absolute addresses, so they depend on the owner's site_url."""
    tags = f'<meta property="og:type" content="website"><meta property="og:title" content="{_text(title)}"><meta property="og:description" content="{_text(about)}">'
    if owner.get("site_url"):
        base = _text(owner["site_url"].rstrip("/"))
        tags += (f'<meta property="og:image" content="{base}/og.png"><meta property="og:image:width" content="1200"><meta property="og:image:height" content="627">'
                 '<meta name="twitter:card" content="summary_large_image">')
    return tags


def _head(heading: str, intro: str, eyebrow: str = "") -> str:
    top = f'<p class="eyebrow">{eyebrow}</p>' if eyebrow else ""
    return f'<section>{top}<h1>{_text(heading)}</h1>{intro}'


def _fact(value: str, detail: str) -> str:
    return f'<div><strong>{_text(value)}</strong>{_text(detail)}</div>'


def _repo_link(row: dict, path: str = "repos/", cards: dict | None = None) -> str:
    name = _text(row.get("name")) or "Unnamed repository"
    if row.get("burst") or row.get("twin"):
        return name  # look-alike groups are named, never linked
    href = _href(row, path, cards)
    return f'<a href="{_text(href)}">{name}</a>' if href else name


def _href(row: dict, path: str = "repos/", cards: dict | None = None) -> str | None:
    known = row if row.get("key") else (cards or {}).get(row.get("id"), {})
    if row.get("burst") or known.get("twin"):
        return None
    if FILE_KEY.fullmatch(known.get("key") or ""):
        return f"{path}{known['key']}.html"
    if row.get("classification") == "pending":
        return None  # an alert alone does not make a repository safe to visit
    return _github_url(row.get("name") or "")


def _usual(row: dict) -> str:
    """The baseline in words. A multiple would be meaningless when stars were falling."""
    pace = row.get("baseline")
    if pace is None:
        return "usual pace not known yet"
    if pace < -1:
        return f"was losing {_number(-pace)} a day"
    if pace < 1:
        return "was flat before"
    label = "average since creation" if row.get("baseline_source") == "lifetime" else "usually"
    return f"{label} {_number(pace)} a day"


def _measured(row: dict) -> tuple[str, str]:
    """The stars actually gained, over the hours actually measured."""
    gain, hours = row.get("gain_24h"), row.get("window_hours")
    if gain is None:
        return "—", "24 h change unavailable"
    if not hours:
        return f"{gain:+,.0f}".replace("-", "−"), "stars in 24 h"
    return f"{gain * hours / 24:+,.0f}".replace("-", "−"), f"stars in {hours:.0f} h"


def _recovering(row: dict) -> bool:
    points = charts.series(row)
    return len(points) > 1 and max(stars for _, stars in points) > points[-1][1]


def _row(row: dict, span: tuple, show_match: bool = False) -> str:
    notes = [_text(row.get("language") or "Language unspecified")]
    if row.get("first_flagged_at"):
        notes.append(f'Flagged {charts.short(row["first_flagged_at"])}')
    github = _github_url(row.get("name") or "")
    if github and not row.get("twin"):
        notes.append(f'<a href="{_text(github)}">GitHub<span class="sr-only">: {_text(row["name"])}</span></a>')
    tags = []
    if row.get("trending_first_seen"):
        tags.append('<span class="tag">Seen on Trending</span>')
    if (row.get("fork_ratio") or 0) >= .3:
        tags.append(f'<span class="tag warn">Many forks: {row["fork_ratio"]:.0%} of star count</span>')
    judge = row.get("judge")
    if judge and judge.get("injection_suspected"):
        tags.append('<span class="tag warn">Possible instruction-like text</span>')
    extra = ""
    if judge:
        extra += f'<p class="soft"><span class="badge">AI summary</span> {_text(judge["summary"])} ({_text(judge["substance"])})</p>'
    if show_match:
        extra += (f'<p class="soft">AI-estimated fit {judge["fit"]}: {_text(judge["fit_reason"])}</p>' if judge
                  else f'<p class="soft">Matched {_text(", ".join(row["matches"]))}</p>')
    gain, over = _measured(row)
    now = f'{_number(row.get("stars"))} stars now'
    points = charts.series(row)
    if _recovering(row):
        when, peak = max(points, key=lambda point: point[1])
        now += f", {peak:,} on {when.day} {when:%b}"
    find = f'{row.get("name") or ""} {row.get("description") or ""}'.casefold()
    search = "" if show_match else f' data-find="{_text(find)}" data-lang="{_text(row.get("language") or "")}"'
    return (f'<li class="repo"{search}><div><h3>{_repo_link(row)}</h3>'
            f'<p class="about">{_text(row.get("description") or "No description provided.")}</p>{extra}'
            f'<p class="meta">{" · ".join(notes)}{"".join(tags)}</p></div>{charts.strip(row, *span)}'
            f'<div class="nums"><strong>{gain}</strong><span>{over}</span><span>{_usual(row)}</span><span>{now}</span></div></li>')


def _group(title: str, intro: str, rows: list[dict], span: tuple, show_match: bool = False) -> str:
    if not rows:
        return ""
    items = [_row(row, span, show_match) for row in rows]
    rest = ""
    if len(items) > SHOWN:
        rest = f'<details data-fold><summary>Show the other {len(items) - SHOWN}</summary><ol class="repos">{"".join(items[SHOWN:])}</ol></details>'
    return (f'<div class="group" data-group><h3>{_text(title)} <span class="muted">{len(rows)}</span></h3><p class="soft">{_text(intro)}</p>'
            f'<ol class="repos">{"".join(items[:SHOWN])}</ol>{rest}</div>')


def _table(labels: list[str], rows: list[list[str]], empty: str, tall: bool = False) -> str:
    if not rows:
        return f'<p class="soft">{_text(empty)}</p>'
    heads = "".join(f'<th scope="col">{_text(label)}</th>' for label in labels)
    cells = "".join(f'<tr>{"".join(f"<td>{cell}</td>" for cell in row)}</tr>' for row in rows)
    return (f'<div class="table-wrap{" tall" if tall else ""}" tabindex="0" role="region" aria-label="{_text(labels[0])} table"><table><thead><tr>{heads}</tr></thead>'
            f'<tbody>{cells}</tbody></table></div>')


def _scope(score: dict, repos: dict) -> str:
    rows = charts.cohort(score)
    drawing = charts.scope(score, lambda row: _href(row, cards=repos))
    if not rows:
        return f"<div>{drawing}</div>"
    return (f'<div>{drawing}<p class="soft how">Blue, inside the ring: the radar was first. Yellow, outside: it was late. Grey: too close to call.</p><div class="key"><span><i class="k sure"></i>Radar first</span><span><i class="k late"></i>Trending first</span>'
            '<span><i class="k maybe"></i>Gap between two checks</span><span><i class="k hole"></i>Never flagged</span></div>'
            '<div class="readout"><div id="scope-out" aria-live="polite"><strong>One spoke, one repository</strong><b>The ring is when Trending first showed it.</b>'
            '<span>Use the arrows, or point at a spoke, to see each repository.</span></div>'
            '<div class="steps"><button id="scope-prev" type="button" aria-label="Previous repository">←</button>'
            '<button id="scope-next" type="button" aria-label="Next repository">→</button></div></div></div>')


def _cohort_table(score: dict, repos: dict) -> str:
    rows = []
    for group, row in charts.cohort(score):
        missed = group in ("missed", "unwatched")
        rows.append([_repo_link(row, cards=repos), _text(charts.GROUP_LABELS[group].capitalize()),
                     "—" if missed else _text(charts.verdict(row)),
                     "—" if missed else _timestamp(row.get("issued_at")),
                     _timestamp(row.get("ts") if missed else row.get("trending_finished_at"))])
    return _table(["Repository", "Result", "Lead or lag", "Alert logged", "First seen on Trending"], rows, "", tall=True)


def _map(alerts: list[dict]) -> str:
    wide = charts.breakout_map(alerts, "wide")
    if not wide:
        return ""
    counts = Counter(row["issued_at"][:10] for row in charts.map_points(alerts))
    first, last = date.fromisoformat(min(counts)), date.fromisoformat(max(counts))
    days = [(day, counts[day]) for day in ((first + timedelta(days=offset)).isoformat()  # quiet days stay visible
                                           for offset in range((last - first).days + 1))]
    tallest = max(count for _, count in days)
    bars = "".join(f'<i style="height:{max(3, count / tallest * 100) if count else 0:.0f}%"{" class=sel" if index == len(days) - 1 else ""}></i>'
                   for index, (_, count) in enumerate(days))
    group = [row for row in alerts if row.get("burst")]
    caution = ""
    if group:
        stars, gains = [row["stars"] for row in group], [row["gain_24h"] for row in group]
        runs = len({row["issued_at"] for row in group})
        caution = (f'<p><b>Do not trust the tight cluster.</b> {len(group):,} of the {len(alerts):,} alerts came from '
                   f'{"one run" if runs == 1 else f"{runs} runs"} on {_day(group[0]["issued_at"])}, with {min(stars)}–{max(stars)} stars each and gains of '
                   f'{min(gains):.0f}–{max(gains):.0f} a day. That looks coordinated, but the data does not prove it. They stay in every total, and they are not linked.</p>')
    return ('<section class="viz" aria-labelledby="map-title"><h2 id="map-title">The radar’s rule, drawn with every alert</h2>'
            '<p class="lede">Each dot is a repository at the moment it was flagged. Further right means it normally gains more stars. Higher means it was growing faster.</p>'
            '<div class="bar"><fieldset class="seg"><legend class="sr-only">Colour the dots by</legend><label><input type="radio" name="view" id="by-day" checked>New that day</label>'
            '<label><input type="radio" name="view" id="by-result">Was it early?</label></fieldset>'
            f'<div class="key daily"><span><i class="k pt on"></i><span id="map-now">flagged {_day(days[-1][0])}</span></span><span><i class="k pt"></i>flagged earlier</span></div>'
            '<div class="key result"><span><i class="k pt on"></i>radar first</span><span><i class="k pt by"></i>Trending first</span><span><i class="k pt close"></i>too close to call</span><span><i class="k pt"></i>not seen on Trending, or time unknown</span></div></div>'
            f'<div id="map" data-src="map.json">{wide}{charts.breakout_map(alerts, "phone")}<div class="tip" id="map-tip" hidden></div></div>'
            f'<div class="scrub"><button class="button" id="map-replay" type="button">Replay</button><div class="track"><div id="map-hist" aria-hidden="true">{bars}</div>'
            f'<input id="map-day" type="range" min="0" max="{len(days) - 1}" value="{len(days) - 1}" aria-label="Show alerts up to this day" data-days="{_text(json.dumps(days))}"></div>'
            f'<output id="map-when" for="map-day"><b>{_day(days[-1][0])}</b>{days[-1][1]:,} new, {len(charts.map_points(alerts)):,} total</output></div>'
            '<div class="say"><p><b>How to read it.</b> The dashed line is the detector’s real growth threshold. A repository must stay on or above it for at least six hours to be flagged. '
            f'Both axes are logarithmic, so big differences look smaller.</p>{caution}</div>'
            '<details><summary>Alerts per day as a table</summary>'
            + _table(["Day", "Alerts"], [[f'<a href="alerts/{day}.html">{_day(day)}</a>', f"{count:,}"] for day, count in days if count], "") + '</details></section>')


def _radar(radar: dict, score: dict, health: dict, repos: dict) -> str:
    breaking, matches, excluded = radar["breaking"], radar["matched"], radar["excluded"]
    twins = [row for row in breaking if row.get("twin")]
    highs = [row for row in breaking if not _recovering(row) and not row.get("twin")]
    lows = [row for row in breaking if _recovering(row) and not row.get("twin")]
    reached = charts.cohort(score)
    ahead = sum(group == "early" for group, _ in reached)
    lede = "Repo Radar flags repositories that gain stars much faster than they usually do. Then it checks itself against GitHub Trending."
    if reached:
        lede += (f' Since {_day(score["coverage_started_at"])}, <strong>{len(reached)}</strong> repositories have newly appeared there. '
                 f'The radar was clearly ahead on <strong>{ahead}</strong>.')
    fastest = max((row for row in highs if row.get("gain_24h")), key=lambda row: row["gain_24h"], default=None)
    callout = ""
    if fastest:
        gain, over = _measured(fastest)
        callout = f'<p class="callout">Fastest right now: {_repo_link(fastest)}, <strong>{gain}</strong> {over}.</p>'
    snapshot = charts.short(health.get("snapshot_at"))
    hero = (f'<section class="hero"><div><p class="eyebrow">{_number(health["watchlist"])} repositories watched<br>Snapshot {snapshot} UTC</p>'
            f'<h1>What is taking off on GitHub, and did the radar see it first?</h1><p class="lede">{lede}</p>{callout}'
            '<div class="buttons"><a class="button main" href="#rising">See what is rising</a><a class="button" href="scoreboard.html">Check the record</a></div></div>'
            f'{_scope(score, repos)}</section>')
    listing = '<section id="rising" aria-labelledby="rising-title"><h2 id="rising-title">Taking off now</h2>'
    dates = [when for row in breaking + matches for when, _ in charts.series(row)]
    dates += [flag for row in breaking + matches if dates and (flag := _time(row.get("first_flagged_at"))) and flag >= min(dates)]
    span = (min(dates), max(dates)) if dates else (datetime.now(timezone.utc),) * 2
    if breaking:
        languages = sorted({row["language"] for row in breaking if row.get("language")}, key=str.casefold)
        options = "".join(f"<option>{_text(language)}</option>" for language in languages)
        listing += (f'<p class="lede">{radar["breaking_count"]} repositories grew much faster than usual over the latest day measured, ranked by radar score within each group. Some may have slowed since. Blue is that latest window, '
                    f'and the dashed line is the first alert. All charts run from {span[0].day} {span[0]:%b} to {span[1].day} {span[1]:%b}, each on its own star scale.</p>'
                    '<form id="filter" role="search"><label>Find a repository<input type="search" autocomplete="off" placeholder="name or description"></label>'
                    f'<label>Language<select><option value="">All languages</option>{options}</select></label><output aria-live="polite"></output></form>'
                    + _group("At their highest point", "No earlier reading shown is higher.", highs, span)
                    + _group("Climbing back after a drop", "Gaining fast again, but still below an earlier count. Stars that come back are not necessarily new interest, and the data does not say why they fell.", lows, span)
                    + _group("Look-alikes", "Created minutes apart, with nearly the same star count. That looks coordinated, but it is not proven. They are not linked, because they may not be safe to visit.", twins, span))
    else:
        empty = "No breakouts in the latest snapshot. A rise must hold before it appears here."
        if (radar.get("history_hours") or 0) < 24:
            empty = "Waiting for at least 24 hours of snapshot history."
        listing += f'<p class="lede">{empty}</p>'
    if radar["has_profile"]:
        if radar.get("for_you_mode") == "ai":
            why = (f"Ranked by AI-estimated fit with the interests profile, not yet checked against the owner’s own ratings. "
                   f"{radar['judged_count']} of {radar['eligible_count']} candidates judged.")
            nothing = "No judged candidate fits the interests profile well enough."
        else:
            why = ("Keyword matches from the owner’s interests profile. Growing, but not necessarily breaking out. "
                   + ("AI ranking starts once a model key is set." if radar.get("judge_stopped") == "no_key" else "No current AI judgements."))
            nothing = "No current candidates match the profile keywords."
        title = "Close to the owner’s interests"
        block = (_group(title, why, matches, span, show_match=True)
                 or f'<div class="group"><h3>{title}</h3><p class="soft">{why} {nothing}</p></div>')
        listing += block if radar.get("for_you_mode") == "ai" else f'<details><summary>{title} ({len(matches)})</summary>{block}</details>'
    if excluded:
        listing += ('<details><summary>Excluded by growth heuristics</summary>'
                    + _table(["Repository", "Reason"], [[_repo_link(row), _text(row["excluded_reason"])] for row in excluded], "") + "</details>")
    listing += "</section>"
    xrays = "".join(f'<li><a href="xray/{_text(key)}.html">{_text(name)}</a></li>' for name, key in sorted(radar["xrays"].items()))
    xray = (f'<section class="prose"><h2>Code X-rays</h2><p class="lede">Which files import which, read by a parser and linked to the source.</p><ul>{xrays}</ul></section>'
            if xrays else "")
    return hero + listing + _map(score["alerts"]) + xray


def _repo(row: dict) -> str:
    name = row["name"]
    gain, over = _measured(row)
    notes = []
    if (row.get("fork_ratio") or 0) >= .3:
        notes.append(f'Forks are {row["fork_ratio"]:.0%} of the star count.')
    if row.get("excluded_reason"):
        notes.append(row["excluded_reason"])
    if row.get("twin"):
        notes.append("Several repositories were created within minutes of this one and have nearly the same star count. That looks coordinated, but it is not proven, so there is no link to it here.")
    judge = row.get("judge")
    facts = [["Stage", _text(row.get("stage") or "—")], ["Forks", _number(row.get("forks"))],
             ["Gain, scaled to 24 h", _number(row.get("gain_24h"))], ["Baseline per day", f'{_number(row.get("baseline"), 1)} ({_text(row.get("baseline_source") or "unknown")})'],
             ["Radar score", _number(row.get("acceleration"), 1)], ["First alert", _timestamp(row.get("first_flagged_at"))],
             ["First observed on Trending", _timestamp(row.get("trending_first_seen"))]]
    if judge:
        facts += [["AI summary", _text(judge["summary"])], ["AI substance", _text(judge["substance"])],
                  ["AI category", _text(judge["category"])],
                  ["AI-estimated fit", f'{_number(judge["fit"])}: {_text(judge["fit_reason"])}'],
                  ["Judged by", f'{_text(judge["model"])} at {_timestamp(judge["judged_at"])}']]
        if judge.get("novelty"):
            facts.append(["AI on what is new", _text(judge["novelty"])])
        if judge.get("injection_suspected"):
            notes.append("The repository text contains possible instruction-like text. Treat the AI fields with care.")
    xray = f'<a class="button" href="../xray/{_text(row["xray"])}.html">Open code X-ray</a>' if row.get("xray") else ""
    points = charts.series(row)
    readings = _table(["Observed", "Stars"], [[_timestamp(store.iso(when)), f"{stars:,}"] for when, stars in reversed(points)], "No observations.", tall=True)
    return ('<section><p class="crumb"><a href="../index.html">← All breakouts</a></p>'
            f'<p class="eyebrow">{_text(row.get("language") or "Language unspecified")}</p><h1>{_text(name)}</h1><p class="lede">{_text(row.get("description") or "No description provided.")}</p>'
            f'<div class="buttons">{"" if row.get("twin") else f'<a class="button main" href="{_text(_github_url(name))}">View on GitHub</a>'}{xray}</div>'
            f'<div class="facts">{_fact(gain, over)}{_fact(_number(row["stars"]), "stars now")}'
            f'{_fact(_number(row.get("baseline")), "stars a day, its usual pace")}</div></section>'
            f'<section><h2>Stars against the usual pace</h2><p class="lede">The shaded gap is the latest growth compared with where its usual pace would have led. An earlier alert was based on the numbers at that time.</p>{charts.history(row)}'
            f'<details><summary>All {len(points)} readings</summary>{readings}</details></section>'
            f'<section><h2>What the radar recorded</h2>{_table(["Signal", "Value"], facts, "")}'
            '<p class="soft">The radar score is the daily gain divided by the baseline plus five. A falling baseline counts as zero. '
            '<a href="../how.html">How it works</a></p>' + "".join(f'<p class="soft">{_text(note)}</p>' for note in notes) + "</section>")


def _alert_rows(alerts: list[dict], repos: dict, path: str = "repos/") -> list[list[str]]:
    return [[_repo_link(row, path, repos), _timestamp(row.get("issued_at")), CLASS_LABELS[row["classification"]],
             f'{_number(row.get("gain_24h"))} a day', _text(_usual(row)), f'{_number(row.get("stars"))} / {_number(row.get("current_stars"))}']
            for row in alerts]


ALERT_LABELS = ["Repository", "Alert logged", "Result", "Gain", "Before", "Stars then / now"]


def _alert_day(day: str, alerts: list[dict], repos: dict, days: list[str]) -> str:
    ordinary = [row for row in alerts if not row.get("burst")]
    group = [row for row in alerts if row.get("burst")]
    at = days.index(day)
    around = [f'<a class="button" href="{other}.html">{_day(other) + " →" if arrow == "→" else "← " + _day(other)}</a>' for other, arrow in
              ((days[at - 1] if at else None, "←"), (days[at + 1] if at + 1 < len(days) else None, "→")) if other]
    suspicious = ""
    more = f" {len(group):,} of them are look-alikes, listed separately at the end." if group else ""
    if group:
        names = "".join(f"<tr><td>{_text(row.get('name'))}</td><td>{_number(row.get('stars'))}</td><td>{_number(row.get('gain_24h'))}</td><td>{_number(row.get('current_stars'))}</td></tr>" for row in group)
        suspicious = (f'<section><h2>{len(group):,} look-alikes from one run</h2><p class="lede">These repositories had nearly the same star count and nearly the same gain at the same moment. '
                      'That looks coordinated, but the data does not prove it. They count in every total. Their names are listed without links, because they may not be safe to visit.</p>'
                      '<details><summary>Show the names</summary><div class="table-wrap tall" tabindex="0" role="region" aria-label="Look-alike repositories"><table><thead><tr><th scope="col">Repository</th>'
                      f'<th scope="col">Stars then</th><th scope="col">Gain a day</th><th scope="col">Stars now</th></tr></thead><tbody>{names}</tbody></table></div></details></section>')
    return (_head(f"Alerts on {_day(day)} {day[:4]}", f'<p class="lede">{len(alerts):,} alerts were logged. “Not seen on Trending” does not mean the alert was wrong, and an alert is not a recommendation. Repositories are linked only when the radar has a page for them or Trending has shown them.{more}</p>'
                  f'<div class="buttons">{"".join(around)}</div>'
                  + _table(ALERT_LABELS, _alert_rows(ordinary, repos, "../repos/"), "Every alert this day belongs to the group below."),
                  '<a href="../scoreboard.html">← Scoreboard</a>') + "</section>" + suspicious)


def _mature(alerts: list[dict]) -> str:
    """Say which alerts the 14-day result covers, so it is not read as the whole record."""
    judged = sorted(row["issued_at"] for row in alerts if row["outcome_14d"] in ("observed", "not_observed"))
    if not judged:
        return "No alert is 14 days old yet."
    since, until = _day(judged[0]), _day(judged[-1])
    newer = [row for row in alerts if row["outcome_14d"] == "pending"]
    later = sum(row["classification"] in ("early", "ambiguous") for row in newer)
    return (f"alerts from {since if since == until else f'{since} to {until}'} reached Trending within 14 days. "
            f"The {len(newer):,} newer alerts are not judged yet, but {later} of them have already appeared there after the alert.")


def _score(score: dict, repos: dict) -> str:
    alerts = score["alerts"]
    counts = Counter(row["classification"] for row in alerts)
    outcomes = Counter(row["outcome_14d"] for row in alerts)
    early = [row for row in alerts if row["classification"] == "early"]
    reached = Counter(group for group, _ in charts.cohort(score))
    total = sum(reached.values())
    lead, lead_detail = "No early alerts", "A median range appears after five early alerts."
    if len(early) >= 5:
        lead = f"{median(row['lead_hours_min'] for row in early):.1f}–{median(row['lead_hours_max'] for row in early):.1f} h"
        lead_detail = f"median head start, counting only the {len(early)} early alerts"
    elif early:
        lead, lead_detail = f"{len(early)} early", "See the individual time ranges below."
    intro = '<p class="lede">Live alerts compared with what GitHub Trending showed.</p>'
    if total:
        intro = (f'<p class="lede">Sometimes, so far. Since {_day(score["coverage_started_at"])}, <strong>{total}</strong> repositories have newly reached Trending. '
                 f'The radar flagged <strong>{reached["early"]}</strong> first, <strong>{reached["late"]}</strong> too late, and {reached["ambiguous"]} too close to call. '
                 f'It never flagged <strong>{reached["missed"] + reached["unwatched"]}</strong>.</p>')
    finished = outcomes["observed"] + outcomes["not_observed"]
    facts = "".join([
        _fact(f"{reached['early']} of {total}" if total else "None yet", "new Trending repositories where the radar was clearly first"),
        _fact(lead, lead_detail),
        _fact(f"{outcomes['observed']} of {finished}", _mature(alerts)),
        _fact(f"{score['coverage_watched']:,} of {score['coverage_total']:,}", "Trending repositories were already being watched"),
    ])
    days = defaultdict(list)
    for row in alerts:
        days[row["issued_at"][:10]].append(row)
    seen = [row for row in alerts if row["classification"] != "pending"]
    missing_rows = [[_repo_link(row, cards=repos), _timestamp(row.get("ts")),
                     "Watched. No live alert was logged." if row["watched_before"] else "Joined the watchlist during or after the sighting."]
                    for row in score["misses"]]
    replay_rows = [[_repo_link(row, cards=repos), _timestamp(row.get("signal_at")), _number(row.get("gain_24h")), _number(row.get("acceleration"), 1)]
                   for row in score["replays"]]
    groups = Counter((row.get("baseline_source") or "Unknown", row["classification"]) for row in alerts)
    baseline_names = sorted({key[0] for key in groups})
    baselines = _table(["Baseline", *CLASS_LABELS.values()],
                       [[_text(name), *[_number(groups[name, key]) for key in CLASS_LABELS]] for name in baseline_names],
                       "Baseline counts appear with the first live alert.")
    cohort_details = f'<details><summary>All {total} repositories in the radar picture</summary>{_cohort_table(score, repos)}</details>' if total else ""
    field_section = ""
    if alerts:
        burst = sum(bool(row.get("burst")) for row in alerts)
        length = (date.fromisoformat(max(days)) - date.fromisoformat(min(days))).days + 1
        quiet = (f" {length - len(days)} days have no alerts. A rise only counts when readings at most {config.MAX_HOLD_GAP_HOURS} hours apart confirm it, "
                 "so long gaps between collections leave the radar blind.") if length > len(days) else ""
        key = "".join(f'<span><i class="k cell {kind}"></i>{label}</span>' for kind, label in
                      [("early", "radar first"), ("amb", "too close"), ("late", "Trending first"), ("unknown", "on Trending, time unknown"), ("", "not seen on Trending")]
                      + ([("burst", "look-alikes from one run")] if burst else []))
        field_section = (f'<section><h2>All {len(alerts):,} alerts</h2><p class="lede">One mark for each alert since {_day(score["live_started_at"] or min(days))}. '
                         f'{counts["pending"]:,} have not been seen on Trending. That does not make them wrong, but it shows how selective Trending is and how noisy stars are. Open a day to see its alerts.{quiet}</p>'
                         + charts.field(alerts, lambda day, some: f'<a href="alerts/{day}.html">{_day(day)}</a>' if some else f"<span>{_day(day)}</span>") + f'<div class="key">{key}</div></section>')
    return (_head("Does the radar beat GitHub Trending?", intro + f'<div class="facts">{facts}</div>{cohort_details}</section>')
            + '<section><h2>How far ahead, or behind?</h2><p class="lede">Each bar runs from the last Trending check without the repository to the first check with it. '
              'The true moment is somewhere inside, so a longer bar means less certainty, not a bigger win.</p>'
            + charts.intervals(alerts, lambda row: _repo_link(row, cards=repos))
            + '<p class="soft">Times are measured from when the detector logged the alert. When readers first saw it is not known.</p>'
            + (f'<details><summary>The {len(seen)} alerts with a Trending sighting, as a table</summary>{_table(ALERT_LABELS, _alert_rows(seen, repos), "")}</details>' if seen else "")
            + f'</section>{field_section}'
            + f'<section><h2>What the radar missed</h2><p class="lede">Repositories that reached Trending without a live alert.</p>'
            + _table(["Repository", "Collector run", "Why"], missing_rows, "No misses in the current coverage cohort.", tall=True) + "</section>"
            + f'<section><h2>More detail</h2><details><summary>Results by growth baseline</summary>{baselines}</details>'
            + f'<details{"" if replay_rows else " open"}><summary>Historical replay</summary><p class="soft">{score["replay_count"]:,} flags computed from older snapshots with an earlier detector. They never count in the live record.</p>'
            + _table(["Repository", "Replayed signal", "Stars / 24 h", "Radar score"], replay_rows, "No historical replay has been saved.") + "</details></section>")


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
    facts = "".join([_fact(_number(found.get("files_parsed", len(files))), "files parsed"),
                     _fact(_number(len(edges)), "internal connections"),
                     _fact(_number(len(unresolved)), "unresolved imports")])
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
    return (_head(f"Code X-ray · {repo}", f'<p class="lede">Parser-verified facts from commit <a href="{_text(url)}/commit/{commit}"><code>{commit[:12]}</code></a>.</p>'
                  f'<div class="facts">{facts}</div></section>')
            + f'<section><h2>How files connect</h2>{imports}</section>'
            + f'<section><h2>Files and definitions</h2>{limitation}{inventory}</section>'
            + f'<section><details><summary>Unresolved imports ({len(unresolved):,})</summary>{gaps}</details></section>')


def _how(xrays: bool = False) -> str:
    return (_head("How Repo Radar works", '<p class="lede">From star counts to an alert that anyone can check.</p>'
                  '<ol class="flow"><li><h3>Collect</h3>Read GitHub star counts and check the Trending page several times a day.</li>'
                  '<li><h3>Compare</h3>Estimate each repository’s 24-hour gain and compare it with its own usual pace.</li>'
                  f'<li><h3>Alert</h3>Log an alert once the gain clears the rule and holds for at least {config.BREAKOUT_HOLD_HOURS} hours.</li>'
                  '<li><h3>Check</h3>Compare every alert with Trending and publish the misses as well as the wins.</li></ol></section>')
            + f"""<section class="prose"><h2>The rule</h2>
<p><code>score = stars gained in 24 h ÷ (usual stars a day + {config.BASELINE_K})</code></p>
<p>A repository is flagged when it gains at least {config.MIN_GAIN_24H} stars a day and scores {config.ACCELERATION_THRESHOLD:g} or more. The added {config.BASELINE_K} stops tiny repositories from scoring high on a handful of stars. If a repository was losing stars, its usual pace counts as zero.</p>
<p>The score decides which repositories are flagged and how they are ranked. The rise must also hold for at least {config.BREAKOUT_HOLD_HOURS} hours, confirmed by readings at most {config.MAX_HOLD_GAP_HOURS} hours apart. The pages show the real gain beside the real usual pace, because “44 times its usual pace” means nothing for a repository that was losing stars.</p></section>
<section class="prose"><h2>What “ahead” means</h2>
<p>Trending is checked every few hours, so nobody knows the exact minute a repository appeared there. The radar only counts as ahead if its alert came before the last check that did not show the repository. Lead times are therefore ranges.</p>
<p>Being ahead does not prove that the radar predicted anything. It shows that the growth was visible in the star counts first.</p></section>
<section class="prose"><h2>Known limits</h2><ul>
<li>Stars can be bought or coordinated. When at least {config.BURST_MIN_ALERTS} alerts in one run have nearly the same stars and gain, they are grouped, labelled and not linked. They still count in every total.</li>
<li>The growth rule sees only stars. It does not know whether a repository is useful, original or safe.</li>
<li>Gaps between collections widen the measured windows and the lead-time ranges.</li>{"<li>Code X-rays use static Python parsing at a pinned commit. The file and import tables link back to the source.</li>" if xrays else ""}</ul></section>""")


def render_site(site_data: Path, out: Path) -> None:
    """Render HTML and assets from site data using only relative internal links."""
    radar = _read(site_data / "radar.json")
    score = _read(site_data / "scoreboard.json")
    health = _read(site_data / "health.json")
    for name in ("radar.css", "radar.js", "theme.js"):
        _write(out / name, (WEB / name).read_text(encoding="utf-8"))
    _json(out / "map.json", charts.map_data(score["alerts"]))
    if (site_data / "og.png").is_file():
        out.mkdir(parents=True, exist_ok=True)
        (out / "og.png").write_bytes((site_data / "og.png").read_bytes())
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
    days = defaultdict(list)
    for row in score["alerts"]:
        days[row["issued_at"][:10]].append(row)
    ordered = sorted(days)
    for day in ordered:
        _write(out / "alerts" / f"{day}.html", _shell(f"Alerts on {_day(day)}", _alert_day(day, days[day], repos, ordered), health, "../"))
    pages = [("index.html", "What is taking off on GitHub?", _radar(radar, score, health, repos)),
             ("scoreboard.html", "Scoreboard", _score(score, repos)), ("how.html", "How it works", _how(bool(radar["xrays"])))]
    for path, title, body in pages:
        _write(out / path, _shell(title, body, health, active=path))
