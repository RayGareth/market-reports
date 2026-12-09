"""Regional publication tests. All provider observations are synthetic."""
import json
import io
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from datetime import date, datetime, time, timedelta
from pathlib import Path

from scripts.build_public_reports import build, generate, make_doc, market_close_label
from scripts.market_close import collect_region, session_close
from scripts.market_sources import Bar
from scripts.publish_public_study import publish
from scripts.refresh_public_market import dated_study, refresh, revise_dated_study

ROOT = Path(__file__).resolve().parents[1]
REVIEWED = "2026-12-31"
DAY = date(2026, 11, 4)
PREVIOUS = date(2026, 11, 3)
CLOSE = datetime.fromisoformat("2026-11-04T21:00:00+00:00")
MORNING = datetime.fromisoformat("2026-11-04T23:00:00+00:00")


class Source:
    def __init__(self, missing=(), day=DAY, previous=PREVIOUS):
        self.calls = []
        self.missing = missing
        self.day = day
        self.previous = previous

    def fetch(self, instrument, target):
        self.calls.append(instrument)
        prices = [Bar(self.previous.isoformat(), 100)]
        if instrument not in self.missing:
            prices.append(Bar(self.day.isoformat(), 101))
        return prices


def configuration():
    config = json.loads((ROOT / "config/market-sources.json").read_text())
    for key in ("yahoo", "naver", "fred"):
        config["providers"][key].update(enabled=True, collectionAllowed=True)
    return config


def collect(config, region, existing=(), now=MORNING, adapters=None):
    if region == "kr":
        target, previous, _ = session_close("XKRX", now, REVIEWED)
        if adapters is None:
            adapters = {key: Source(day=target, previous=previous) for key in ("yahoo", "naver")}
        return collect_region(config, region, existing, now, adapters,
                              verified_clock=lambda: now + timedelta(seconds=2))
    return collect_region(
        config, region, existing, now,
        adapters if adapters is not None else {key: Source() for key in ("yahoo", "naver", "fred")},
        lambda *args: (DAY, PREVIOUS, CLOSE),
        verified_clock=lambda: now + timedelta(seconds=2),
    )


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


