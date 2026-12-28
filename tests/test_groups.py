"""Coordinated groups, exercised with a wave the radar recorded on 24 December 2026.

Star counts, forks, dates and languages are as observed. Names and ids are withheld in
the fixture, because the accounts behind them may belong to someone else.
"""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from radar import config, detect, groups, store

CAPTURE = json.loads((Path(__file__).parent / "fixtures" / "coordinated_group.json").read_text(encoding="utf-8"))
REGISTRY = {row["id"]: row for row in CAPTURE["registry"]}
GROUP, REAL = set(CAPTURE["group"]), set(CAPTURE["real_alerts"])
LAST = {row["id"]: (row["stars"], row["forks"]) for row in CAPTURE["snapshots"][-1]["rows"]}


class FindTests(unittest.TestCase):
    def test_the_recorded_group_is_found_and_nothing_else(self):
        self.assertEqual(set(groups.find(LAST, REGISTRY)), GROUP)

    def test_a_group_below_the_size_limit_is_left_alone(self):
        few = {repo_id: LAST[repo_id] for repo_id in CAPTURE["group"][:config.GROUP_MIN_REPOS - 1]}
        self.assertEqual(groups.find(few, REGISTRY), {})

    def test_forks_low_counts_and_spread_out_stars_each_break_the_group(self):
        ids = CAPTURE["group"]
        for name, values in {"forked": [(323, 4)] * len(ids), "small": [(config.GROUP_MIN_STARS - 1, 0)] * len(ids),
                             "spread": [(50 + 40 * place, 0) for place in range(len(ids))]}.items():
            with self.subTest(name):
                self.assertEqual(groups.find(dict(zip(ids, values)), REGISTRY), {})

    def test_a_group_split_over_two_languages_or_two_days_is_left_alone(self):
        ids = CAPTURE["group"][:config.GROUP_MIN_REPOS]
        same = {repo_id: (323, 0) for repo_id in ids}
        base = {repo_id: {"created_at": "2026-12-14T00:10:00Z", "language": "Rust"} for repo_id in ids}
        self.assertEqual(set(groups.find(same, base)), set(ids))
        for field, value in (("language", "Go"), ("created_at", "2026-12-15T00:10:00Z")):
            with self.subTest(field):
                split = base | {ids[0]: base[ids[0]] | {field: value}}
                self.assertEqual(groups.find(same, split), {})


class PipelineTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        store.append_jsonl(self.data / store.REGISTRY, CAPTURE["registry"])
        for capture in CAPTURE["snapshots"]:
            moment = store.snapshot_time(Path(capture["path"]))
            store.write_snapshot(self.data, moment, capture["rows"])
            detect.run(self.data, clock=lambda: moment)

    def latest(self):
        return {row["id"] for row in json.loads((self.data / "detect" / "latest.json").read_text(encoding="utf-8"))["repos"]}

    def test_alerts_are_recorded_but_the_group_never_becomes_a_candidate(self):
        flagged = {row["id"] for row in store.read_jsonl(self.data / "detect" / "flags.jsonl")}
        self.assertTrue(GROUP <= flagged)
        self.assertTrue(REAL <= flagged)
        self.assertFalse(GROUP & self.latest())
        self.assertTrue(REAL <= self.latest())
        found = [row["id"] for row in store.read_jsonl(self.data / groups.GROUPS)]
        self.assertEqual(sorted(found), sorted(GROUP))  # one line each, over several runs

    def test_a_group_does_not_crowd_real_candidates_out_of_the_limited_list(self):
        (self.data / "detect" / "latest.json").unlink()
        (self.data / "detect" / "state.json").unlink()
        with mock.patch.object(config, "CANDIDATE_LIMIT", len(REAL)):
            detect.run(self.data)
        self.assertEqual(len(self.latest()), len(REAL))
        self.assertFalse(GROUP & self.latest())

    def test_a_grouped_repo_seen_on_trending_is_still_a_candidate(self):
        seen = CAPTURE["group"][0]
        store.append_jsonl(store.trending_path(self.data, datetime(2026, 12, 24, tzinfo=timezone.utc)),
                           [{"ts": "2026-12-24T17:18:15Z", "rank": 1, "name": REGISTRY[seen]["name"], "id": seen}])
        (self.data / "detect" / "state.json").unlink()
        detect.run(self.data)
        self.assertEqual(GROUP & self.latest(), {seen})

    def test_a_grouped_repo_that_people_start_forking_becomes_a_candidate_again(self):
        used = CAPTURE["group"][0]
        rows = [dict(row, forks=30) if row["id"] == used else row for row in CAPTURE["snapshots"][-1]["rows"]]
        store.write_snapshot(self.data, store.snapshot_time(Path(CAPTURE["snapshots"][-1]["path"])), rows)
        (self.data / "detect" / "state.json").unlink()
        detect.run(self.data)
        self.assertIn(used, groups.load(self.data))
        self.assertEqual(GROUP & self.latest(), {used})


if __name__ == "__main__":
    unittest.main()
