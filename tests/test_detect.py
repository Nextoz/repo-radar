"""Exercise live and replay behaviour with real data-branch observations."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from radar import detect, store

CAPTURE = json.loads((Path(__file__).parent / "fixtures" / "detection_history.json").read_text(encoding="utf-8"))
SIGNAL = "2026-11-15T06:34:48Z"
ISSUED = "2026-12-08T17:20:00Z"
# Real early catches from SPEC 2.1, all under 30 days old in mid-November.
BREAKOUT_IDS = {"R_kgDOVY1LuQ", "R_kgDOVcFqUA", "R_kgDOVZiX2A"}
# Over a year old; their only baseline in the first three days is the lifetime average.
OLD_IDS = {"R_kgDONHoN8A", "R_kgDOPRMXrw"}


class DetectionTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        store.append_jsonl(self.data / store.REGISTRY, CAPTURE["registry"])

    def add_snapshots(self, start, stop):
        for capture in CAPTURE["snapshots"][start:stop]:
            stamp = store.snapshot_time(Path(capture["path"]))
            store.write_snapshot(self.data, stamp, capture["rows"])

    def flags(self, replay=False):
        folder = self.data / "detect"
        if replay:
            folder /= "replay"
        return list(store.read_jsonl(folder / "flags.jsonl"))

    def test_replay_preserves_the_observed_hold_without_inventing_issuance_time(self):
        self.add_snapshots(0, 12)
        result = detect.run(self.data, replay=True)
        self.assertEqual(result["new_flags"], 3)
        flags = self.flags(replay=True)
        self.assertEqual({row["id"] for row in flags}, BREAKOUT_IDS)
        self.assertTrue(all(row["signal_at"] == SIGNAL and row["issued_at"] is None for row in flags))
        self.assertEqual(self.flags(), [])
        self.assertEqual(detect.run(self.data, replay=True)["new_flags"], 0)
        self.assertEqual(self.flags(replay=True), flags)

    def test_incremental_live_run_records_the_hold_once_with_the_actual_clock(self):
        self.add_snapshots(0, 7)
        self.assertEqual(detect.run(self.data)["new_flags"], 0)
        self.add_snapshots(7, 8)
        clock = lambda: datetime.fromisoformat(ISSUED)
        self.assertEqual(detect.run(self.data, clock=clock)["new_flags"], 3)
        flags = self.flags()
        self.assertEqual({row["id"] for row in flags}, BREAKOUT_IDS)
        self.assertTrue(all(row["signal_at"] == SIGNAL and row["issued_at"] == ISSUED for row in flags))
        self.assertEqual(detect.run(self.data, clock=clock)["processed"], 0)
        self.assertEqual(self.flags(), flags)

    def test_a_partial_snapshot_resets_the_hold(self):
        self.add_snapshots(0, 7)
        detect.run(self.data)
        self.add_snapshots(7, 9)
        failed = CAPTURE["snapshots"][7]["path"]
        store.append_jsonl(self.data / store.RUNS, [{"snapshot_file": failed, "ok": False}])
        self.assertEqual(detect.run(self.data)["new_flags"], 0)
        self.assertEqual(self.flags(), [])

    def test_new_radar_outputs_an_empty_ranking_until_it_has_one_day_of_history(self):
        self.add_snapshots(0, 4)
        detect.run(self.data)
        latest = json.loads((self.data / "detect" / "latest.json").read_text(encoding="utf-8"))
        self.assertLess(latest["history_hours"], 24)
        self.assertEqual(latest["repos"], [])

    def test_an_older_repo_is_never_flagged_on_its_lifetime_average(self):
        # Breaks if the age limit on the lifetime baseline in detect._rank is removed:
        # both old repos then qualify in the first three days, as they did in detector v1.
        self.add_snapshots(0, 12)
        detect.run(self.data, replay=True)
        self.assertFalse(OLD_IDS & {row["id"] for row in self.flags(replay=True)})
        latest = json.loads((self.data / "detect" / "replay" / "latest.json").read_text(encoding="utf-8"))
        sources = {row["id"]: row["baseline_source"] for row in latest["repos"]}
        self.assertTrue(all(sources.get(repo_id) in (None, "72h", "7d") for repo_id in OLD_IDS))

    def test_a_new_detector_version_restarts_the_live_record(self):
        # Breaks if live_started_at is carried over from an older detector version.
        self.add_snapshots(0, 7)
        old_state = {"live_started_at": "2026-12-01T00:00:00Z", "last_snapshot": "x",
                     "active": {}, "detector_version": detect.DETECTOR_VERSION - 1}
        (self.data / "detect").mkdir(parents=True)
        (self.data / "detect" / "state.json").write_text(json.dumps(old_state), encoding="utf-8")
        detect.run(self.data, clock=lambda: datetime.fromisoformat(ISSUED))
        state = json.loads((self.data / "detect" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["detector_version"], detect.DETECTOR_VERSION)
        self.assertEqual(state["live_started_at"], ISSUED)

    def test_an_older_repo_uses_its_own_short_history_when_seven_days_are_missing(self):
        # Breaks if the short-history fallback in detect._rank is removed: the old repos
        # then have no baseline at all and drop out of the ranking.
        self.add_snapshots(0, 12)
        # The fixture spans three days, so its "72 h" window is narrowed to fit the capture.
        with mock.patch.dict(detect.WINDOWS, {72: (20, 45)}):
            detect.run(self.data, replay=True)
        latest = json.loads((self.data / "detect" / "replay" / "latest.json").read_text(encoding="utf-8"))
        sources = {row["id"]: row["baseline_source"] for row in latest["repos"]}
        self.assertEqual({sources.get(repo_id) for repo_id in OLD_IDS}, {"72h"})

    def test_flags_from_an_older_detector_do_not_block_new_alerts(self):
        # Breaks if detect.run treats flags from an older detector version as already issued.
        self.add_snapshots(0, 7)
        store.append_jsonl(self.data / "detect" / "flags.jsonl", [
            {"id": repo_id, "signal_at": SIGNAL, "issued_at": ISSUED, "detector_version": detect.DETECTOR_VERSION - 1}
            for repo_id in BREAKOUT_IDS])
        old_state = {"live_started_at": "2026-12-01T00:00:00Z", "last_snapshot": "x",
                     "active": {}, "detector_version": detect.DETECTOR_VERSION - 1}
        (self.data / "detect" / "state.json").write_text(json.dumps(old_state), encoding="utf-8")
        detect.run(self.data)
        self.add_snapshots(7, 12)
        detect.run(self.data, clock=lambda: datetime.fromisoformat(ISSUED))
        current = {row["id"] for row in self.flags() if row["detector_version"] == detect.DETECTOR_VERSION}
        self.assertEqual(current, BREAKOUT_IDS)

    def test_the_age_limit_applies_at_the_observation_not_at_the_baseline(self):
        # Breaks if the 30-day limit is checked against the older anchor snapshot:
        # the repo is just under 30 days old there but over it at the signal.
        repo_id = sorted(BREAKOUT_IDS)[0]
        signal = datetime.fromisoformat(SIGNAL)
        registry = [dict(row) for row in CAPTURE["registry"]]
        for row in registry:
            if row["id"] == repo_id:
                row["created_at"] = store.iso(signal - timedelta(days=30, hours=-1) - timedelta(hours=2))
        (self.data / store.REGISTRY).unlink()
        store.append_jsonl(self.data / store.REGISTRY, registry)
        self.add_snapshots(0, 12)
        detect.run(self.data, replay=True)
        self.assertNotIn(repo_id, {row["id"] for row in self.flags(replay=True)})
