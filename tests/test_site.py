"""Exercise the site with collector captures and explicit time-boundary cases."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from radar import charts, config, site, store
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

    def test_large_alert_group_is_labelled_counted_and_never_linked(self):
        group = [{"issued_at": "2026-12-24T17:27:52Z", "id": f"n{index}", "name": f"owner{index}/tool",
                  "stars": 320 + index % 9, "gain_24h": 110 + index % 7, "baseline": 7, "classification": "pending"}
                 for index in range(config.BURST_MIN_ALERTS)]
        other = group[0] | {"id": "other", "name": "real/project", "stars": 5000, "gain_24h": 400, "classification": "late"}
        unknown = other | {"id": "unknown", "name": "free/download", "classification": "pending"}
        alerts = [*group, other, unknown]
        site._mark_bursts(alerts)
        self.assertEqual(sum(bool(row.get("burst")) for row in alerts), config.BURST_MIN_ALERTS)
        self.assertNotIn("burst", other)
        page = site._alert_day("2026-12-24", alerts, {}, ["2026-12-24"])
        self.assertIn(f"{len(alerts)} alerts were logged", page)
        self.assertIn("owner3/tool", page)
        self.assertNotIn("github.com/owner3/tool", page)
        self.assertIn("github.com/real/project", page)
        self.assertIn("free/download", page)
        self.assertNotIn("github.com/free/download", page)

    def test_a_group_below_the_limit_is_not_labelled(self):
        alerts = [{"issued_at": "2026-12-24T17:27:52Z", "stars": 320, "gain_24h": 110}
                  for _ in range(config.BURST_MIN_ALERTS - 1)]
        site._mark_bursts(alerts)
        self.assertFalse(any(row.get("burst") for row in alerts))

    def test_repositories_created_together_with_equal_stars_lose_their_links(self):
        rows = [{"id": str(index), "name": f"copy{index}/tool", "created_at": f"2026-12-26T20:2{index}:00Z", "stars": 205 + index}
                for index in range(config.TWIN_MIN_REPOS)]
        other = {"id": "x", "name": "real/project", "created_at": "2026-12-26T20:21:00Z", "stars": 900}
        site._mark_twins([*rows, other])
        self.assertTrue(all(row.get("twin") for row in rows))
        self.assertNotIn("twin", other)
        self.assertEqual(site._repo_link(rows[0]), "copy0/tool")
        self.assertIn("github.com/real/project", site._repo_link(other))
        site._mark_twins(pair := [dict(row, twin=False) for row in rows[:2]])
        self.assertFalse(any(row["twin"] for row in pair))

    def test_fourteen_day_result_names_the_alerts_it_covers(self):
        old = {"issued_at": "2026-12-09T10:00:00Z", "outcome_14d": "not_observed", "classification": "pending"}
        new = {"issued_at": "2026-12-25T10:00:00Z", "outcome_14d": "pending", "classification": "early"}
        words = site._mature([old, new, new | {"classification": "late"}])
        self.assertIn("alerts from 9 Dec reached Trending", words)
        self.assertIn("The 2 newer alerts are not judged yet, but 1 of them", words)

    def test_chart_reaches_an_alert_logged_after_the_last_reading(self):
        row = {"series": [["2026-12-27T17:00:00Z", 100], ["2026-12-28T17:44:00Z", 400]], "window_hours": 24,
               "baseline": 5, "first_flagged_at": "2026-12-28T17:55:00Z"}
        self.assertIn("Radar alert", charts.history(row))

    def test_usual_pace_is_worded_without_a_multiple(self):
        for pace, words in ((-51, "was losing 51 a day"), (0, "was flat before"), (77.4, "usually 77 a day"),
                            (None, "usual pace not known yet")):
            self.assertEqual(site._usual({"baseline": pace}), words)

    def test_gain_is_shown_for_the_hours_actually_measured(self):
        self.assertEqual(site._measured({"gain_24h": 240, "window_hours": 12}), ("+120", "stars in 12 h"))
        self.assertEqual(site._measured({"gain_24h": None})[0], "—")

    def test_cohort_puts_each_new_trending_repository_in_one_group(self):
        alert = {"issued_at": "2026-12-20T00:00:00Z", "last_absent_at": "2026-12-20T06:00:00Z",
                 "trending_finished_at": "2026-12-20T12:00:00Z", "lead_hours_min": 6, "lead_hours_max": 12,
                 "classification": "early", "in_cohort": True, "name": "a/ahead"}
        score = {"alerts": [alert, alert | {"in_cohort": False, "name": "b/old"}],
                 "misses": [{"name": "c/missed", "watched_before": True, "ts": None},
                            {"name": "d/late-join", "watched_before": False, "ts": None}]}
        self.assertEqual([(group, row["name"]) for group, row in charts.cohort(score)],
                         [("early", "a/ahead"), ("missed", "c/missed"), ("unwatched", "d/late-join")])
        self.assertEqual(charts.scope(score, lambda row: None).count("<g class=\"sp "), 3)

    def test_owner_branding_accepts_only_https_links_and_is_escaped(self):
        profile = self.inputs.parent / "profile"
        profile.mkdir()
        (profile / "site.json").write_text(json.dumps({
            "brand": "<b>me</b>", "home_url": "javascript:alert(1)", "source_url": "https://example.org/x"}), encoding="utf-8")
        found = site._site_profile(profile)
        self.assertNotIn("home_url", found)
        self.assertEqual(found["source_url"], "https://example.org/x")
        page = site._shell("T", "", {"watchlist": 0, "site": {"brand": "<b>me</b>", "home_url": "https://example.org"}})
        self.assertIn("&lt;b&gt;me&lt;/b&gt;", page)
        self.assertEqual(site._site_profile(None), {})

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
