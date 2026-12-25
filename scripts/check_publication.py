"""Read-only observation of the domestic report on main and public Pages."""
import json
import os
import re
from datetime import datetime, time, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

if __package__:
    from .market_close import session_close
    from .build_public_reports import approved, pending_public_close
    from .section02_news import KST
else:
    from market_close import session_close
    from build_public_reports import approved, pending_public_close
    from section02_news import KST

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_SITE = "https://raygareth.github.io/market-reports/"
PAGES = PUBLIC_SITE + "reports/"


def target_date(now):
    day = now.date()
    if now.time() < time(18, 50):
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def download_site(path):
    with urlopen(PUBLIC_SITE + path, timeout=6) as response:
        return response.read().decode("utf-8")


def download(path):
    return download_site("reports/" + path)


def publication_state(root, day, fetch=download):
    """Match the production archive and the exact dated file against main."""
    if not (root / "content/daily" / f"{day}.json").is_file():
        return "no_manuscript"
    entries = json.loads((root / "reports/index.json").read_text())
    local = next((row["url"] for row in entries if row["date"] == day), None)
    if not local or not re.fullmatch(rf"daily/{re.escape(day)}(?:-r[0-9]+)?\.html", local):
        raise ValueError(f"Invalid main archive entry for {day}")
    expected = (root / "reports" / local).read_text()
    try:
        index = json.loads(fetch("index.json"))
        if not isinstance(index, list):
            return "unknown"
        public = next((row["url"] for row in index if row["date"] == day), None)
        return "current" if public == local and fetch(local) == expected else "stale"
    except HTTPError as error:
        return "stale" if error.code == 404 else "unknown"
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"


class PublicationPending(ValueError):
    """The requested edition is not yet present at the observation time."""


def check(root, day, fetch):
    manuscript = root / "content/daily" / f"{day}.json"
    if not manuscript.exists():
        raise PublicationPending("main: first manuscript missing")
    if json.loads(manuscript.read_text())["date"] != day:
        raise ValueError("main: manuscript date mismatch")
    local = json.loads((root / "reports/index.json").read_text())
    if not any(item["date"] == day for item in local):
        raise ValueError("main: archive entry missing")
    public = json.loads(fetch("index.json"))
    entry = next((item for item in public if item["date"] == day), None)
    if not entry:
        raise PublicationPending("Pages: dated archive entry missing")
    if not re.fullmatch(rf"daily/{day}(?:-r[0-9]+)?\.html", entry["url"]):
        raise ValueError("Pages: invalid dated archive link")
    # Read the exact edition referenced by the public archive. A learning-only
    # first edition may be visible while a close-bearing revision is still deploying.
    html = root / "reports" / entry["url"]
    edition = root / "content/daily" / (html.stem + ".json")
    if not html.is_file() or not edition.is_file():
        raise ValueError("main: public edition missing")
    doc = json.loads(edition.read_text())
    if doc["date"] != day:
        raise ValueError("main: public edition date mismatch")
    expected = html.read_text()
    title = f"<title>{day} | Market Daily</title>"
    visible = fetch(entry["url"])
    if title not in visible:
        raise ValueError(f"Pages: report date mismatch in {entry['url']}")
    if visible != expected:
        raise ValueError(f"Pages: public edition mismatch in {entry['url']}")
    expected_alias = root / "reports/latest.html"
    if expected_alias.exists():
        try:
            if fetch("latest.html") != expected_alias.read_text():
                print("::warning::Pages latest alias differs from main; dated edition was verified")
        except (OSError, ValueError):
            print("::warning::Pages latest alias is unobservable; dated edition was verified")
    else:
        # Retain support for callers working with a standalone dated fixture.
        alias = expected.replace('href="../../', 'href="../').replace('src="../../', 'src="../')
        if fetch("latest.html") != alias:
            raise ValueError("Pages: public edition mismatch in latest.html")
    return any(row.get("id") in {"kospi", "kosdaq"} and row.get("region") == "kr"
               and row.get("asOf") == day and (approved(row) or pending_public_close(row))
               for row in doc.get("indices", []))


def observe(now):
    day = target_date(now)
    config = json.loads((ROOT / "config/market-sources.json").read_text())
    slot = datetime.combine(day, time(18, 50), KST)
    completed, _, _ = session_close("XKRX", slot, config["calendarReviewedThrough"])
    if completed != day:
        print(f"{day}: no completed Korean session at check time")
        return
    try:
        has_close = check(ROOT, day.isoformat(), download)
    except PublicationPending as pending:
        observed = datetime.now(KST)
        report_pending(day, observed, str(pending))
        return
    except HTTPError as error:
        status = "stale" if error.code == 404 else "unknown"
        report_pending(day, datetime.now(KST), f"publication_state={status}; HTTP {error.code}")
        return
    except (URLError, OSError, ValueError) as error:
        report_pending(day, datetime.now(KST), f"publication_state=unknown; {error}")
        return
    observed = datetime.now(KST)
    if not has_close:
        report_pending(day, observed, "public study visible; domestic closing prices unavailable")
        return
    timing = ("confirmed by 19:00" if observed <= datetime.combine(day, time(19), KST)
              else "checked after deadline; first public time unknown")
    print(f"{day}: actual public report contains a domestic close; publicly visible at {observed.isoformat()}; {timing}")


def recovery_request(root, now, fetch=download):
    config = json.loads((root / "config/market-sources.json").read_text())
    observed_day = target_date(now)
    today = now.astimezone(KST).date()
    completed, _, _ = session_close("XKRX", now, config["calendarReviewedThrough"])
    for day in dict.fromkeys((observed_day, today)):
        if day > completed:
            continue
        slot = min(now, datetime.combine(day, time(18, 50), KST))
        if session_close("XKRX", slot, config["calendarReviewedThrough"])[0] != day:
            continue
        state = publication_state(root, day.isoformat(), fetch)
        if state == "no_manuscript":
            return day, "publish"
        if state == "stale":
            return day, "pages"
        if state == "unknown":
            return None
    return None


def main():
    now = datetime.now(KST)
    observe(now)
    output = os.environ.get("GITHUB_OUTPUT")
    if output and (request := recovery_request(ROOT, now)):
        day, mode = request
        print(f"{day}: conditional publication request; mode={mode}")
        with Path(output).open("a", encoding="utf-8") as stream:
            stream.write(f"report_date={day}\nmode={mode}\n")


def report_pending(day, observed, reason):
    timing = ("before deadline; 19:00 outcome pending"
              if observed < datetime.combine(day, time(19), KST)
              else "at or after deadline; domestic close publication not confirmed at observation")
    print(f"::warning::{day}: {reason}; observed at {observed.isoformat()}; {timing}")


if __name__ == "__main__":
    main()
