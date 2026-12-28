"""Draw the dashboard's charts as static SVG and HTML, readable without JavaScript."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from html import escape
from statistics import median

from . import config

RING = 172          # scope radius at which Trending first showed a repository
RING_HOURS = 48     # hours drawn before a spoke is cut short and marked with a dot
RING_PER_HOUR = 1.98
SPAN_HOURS = 48     # half-width of the lead-time axis
ORDER = ("early", "ambiguous", "late", "unclassifiable", "missed", "unwatched")
GROUP_LABELS = {"early": "ahead", "ambiguous": "unclear", "late": "behind",
                "unclassifiable": "time unknown", "missed": "missed", "unwatched": "not watched"}


def text(value: object) -> str:
    return escape(str(value)) if value is not None else ""


def parse(stamp: str | None) -> datetime | None:
    try:
        return datetime.strptime(stamp or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def short(stamp: str | None) -> str:
    instant = parse(stamp)
    return f"{instant.day} {instant:%b %H:%M}" if instant else "—"


def bounds(alert: dict) -> tuple[float, float] | None:
    """Hours from our alert to Trending: last poll without the repo, first poll with it."""
    issued, absent, found = (parse(alert.get(key)) for key in ("issued_at", "last_absent_at", "trending_finished_at"))
    if not (issued and absent and found):
        return None
    return (absent - issued).total_seconds() / 3600, (found - issued).total_seconds() / 3600


def verdict(alert: dict) -> str:
    limits = bounds(alert)
    if alert["classification"] == "early":
        return f"Radar ahead by {alert['lead_hours_min']:.1f} to {alert['lead_hours_max']:.1f} h"
    if limits is None:
        return "Behind; the gap was not measured" if alert["classification"] == "late" else "Timing unknown"
    low, high = limits
    if alert["classification"] == "late":
        return f"Radar behind by {-high:.1f} to {-low:.1f} h"
    return f"Too close to call: {-low * 60:.0f} min behind to {high:.1f} h ahead"


def evidence(alert: dict) -> str:
    return (f"Alert {short(alert.get('issued_at'))}. Trending checked without it {short(alert.get('last_absent_at'))}, "
            f"first seen there {short(alert.get('trending_finished_at'))} UTC.")


def cohort(score: dict) -> list[tuple[str, dict]]:
    """Every repository that newly reached Trending, grouped by how the radar did."""
    groups = defaultdict(list)
    for alert in score["alerts"]:
        if alert.get("in_cohort") and alert["classification"] in ORDER:
            groups[alert["classification"]].append(alert)
    for row in score["misses"]:
        groups["missed" if row["watched_before"] else "unwatched"].append(row)
    for key in ("early", "late"):
        groups[key].sort(key=lambda row: min(map(abs, bounds(row) or (0, 0))))
    return [(key, row) for key in ORDER for row in groups[key]]


def _polar(radius: float, angle: float) -> str:
    return f"{radius * math.sin(angle):.1f} {-radius * math.cos(angle):.1f}"


def _spoke(group: str, row: dict, angle: float) -> str:
    if group in ("missed", "unwatched"):
        x, y = _polar(RING, angle).split()
        radius = 3.2 if group == "missed" else 1.6
        return f'<circle cx="{x}" cy="{y}" r="{radius}"/>'
    limits = bounds(row)
    if limits is None:
        return f'<path d="M{_polar(RING - 5, angle)}L{_polar(RING + 5, angle)}"/>'

    def at(hours: float) -> float:  # hours ahead is inside the ring
        return RING - max(-RING_HOURS, min(RING_HOURS, hours)) * RING_PER_HOUR

    low, high = limits
    if group == "ambiguous":
        return f'<path class="maybe" d="M{_polar(at(low) + 2, angle)}L{_polar(at(high), angle)}"/>'
    near, far = (low, high) if group == "early" else (high, low)
    marks = f'<path class="sure" d="M{_polar(RING, angle)}L{_polar(at(near), angle)}"/>'
    if abs(near) < RING_HOURS:
        marks += f'<path class="maybe" d="M{_polar(at(near), angle)}L{_polar(at(far), angle)}"/>'
    if abs(far) > RING_HOURS:
        x, y = _polar(at(far) + (-7 if group == "early" else 7), angle).split()
        marks += f'<circle class="cut" cx="{x}" cy="{y}" r="2.8"/>'
    return marks


def scope(score: dict, link) -> str:
    """The signature: one spoke for each repository that reached Trending."""
    rows = cohort(score)
    if not rows:
        return '<p class="panel muted">No repository has newly reached Trending since live detection started.</p>'
    count = len(rows)
    step = 2 * math.pi / (count + 4)
    spokes, spans = [], defaultdict(list)
    for index, (group, row) in enumerate(rows):
        angle = step * (index + 2.5)
        spans[group].append(angle)
        if group in ("missed", "unwatched"):
            says = "Watched, but the radar never flagged it" if group == "missed" else "Not on the watchlist in time"
            when = f"First seen on Trending in the run of {short(row.get('ts'))} UTC."
        else:
            says, when = verdict(row), evidence(row)
        href = link(row)
        spokes.append(f'<g class="sp {group}" data-a="{angle:.4f}" data-n="{text(row.get("name"))}" data-v="{text(says)}" '
                      f'data-t="{text(when)}" data-h="{text(href or "")}">{_spoke(group, row, angle)}</g>')
    rings = "".join(f'<circle class="ring" r="{RING + sign * hours * RING_PER_HOUR:.1f}"/>'
                    for hours in (24, 48) for sign in (-1, 1))
    ticks = "".join(f'<text class="rl" y="{-(RING + sign * hours * RING_PER_HOUR) + 4:.1f}">{hours}h</text>'
                    for hours in (24, 48) for sign in (-1, 1))
    labels = []
    for group, angles in spans.items():
        middle = (angles[0] + angles[-1]) / 2
        radius = {"late": 116, "missed": 118, "unwatched": 116}.get(group, 226)
        x, y = _polar(radius, middle).split()
        labels.append(f'<text class="gl" x="{x}" y="{y}"><tspan class="gn" x="{x}">{len(angles)}</tspan>'
                      f'<tspan x="{x}" dy="18">{GROUP_LABELS[group]}</tspan></text>')
    ahead = len(spans["early"])
    title = (f"Of {count} repositories that newly reached Trending, the radar was ahead on {ahead}, unclear on "
             f"{len(spans['ambiguous'])}, behind on {len(spans['late'])}, missed {len(spans['missed'])} it watched, "
             f"and {len(spans['unwatched'])} were not watched.")
    return (f'<svg id="scope" viewBox="-290 -290 580 580" role="img" aria-label="{text(title)}">'
            f'{rings}<circle class="zero" r="{RING}"/>{"".join(spokes)}{ticks}'
            f'<text class="rl" y="{-RING + 4}">0</text>{"".join(labels)}'
            f'<line id="arm" x1="0" y1="0" x2="0" y2="0"/><text class="cn" y="6">{ahead}</text>'
            f'<text class="cs" y="30">of {count}</text></svg>')


# --- The breakout map: the detector's rule, drawn with every alert ---------------------------------

def _symlog(value: float) -> float:
    return math.copysign(math.log10(1 + abs(value) / 4), value)


def map_points(alerts: list[dict]) -> list[dict]:
    return [row for row in alerts if row.get("gain_24h") and row["gain_24h"] > 0 and row.get("baseline") is not None]


def map_scale(points: list[dict], width: int, height: int, left: int, bottom: int):
    top, right = 30, 14
    low_x = min(-10, *(row["baseline"] for row in points))
    high_x = max(100, *(row["baseline"] for row in points))
    low_y, high_y = 20.0, max(1000, *(row["gain_24h"] for row in points)) * 1.15
    x0, x1 = _symlog(low_x * 1.1), _symlog(high_x * 1.1)
    y0, y1 = math.log10(low_y), math.log10(high_y)

    def place(baseline: float, gain: float) -> tuple[float, float]:
        return (left + (_symlog(baseline) - x0) / (x1 - x0) * (width - left - right),
                height - bottom - (math.log10(max(gain, low_y)) - y0) / (y1 - y0) * (height - top - bottom))
    return place, (low_x, high_x, low_y, high_y)


MAP_SIZES = {"wide": (1120, 520, 66, 46), "phone": (400, 430, 46, 40)}


def breakout_map(alerts: list[dict], variant: str) -> str:
    points = map_points(alerts)
    if len(points) < 2:
        return ""
    width, height, left, bottom = MAP_SIZES[variant]
    place, (low_x, high_x, low_y, high_y) = map_scale(points, width, height, left, bottom)
    phone = variant == "phone"
    x_ticks = [-300, -30, 0, 10, 100, 1000] if phone else [-1000, -300, -100, -30, -10, 0, 10, 30, 100, 300, 1000]
    y_ticks = [25, 100, 1000, 10000] if phone else [25, 50, 100, 250, 500, 1000, 2500, 5000, 10000]
    grid = []
    base_y, zero_x = height - bottom, place(0, low_y)[0]
    for tick in x_ticks:
        if low_x * 1.1 <= tick <= high_x * 1.1:
            x = place(tick, low_y)[0]
            grid.append(f'<path class="{"zero" if tick == 0 else "grid"}" d="M{x:.1f} 30V{base_y}"/>'
                        f'<text class="tick mid" x="{x:.1f}" y="{base_y + 18}">{str(tick).replace("-", "−")}</text>')
    for tick in y_ticks:
        if low_y <= tick <= high_y:
            y = place(0, tick)[1]
            grid.append(f'<path class="grid" d="M{left} {y:.1f}H{width - 14}"/>'
                        f'<text class="tick end" x="{left - 8}" y="{y + 4:.1f}">{tick:,}</text>')
    threshold = lambda pace: config.ACCELERATION_THRESHOLD * (max(pace, 0) + config.BASELINE_K)
    rule = []
    for index in range(61):  # the rule bends on these axes, so sample it
        pace = high_x * 1.1 * (index / 60) ** 3
        rule.append("%.1f %.1f" % place(pace, threshold(pace)))
    start = place(0, threshold(0))
    path = f'M{left} {start[1]:.1f}L{"L".join(rule)}'
    days = defaultdict(lambda: defaultdict(list))
    for row in points:
        x, y = place(row["baseline"], row["gain_24h"])
        kind = row["classification"] if row["classification"] in ("early", "ambiguous", "late") else "none"
        days[row["issued_at"][:10]][kind].append(f"M{x:.1f} {y:.1f}h0")
    newest = max(days)
    dots = "".join(
        f'<g class="day{" now" if day == newest else ""}" data-d="{day}">'
        + "".join(f'<path class="d {kind}" d="{"".join(marks)}"/>' for kind, marks in sorted(kinds.items(), key=lambda item: item[0] != "none"))
        + "</g>" for day, kinds in sorted(days.items()))
    note = ""
    group = [row for row in points if row.get("burst")]
    if group:
        cx, cy = place(median(row["baseline"] for row in group), median(row["gain_24h"] for row in group))
        radius = 20 if phone else 32
        day = parse(group[0]["issued_at"])
        tx, ty = (cx - (110 if phone else 300), cy - (90 if phone else 120))
        note = (f'<g class="note" data-d="{group[0]["issued_at"][:10]}"><circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius}"/>'
                f'<path d="M{cx - radius * .7:.1f} {cy - radius * .72:.1f}L{tx + 40:.1f} {ty + 24:.1f}"/>'
                f'<text x="{tx:.1f}" y="{ty:.1f}">{len(group)} look-alikes<tspan x="{tx:.1f}" dy="17">in one run, {day.day} {day:%b}</tspan></text></g>')
    label = (f"{len(points):,} alerts by usual stars per day and stars gained in 24 hours. "
             "All sit on or above the detector's threshold line.")
    losing = "" if phone else f'<text class="zone" x="{left + 10}" y="48">was losing stars before the alert</text>'
    return (f'<svg class="map {variant}" viewBox="0 0 {width} {height}" data-left="{left}" data-bottom="{bottom}" role="img" aria-label="{text(label)}">'
            f'<rect class="neg" x="{left}" y="30" width="{zero_x - left:.1f}" height="{base_y - 30}"/>{"".join(grid)}{losing}'
            f'<path class="rule" d="{path}"/><text class="rulelab" x="{left + 8}" y="{start[1] + 16:.1f}">the radar’s rule</text>'
            f'<text class="zone end" x="{width - 20}" y="{base_y - 10}">{"not flagged" if phone else "below the line: not flagged"}</text>'
            f'{dots}{note}<circle class="pick" r="{8 if not phone else 7}" cx="-20" cy="-20"/>'
            f'<text class="axis end" x="{width - 14}" y="{height - 6}">usual stars a day →</text><text class="axis" x="0" y="14">↑ stars gained per 24 h, estimated</text></svg>')


def map_data(alerts: list[dict]) -> dict:
    """Positions and labels for the pointer readout, loaded only when someone uses the map."""
    points = map_points(alerts)
    if len(points) < 2:
        return {"points": []}
    places = {name: map_scale(points, *size)[0] for name, size in MAP_SIZES.items()}
    output = []
    for row in points:
        spots = [round(value, 1) for name in ("wide", "phone") for value in places[name](row["baseline"], row["gain_24h"])]
        output.append([row.get("name"), round(row["gain_24h"]), round(row["baseline"], 1), row.get("stars"),
                       row["issued_at"][:10], row["classification"], bool(row.get("burst")), *spots])
    return {"points": output}


# --- Star history ----------------------------------------------------------------------------------

def series(row: dict) -> list[tuple[datetime, int]]:
    return sorted((parse(stamp), stars) for stamp, stars in row.get("series", []) if parse(stamp))


def _percent(points, start, finish, low, high, pad=6.0) -> list[tuple[float, float]]:
    duration = max((finish - start).total_seconds(), 1)
    return [((when - start).total_seconds() / duration * 100,
             100 - pad - (stars - low) / max(high - low, 1) * (100 - 2 * pad)) for when, stars in points]


def _line(coords) -> str:
    return "M" + "L".join(f"{x:.2f} {y:.2f}" for x, y in coords)


def _window(row: dict, points: list) -> int:
    """Index of the observation the measured gain starts from."""
    hours = row.get("window_hours")
    if not hours:
        return len(points) - 1
    begin = points[-1][0].timestamp() - hours * 3600
    return min(range(len(points)), key=lambda index: abs(points[index][0].timestamp() - begin))


def strip(row: dict, start: datetime, finish: datetime) -> str:
    """A compact star history. All strips share dates; each prints its own low and high."""
    points = series(row)
    if len(points) < 2:
        return '<p class="soft">Waiting for more star observations.</p>'
    low, high = min(stars for _, stars in points), max(stars for _, stars in points)
    coords = _percent(points, start, finish, low, high)
    split = _window(row, points)
    recent = coords[split:]
    area = f'<path class="ar" d="{_line(recent)}V100H{recent[0][0]:.2f}Z"/>' if len(recent) > 1 else ""
    flag = parse(row.get("first_flagged_at"))
    mark = ""
    if flag and start <= flag <= finish:
        x = (flag - start).total_seconds() / max((finish - start).total_seconds(), 1) * 100
        mark = f'<path class="fl" d="M{x:.2f} 0V100"/>'
    label = (f"Stars from {points[0][1]:,} on {points[0][0].day} {points[0][0]:%b} to {points[-1][1]:,} on {points[-1][0].day} {points[-1][0]:%b}. "
             f"Lowest {low:,}, highest {high:,}.")
    return (f'<div class="strip" role="img" aria-label="{text(label)}"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">'
            f'{area}<path class="old" d="{_line(coords[:split + 1])}"/>'
            f'{f"""<path class="new" d="{_line(recent)}"/>""" if len(recent) > 1 else ""}{mark}</svg>'
            f'<span class="hi">{high:,}</span><span class="lo">{low:,}</span></div>')


def history(row: dict) -> str:
    """The large chart on a repository page: real stars against the usual pace."""
    points = series(row)
    if len(points) < 2 or points[0][0] == points[-1][0]:
        return '<p class="soft">Waiting for more star observations.</p>'
    start, last = points[0][0], points[-1][0]
    finish = max(last, parse(row.get("first_flagged_at")) or last)
    split = _window(row, points)
    begin, base_stars = points[split]
    expected = base_stars + (row.get("baseline") or 0) * (last - begin).total_seconds() / 86400
    values = [stars for _, stars in points] + [expected]
    low, high = min(values), max(values)
    coords = _percent(points, start, finish, low, high)
    usual = _percent([points[split], (last, expected)], start, finish, low, high)
    gap = f'<path class="gap" d="{_line(coords[split:])}L{usual[1][0]:.2f} {usual[1][1]:.2f}L{usual[0][0]:.2f} {usual[0][1]:.2f}Z"/>'
    ticks = []
    for part in range(5):
        value = low + (high - low) * part / 4
        y = 94 - part / 4 * 88
        ticks.append(f'<span class="yt" style="top:{y:.1f}%">{value:,.0f}</span>')
    lines = "".join(f'<path class="grid" d="M0 {94 - part * 22}H100"/>' for part in range(5))
    dates = []
    for part in range(5):
        when = start + (finish - start) * part / 4
        dates.append(f'<span style="left:{part * 25}%">{when.day} {when:%b}</span>')
    events = []
    for key, title, kind in (("first_flagged_at", "Radar alert", "radar"), ("trending_first_seen", "Seen on Trending", "trend")):
        instant = parse(row.get(key))
        if instant and start <= instant <= finish:
            x = (instant - start).total_seconds() / (finish - start).total_seconds() * 100
            side = " flip" if x > 45 else ""
            events.append(f'<div class="ev {kind}{side}" style="left:{x:.2f}%"><span>{title} · {instant.day} {instant:%b %H:%M}</span></div>')
    data = ";".join(f"{x:.2f},{y:.2f},{stars},{when.day} {when:%b %H:%M}" for (x, y), (when, stars) in zip(coords, points))
    label = f"Stars from {points[0][1]:,} to {points[-1][1]:,}. Observed range {min(values[:-1]):,} to {max(values[:-1]):,}."
    return (f'<div class="big" role="img" aria-label="{text(label)}"><div class="ys" aria-hidden="true">{"".join(ticks)}</div>'
            f'<div class="plot" data-p="{text(data)}"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">{lines}{gap}'
            f'<path class="usual" d="{_line(usual)}"/><path class="old" d="{_line(coords[:split + 1])}"/><path class="new" d="{_line(coords[split:])}"/></svg>'
            f'{"".join(events)}</div><div class="xs" aria-hidden="true">{"".join(dates)}</div></div>'
            '<div class="key"><span><i class="k new"></i>Measured window</span><span><i class="k old"></i>Earlier stars</span>'
            '<span><i class="k usual"></i>At its usual pace</span></div>')


# --- Lead times and the alert field ----------------------------------------------------------------

def intervals(alerts: list[dict], link) -> str:
    """One bar for each timed alert, from the last poll without the repo to the first with it."""
    blocks = []
    for kind, title in (("early", "Radar was ahead"), ("ambiguous", "Too close to call"), ("late", "Radar was behind")):
        rows = sorted((row for row in alerts if row["classification"] == kind and bounds(row)),
                      key=lambda row: min(map(abs, bounds(row))))
        if not rows:
            continue
        items = []
        for row in rows:
            low, high = bounds(row)
            left = (max(-SPAN_HOURS, min(SPAN_HOURS, low)) + SPAN_HOURS) / (2 * SPAN_HOURS) * 100
            right = (max(-SPAN_HOURS, min(SPAN_HOURS, high)) + SPAN_HOURS) / (2 * SPAN_HOURS) * 100
            cut = " cutr" if high > SPAN_HOURS else " cutl" if low < -SPAN_HOURS else ""
            if right - left < 1:
                left, right = (99, 100) if low > 0 else (0, 1)
            says = {"early": f"{low:.1f}–{high:.1f} h", "late": f"{-high:.1f}–{-low:.1f} h",
                    "ambiguous": f"−{-low * 60:.0f} min to +{high:.1f} h"}[kind]
            rebound = ' <span class="tag">was losing stars</span>' if (row.get("baseline") or 0) < -1 else ""
            items.append(f'<li title="{text(evidence(row))}"><span class="nm">{link(row)}{rebound}</span><span class="tr"><i class="{kind}{cut}" '
                         f'style="left:{left:.1f}%;width:{right - left:.1f}%"></i></span><span class="rg">{says}</span></li>')
        blocks.append(f'<h3>{title} <span class="muted">{len(rows)}</span></h3><ol class="iv">{"".join(items)}</ol>')
    if not blocks:
        return '<p class="soft">Lead times appear here when an alerted repository reaches Trending.</p>'
    axis = ('<div class="ax" aria-hidden="true"><span></span><span class="tr"><b style="left:0">48 h behind</b>'
            '<b style="left:50%">our alert</b><b style="left:100%">48 h ahead</b></span><span></span></div>')
    return f'<div class="race">{axis}{"".join(blocks)}</div>'


def field(alerts: list[dict], day_link) -> str:
    """Every alert as one mark, one row per day."""
    days = defaultdict(list)
    for row in alerts:
        days[row["issued_at"][:10]].append(row)
    rows, stamps = [], sorted(days)
    first = datetime.strptime(stamps[0], "%Y-%m-%d")
    for offset in range((datetime.strptime(stamps[-1], "%Y-%m-%d") - first).days):
        days[f"{first + timedelta(days=offset):%Y-%m-%d}"]  # a day without alerts keeps its row
    rank = {"early": 0, "ambiguous": 1, "late": 2, "unclassifiable": 3}
    for day, items in sorted(days.items(), reverse=True):
        items.sort(key=lambda row: (rank.get(row["classification"], 4), bool(row.get("burst"))))
        marks = []
        for row in items:
            kind = row["classification"] if row["classification"] != "pending" else ("burst" if row.get("burst") else "none")
            marks.append(f'<i class="{kind}"></i>')
        rows.append(f'<li>{day_link(day, bool(items))}<span class="ct">{len(items):,}</span><span class="ce" aria-hidden="true">{"".join(marks)}</span></li>')
    return f'<ol class="fd">{"".join(rows)}</ol>'
