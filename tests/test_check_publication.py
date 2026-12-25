import io
import json
from contextlib import redirect_stdout
import tempfile
import unittest
from datetime import date, datetime, time
from pathlib import Path
from unittest.mock import patch

from scripts.check_publication import check, recovery_request, report_pending, target_date
from scripts.section02_news import EVENING_SLOTS, KST


class PublicationCheckTests(unittest.TestCase):
    def test_delayed_friday_check_and_early_news_cutoff(self):
        self.assertEqual(target_date(datetime(2026, 11, 21, 2, tzinfo=KST)), date(2026, 11, 20))
        self.assertEqual(EVENING_SLOTS["7 8 * * 1-5"], time(17, 7))

    def test_public_artifacts_must_match_target_date(self):
        day = "2026-11-19"
        entry = {"date": day, "url": f"daily/{day}-r001.html"}
        archive = json.dumps([entry])
        title = f"<title>{day} | Market Daily</title>"
        page = title + '<link href="../../assets/style.css">'
        responses = {"index.json": archive, entry["url"]: page,
                     "latest.html": title + '<link href="../assets/style.css">'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "reports/index.json").write_text(archive)
            (root / "content/daily").mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "manuscript missing"):
                check(root, day, responses.__getitem__)
            (root / f"content/daily/{day}.json").write_text(json.dumps({"date": day}))
            (root / "reports/daily").mkdir()
            html = root / "reports" / entry["url"]
            html.write_text(page)
            doc = root / "content/daily" / (html.stem + ".json")
            doc.write_text(json.dumps({"date": day, "indices": []}))
            self.assertFalse(check(root, day, responses.__getitem__))
            row = {"id": "kospi", "region": "kr", "asOf": day, "verified": True,
                   "source": "https://example.invalid/fixture"}
            doc.write_text(json.dumps({"date": day, "indices": [row]}))
            self.assertTrue(check(root, day, responses.__getitem__))
            with self.assertRaisesRegex(ValueError, "edition mismatch"):
                check(root, day, (responses | {"latest.html": title + "old content"}).__getitem__)
            doc.write_text(json.dumps({"date": day, "indices": [{**row, "asOf": "2026-11-18"}]}))
            self.assertFalse(check(root, day, responses.__getitem__))
            for path, bad in (("latest.html", title.replace(day, "2026-11-18")),
                              ("index.json", "[]"), (entry["url"], "not a report")):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    check(root, day, (responses | {path: bad}).__getitem__)

    def test_delayed_check_considers_today_if_prior_publication_is_current(self):
        root = Path(__file__).resolve().parents[1]
        now = datetime(2026, 12, 15, 16, 5, tzinfo=KST)
        with patch("scripts.check_publication.publication_state", side_effect=["current", "no_manuscript"]) as probe:
            self.assertEqual(recovery_request(root, now), (now.date(), "publish"))
        self.assertEqual([call.args[1] for call in probe.call_args_list], ["2026-12-14", "2026-12-15"])

    def test_prior_pages_recovery_and_unobservable_state_take_precedence(self):
        root = Path(__file__).resolve().parents[1]
        now = datetime(2026, 12, 15, 16, 5, tzinfo=KST)
        for state, expected in (("stale", (date(2026, 12, 14), "pages")), ("unknown", None)):
            with self.subTest(state=state), patch("scripts.check_publication.publication_state",
                                                  return_value=state) as probe:
                self.assertEqual(recovery_request(root, now), expected)
                self.assertEqual(probe.call_count, 1)

    def test_today_is_not_probed_before_close_readiness_or_on_a_holiday(self):
        root = Path(__file__).resolve().parents[1]
        for now in (datetime(2026, 12, 15, 15, 59, tzinfo=KST),
                    datetime(2026, 12, 25, 16, 5, tzinfo=KST)):
            with self.subTest(now=now), patch("scripts.check_publication.publication_state",
                                              return_value="current") as probe:
                self.assertIsNone(recovery_request(root, now))
                self.assertEqual(probe.call_count, 1)

    def test_pending_observation_does_not_report_deadline_success_or_system_failure(self):
        day = date(2026, 11, 19)
        for at, expected in ((time(18, 50), "19:00 outcome pending"),
                             (time(19, 5), "not confirmed at observation")):
            with self.subTest(at=at), redirect_stdout(io.StringIO()) as log:
                report_pending(day, datetime.combine(day, at, KST), "domestic closing prices unavailable")
                self.assertIn("::warning::", log.getvalue())
                self.assertIn(expected, log.getvalue())
                self.assertNotIn("confirmed by 19:00", log.getvalue())
