"""Focused coverage for the news-led report and dated upgrade."""
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from scripts.build_public_reports import build
from scripts.refresh_public_market import supplement_news
from scripts.section02_news import collect


DAY = date(2026, 11, 30)
AFTER = datetime.fromisoformat("2026-11-27T18:30:00+09:00")
CUTOFF = datetime.fromisoformat("2026-11-30T18:30:00+09:00")
NOW = datetime.fromisoformat("2026-12-01T10:00:00+09:00")
REVIEWED = Path(__file__).resolve().parents[1] / "config/reviewed-economic-news.json"


class NewsLedLearningTests(unittest.TestCase):
    def test_first_edition_waits_for_news_without_legacy_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build(root, DAY, news_learning_mode=True)
            page = (root / f"reports/daily/{DAY}.html").read_text()
            doc = json.loads((root / f"content/daily/{DAY}.json").read_text())
            self.assertNotIn("lesson", doc)
            self.assertEqual(page.count("확인 대기 ·"), 3)
            self.assertNotIn("market-quiz", page)
            self.assertNotIn("분산", page)

    def test_reviewed_story_upgrades_only_the_new_revision(self):
        def news(root, day, cutoff):
            return collect(AFTER, cutoff, fetch=lambda url: "<feed/>",
                           reviewed_path=REVIEWED, require_learning=True)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build(root, DAY, market={"indices": [], "marketStatus": [],
                                     "firstPublishedAt": "2026-11-30T19:17:22+09:00"})
            original = root / f"reports/daily/{DAY}.html"
            original_bytes = original.read_bytes()
            self.assertTrue(supplement_news(root, DAY, CUTOFF, NOW, news, news_learning_mode=True))
            revision = (root / f"reports/daily/{DAY}-r001.html").read_text()
            self.assertEqual(original.read_bytes(), original_bytes)
            self.assertEqual(revision.count("뉴스와 연결해 보기"), 2)
            self.assertEqual(revision.count("정답 및 해설 확인"), 2)
            self.assertIn("설비투자 보조금", revision)
            self.assertIn("부산항만공사 사업 발표", revision)
            self.assertFalse(supplement_news(root, DAY, CUTOFF, NOW, news, news_learning_mode=True))
