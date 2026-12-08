"""Exercise live and replay behaviour with real data-branch observations."""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from radar import detect, store

CAPTURE = json.loads((Path(__file__).parent / "fixtures" / "detection_history.json").read_text(encoding="utf-8"))
SIGNAL = "2026-11-15T06:34:48Z"
ISSUED = "2026-12-08T17:20:00Z"
BREAKOUT_IDS = {row["id"] for row in CAPTURE["registry"]}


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
        self.assertEqual(result["new_flags"], 2)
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
        self.assertEqual(detect.run(self.data, clock=clock)["new_flags"], 2)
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
