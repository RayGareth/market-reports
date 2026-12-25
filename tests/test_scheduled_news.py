"""Focused tests for the new receive-and-publish connection (no live sources)."""
import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from scripts import publish_scheduled_news as scheduled
from scripts.build_public_reports import build

ROOT = Path(__file__).resolve().parents[1]
DAY = date(2026, 12, 28)
PREVIOUS = date(2026, 12, 24)
NOW = datetime.fromisoformat("2026-12-28T18:51:00+09:00")


def payload():
    row = {
        "source": "https://www.yna.co.kr/view/AKR20261228000000000",
        "sourceName": "연합뉴스", "publishedAt": "2026-12-28T18:30:00+09:00",
        "region": "kr", "priority": 3, "topic": "sample_topic",
        "eventId": "synthetic-learning-20261228", "title": "합성 시험 기사",
        "fact": "합성 사례입니다.", "interpretation": "합성 해석입니다.",
        "study": "합성 학습입니다.", "verified": True,
        "learning": {
            "lessons": [
                {"term": "개념 가", "meaning": "의미 가", "connection": "연결 가", "example": "사례 가"},
                {"term": "개념 나", "meaning": "의미 나", "connection": "연결 나", "example": "사례 나"}],
            "quizzes": [
                {"term": "개념 가", "question": "합성 문제 가?", "options": ["보기 가", "보기 나"],
                 "answer": 0, "explanation": "설명 가"},
                {"term": "개념 나", "question": "합성 문제 나?", "options": ["보기 다", "보기 라"],
                 "answer": 1, "explanation": "설명 나"}]}}
    return {"schemaVersion": 1, "reportDate": str(DAY),
            "cutoff": "2026-12-28T18:30:00+09:00",
            "reviewedAt": "2026-12-28T18:45:00+09:00", "articles": [row]}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True,
                                   stderr=subprocess.DEVNULL).strip()


