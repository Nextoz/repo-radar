"""Capture real README excerpts for the judge tests through radar.judge.fetch_readme.

Run from the repository root with GITHUB_TOKEN set:
    PYTHONPATH=. python scripts/capture_judge_inputs.py
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from radar.judge import fetch_readme

NAMES = ["basetenlabs/deepseek-ultrafast", "affifuddin-hazam/ghost-infer", "egoist/asuka"]

captured = {}
for name in NAMES:
    text = fetch_readme(name, os.environ.get("GITHUB_TOKEN"))
    if text is None:
        raise SystemExit(f"could not fetch the README of {name}")
    captured[name] = text
target = Path("tests/fixtures/judge/readmes.json")
target.write_text(json.dumps({
    "source": "GitHub REST readme endpoint via radar.judge.fetch_readme, "
              + datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
    "readmes": captured,
}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
print({name: len(text) for name, text in captured.items()})
