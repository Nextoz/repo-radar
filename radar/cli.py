"""Command line: `python -m radar <command>`."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import collect as collector
from . import config, detect, store


def cmd_collect(args: argparse.Namespace) -> int:
    report = collector.collect(
        Path(args.data),
        skip_if_newer_hours=None if args.force else config.SKIP_IF_NEWER_HOURS,
        discover_established=True,
    )
    return 0 if report.ok else 1


def cmd_detect(args: argparse.Namespace) -> int:
    try:
        result = detect.run(args.data, replay=args.replay)
    except (OSError, EOFError, ValueError) as error:
        print(f"detect: {error}", file=sys.stderr)
        return 1
    print(f"{'replay' if args.replay else 'detect'}: {result['processed']} snapshots, {result['new_flags']} new flags")
    return 0


def cmd_judge(args: argparse.Namespace) -> int:
    from . import judge

    try:
        summary = judge.run(args.data, args.profile, run_id=args.run_id)
    except (OSError, ValueError) as error:
        print(f"judge: {error}", file=sys.stderr)
        return 1
    # A missing key or a spent budget is a normal stop; an API that rejects every call is not.
    return 1 if summary["stopped"] in ("api_failure", "no_allowance", "grant_used") else 0


def cmd_judge_allowance(args: argparse.Namespace) -> int:
    from .ai import budget

    try:
        amount = budget.grant(args.data, args.run_id, datetime.now(timezone.utc))
    except (OSError, ValueError) as error:
        print(f"judge-allowance: {error}", file=sys.stderr)
        return 1
    print(f"judge-allowance: ${amount:.4f} granted to run {args.run_id}")
    return 0


def cmd_site_data(args: argparse.Namespace) -> int:
    from .site import build_data

    build_data(args.data, args.out, args.profile)
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    from .site import render_site

    render_site(args.site_data, args.out)
    return 0


def cmd_xray(args: argparse.Namespace) -> int:
    from .xray import build_graph

    try:
        graph = build_graph(args.repo, args.commit, args.source)
        owner, repo = args.repo.lower().split("/")
        target = args.data / "xray" / f"{owner}__{repo}" / args.commit[:12] / "graph.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        output = json.dumps(graph, ensure_ascii=False, indent=2) + "\n"
        if target.exists() and target.read_text(encoding="utf-8") != output:
            raise ValueError(f"X-ray already exists with different content: {target}")
        if not target.exists():
            target.write_text(output, encoding="utf-8", newline="\n")
    except (OSError, ValueError) as error:
        print(f"xray: {error}", file=sys.stderr)
        return 1
    print(f"xray: {len(graph['files'])} files, {len(graph['edges'])} resolved edges")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Health check: judge the pipeline by the age of its newest data file."""
    data_dir = Path(args.data)
    snapshots = store.list_snapshots(data_dir)
    if not snapshots:
        print("status: no snapshots yet")
        return 1
    newest = snapshots[-1]
    age_hours = (datetime.now(timezone.utc) - store.snapshot_time(newest)).total_seconds() / 3600
    try:
        rows = sum(1 for _ in store.read_jsonl(newest))
    except (OSError, EOFError) as error:
        print(f"status: UNREADABLE newest snapshot ({type(error).__name__})")
        return 1
    runs = list(store.read_jsonl(data_dir / store.RUNS))
    failed = sum(1 for run in runs if not run.get("ok"))
    print(f"snapshots: {len(snapshots)}  newest: {newest.relative_to(data_dir).as_posix()}")
    print(f"newest age: {age_hours:.1f} h  rows: {rows}")
    print(f"watched repos: {len(store.load_registry(data_dir))}  gone: {len(store.load_gone(data_dir))}")
    print(f"runs: {len(runs)}  failed: {failed}")
    last_run_ok = bool(runs) and bool(runs[-1].get("ok"))
    fresh = 0 <= age_hours <= args.max_age_hours  # a snapshot from the future is a clock fault
    if not fresh:
        print(f"status: STALE (age {age_hours:.1f} h, limit {args.max_age_hours} h)")
    elif rows == 0:
        print("status: EMPTY newest snapshot")
    elif not last_run_ok:
        print("status: LAST RUN FAILED (see runs.jsonl)")
    else:
        print("status: healthy")
        return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    # Windows consoles default to a legacy codepage; repo descriptions are UTF-8.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="radar", description="Repo Radar pipeline")
    commands = parser.add_subparsers(dest="command", required=True)

    collect = commands.add_parser("collect", help="discover repos and snapshot star counts")
    collect.add_argument("--data", required=True, help="checkout of the data branch")
    collect.add_argument("--force", action="store_true", help="collect even if the latest snapshot is fresh")
    collect.set_defaults(run=cmd_collect)

    detector = commands.add_parser("detect", help="rank growth and record live alerts")
    detector.add_argument("--data", type=Path, required=True)
    detector.add_argument("--replay", action="store_true", help="replay archived observations separately")
    detector.set_defaults(run=cmd_detect)

    judging = commands.add_parser("judge", help="ask the model what each candidate is and how it fits")
    judging.add_argument("--data", type=Path, required=True)
    judging.add_argument("--profile", type=Path)
    judging.add_argument("--run", dest="run_id", help="Actions run whose granted allowance limits spending")
    judging.set_defaults(run=cmd_judge)

    allowance = commands.add_parser("judge-allowance", help="grant one judge run part of today's AI budget")
    allowance.add_argument("--data", type=Path, required=True)
    allowance.add_argument("--run", dest="run_id", required=True)
    allowance.set_defaults(run=cmd_judge_allowance)

    build = commands.add_parser("build-data", help="prepare the public dashboard data")
    build.add_argument("--data", type=Path, required=True)
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--profile", type=Path)
    build.set_defaults(run=cmd_site_data)

    render = commands.add_parser("render", help="render the static dashboard")
    render.add_argument("--site-data", type=Path, required=True)
    render.add_argument("--out", type=Path, required=True)
    render.set_defaults(run=cmd_render)

    xray = commands.add_parser("xray", help="map Python imports in a pinned local source export")
    xray.add_argument("--repo", required=True, help="GitHub owner/repository")
    xray.add_argument("--commit", required=True, help="commit of the local export")
    xray.add_argument("--source", type=Path, required=True)
    xray.add_argument("--data", type=Path, required=True)
    xray.set_defaults(run=cmd_xray)

    status = commands.add_parser("status", help="check that data is fresh")
    status.add_argument("--data", required=True)
    status.add_argument("--max-age-hours", type=float, default=config.STALE_WARN_HOURS)
    status.set_defaults(run=cmd_status)

    args = parser.parse_args(argv)
    return args.run(args)