class ScheduledNewsTests(unittest.TestCase):
    def check_payload(self, obj):
        return scheduled.validate_payload(json.dumps(obj), DAY, PREVIOUS, NOW)

    def test_cutoff_inclusive_and_delayed_receipt(self):
        self.assertEqual(self.check_payload(payload()), payload()["articles"])

    def test_bad_date_cutoff_timestamp_and_oversize_rejected(self):
        for key, value in (
            ("reportDate", "2026-12-29"), ("cutoff", "2026-12-28T18:37:00+09:00"),
            ("reviewedAt", "2026-12-28T18:29:59+09:00"),
            ("reviewedAt", "2026-12-28T18:52:00+09:00"), ("reviewedAt", "2026-12-28T18:45:00"),
            ("schemaVersion", True), ("articles", "x" * 65536),
        ):
            obj = payload()
            obj[key] = value
            with self.subTest(key=key, value=str(value)[:60]), self.assertRaises(ValueError):
                self.check_payload(obj)

    def test_invalid_article_source_verification_quiz_and_duplicate_rejected(self):
        for key, value in (
            ("source", "https://example.invalid/article"), ("verified", False),
            ("publishedAt", "2026-12-28T18:30:01+09:00"),
            ("publishedAt", "2026-12-24T18:30:00+09:00"), ("learning", {}),
            ("priority", True),
        ):
            obj = payload()
            obj["articles"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check_payload(obj)
        obj = payload()
        obj["articles"].append(copy.deepcopy(obj["articles"][0]))
        with self.assertRaises(ValueError):
            self.check_payload(obj)

    def test_slot_routes_even_without_close_recovery_and_calendar_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            shutil.copy(ROOT / "config/market-sources.json", root / "config")
            with patch.object(scheduled, "dated_study", side_effect=lambda _, day: (
                    {"learningMode": "news"} if day in {DAY, date(2026, 12, 25), date(2026, 12, 26)} else None)):
                days = dict(scheduled.eligible_days(root, NOW))
                self.assertEqual(days[DAY], PREVIOUS)
                self.assertNotIn(date(2026, 12, 25), days)
                self.assertNotIn(date(2026, 12, 26), days)
                self.assertNotIn(DAY, dict(scheduled.eligible_days(root, NOW.replace(hour=18, minute=29))))
        check = (ROOT / ".github/workflows/check-publication.yml").read_text()
        publish = (ROOT / ".github/workflows/publish-study.yml").read_text()
        reusable = (ROOT / ".github/workflows/publish-reviewed-news.yml").read_text()
        self.assertIn("needs.recover.result == 'skipped'", check)
        self.assertIn("uses: ./.github/workflows/publish-reviewed-news.yml", check)
        self.assertIn("inputs.conditional_mode == ''", publish)
        self.assertNotIn("cron:", reusable)
        self.assertIn("needs.news.outputs.changed == 'true'", reusable)

    def test_late_inbox_to_revision_with_real_local_git_and_no_republication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote, repo = root / "remote.git", root / "worker"
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
            subprocess.run(["git", "clone", "-q", str(remote), str(repo)], check=True,
                           stderr=subprocess.DEVNULL)
            git(repo, "checkout", "-b", "main")
            git(repo, "config", "user.name", "Synthetic test")
            git(repo, "config", "user.email", "test@example.invalid")
            shutil.copytree(ROOT / "scripts", repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(ROOT / "config", repo / "config")
            (repo / "config/reviewed-economic-news.json").write_text("[]")
            # Keep the real selector/validators: replace only external official RSS fetch.
            selector = repo / "scripts/section02_news.py"
            selector.write_text(selector.read_text().replace(
                "collect(args.after, args.through, args.seen, reviewed_path=reviewed,",
                'collect(args.after, args.through, args.seen, fetch=lambda _: "<rss/>", reviewed_path=reviewed,'))
            # Freeze the subprocess clock for reproducibility on any execution date.
            refresh = repo / "scripts/refresh_public_market.py"
            refresh.write_text(refresh.read_text().replace(
                "refresh_dated_news(ROOT, args.news_date, news_learning_mode=True,",
                f"refresh_dated_news(ROOT, args.news_date, now=datetime.fromisoformat('{NOW.isoformat()}'), news_learning_mode=True,"))
            build(repo, DAY, market={"indices": [], "marketStatus": [],
                                    "firstPublishedAt": "2026-12-28T17:10:00+09:00"}, news_learning_mode=True)
            original = (repo / f"reports/daily/{DAY}.html").read_bytes()
            git(repo, "add", ".")
            git(repo, "commit", "-m", "Initial published study")
            git(repo, "push", "origin", "main")
            initial = git(repo, "rev-parse", "HEAD")
            git(repo, "checkout", "--orphan", "news-review-inbox")
            git(repo, "rm", "-rf", ".")
            (repo / "reviewed").mkdir()
            (repo / f"reviewed/{DAY}.json").write_text(json.dumps(payload()))
            # An unrelated file on the inbox ref must never enter main.
            (repo / "untrusted-code.py").write_text("raise RuntimeError('never execute')")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "Synthetic late delivery")
            git(repo, "push", "origin", "news-review-inbox")
            git(repo, "checkout", "main")
            output = root / "output"
            with patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}):
                scheduled.run(repo, NOW)
                self.assertEqual(output.read_text(), "changed=true\n")
                output.unlink()
                scheduled.run(repo, NOW)
                self.assertEqual(output.read_text(), "changed=false\n")
            git(repo, "pull", "--ff-only", "origin", "main")
            self.assertEqual(git(repo, "rev-list", "--count", f"{initial}..HEAD"), "1")
            self.assertEqual((repo / f"reports/daily/{DAY}.html").read_bytes(), original)
            revised = json.loads((repo / f"content/daily/{DAY}-r001.json").read_text())
            self.assertEqual(revised["section02"]["issues"][0]["eventId"], payload()["articles"][0]["eventId"])
            self.assertEqual(revised["indices"], [])
            self.assertEqual((repo / "config/reviewed-economic-news.json").read_text(), "[]")
            self.assertFalse((repo / "untrusted-code.py").exists())
            self.assertFalse((repo / "reviewed").exists())
            self.assertIn("정답 및 해설 확인", (repo / f"reports/daily/{DAY}-r001.html").read_text())


if __name__ == "__main__":
    unittest.main()
