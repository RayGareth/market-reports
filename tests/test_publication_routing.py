"""Focused tests for trading-date and Pages recovery routing."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from scripts import publish_public_study
from scripts.check_pages_bundle import MANIFEST, observe_bundle
from scripts.check_publication import publication_state
from scripts.refresh_public_market import kr_close_ready_wait, select_kr_day
from scripts.section02_news import KST


class PublicationRoutingTests(unittest.TestCase):
    def test_morning_role_does_not_take_current_evening_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/market-sources.json").write_text('{"calendarReviewedThrough":"2026-12-31"}')
            now = datetime(2026, 12, 7, 20, tzinfo=KST)

            def calendar(exchange, clock, reviewed_through):
                day = clock.astimezone(KST).date()
                while day.weekday() >= 5:
                    day -= timedelta(days=1)
                return day, day - timedelta(days=1), clock

            with patch("scripts.refresh_public_market.session_close", side_effect=calendar):
                self.assertEqual(select_kr_day(root, now, recover=True), date(2026, 12, 4))
                self.assertEqual(select_kr_day(root, now), date(2026, 12, 7))
                with self.assertRaisesRegex(ValueError, "outside"):
                    select_kr_day(root, now, recover=True, explicit=now.date())

    def test_delayed_recovery_selects_only_a_missing_completed_study(self):
        day = date(2026, 12, 10)
        previous = day - timedelta(days=1)

        def session(_exchange, clock, _reviewed):
            target = clock.astimezone(KST)
            completed = target.date() - timedelta(days=target.hour < 16)
            return completed, completed - timedelta(days=1), clock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/market-sources.json").write_text('{"calendarReviewedThrough":"2026-12-31"}')
            morning = datetime(2026, 12, 10, 9, tzinfo=KST)
            with (
                patch("scripts.refresh_public_market.session_close", side_effect=session),
                patch("scripts.refresh_public_market.dated_study", side_effect=lambda root, day: (
                    None if day == previous else {})),
            ):
                self.assertIsNone(select_kr_day(root, morning))
                self.assertEqual(select_kr_day(root, morning, recover=True, missing_only=True), previous)
                in_buffer = morning.replace(hour=15, minute=45)
                self.assertIsNone(select_kr_day(root, in_buffer))
                self.assertIsNone(select_kr_day(root, in_buffer, recover=True, missing_only=True))
                self.assertEqual(select_kr_day(root, morning.replace(hour=18)), day)
            with (
                patch("scripts.refresh_public_market.session_close", side_effect=session),
                patch("scripts.refresh_public_market.dated_study", return_value={}),
            ):
                self.assertIsNone(select_kr_day(root, morning, recover=True, missing_only=True))

    def test_delayed_recovery_preserves_the_selected_date_for_pages_and_news(self):
        previous = date(2026, 12, 9)
        with (
            patch("scripts.refresh_public_market.kr_close_ready_wait", return_value=0),
            patch("scripts.refresh_public_market.select_kr_day", side_effect=[None, previous]) as select,
            patch("scripts.check_publication.publication_state", return_value="stale") as public_state,
            patch.object(publish_public_study, "git", return_value=SimpleNamespace(stdout="current-head")),
            patch.object(publish_public_study.subprocess, "run", side_effect=AssertionError("collector started")),
            tempfile.TemporaryDirectory() as folder,
        ):
            output = Path(folder) / "output"
            with patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}):
                self.assertEqual(publish_public_study.publish(".", region="kr", managed_kr=True,
                                                              recover_before_close=True), "current-head")
            self.assertEqual(select.call_args.kwargs, {"recover": True, "missing_only": True})
            self.assertEqual(public_state.call_args.args[1], previous.isoformat())
            self.assertEqual(dict(line.split("=", 1) for line in output.read_text().splitlines()),
                             {"delayed_recovery": "true", "pages_only": "true", "report_date": "2026-12-09"})

    def test_waits_only_near_the_reviewed_calendar_close(self):
        root = Path(__file__).resolve().parents[1]
        close = datetime(2026, 12, 15, 15, 30, tzinfo=KST)
        ready = close + timedelta(minutes=30)
        for now, expected in (
            (close - timedelta(seconds=1), 0),
            (ready - timedelta(seconds=181), 0),
            (ready - timedelta(seconds=180), 180),
            (ready - timedelta(seconds=32), 32),
            (ready, 0),
            (datetime(2026, 12, 25, 15, 59, tzinfo=KST), 0),
        ):
            with self.subTest(now=now):
                self.assertEqual(kr_close_ready_wait(root, now), expected)

    def test_scheduled_evening_run_reselects_after_waiting(self):
        near_ready = datetime(2026, 12, 15, 15, 59, 28, tzinfo=KST)
        ready = near_ready + timedelta(seconds=32)
        with (
            patch.object(publish_public_study, "datetime") as clock,
            patch("scripts.refresh_public_market.kr_close_ready_wait", return_value=32),
            patch.object(publish_public_study, "sleep") as sleep,
            patch("scripts.refresh_public_market.select_kr_day", return_value=ready.date()) as select,
            patch("scripts.check_publication.publication_state", return_value="stale"),
            patch.object(publish_public_study, "git", return_value=SimpleNamespace(stdout="head")),
        ):
            clock.now.side_effect = [near_ready, ready]
            publish_public_study.publish(".", region="kr", managed_kr=True, recover_before_close=True)
            sleep.assert_called_once_with(32)
            self.assertEqual(select.call_args.args[1], ready)

    def test_delayed_morning_uses_today_after_prior_recovery_is_a_noop(self):
        prior, today = date(2026, 12, 15), date(2026, 12, 16)
        no_op = SimpleNamespace(returncode=0, stdout="")
        with (
            patch("scripts.refresh_public_market.select_kr_day", side_effect=[prior, today]),
            patch("scripts.check_publication.publication_state", side_effect=["current", "no_manuscript",
                                                                            "no_manuscript"]),
            patch.object(publish_public_study, "git", return_value=SimpleNamespace(stdout="head", returncode=0)),
            patch.object(publish_public_study.subprocess, "run", return_value=no_op) as run,
        ):
            publish_public_study.publish(".", region="kr", managed_kr=True, recover=True, recover_then_today=True)
            commands = [call.args[0][2:] for call in run.call_args_list]
            self.assertEqual(commands, [
                ["--region", "kr", "--recover", "--report-date", prior.isoformat()],
                ["--region", "kr", "--report-date", today.isoformat()],
            ])

    def test_delayed_morning_prior_pages_repair_takes_precedence(self):
        with (
            patch("scripts.refresh_public_market.select_kr_day", return_value=date(2026, 12, 15)) as select,
            patch("scripts.check_publication.publication_state", return_value="stale"),
            patch.object(publish_public_study, "git", return_value=SimpleNamespace(stdout="head")),
            patch.object(publish_public_study, "write_run_outputs") as output,
            patch.object(publish_public_study.subprocess, "run", side_effect=AssertionError("collector started")),
        ):
            publish_public_study.publish(".", region="kr", managed_kr=True, recover=True, recover_then_today=True)
            self.assertEqual(select.call_count, 1)
            output.assert_called_once_with("MARKET_DAILY_REPORT_DATE=2026-12-15", "kr", False,
                                           changed=False, pages_only=True)

    def test_public_probe_distinguishes_missing_stale_and_unobservable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            day, url = "2026-12-04", "daily/2026-12-04.html"
            self.assertEqual(publication_state(root, day), "no_manuscript")
            (root / "content/daily").mkdir(parents=True)
            (root / f"content/daily/{day}.json").write_text("{}")
            (root / "reports/daily").mkdir(parents=True)
            index = json.dumps([{"date": day, "url": url}])
            (root / "reports/index.json").write_text(index)
            (root / "reports" / url).write_text("current")
            self.assertEqual(publication_state(root, day, {"index.json": index, url: "current"}.__getitem__), "current")
            self.assertEqual(publication_state(root, day, lambda path: "[]"), "stale")

            def missing(path):
                raise HTTPError(path, 404, "missing", None, None)

            def unavailable(path):
                raise URLError("timeout")

            self.assertEqual(publication_state(root, day, missing), "stale")
            self.assertEqual(publication_state(root, day, unavailable), "unknown")

    def test_missing_public_edition_routes_to_pages_without_collection(self):
        for state in ("stale", "unknown"):
            with (
                self.subTest(state=state),
                patch("scripts.refresh_public_market.select_kr_day", return_value=date(2026, 12, 4)),
                patch("scripts.check_publication.publication_state", return_value=state),
                patch.object(publish_public_study, "git", return_value=SimpleNamespace(stdout="current-head")),
                patch.object(publish_public_study, "write_run_outputs") as output,
                patch.object(publish_public_study.subprocess, "run", side_effect=AssertionError("collector started")),
            ):
                self.assertEqual(publish_public_study.publish(".", region="kr", managed_kr=True), "current-head")
                output.assert_called_once_with("MARKET_DAILY_REPORT_DATE=2026-12-04", "kr", False,
                                               changed=False, pages_only=True)

    def test_fast_forward_retry_keeps_the_original_report_date(self):
        attempts = []

        def git_work(repo, *args, **kwargs):
            if "push" in args:
                return SimpleNamespace(returncode=1 if len(attempts) == 1 else 0, stdout="")
            return SimpleNamespace(returncode=1 if "diff" in args else 0, stdout="head")

        def run(command, **kwargs):
            attempts.append(command)
            return SimpleNamespace(returncode=0, stdout="MARKET_DAILY_REPORT_DATE=2026-12-04")

        with (
            patch("scripts.refresh_public_market.select_kr_day", return_value=date(2026, 12, 4)) as select,
            patch("scripts.check_publication.publication_state", return_value="no_manuscript"),
            patch.object(publish_public_study, "git", side_effect=git_work),
            patch.object(publish_public_study.subprocess, "run", side_effect=run),
        ):
            self.assertEqual(publish_public_study.publish(".", region="kr", managed_kr=True), "head")
        self.assertEqual(select.call_count, 1)
        self.assertEqual([command[-2:] for command in attempts], [["--report-date", "2026-12-04"]] * 2)

    def test_conditional_request_rechecks_main_and_skips_unneeded_writes(self):
        day = date(2026, 12, 15)
        for mode, state in (("publish", "current"), ("publish", "unknown"), ("pages", "no_manuscript")):
            with (
                self.subTest(mode=mode, state=state),
                patch("scripts.refresh_public_market.select_kr_day", return_value=day) as select,
                patch("scripts.check_publication.publication_state", return_value=state),
                patch.object(publish_public_study, "git", return_value=SimpleNamespace(stdout="head")),
                patch.object(publish_public_study.subprocess, "run", side_effect=AssertionError("collector started")),
                patch.object(publish_public_study, "write_run_outputs") as output,
            ):
                publish_public_study.publish(".", region="kr", managed_kr=True, report_date=day, conditional_mode=mode)
                self.assertEqual(select.call_args.kwargs["explicit"], day)
                output.assert_not_called()

    def test_bundle_marker_alone_cannot_confirm_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "data").mkdir()
            files = ("reports/index.json", "reports/latest.html", "data/public-market.json")
            for path in files:
                (root / path).write_text(path)
            responses = {MANIFEST: '{"bundle":"expected"}'} | {path: path for path in files}
            self.assertEqual(observe_bundle(root, "expected", responses.__getitem__), "current")
            responses["reports/latest.html"] = "old page"
            self.assertEqual(observe_bundle(root, "expected", responses.__getitem__), "stale")
