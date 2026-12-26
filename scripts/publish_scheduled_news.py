"""Read date-scoped reviewed JSON as data; reuse the news-only publication path."""
import json
import os
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

if __package__:
    from . import reviewed_news
    from .market_close import session_close
    from .publish_public_study import git, publish, write_run_outputs
    from .refresh_public_market import dated_study, REVISION_WINDOW
    from .section02_news import KST, LAST_SLOT
else:
    import reviewed_news
    from market_close import session_close
    from publish_public_study import git, publish, write_run_outputs
    from refresh_public_market import dated_study, REVISION_WINDOW
    from section02_news import KST, LAST_SLOT

INBOX_REF = "refs/heads/news-review-inbox"
MAX_BYTES = 64 * 1024


def validate_payload(raw, day, previous, now):
    """The producer attests editorial review through the actual KST cutoff."""
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Inbox file too large")
    obj = json.loads(raw)
    cutoff = datetime.combine(day, LAST_SLOT, KST)
    after = datetime.combine(previous, LAST_SLOT, KST)
    if (not isinstance(obj, dict) or set(obj) !=
            {"schemaVersion", "reportDate", "cutoff", "reviewedAt", "articles"}
            or type(obj["schemaVersion"]) is not int or obj["schemaVersion"] != 1
            or obj["reportDate"] != day.isoformat()):
        raise ValueError("Inbox date/schema mismatch")
    reviewed_at = datetime.fromisoformat(obj["reviewedAt"])
    declared_cutoff = datetime.fromisoformat(obj["cutoff"])
    if (declared_cutoff.utcoffset() is None or declared_cutoff != cutoff
            or reviewed_at.utcoffset() is None or not cutoff <= reviewed_at <= now):
        raise ValueError("Inbox review timestamp/cutoff mismatch")
    rows = obj["articles"]
    if not isinstance(rows, list) or len(rows) > 2:
        raise ValueError("Inbox article count invalid")
    urls, events = set(), set()
    for row in rows:
        if (not reviewed_news.editorial_article(row) or not row.get("learning")
                or type(row.get("priority", 1)) is not int or row.get("priority", 1) not in (1, 2, 3)
                or not after < datetime.fromisoformat(row["publishedAt"]) <= cutoff
                or row["source"] in urls or row["eventId"] in events):
            raise ValueError("Inbox article failed editorial/window/duplicate validation")
        urls.add(row["source"])
        events.add(row["eventId"])
    return rows


def read_payload(repo, head, day, previous, now):
    object_name = f"{head}:reviewed/{day.isoformat()}.json"
    size = git(repo, "cat-file", "-s", object_name, check=False)
    if size.returncode:
        return None
    kind = git(repo, "cat-file", "-t", object_name, check=False)
    if kind.returncode or kind.stdout.strip() != "blob" or int(size.stdout) > MAX_BYTES:
        raise ValueError("Inbox object is not a bounded blob")
    return validate_payload(git(repo, "cat-file", "blob", object_name).stdout, day, previous, now)


def eligible_days(root, now):
    """Only existing news-led manuscripts for completed, recently reviewed XKRX sessions."""
    today = now.astimezone(KST).date()
    config = json.loads((root / "config/market-sources.json").read_text())
    for offset in reversed(range(REVISION_WINDOW + 1)):
        day = today - timedelta(days=offset)
        cutoff = datetime.combine(day, LAST_SLOT, KST)
        if now < cutoff:
            continue
        current = dated_study(root, day)
        if (current or {}).get("learningMode") != "news":
            continue
        if len(current.get("section02", {}).get("issues", [])) >= 2:
            continue
        completed, previous, _ = session_close("XKRX", cutoff, config["calendarReviewedThrough"])
        if completed == day:
            yield day, previous


def run(repo, now, fallback=None):
    # Fetch the branch by exact ref, then pin its commit. Never check out or execute it.
    fetched = git(repo, "fetch", "--no-tags", "origin", INBOX_REF, check=False)
    head = None if fetched.returncode else git(repo, "rev-parse", "FETCH_HEAD").stdout.strip()
    if head is None:
        print("::warning::Reviewed news inbox unavailable; preserving existing news fallback")
    changed = False
    # Reuse the existing approved main config for the original scheduled target.
    # Inbox-only dates are attempted only when a valid nonempty delivery exists.
    for day, previous in eligible_days(repo, now):
        rows = None
        if head:
            try:
                rows = read_payload(repo, head, day, previous, now)
            except (ValueError, TypeError, KeyError, OSError, RuntimeError):
                print(f"::warning::{day}: reviewed inbox rejected; no inbox content used")
        if not rows and day != fallback:
            continue
        with tempfile.TemporaryDirectory(prefix="market-news-result-") as folder:
            result_file = Path(folder) / "outputs"
            original = os.environ.get("GITHUB_OUTPUT")
            try:
                os.environ["GITHUB_OUTPUT"] = str(result_file)
                publish(repo, news_date=day, auto_news=True, reviewed_rows=rows or ())
                changed |= result_file.exists() and "changed=true" in result_file.read_text().splitlines()
            except (RuntimeError, OSError, ValueError):
                # A later slot can retry this date; still deploy other successful revisions.
                print(f"::warning::{day}: news publication failed; retained for retry")
            finally:
                if original is None:
                    os.environ.pop("GITHUB_OUTPUT", None)
                else:
                    os.environ["GITHUB_OUTPUT"] = original
    write_run_outputs("", None, True, changed=changed)


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Run through the scheduled publication workflow")
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--report-date", type=date.fromisoformat)
    args = parser.parse_args()
    run(Path(__file__).resolve().parents[1], datetime.now(KST), args.report_date)
