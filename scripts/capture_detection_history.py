"""Regenerate the detector test fixture from the Repo Radar data branch."""

import argparse
import json
from pathlib import Path

from radar import store

# Two repos over a year old that trended (they must not flag on a lifetime baseline) and
# three young repos that the spec names as real early catches (SPEC 2.1).
OLD_IDS = {"R_kgDONHoN8A", "R_kgDOPRMXrw"}
YOUNG_IDS = {"R_kgDOVY1LuQ", "R_kgDOVcFqUA", "R_kgDOVZiX2A"}
IDS = OLD_IDS | YOUNG_IDS
START = "2026-11-13T18:17:40Z"
END = "2026-11-16T19:37:26Z"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    registry = store.load_registry(args.data)
    snapshots = []
    for path in store.list_snapshots(args.data):
        if START <= store.iso(store.snapshot_time(path)) <= END:
            snapshots.append({
                "path": path.relative_to(args.data).as_posix(),
                "rows": [row for row in store.read_jsonl(path) if row["id"] in IDS],
            })
    if len(snapshots) != 12 or not IDS <= registry.keys():
        parser.error("The checkout does not contain the expected captured history.")
    result = {
        "source": "Nextoz/repo-radar data branch, 2026-11-13 to 2026-11-16, five repositories selected by ID",
        "registry": [registry[repo_id] for repo_id in sorted(IDS)],
        "snapshots": snapshots,
    }
    output = Path(__file__).parent.parent / "tests" / "fixtures" / "detection_history.json"
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
