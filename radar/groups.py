"""Find large groups of repositories that look coordinated: same birthday, same language, same stars.

A star farm that gives every repository its own name and account passes the
same-name rule in `site`. What it cannot hide is that dozens of repositories
created on one day hold almost the same star count and hardly anyone has
forked them. The rule says "coordinated", not who did it or why.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from pathlib import Path

from . import config, store

GROUPS = Path("detect") / "groups.jsonl"


def hardly_forked(stars: int, forks: int) -> bool:
    return forks <= stars * config.GROUP_MAX_FORK_RATIO


def find(snapshot: dict[str, tuple[int, int]], registry: dict[str, dict]) -> dict[str, str]:
    """Map repo id to group label for every repository in a coordinated-looking group."""
    peers = defaultdict(list)
    for repo_id, (stars, forks) in snapshot.items():
        row = registry.get(repo_id)
        if stars >= config.GROUP_MIN_STARS and hardly_forked(stars, forks) and row and row.get("created_at"):
            peers[row["created_at"][:10], row.get("language") or "no language"].append((stars, repo_id))
    found = {}
    for (day, language), members in peers.items():
        members.sort()
        counts = [stars for stars, _ in members]
        for first, stars in enumerate(counts):
            end = bisect_right(counts, stars * (1 + config.GROUP_STAR_SPREAD))
            if end - first >= config.GROUP_MIN_REPOS:
                found.update((repo_id, f"{day} {language}") for _, repo_id in members[first:end])
    return found


def load(data_dir: Path) -> dict[str, str]:
    """Everything ever recorded as grouped, whatever happened to the repository since."""
    return {row["id"]: row.get("group", "") for row in store.read_jsonl(data_dir / GROUPS) if row.get("id")}