class RegionalRefreshTests(unittest.TestCase):
    def test_section_01_closing_timestamp_and_signed_change(self):
        self.assertEqual(market_close_label("2026-11-04T21:00:00+00:00"), "11.05 06:00 KST")
        self.assertEqual(market_close_label("invalid"), "")
        document = make_doc(DAY)
        index = collect(configuration(), "us")["indices"][0]
        document["indices"] = [index]
        page = generate(document)
        self.assertIn("마감 11.05 06:00 KST", page)
        self.assertIn('class="market-up">+1.00%</td>', page)
        index["changePct"] = -0.85
        page = generate(document)
        self.assertIn('class="market-down">−0.85%</td>', page)

    def test_exact_cross_check_pairs_and_source_switches(self):
        cfg = configuration()
        adapters = {key: Source() for key in ("yahoo", "naver", "fred", "fsc")}
        kr = collect(cfg, "kr", adapters=adapters)
        self.assertEqual([row["id"] for row in kr["indices"]], ["kospi", "kosdaq"])
        self.assertEqual(adapters["naver"].calls, ["kospi", "kosdaq"])
        self.assertEqual(adapters["fred"].calls, [])
        self.assertEqual(adapters["fsc"].calls, [])

        cfg["providers"]["fred"]["enabled"] = False
        blocked = collect(cfg, "us", adapters=adapters)
        self.assertEqual(blocked["indices"], [])
        self.assertEqual(adapters["fred"].calls, [])
        self.assertEqual(adapters["yahoo"].calls, ["kospi", "kosdaq"])
        self.assertTrue(all(state["status"] == "source_unavailable" for state in blocked["marketStatus"]))

    def test_delayed_us_close_updates_matching_date_as_revision(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            build(repo, DAY)
            report = repo / "reports/daily/2026-11-04.html"
            original = report.read_bytes()

            # Thu 08:00 KST receives Wed U.S. closes.
            refresh(repo, "us", MORNING, collect)
            revision = repo / "reports/daily/2026-11-04-r001.html"
            self.assertTrue(revision.is_file())
            self.assertEqual(report.read_bytes(), original)
            self.assertIn("101.00", revision.read_text())
            self.assertIn("마감 11.05 06:00 KST", revision.read_text())
            archive = json.loads((repo / "reports/index.json").read_text())
            self.assertEqual(archive[0]["url"], "daily/2026-11-04-r001.html")
            self.assertEqual(json.loads((repo / "data/public-market.json").read_text())["reportDate"],
                             DAY.isoformat())

            # A successful repeat check must not create a duplicate revision.
            refresh(repo, "us", MORNING + timedelta(hours=6), collect)
            self.assertEqual(len(list(report.parent.glob("2026-11-04-r*.html"))), 1)
            self.assertFalse((repo / "reports/daily/2026-11-05.html").exists())

    def test_kr_late_close_updates_existing_study_as_revision(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            build(repo, DAY)
            report = repo / "reports/daily/2026-11-04.html"
            original = report.read_bytes()
            result = collect(configuration(), "kr")
            self.assertTrue(revise_dated_study(repo, DAY, "kr", result))
            self.assertTrue((repo / "reports/daily/2026-11-04-r001.html").is_file())
            self.assertEqual(report.read_bytes(), original)
            self.assertFalse(revise_dated_study(repo, DAY, "kr", result))

    def test_us_retries_only_missing_index_and_preserves_verification_time(self):
        cfg = configuration()
        adapters = {"yahoo": Source(), "fred": Source(missing=("nasdaq",))}
        morning = collect(cfg, "us", adapters=adapters)
        self.assertEqual([row["id"] for row in morning["indices"]], ["sp500", "nasdaq"])
        self.assertEqual(morning["indices"][0]["closeAt"], CLOSE.isoformat())
        self.assertEqual(morning["indices"][0]["verifiedAt"], (MORNING + timedelta(seconds=2)).isoformat())
        self.assertEqual(morning["indices"][0]["changePct"], 1.0)
        self.assertEqual(morning["marketStatus"][1]["collection"], "partial")
        self.assertEqual(morning["marketStatus"][1]["crossCheck"], "pending")
        pending = morning["indices"][1]
        self.assertFalse(pending["verified"])
        self.assertEqual(pending["verificationStatus"], "pending")
        self.assertEqual(pending["previousAsOf"], PREVIOUS.isoformat())
        self.assertEqual(pending["collectedAt"], (MORNING + timedelta(seconds=2)).isoformat())
        self.assertNotIn("verificationSource", pending)
        doc = make_doc(DAY)
        for changes in ({"region": "kr"}, {"collectedAt": "2026-11-04T20:00:00Z"},
                        {"collectedAt": "2026-11-04T23:00:00"},
                        {"verificationSource": "https://fred.stlouisfed.org/series/NASDAQCOM"},
                        {"publication": {"status": "private_only"}}):
            with self.subTest(changes=changes):
                doc["indices"] = [{**pending, **changes}]
                with self.assertRaises(ValueError):
                    generate(doc)

        adapters = {"yahoo": Source(), "fred": Source()}
        afternoon = collect(cfg, "us", morning["indices"], MORNING + timedelta(hours=6), adapters)
        self.assertEqual(adapters["fred"].calls, ["nasdaq"])
        self.assertEqual(adapters["yahoo"].calls, ["nasdaq"])
        self.assertEqual(afternoon["indices"][0], morning["indices"][0])
        self.assertTrue(afternoon["indices"][1]["verified"])
        self.assertEqual(afternoon["indices"][1]["collectedAt"], pending["collectedAt"])
        self.assertEqual(afternoon["marketStatus"][1]["crossCheck"], "passed")

        adapters = {"yahoo": Source(), "fred": Source()}
        evening = collect(cfg, "us", afternoon["indices"], MORNING + timedelta(hours=10), adapters)
        self.assertEqual(adapters["fred"].calls, [])
        self.assertEqual(adapters["yahoo"].calls, [])
        self.assertEqual(evening["indices"], afternoon["indices"])

    def test_retains_old_verified_quote_with_original_dates_when_sources_work(self):
        cfg = configuration()
        old = collect(cfg, "us")["indices"][0]
        old.update(asOf=PREVIOUS.isoformat(), closeAt="2026-11-03T21:00:00+00:00",
                   verifiedAt="2026-11-03T23:01:00+00:00")
        adapters = {"yahoo": Source(missing=("sp500", "nasdaq")), "fred": Source()}
        result = collect(cfg, "us", [old], adapters=adapters)
        self.assertEqual(result["indices"], [old])
        self.assertEqual(result["marketStatus"][0]["expectedAsOf"], DAY.isoformat())
        self.assertIn("최신 거래일 검증 대기", result["marketStatus"][0]["message"])
        cfg["providers"]["fred"]["enabled"] = False
        result = collect(cfg, "us", [old], adapters=adapters)
        self.assertEqual(result["indices"], [])

    def test_us_provisional_requires_valid_yahoo_and_a_transient_comparison_failure(self):
        class Reply:
            def __init__(self, bars=None):
                self.bars = bars

            def fetch(self, instrument, target):
                if self.bars is None:
                    raise TimeoutError("DO_NOT_PUBLISH_THIS")
                return self.bars

        cfg = configuration()
        valid = [Bar(PREVIOUS.isoformat(), 100), Bar(DAY.isoformat(), 101)]
        delayed = collect(cfg, "us", adapters={"yahoo": Reply(valid), "fred": Reply()})
        self.assertTrue(all(state["status"] == "single_source" for state in delayed["marketStatus"]))
        self.assertTrue(all(state["verificationReason"] == "provider_error" for state in delayed["marketStatus"]))
        self.assertNotIn("DO_NOT_PUBLISH_THIS", json.dumps(delayed))
        retry = collect(cfg, "us", delayed["indices"], adapters={"yahoo": Reply(), "fred": Reply(valid)})
        self.assertEqual(retry["indices"], delayed["indices"])
        for bars in (valid[1:], [*valid, valid[1]], [valid[0], Bar(DAY.isoformat(), 0)],
                     [valid[0], Bar(DAY.isoformat(), 101, 9.5)],
                     [valid[0], Bar("2026-11-05", 101)]):
            with self.subTest(bars=bars):
                self.assertEqual(collect(cfg, "us", adapters={"yahoo": Reply(bars), "fred": Reply()})["indices"], [])
        for fred in ([valid[0], Bar(DAY.isoformat(), 103)],
                     [Bar(PREVIOUS.isoformat(), 97), valid[1]]):
            result = collect(cfg, "us", adapters={"yahoo": Reply(valid), "fred": Reply(fred)})
            self.assertEqual(result["indices"], [])
            self.assertTrue(all(state["crossCheck"] == "failed" for state in result["marketStatus"]))
        result = collect(cfg, "us", adapters={"yahoo": Reply(valid), "fred": Reply([valid[0], Bar(DAY.isoformat(), 0)])})
        self.assertTrue(all(row["verificationStatus"] == "pending" for row in result["indices"]))
        self.assertTrue(all(state["verificationReason"] == "invalid" for state in result["marketStatus"]))

    def test_long_pending_close_survives_new_sessions_and_advances_without_fred(self):
        class Feed:
            def __init__(self, mode):
                self.mode = mode

            def fetch(self, instrument, target):
                if self.mode == 'timeout':
                    raise TimeoutError('private diagnostic')
                if self.mode == 'invalid':
                    return [Bar((target - timedelta(days=1)).isoformat(), 100), Bar(target.isoformat(), 0)]
                return [Bar((target - timedelta(days=1)).isoformat(), 100), Bar(target.isoformat(), 101)]

        def run(now, rows=(), mode='valid'):
            return collect_region(configuration(), 'us', rows, now,
                                  {'yahoo': Feed(mode), 'fred': Feed('timeout')},
                                  verified_clock=lambda: now + timedelta(seconds=2))

        initial = run(MORNING)
        rows = initial['indices']
        for days in (1, 2, 7, 14, 28):
            delayed = run(MORNING + timedelta(days=days), rows, 'timeout')
            self.assertEqual(delayed['indices'], rows)
            self.assertTrue(all(state['expectedAsOf'] > rows[0]['asOf'] for state in delayed['marketStatus']))
            self.assertTrue(all(row['verificationStatus'] == 'pending' for row in delayed['indices']))
        invalid = run(MORNING + timedelta(days=1), rows, 'invalid')
        self.assertEqual(invalid['indices'], rows)
        self.assertTrue(all(state['status'] == 'invalid' for state in invalid['marketStatus']))
        advanced = run(MORNING + timedelta(days=1), rows)
        self.assertTrue(all(row['asOf'] > rows[0]['asOf'] for row in advanced['indices']))
        self.assertTrue(all(state['status'] == 'single_source' for state in advanced['marketStatus']))
        # An invalid replacement for the same session is never accepted.
        self.assertEqual(run(MORNING, rows, 'invalid')['indices'], [])

    def test_nov06_missing_sp500_is_retried_without_replacing_newer_report(self):
        from scripts.refresh_public_market import retry_dated_us_study

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for folder in ('content/daily', 'reports/daily'):
                (root / folder).mkdir(parents=True)
                for suffix in ('', '-r001'):
                    extension = '.json' if folder.startswith('content') else '.html'
                    source = ROOT / folder / ('2026-11-06' + suffix + extension)
                    shutil.copy2(source, root / folder / source.name)
            originals = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
            build(root, date(2026, 11, 10))
            dashboard = root / "data/public-market.json"
            latest_snapshot = json.loads(dashboard.read_text())
            latest_snapshot["checkedAt"] = "2026-11-11T00:00:00+00:00"
            dashboard.write_text(json.dumps(latest_snapshot))
            originals[dashboard] = dashboard.read_bytes()
            current = {'marketStatus': [{'expectedAsOf': '2026-11-09'}]}
            calls = []

            def feed(config, region, existing, now):
                calls.append(config['providers']['yahoo']['instruments'])
                return collect_region(config, region, existing, now,
                                      {'yahoo': Source(day=date(2026, 11, 6), previous=date(2026, 11, 5)),
                                       'fred': Source(missing=('sp500',), day=date(2026, 11, 6), previous=date(2026, 11, 5))},
                                      verified_clock=lambda: datetime.fromisoformat('2026-11-11T00:00:00+00:00'))

            self.assertEqual(retry_dated_us_study(root, date(2026, 11, 11), configuration(), current, feed), 1)
            edition = root / 'content/daily/2026-11-06-r002.json'
            row = next(row for row in json.loads(edition.read_text())['indices'] if row['id'] == 'sp500')
            self.assertEqual(row['verificationStatus'], 'pending')
            self.assertEqual(calls, [['sp500']])
            self.assertEqual(retry_dated_us_study(root, date(2026, 11, 11), configuration(), current, feed), 0)
            self.assertFalse((root / 'content/daily/2026-11-06-r003.json').exists())
            for path, content in originals.items():
                self.assertEqual(path.read_bytes(), content)
            archive = json.loads((root / 'reports/index.json').read_text())
            self.assertIn('2026-11-10', archive[0]['url'])
            self.assertIn('2026-11-06-r002', archive[1]['url'])

    def test_invalid_yahoo_withdraws_dated_provisional_with_review_notice(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pending = collect(configuration(), 'us', adapters={
                'yahoo': Source(), 'fred': Source(missing=('sp500', 'nasdaq'))})
            build(root, DAY, market=pending)
            before = (root / f'reports/daily/{DAY}.html').read_bytes()
            invalid = {'indices': [], 'marketStatus': [
                dict(state, status='invalid', message='수치 검증 보류')
                for state in pending['marketStatus']]}
            self.assertTrue(revise_dated_study(root, DAY, 'us', invalid))
            reviewed = root / f'reports/daily/{DAY}-r001.html'
            self.assertIn('재검토 중', reviewed.read_text())
            self.assertNotIn('101.00', reviewed.read_text())
            self.assertFalse(revise_dated_study(root, DAY, 'us', invalid))
            self.assertEqual((root / f'reports/daily/{DAY}.html').read_bytes(), before)

    def test_us_disagreement_withdraws_provisional_and_recovers_without_duplicate_editions(self):
        class Different(Source):
            def fetch(self, instrument, target):
                return [Bar(PREVIOUS.isoformat(), 100), Bar(DAY.isoformat(), 103)]

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/market-sources.json").write_text(json.dumps(configuration()))
            build(root, DAY)
            originals = {p: p.read_bytes() for p in (
                root / f"reports/daily/{DAY}.html", root / f"content/daily/{DAY}.json"
            )}
            build(root, DAY + timedelta(days=1))
            latest = (root / "reports/latest.html").read_bytes()
            dashboard = root / "data/public-market.json"
            seed = json.loads(dashboard.read_text())
            retained = collect(configuration(), "us")["indices"][0]
            retained.update(asOf=PREVIOUS.isoformat(), previousAsOf="2026-11-02",
                            closeAt="2026-11-03T21:00:00+00:00", collectedAt="2026-11-03T23:00:00+00:00",
                            verifiedAt="2026-11-03T23:01:00+00:00")
            seed["indices"] = [retained]
            dashboard.write_text(json.dumps(seed))

            def run(fred, offset):
                def feed(config, region, existing, now):
                    return collect(config, region, existing, now, {"yahoo": Source(), "fred": fred})
                refresh(root, "us", MORNING + timedelta(hours=offset), feed)
                return json.loads(dashboard.read_text())

            pending = run(Source(missing=("sp500", "nasdaq")), 0)
            self.assertEqual(pending["lastVerifiedUs"], [retained])
            first = root / f"reports/daily/{DAY}-r001.html"
            pending_page = first.read_bytes()
            self.assertIn("교차 검증 전", pending_page.decode())
            self.assertNotIn("FRED", pending_page.decode())
            run(Source(missing=("sp500", "nasdaq")), 1)
            self.assertEqual(len(list(first.parent.glob(f"{DAY}-r*.html"))), 1)

            conflict = run(Different(), 2)
            self.assertEqual(conflict["indices"], [retained])
            self.assertEqual(conflict["marketStatus"][0]["status"], "disagreement")
            second = first.with_name(f"{DAY}-r002.html")
            self.assertIn("재검토 중", second.read_text())
            self.assertNotIn("101.00", second.read_text())
            self.assertEqual(run(Source(missing=("sp500", "nasdaq")), 3)["indices"], [retained])
            self.assertEqual(len(list(first.parent.glob(f"{DAY}-r*.html"))), 2)

            resolved = run(Source(), 4)
            self.assertTrue(all(row["verified"] for row in resolved["indices"]))
            third = first.with_name(f"{DAY}-r003.html")
            self.assertIn("교차 검증 완료", third.read_text())
            self.assertEqual(first.read_bytes(), pending_page)
            self.assertTrue(all(path.read_bytes() == before for path, before in originals.items()))
            self.assertEqual((root / "reports/latest.html").read_bytes(), latest)
            archive = json.loads((root / "reports/index.json").read_text())
            self.assertEqual(archive[1]["url"], f"daily/{DAY}-r003.html")
            run(Source(), 5)
            self.assertEqual(len(list(first.parent.glob(f"{DAY}-r*.html"))), 3)

    def test_late_comparison_revises_older_session_without_replacing_latest_snapshot(self):
        class Feed:
            def __init__(self, missing=False):
                self.missing = missing

            def fetch(self, instrument, target):
                return [Bar((target - timedelta(days=1)).isoformat(), 100)] + (
                    [] if self.missing else [Bar(target.isoformat(), 101)]
                )

        def feed(config, region, existing, now):
            return collect_region(config, region, existing, now,
                                  {"yahoo": Feed(), "fred": Feed(missing=now == MORNING)},
                                  verified_clock=lambda: now + timedelta(seconds=2))

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/market-sources.json").write_text(json.dumps(configuration()))
            build(root, DAY)
            refresh(root, "us", MORNING, feed)
            new_day = DAY + timedelta(days=1)
            refresh(root, "us", MORNING + timedelta(days=1), feed)
            old_doc = json.loads((root / f"content/daily/{DAY}-r002.json").read_text())
            self.assertTrue(all(row["verified"] for row in old_doc["indices"]))
            snapshot = json.loads((root / "data/public-market.json").read_text())
            self.assertEqual({row["asOf"] for row in snapshot["indices"]}, {new_day.isoformat()})

    def test_real_exchange_calendar_close_metadata_including_holiday_dst_and_early_close(self):
        cases = [
            ("XKRX", "2026-11-04T09:00:00+00:00", DAY, "2026-11-04T06:30:00+00:00"),
            ("XNYS", "2026-11-04T23:00:00+00:00", DAY, "2026-11-04T21:00:00+00:00"),
            ("XNAS", "2026-07-03T23:00:00+00:00", date(2026, 7, 2), "2026-07-02T20:00:00+00:00"),
            ("XNAS", "2026-11-27T23:00:00+00:00", date(2026, 11, 27), "2026-11-27T18:00:00+00:00"),
        ]
        for exchange, now, day, close in cases:
            with self.subTest(exchange=exchange, now=now):
                actual_day, _, actual_close = session_close(exchange, datetime.fromisoformat(now), REVIEWED)
                self.assertEqual(actual_day, day)
                self.assertEqual(actual_close.isoformat(), close)

    def test_kr_provisional_validates_each_source_and_requires_naver_public_opt_in(self):
        cfg = configuration()
        pending = collect(cfg, "kr", adapters={
            "yahoo": Source(), "naver": Source(missing=("kospi", "kosdaq")),
        })
        self.assertEqual({r["id"] for r in pending["indices"]}, {"kospi", "kosdaq"})
        self.assertTrue(all(row["validated"] is True and row["verified"] is False
                            for row in pending["indices"]))
        self.assertTrue(all(state["status"] == "single_source"
                            for state in pending["marketStatus"]))
        doc = make_doc(DAY)
        doc["indices"] = pending["indices"]
        self.assertIn("교차 검증 전", generate(doc))
        row = pending["indices"][0]
        for changes in (
            {"region": "us"},
            {"source": "https://finance.naver.com/sise/sise_index_day.naver?code=KOSDAQ"},
            {"collectedAt": "2026-11-04T06:29:00+00:00"},
            {"collectedAt": "2026-11-04T23:00:00"},
            {"verificationSource": "https://finance.naver.com/"},
            {"publication": {"status": "private_only"}},
        ):
            with self.subTest(changes=changes):
                doc["indices"] = [{**row, **changes}]
                with self.assertRaises(ValueError):
                    generate(doc)

        cfg["providers"]["naver"]["publicProvisionalClose"] = False
        missing_yahoo = collect(cfg, "kr", adapters={
            "yahoo": Source(missing=("kospi", "kosdaq")), "naver": Source(),
        })
        self.assertEqual(missing_yahoo["indices"], [])
        cfg["providers"]["naver"]["publicProvisionalClose"] = True
        alternate = collect(cfg, "kr", adapters={
            "yahoo": Source(missing=("kospi", "kosdaq")), "naver": Source(missing=("kosdaq",)),
        })
        self.assertEqual([row["id"] for row in alternate["indices"]], ["kospi"])
        naver = alternate["indices"][0]
        self.assertEqual(naver["sourceName"], "네이버 금융")
        self.assertEqual(naver["collectedAt"], (MORNING + timedelta(seconds=2)).isoformat())
        doc["indices"] = [naver]
        self.assertIn("교차 검증 전", generate(doc))
        doc["indices"] = [{**naver, "sourceName": "Yahoo Finance"}]
        with self.assertRaises(ValueError):
            generate(doc)

        class Invalid(Source):
            def fetch(self, instrument, target):
                return [Bar(PREVIOUS.isoformat(), 100), Bar(DAY.isoformat(), 0)]

        invalid_checker = collect(cfg, "kr", adapters={
            "yahoo": Source(), "naver": Invalid(),
        })
        self.assertTrue(all(row["sourceName"] == "Yahoo Finance" and not row["verified"]
                            for row in invalid_checker["indices"]))
        self.assertEqual(len(invalid_checker["indices"]), 2)
        invalid_primary = collect(cfg, "kr", adapters={"yahoo": Invalid(), "naver": Source()})
        self.assertEqual(len(invalid_primary["indices"]), 2)
        self.assertTrue(all(row["sourceName"] == "네이버 금융" and not row["verified"]
                            for row in invalid_primary["indices"]))

        class Disagree(Source):
            def fetch(self, instrument, target):
                return [Bar(PREVIOUS.isoformat(), 100), Bar(DAY.isoformat(), 103)]

        disagreement = collect(cfg, "kr", adapters={
            "yahoo": Source(), "naver": Disagree(),
        })
        self.assertEqual(disagreement["indices"], [])
        self.assertTrue(all(state["status"] == "disagreement"
                            for state in disagreement["marketStatus"]))

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            build(root, DAY, market=pending)
            original = (root / f"reports/daily/{DAY}.html").read_bytes()
            self.assertTrue(revise_dated_study(root, DAY, "kr", disagreement))
            self.assertEqual((root / f"reports/daily/{DAY}.html").read_bytes(), original)
            revision = json.loads((root / f"content/daily/{DAY}-r001.json").read_text())
            self.assertFalse(revision["indices"])
            self.assertIn("재검토 중", (root / f"reports/daily/{DAY}-r001.html").read_text())

    def test_kr_disagreement_stays_held_until_both_sources_agree(self):
        from scripts.refresh_public_market import dated_study

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            cfg = configuration()
            cfg["providers"]["naver"]["publicProvisionalClose"] = True
            (root / "config/market-sources.json").write_text(json.dumps(cfg))
            now = datetime.fromisoformat("2026-11-04T09:00:00+00:00")

            def run(at, yahoo, naver):
                def feeds(cfg, region, existing, now):
                    return collect(cfg, region, existing, now, {"yahoo": yahoo, "naver": naver})

                refresh(root, "kr", at, feeds)

            class Disagree(Source):
                def fetch(self, instrument, target):
                    return [Bar(PREVIOUS.isoformat(), 100), Bar(DAY.isoformat(), 103)]

            missing = Source(missing=("kospi", "kosdaq"))
            run(now, missing, Source())
            original = (root / f"content/daily/{DAY}.json").read_bytes()
            run(now + timedelta(minutes=15), Source(), Disagree())
            held = dated_study(root, DAY)
            self.assertFalse(held["indices"])
            run(now + timedelta(minutes=30), missing, Source())
            self.assertEqual(dated_study(root, DAY), held)
            with redirect_stdout(io.StringIO()) as log:
                run(now + timedelta(hours=2), Source(), Source())
            self.assertNotIn("late domestic close manuscript", log.getvalue())
            up_to_date = dated_study(root, DAY)
            self.assertEqual(up_to_date["revision"], 2)
            self.assertTrue(all(row["verified"] for row in up_to_date["indices"]))
            self.assertEqual((root / f"content/daily/{DAY}.json").read_bytes(), original)

    def test_kr_first_publication_waits_for_same_day_verified_close(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            build(repo, date(2026, 10, 8))
            archive = repo / "reports/index.json"
            original_archive = archive.read_bytes()
            original = repo / "reports/daily/2026-10-08.html"
            original_html = original.read_bytes()
            # Friday October 9 is a Korean exchange holiday. On November 4
            # there is also no settled current close before 16:00 KST.
            for stamp in ("2026-10-09T09:00:00+00:00",
                          "2026-11-04T06:29:00+00:00",
                          "2026-11-04T06:59:00+00:00"):
                with self.subTest(now=stamp):
                    refresh(repo, "kr", datetime.fromisoformat(stamp), collect)
                    self.assertEqual(archive.read_bytes(), original_archive)
                    self.assertEqual(original.read_bytes(), original_html)
                    self.assertFalse((repo / "reports/daily/2026-10-09.html").exists())
                    self.assertFalse((repo / "reports/daily/2026-11-04.html").exists())

            publish_time = datetime.fromisoformat("2026-11-04T09:00:00+00:00")
            def missing_close(config, region, existing, now):
                feeds = {"yahoo": Source(), "naver": Source(missing=("kospi", "kosdaq"))}
                return collect(config, region, existing, now, feeds)

            refresh(repo, "kr", publish_time, missing_close)
            report = repo / "reports/daily/2026-11-04.html"
            self.assertTrue(report.exists())
            pending_original = report.read_bytes()
            pending_doc = json.loads((repo / "content/daily/2026-11-04.json").read_text())
            self.assertEqual({row["id"] for row in pending_doc["indices"]}, {"kospi", "kosdaq"})
            self.assertTrue(all(row["verificationStatus"] == "pending" for row in pending_doc["indices"]))
            self.assertIn("교차 검증 전".encode(), pending_original)
            self.assertEqual([x["date"] for x in json.loads(archive.read_text())],
                             ["2026-11-04", "2026-10-08"])

            refresh(repo, "kr", publish_time + timedelta(minutes=15), collect)
            revised = repo / "reports/daily/2026-11-04-r001.html"
            self.assertTrue(revised.exists())
            self.assertEqual(report.read_bytes(), pending_original)
            self.assertIn(b"101.00", revised.read_bytes())
            self.assertIn("교차 검증 완료".encode(), revised.read_bytes())
            self.assertEqual(json.loads(archive.read_text())[0]["url"], "daily/2026-11-04-r001.html")
            refresh(repo, "kr", publish_time + timedelta(minutes=30), collect)
            self.assertEqual(report.read_bytes(), pending_original)
            self.assertEqual(len(list(report.parent.glob("2026-11-04-r*.html"))), 1)
            self.assertEqual(original.read_bytes(), original_html)

    def test_us_never_creates_report_and_retry_does_not_rewrite_dated_study(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            refresh(repo, "us", MORNING, collect)
            self.assertFalse((repo / "reports").exists())
            kr_now = datetime.fromisoformat("2026-11-05T09:00:00+00:00")
            refresh(repo, "kr", kr_now, collect)
            report = repo / "reports/daily/2026-11-05.html"
            original = report.read_bytes()
            refresh(repo, "kr", kr_now + timedelta(minutes=15), collect)
            refresh(repo, "us", kr_now, collect)
            self.assertEqual(report.read_bytes(), original)
            self.assertEqual(len(list(report.parent.glob("*.html"))), 1)
            snapshot = json.loads((repo / "data/public-market.json").read_text())
            self.assertEqual([row["region"] for row in snapshot["indices"]], ["kr", "kr", "us", "us"])
            self.assertEqual(snapshot["reportDate"], "2026-11-05")

    def test_kr_delayed_past_seoul_midnight_publishes_the_completed_session(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            build(repo, date(2026, 11, 10))
            prior = repo / "reports/daily/2026-11-10.html"
            original = prior.read_bytes()
            delayed = datetime.fromisoformat("2026-11-11T16:54:23+00:00")
            report = repo / "reports/daily/2026-11-11.html"
            manuscript = repo / "content/daily/2026-11-11.json"

            class InvalidClose(Source):
                def fetch(self, instrument, target):
                    return [Bar("2026-11-10", 100), Bar("2026-11-11", 0)]

            def invalid_close(config, region, existing, now):
                return collect(config, region, existing, now, {"yahoo": InvalidClose(), "naver": InvalidClose()})

            def news(root, day, cutoff):
                self.assertEqual(day, date(2026, 11, 11))
                self.assertEqual(cutoff.isoformat(), "2026-11-11T18:15:00+09:00")
                return {"status": "pending", "issues": [],
                        "window": {"after": "2026-11-10T18:30:00+09:00",
                                   "through": cutoff.isoformat()}}

            with redirect_stdout(io.StringIO()) as log:
                refresh(repo, "kr", delayed, invalid_close)
            self.assertIn("kospi yahoo 2026-11-11 / 2026-11-10: Invalid price", log.getvalue())
            self.assertIn("Korean closes: unavailable", log.getvalue())
            self.assertIn("국내 종가가 확보되지 않아서, Ray가 직접 확인해서 알려줘.", log.getvalue())
            self.assertTrue(report.exists())
            first = manuscript.read_bytes()
            self.assertIn("국내 종가 확인 대기", report.read_text())

            def news(root, day, cutoff):
                self.assertEqual(day, date(2026, 11, 11))
                self.assertEqual(cutoff.isoformat(), "2026-11-11T18:15:00+09:00")
                return {"status": "pending", "issues": [],
                        "window": {"after": "2026-11-10T18:30:00+09:00",
                                   "through": cutoff.isoformat()}}
            with redirect_stdout(io.StringIO()) as log:
                target = refresh(repo, "kr", delayed, collect, news=news, news_slot=time(18, 15))
            self.assertEqual(target, date(2026, 11, 11))
            self.assertIn("late domestic close manuscript; 19:00 KST target missed", log.getvalue())
            doc = json.loads((repo / "content/daily/2026-11-11-r001.json").read_text())
            self.assertEqual(doc["firstPublishedAt"], delayed.isoformat())
            self.assertEqual({r["asOf"] for r in doc["indices"]}, {"2026-11-11"})
            self.assertEqual(manuscript.read_bytes(), first)
            generated = (report.read_bytes(), manuscript.read_bytes())
            refresh(repo, "kr", delayed + timedelta(minutes=15), collect,
                    news=lambda *args: self.fail("Existing news must be preserved"))
            self.assertEqual((report.read_bytes(), manuscript.read_bytes()), generated)
            self.assertEqual(len(list(report.parent.glob("2026-11-11-r*.html"))), 1)
            self.assertFalse((report.parent / "2026-11-12.html").exists())
            self.assertEqual(prior.read_bytes(), original)

    def test_kr_morning_slot_recovers_prior_session_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            for existing_day in (5, 6, 9, 10):
                build(repo, date(2026, 11, existing_day))
            original = (repo / "reports/daily/2026-11-10.html").read_bytes()
            morning = datetime.fromisoformat("2026-11-11T22:40:00+00:00")
            def news(root, day, cutoff):
                self.assertEqual(day, date(2026, 11, 11))
                self.assertEqual(cutoff.isoformat(), "2026-11-11T18:30:00+09:00")
                return {"status": "pending", "issues": []}

            target = refresh(repo, "kr", morning, collect, recover=True, news=news)
            self.assertEqual(target, date(2026, 11, 11))
            report = repo / "reports/daily/2026-11-11.html"
            self.assertTrue(report.is_file())
            self.assertFalse((repo / "reports/daily/2026-11-12.html").exists())
            doc = json.loads((repo / "content/daily/2026-11-11.json").read_text())
            self.assertEqual({r["id"] for r in doc["indices"] if r["region"] == "kr"},
                             {"kospi", "kosdaq"})
            self.assertEqual({r["asOf"] for r in doc["indices"]}, {"2026-11-11"})
            self.assertEqual((repo / "reports/daily/2026-11-10.html").read_bytes(), original)
            saved = report.read_bytes()
            refresh(repo, "kr", morning + timedelta(minutes=15), collect, recover=True)
            self.assertEqual(report.read_bytes(), saved)
            self.assertFalse((repo / "reports/daily/2026-11-11-r001.html").exists())

    def test_managed_past_recovery_preserves_dashboard_without_creating_today(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            now = datetime.fromisoformat("2026-11-12T11:00:00+00:00")
            target = date(2026, 11, 11)
            build(repo, date(2026, 11, 10))
            path = repo / "data/public-market.json"
            dashboard = json.loads(path.read_text())
            result = collect(configuration(), "kr", now=now)
            dashboard.update(indices=result["indices"], marketStatus=result["marketStatus"],
                             reportDate="2026-11-12")
            path.write_text(json.dumps(dashboard, ensure_ascii=False, indent=2) + "\n")
            original = path.read_bytes()
            self.assertEqual(refresh(repo, "kr", now, collect, recover=True, report_date=target,
                                     news_learning_mode=True), target)
            manuscript = json.loads((repo / f"content/daily/{target}.json").read_text())
            self.assertEqual({row["asOf"] for row in manuscript["indices"]}, {str(target)})
            self.assertEqual(manuscript["learningMode"], "news")
            self.assertFalse((repo / "reports/daily/2026-11-12.html").exists())
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(refresh(repo, "kr", now, lambda *args, **kwargs: self.fail("fetched verified quotes"),
                                     recover=True, report_date=target), target)

    def test_managed_kr_publishes_learning_edition_without_closes(self):
        target = date(2026, 11, 11)
        for recover, now in (
            (False, datetime.fromisoformat("2026-11-11T09:00:00+00:00")),
            (True, datetime.fromisoformat("2026-11-12T11:00:00+00:00")),
        ):
            with self.subTest(recover=recover), tempfile.TemporaryDirectory() as temp:
                repo = Path(temp)
                (repo / "config").mkdir()
                (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
                build(repo, date(2026, 11, 10))

                def no_kr_closes(config, region, existing, now):
                    sources = {name: Source(missing=("kospi", "kosdaq"), day=target,
                                            previous=date(2026, 11, 10))
                               for name in ("yahoo", "naver")}
                    return collect(config, region, existing, now, adapters=sources)

                self.assertEqual(refresh(repo, "kr", now, no_kr_closes, recover=recover,
                                         report_date=target, news_learning_mode=True), target)
                doc_path = repo / f"content/daily/{target}.json"
                initial = json.loads(doc_path.read_text())
                self.assertEqual(initial["learningMode"], "news")
                self.assertFalse(any(row["region"] == "kr" for row in initial["indices"]))
                original = (repo / f"reports/daily/{target}.html").read_bytes()
                self.assertEqual(refresh(repo, "kr", now, collect, recover=recover,
                                         report_date=target, news_learning_mode=True), target)
                latest = dated_study(repo, target)
                self.assertEqual(latest["revision"], 1)
                self.assertEqual({row["id"] for row in latest["indices"] if row["region"] == "kr"},
                                 {"kospi", "kosdaq"})
                self.assertEqual((repo / f"reports/daily/{target}.html").read_bytes(), original)

    def test_managed_past_recovery_updates_each_dashboard_index_by_date(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            target = date(2026, 11, 11)
            now = datetime.fromisoformat("2026-11-12T11:00:00+00:00")
            build(repo, date(2026, 11, 10))
            path = repo / "data/public-market.json"
            dashboard = json.loads(path.read_text())
            older = collect(configuration(), "kr", now=now - timedelta(days=2))
            newer = collect(configuration(), "kr", now=now)
            us = collect(configuration(), "us")
            dashboard.update(
                reportDate="2026-11-12",
                indices=[older["indices"][0], newer["indices"][1]] + us["indices"],
                marketStatus=[older["marketStatus"][0], newer["marketStatus"][1]] + us["marketStatus"],
            )
            path.write_text(json.dumps(dashboard))

            def yahoo_only(config, region, existing, now):
                previous = date(2026, 11, 10)
                sources = {"yahoo": Source(day=target, previous=previous),
                           "naver": Source(missing=("kospi", "kosdaq"), day=target, previous=previous)}
                return collect(config, region, existing, now, adapters=sources)

            self.assertEqual(refresh(repo, "kr", now, yahoo_only, recover=True, report_date=target), target)
            provisional = json.loads(path.read_text())
            self.assertEqual(provisional["indices"][0]["asOf"], str(target))
            self.assertFalse(provisional["indices"][0]["verified"])
            self.assertEqual(refresh(repo, "kr", now, collect, recover=True, report_date=target), target)
            updated = json.loads(path.read_text())
            self.assertEqual(updated["reportDate"], "2026-11-12")
            self.assertEqual(updated["indices"][0]["asOf"], str(target))
            self.assertTrue(updated["indices"][0]["verified"])
            self.assertEqual(updated["marketStatus"][0]["expectedAsOf"], str(target))
            self.assertEqual(updated["indices"][1:], dashboard["indices"][1:])
            self.assertEqual(updated["marketStatus"][1:], dashboard["marketStatus"][1:])

    def test_kr_morning_slot_backfills_older_gap_without_replacing_latest(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            for day in (6, 9, 10, 12):
                build(repo, date(2026, 11, day))
            latest_original = (repo / "reports/daily/2026-11-12.html").read_bytes()
            morning = datetime.fromisoformat("2026-11-12T22:40:00+00:00")
            refresh(repo, "kr", morning, collect, recover=True)
            archive = json.loads((repo / "reports/index.json").read_text())
            self.assertEqual([row["date"] for row in archive],
                             ["2026-11-12", "2026-11-11", "2026-11-10",
                              "2026-11-09", "2026-11-06"])
            self.assertEqual((repo / "reports/daily/2026-11-12.html").read_bytes(), latest_original)
            latest = (repo / "reports/latest.html").read_bytes()
            self.assertIn(b"2026-11-12", latest)
            self.assertTrue((repo / "reports/daily/2026-11-11.html").exists())
            refresh(repo, "kr", morning + timedelta(minutes=15), collect, recover=True)
            self.assertEqual(len(json.loads((repo / "reports/index.json").read_text())), 5)
            self.assertEqual((repo / "reports/latest.html").read_bytes(), latest)

    def test_kr_study_excludes_stale_us_snapshot_when_us_slots_were_missed(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            refresh(repo, "us", MORNING, collect)
            # By Friday evening in Seoul, the completed U.S. session is Nov 5.
            # The Nov 4 cached dashboard values must stay dated Nov 4 and
            # must not enter the new study note as the currently expected close.
            kr_now = datetime.fromisoformat("2026-11-06T09:00:00+00:00")
            refresh(repo, "kr", kr_now, collect)
            doc = json.loads((repo / "content/daily/2026-11-06.json").read_text())
            self.assertFalse(any(row["region"] == "us" for row in doc["indices"]))
            us = [state for state in doc["marketStatus"] if state["region"] == "us"]
            self.assertEqual({state["expectedAsOf"] for state in us}, {"2026-11-05"})
            self.assertEqual({state["status"] for state in us}, {"missing"})
            live = json.loads((repo / "data/public-market.json").read_text())
            self.assertEqual({row["asOf"] for row in live["indices"] if row["region"] == "us"},
                             {"2026-11-04"})

    def test_overlapping_fast_forward_publish_preserves_both_regions(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            remote, kr, us = (base / name for name in ("remote.git", "kr", "us"))
            git(base, "init", "--bare", "--initial-branch=main", str(remote))
            git(base, "clone", str(remote), str(kr))
            git(kr, "config", "user.name", "Fixture")
            git(kr, "config", "user.email", "fixture@example.invalid")
            (kr / "scripts").mkdir()
            for name in ("build_public_reports.py", "section02_news.py", "reviewed_news.py", "news_learning.py", "market_close.py", "market_sources.py", "collect_close.py"):
                shutil.copy(ROOT / "scripts" / name, kr / "scripts")
            shutil.copy(ROOT / "scripts/refresh_public_market.py", kr / "scripts/refresh_impl.py")
            (kr / "scripts/refresh_public_market.py").write_text(
                "from datetime import datetime\n"
                "import sys\n"
                "from refresh_impl import ROOT, refresh, collect_region\n"
                "from market_sources import Bar\n"
                "class Feed:\n"
                "    def fetch(self, instrument, target):\n"
                "        return [Bar('2026-11-04', 100), Bar('2026-11-05', 101)]\n"
                "def collect(config, region, existing, now):\n"
                "    return collect_region(config, region, existing, now, "
                "{'yahoo': Feed(), 'naver': Feed()}, verified_clock=lambda: now)\n"
                "refresh(ROOT, sys.argv[-1], datetime.fromisoformat('2026-11-05T09:00:00+00:00'), collect)\n"
            )
            (kr / "config").mkdir()
            shutil.copy(ROOT / "config/market-sources.json", kr / "config/market-sources.json")
            # An isolated Git concurrency fixture must never request live prices.
            isolated = json.loads((kr / "config/market-sources.json").read_text())
            isolated["providers"]["fred"].update(enabled=False, collectionAllowed=False)
            (kr / "config/market-sources.json").write_text(json.dumps(isolated))
            git(kr, "add", ".")
            git(kr, "commit", "-m", "baseline")
            git(kr, "push", "origin", "main")
            git(base, "clone", str(remote), str(us))
            git(us, "config", "user.name", "Fixture")
            git(us, "config", "user.email", "fixture@example.invalid")

            def concurrent_us(attempt):
                if attempt == 0:
                    publish(us, region="us")

            publish(kr, region="kr", before_push=concurrent_us)
            head = git(remote, "rev-parse", "main")
            self.assertEqual(publish(kr, region="kr"), head)
            self.assertEqual(publish(us, region="us"), head)
            self.assertEqual(git(remote, "rev-list", "--count", "main"), "3")
            snapshot = json.loads(git(remote, "show", "main:data/public-market.json"))
            self.assertEqual([row["region"] for row in snapshot["marketStatus"]], ["kr", "kr", "us", "us"])
            self.assertEqual({row["id"] for row in snapshot["indices"]}, {"kospi", "kosdaq"})
            self.assertEqual(len(json.loads(git(remote, "show", "main:reports/index.json"))), 1)

    def test_us_publication_commits_revision_and_archive_without_replacing_original(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            remote, repo = base / "remote.git", base / "repo"
            git(base, "init", "--bare", "--initial-branch=main", str(remote))
            git(base, "clone", str(remote), str(repo))
            git(repo, "config", "user.name", "Fixture")
            git(repo, "config", "user.email", "fixture@example.invalid")
            build(repo, DAY)
            (repo / "scripts").mkdir()
            for name in ("build_public_reports.py", "section02_news.py", "reviewed_news.py", "news_learning.py", "market_close.py", "market_sources.py", "collect_close.py"):
                shutil.copy(ROOT / "scripts" / name, repo / "scripts")
            shutil.copy(ROOT / "scripts/refresh_public_market.py", repo / "scripts/refresh_impl.py")
            (repo / "scripts/refresh_public_market.py").write_text(
                "from datetime import datetime\n"
                "from refresh_impl import ROOT, refresh, collect_region\n"
                "from market_sources import Bar\n"
                "class Feed:\n"
                "    def fetch(self, instrument, target):\n"
                "        return [Bar('2026-11-03', 100), Bar('2026-11-04', 101)]\n"
                "now = datetime.fromisoformat('2026-11-04T23:00:00+00:00')\n"
                "def collect(config, region, existing, now):\n"
                "    return collect_region(config, region, existing, now, "
                "{'yahoo': Feed(), 'fred': Feed()}, verified_clock=lambda: now)\n"
                "refresh(ROOT, 'us', now, collect)\n"
            )
            (repo / "config").mkdir()
            (repo / "config/market-sources.json").write_text(json.dumps(configuration()))
            git(repo, "add", ".")
            git(repo, "commit", "-m", "baseline")
            git(repo, "push", "origin", "main")
            original_paths = (f"reports/daily/{DAY}.html", f"content/daily/{DAY}.json")
            originals = [git(remote, "rev-parse", f"main:{path}") for path in original_paths]

            head = publish(repo, region="us")
            archive = json.loads(git(remote, "show", "main:reports/index.json"))
            self.assertEqual([entry["url"] for entry in archive], [f"daily/{DAY}-r001.html"])
            self.assertIn("101.00", git(remote, "show", f"main:reports/daily/{DAY}-r001.html"))
            self.assertIn("101.00", git(remote, "show", "main:reports/latest.html"))
            revision = json.loads(git(remote, "show", f"main:content/daily/{DAY}-r001.json"))
            self.assertEqual({row["id"] for row in revision["indices"]}, {"sp500", "nasdaq"})
            self.assertEqual([git(remote, "rev-parse", f"main:{path}") for path in original_paths], originals)
            self.assertEqual(publish(repo, region="us"), head)


    def test_missing_all_korean_closes_requests_ray_then_publishes_partial_close(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/market-sources.json").write_text(json.dumps(configuration()))
            now = datetime.fromisoformat("2026-11-16T09:00:00+00:00")

            def missing(config, region, existing, now):
                target, previous, _ = session_close("XKRX", now, REVIEWED)
                return collect(config, region, existing, now, {
                    "yahoo": Source(missing=("kospi", "kosdaq"), day=target, previous=previous),
                    "naver": Source(missing=("kospi", "kosdaq"), day=target, previous=previous),
                })

            def news(root, day, cutoff):
                self.assertEqual(day, date(2026, 11, 16))
                self.assertEqual(cutoff.isoformat(), "2026-11-16T18:00:00+09:00")
                return {"status": "pending", "issues": [],
                        "window": {"after": "2026-11-13T18:30:00+09:00",
                                   "through": cutoff.isoformat()}}

            with redirect_stdout(io.StringIO()) as log:
                refresh(root, "kr", now, missing,
                        news=news,
                        news_slot=time(18))
            self.assertIn("Publication 2026-11-16: created; Korean closes: unavailable", log.getvalue())
            original_path = root / "content/daily/2026-11-16.json"
            initial = original_path.read_bytes()
            self.assertFalse(json.loads(initial)["indices"])

            def partial(config, region, existing, now):
                target, previous, _ = session_close("XKRX", now, REVIEWED)
                return collect(config, region, existing, now, {
                    "yahoo": Source(missing=("kosdaq",), day=target, previous=previous),
                    "naver": Source(missing=("kospi", "kosdaq"), day=target, previous=previous),
                })
            refresh(root, "kr", now + timedelta(minutes=15), partial,
                    news=lambda *args: self.fail("Existing news must be preserved"), news_slot=time(18, 15))
            doc = json.loads((root / "content/daily/2026-11-16-r001.json").read_text())
            self.assertEqual([r["id"] for r in doc["indices"]], ["kospi"])
            self.assertEqual(doc["indices"][0]["verificationStatus"], "pending")
            page = root / "reports/daily/2026-11-16.html"
            self.assertIn("확인 대기", page.read_text())
            self.assertEqual(page.read_text().count('class="eyebrow">SECTION '), 4)
            original = page.read_bytes()
            refresh(root, "kr", now + timedelta(minutes=47), missing,
                    news=lambda *args: self.fail("Repeated run must not collect news"))
            self.assertEqual(page.read_bytes(), original)
            self.assertEqual(len(list(page.parent.glob("*-r*.html"))), 1)

            morning = datetime.fromisoformat("2026-11-16T22:40:00+00:00")
            for earlier in (10, 11, 12, 13):
                build(root, date(2026, 11, earlier), market=collect(
                    configuration(), "kr", now=datetime.fromisoformat(f"2026-11-{earlier}T09:00:00+00:00")))
            refresh(root, "kr", morning, collect, recover=True,
                    news=lambda *args: self.fail("Supplement must preserve original news"))
            revised = json.loads((root / "content/daily/2026-11-16-r002.json").read_text())
            self.assertEqual(revised["section02"], doc["section02"])
            self.assertEqual(revised["lesson"], doc["lesson"])
            self.assertEqual(revised["firstPublishedAt"], doc["firstPublishedAt"])
            self.assertEqual(revised["closeSupplementedAt"], morning.isoformat())
            self.assertEqual({r["id"] for r in revised["indices"]}, {"kospi", "kosdaq"})
            self.assertTrue(all(r["verified"] for r in revised["indices"]))
            self.assertEqual(page.read_bytes(), original)
            refresh(root, "kr", morning + timedelta(minutes=15), collect, recover=True)
            self.assertEqual(len(list(page.parent.glob("2026-11-16-r*.html"))), 2)
            self.assertEqual(original_path.read_bytes(), initial)
            self.assertEqual(len(json.loads((root / "reports/index.json").read_text())), 5)

    def test_morning_supplements_older_pending_report_without_replacing_latest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/market-sources.json").write_text(json.dumps(configuration()))
            for day in (5, 6, 9, 10):
                market = collect(configuration(), "kr",
                                 now=datetime.fromisoformat(f"2026-11-{day:02d}T09:00:00+00:00"))
                if day == 6:
                    market["indices"] = []
                    for state in market["marketStatus"]:
                        state.update(status="missing", message="확인 대기")
                    market["firstPublishedAt"] = "2026-11-06T09:00:00+00:00"
                build(root, date(2026, 11, day), market=market)
            latest = (root / "reports/latest.html").read_bytes()
            dashboard = json.loads((root / "data/public-market.json").read_text())
            original = (root / "reports/daily/2026-11-06.html").read_bytes()
            morning = datetime.fromisoformat("2026-11-10T22:40:00+00:00")
            with redirect_stdout(io.StringIO()) as log:
                refresh(root, "kr", morning, collect, recover=True)
            self.assertIn("Publication 2026-11-10: already_published", log.getvalue())
            revision = json.loads((root / "content/daily/2026-11-06-r001.json").read_text())
            self.assertTrue(all(r["asOf"] == "2026-11-06" for r in revision["indices"]))
            self.assertEqual(revision["closeSupplementedAt"], morning.isoformat())
            self.assertEqual((root / "reports/latest.html").read_bytes(), latest)
            self.assertEqual((root / "reports/daily/2026-11-06.html").read_bytes(), original)
            after = json.loads((root / "data/public-market.json").read_text())
            self.assertEqual(after["indices"], dashboard["indices"])
            self.assertEqual(after["reportDate"], "2026-11-10")

    def test_partial_korean_close_does_not_hide_missing_market(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/market-sources.json").write_text(json.dumps(configuration()))
            now = datetime.fromisoformat("2026-11-04T09:00:00+00:00")

            def partial(config, region, existing, now):
                return collect(config, region, existing, now, {
                    "yahoo": Source(missing=("kosdaq",)), "naver": Source(missing=("kosdaq",)),
                })

            refresh(root, "kr", now, partial)
            doc = json.loads((root / "content/daily/2026-11-04.json").read_text())
            self.assertEqual([row["id"] for row in doc["indices"]], ["kospi"])
            page = (root / "reports/daily/2026-11-04.html").read_text()
            self.assertIn("KOSDAQ", page)
            self.assertIn("확인 대기", page)

    def test_publication_verifies_output_instead_of_trusting_builder_exit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/market-sources.json").write_text(json.dumps(configuration()))
            now = datetime.fromisoformat("2026-11-04T09:00:00+00:00")
            with patch("scripts.refresh_public_market.build"):
                with self.assertRaises((RuntimeError, FileNotFoundError)):
                    refresh(root, "kr", now, collect)


    def test_no_domestic_close_after_1900_publishes_study_with_ray_request(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config/market-sources.json").write_text(json.dumps(configuration()))
            now = datetime.fromisoformat("2026-11-16T10:00:00+00:00")
            def missing(config, region, existing, now):
                target, previous, _ = session_close("XKRX", now, REVIEWED)
                return collect(config, region, existing, now, {
                    key: Source(missing=("kospi", "kosdaq"), day=target, previous=previous)
                    for key in ("yahoo", "naver")})
            with redirect_stdout(io.StringIO()) as log:
                refresh(root, "kr", now, missing)
            self.assertIn("국내 종가가 확보되지 않아서, Ray가 직접 확인해서 알려줘.", log.getvalue())
            self.assertIn("19:00 KST domestic close publication target missed", log.getvalue())
            self.assertTrue((root / "reports/daily/2026-11-16.html").exists())
            self.assertFalse(json.loads((root / "content/daily/2026-11-16.json").read_text())["indices"])

    def test_each_single_source_publishes_then_cross_checks(self):
        from scripts.refresh_public_market import dated_study
        for source in ("naver", "yahoo"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                (root / "config").mkdir()
                cfg = configuration()
                self.assertTrue(cfg["providers"]["naver"]["publicProvisionalClose"])
                (root / "config/market-sources.json").write_text(json.dumps(cfg))
                at = datetime.fromisoformat("2026-11-04T08:07:00+00:00")

                def single(config, region, existing, now):
                    return collect(config, region, existing, now, {
                        key: Source(missing=("kosdaq",) if key == source else ("kospi", "kosdaq"))
                        for key in ("naver", "yahoo")
                    })

                refresh(root, "kr", at, single, news_slot=time(17, 7))
                original_json = root / f"content/daily/{DAY}.json"
                original_html = root / f"reports/daily/{DAY}.html"
                original = original_json.read_bytes(), original_html.read_bytes()
                doc = json.loads(original[0])
                self.assertEqual([row["id"] for row in doc["indices"]], ["kospi"])
                self.assertEqual(doc["indices"][0]["source"], cfg["providers"][source]["sourceUrls"]["kospi"])
                self.assertEqual(doc["indices"][0]["verificationStatus"], "pending")
                self.assertIn("교차 검증 전", original_html.read_text())
                self.assertIn("KOSDAQ", original_html.read_text())
                self.assertIn("확인 대기", original_html.read_text())
                refresh(root, "kr", at + timedelta(hours=1), collect)
                revised = dated_study(root, DAY)
                self.assertEqual(revised["revision"], 1)
                self.assertEqual(revised["lesson"], doc["lesson"])
                self.assertTrue(all(row["verified"] for row in revised["indices"]))
                self.assertEqual(len(revised["indices"]), 2)
                self.assertEqual((original_json.read_bytes(), original_html.read_bytes()), original)
                self.assertIn("교차 검증 완료", (root / f"reports/daily/{DAY}-r001.html").read_text())
