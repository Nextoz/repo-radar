"""Exercise the site with collector captures and explicit time-boundary cases."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from radar import site, store
from tests.test_collect import FakeGitHub, SEARCH_DAY, run


class SiteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        work = Path(temporary.name)
        self.data, self.inputs, self.html = (work / name for name in ("data", "input", "site"))

    def test_empty_site_has_working_relative_navigation(self):
        site.build_data(self.data, self.inputs)
        site.render_site(self.inputs, self.html)
        home = (self.html / "index.html").read_text(encoding="utf-8")
        self.assertIn("Waiting for at least 24 hours", home)
        self.assertIn('href="scoreboard.html"', home)
        self.assertIn("Waiting for first snapshot", home)
        self.assertTrue((self.html / "radar.css").is_file())
        score = (self.html / "scoreboard.html").read_text(encoding="utf-8")
        self.assertIn("No early alerts", score)
        self.assertIn("No historical replay has been saved", score)

    def test_card_renders_real_repo_metadata_with_untrusted_description_escaped(self):
        when = datetime.fromisoformat(SEARCH_DAY).replace(tzinfo=timezone.utc) + timedelta(days=1)
        report = run(self.data, when, FakeGitHub())
        row = next(store.read_jsonl(self.data / report.snapshot_file))
        node_id = row["id"]
        metadata = store.load_registry(self.data)[node_id]
        # Use a real capture for identity, metadata and observations. Supply the
        # view-model fields whose renderer behavior this regression exercises.
        model = {
            "history_hours": 24, "repos": [row | {
                "breakout": True, "description": 'A <script>alert("🚀")</script> sample',
                "gain_24h": 12, "acceleration": 6.1, "stage": "rising",
                "series": [[store.iso(when), row["stars"]]],
            }],
        }
        output = self.data / "detect" / "latest.json"
        output.parent.mkdir()
        output.write_text(json.dumps(model), encoding="utf-8")
        site.build_data(self.data, self.inputs)
        site.render_site(self.inputs, self.html)
        home = (self.html / "index.html").read_text(encoding="utf-8")
        self.assertIn(metadata["name"], home)
        self.assertIn("&lt;script&gt;", home)
        self.assertNotIn("<script>", home)
        page = next((self.html / "repos").glob("*.html")).read_text(encoding="utf-8")
        self.assertIn(f'href="https://github.com/{metadata["name"]}"', page)
        self.assertIn('href="../index.html"', page)

    def test_live_time_range_uses_poll_bounds_instead_of_collector_start(self):
        beginning = datetime(2026, 12, 8, 8, tzinfo=timezone.utc)
        issued = store.iso(beginning)
        previous = ("2026-12-08T10:00:00Z", "2026-12-08T10:01:00Z")
        first = ("2026-12-08T13:00:00Z", "2026-12-08T13:06:00Z")
        row = site._live_alert({"issued_at": issued}, {"ts": "2026-12-08T12:55:00Z"}, first,
                               [previous], beginning + timedelta(days=1))
        self.assertEqual(row["classification"], "early")
        self.assertEqual(row["lead_hours_min"], 2)
        self.assertEqual(row["lead_hours_max"], 5.1)
        self.assertEqual(row["outcome_14d"], "pending")

    def test_old_trending_rows_can_never_prove_live_lead_time(self):
        beginning = datetime(2026, 12, 8, 8, tzinfo=timezone.utc)
        row = site._live_alert({"issued_at": store.iso(beginning)}, {"ts": "2026-12-08T12:55:00Z"},
                               None, [], beginning + timedelta(days=1))
        self.assertEqual(row["classification"], "unclassifiable")
        self.assertNotIn("lead_hours_min", row)

    def test_a_positive_poll_cannot_prove_lead_without_a_prior_absence(self):
        beginning = datetime(2026, 12, 8, 8, tzinfo=timezone.utc)
        first = ("2026-12-08T13:00:00Z", "2026-12-08T13:06:00Z")
        row = site._live_alert({"issued_at": store.iso(beginning)}, {"ts": "2026-12-08T12:55:00Z"},
                               first, [], beginning + timedelta(days=1))
        self.assertEqual(row["classification"], "unclassifiable")
        self.assertNotIn("lead_hours_min", row)

    def test_scoreboard_counts_only_alerts_from_the_current_detector(self):
        detect = self.data / "detect"
        detect.mkdir(parents=True)
        (detect / "state.json").write_text(json.dumps(
            {"live_started_at": "2026-12-09T01:00:00Z", "detector_version": 2}), encoding="utf-8")
        flags = [{"id": "old", "name": "a/old", "issued_at": "2026-12-08T23:00:00Z", "detector_version": 1},
                 {"id": "new", "name": "a/new", "issued_at": "2026-12-09T08:00:00Z", "detector_version": 2}]
        store.append_jsonl(detect / "flags.jsonl", flags)
        score = site._scoreboard(self.data, [], {}, {}, None, datetime(2026, 12, 10, tzinfo=timezone.utc))
        self.assertEqual([row["id"] for row in score["alerts"]], ["new"])

    def test_misses_are_counted_only_from_when_the_current_detector_went_live(self):
        detect = self.data / "detect"
        detect.mkdir(parents=True)
        (detect / "state.json").write_text(json.dumps(
            {"live_started_at": "2026-12-09T01:00:00Z", "detector_version": 2}), encoding="utf-8")
        runs = [{"started_at": "2026-12-08T17:00:00Z", "established_ok": True}]
        score = site._scoreboard(self.data, runs, {}, {}, None, datetime(2026, 12, 10, tzinfo=timezone.utc))
        self.assertEqual(score["coverage_started_at"], "2026-12-09T01:00:00Z")
