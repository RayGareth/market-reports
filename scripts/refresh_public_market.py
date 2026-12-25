#!/usr/bin/env python3
"""Update one regional dashboard snapshot, optionally creating the daily study."""
import argparse
import json
import subprocess
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from . import news_learning
    from .build_public_reports import build, make_doc, validate
    from .section02_news import KST, LAST_SLOT
    from .market_close import CLOSE_READY_GRACE, INSTRUMENTS, MESSAGES, collect_region, session_close
except ImportError:
    import news_learning
    from build_public_reports import build, make_doc, validate
    from section02_news import KST, LAST_SLOT
    from market_close import CLOSE_READY_GRACE, INSTRUMENTS, MESSAGES, collect_region, session_close

ROOT = Path(__file__).resolve().parents[1]
DISPLAY_STATES = {"verified", "single_source"}
REVISION_WINDOW = 7
RAY_CLOSE_REQUEST = "국내 종가가 확보되지 않아서, Ray가 직접 확인해서 알려줘."


def had_dated_korean_close(root, day):
    folder = root / "content/daily"
    manuscripts = [folder / f"{day}.json", *folder.glob(f"{day}-r*.json")]
    return any(row["region"] == "kr" and row["asOf"] == str(day)
               for manuscript in manuscripts if manuscript.is_file()
               for row in json.loads(manuscript.read_text()).get("indices", []))


def study_snapshot(snapshot, config, now):
    """A dated note only includes rows for the session expected at publication."""
    states = []
    for original in snapshot["marketStatus"]:
        state = dict(original)
        if state["region"] == "us":
            # U.S. slots can be delayed independently. A cached verified state
            # must not authorize an earlier close for the new dated note.
            try:
                target, _, close = session_close(
                    INSTRUMENTS[state["id"]]["calendar"], now, config["calendarReviewedThrough"]
                )
            except (KeyError, ValueError):
                state.pop("expectedAsOf", None)
                state.pop("expectedCloseAt", None)
                state.update(status="calendar_unavailable", message=MESSAGES["calendar_unavailable"],
                             collection="not_attempted", crossCheck="not_attempted", publication="pending")
            else:
                expected = target.isoformat()
                if state.get("expectedAsOf") != expected and state["status"] != "source_unavailable":
                    state.update(status="missing", message=MESSAGES["latest_pending"],
                                 collection="not_attempted", crossCheck="not_attempted", publication="pending")
                state.update(expectedAsOf=expected, expectedCloseAt=close.isoformat())
        states.append(state)
    targets = {state["id"]: state.get("expectedAsOf") for state in states if state["status"] in DISPLAY_STATES}
    return {
        "indices": [row for row in snapshot["indices"] if targets.get(row["id"]) == row["asOf"]],
        "marketStatus": states,
    }


def dated_study(root, session_day):
    report = root / "reports/daily" / f"{session_day}.html"
    manuscript = root / "content/daily" / f"{session_day}.json"
    if not report.is_file() or not manuscript.is_file():
        return None
    variants = sorted((root / "content/daily").glob(f"{session_day}-r*.json"))
    return json.loads((variants[-1] if variants else manuscript).read_text())


def prepare_section02(root, day, cutoff, *, news_learning_mode=False):
    """Use published report history and keep source delays off the publication path."""
    pending = {"status": "pending", "issues": []}
    try:
        index = root / 'reports/index.json'
        entries = json.loads(index.read_text()) if index.exists() else []
        after = None
        seen = set()
        for report in sorted(entries, key=lambda item: item['date'], reverse=True):
            if report.get('status') != 'published':
                continue
            report_day = date.fromisoformat(report['date'])
            prior = dated_study(root, report_day)
            if prior is None:
                continue
            news = prior.get('section02', {})
            if report_day == day:
                # A retry keeps the first edition's lower boundary.
                frozen_after = news.get('window', {}).get('after')
                if frozen_after:
                    after = datetime.fromisoformat(frozen_after)
            if news_learning_mode and prior.get('learningMode') == 'news':
                _, quizzes = news_learning.select(news.get('issues', []))
                seen.update(f'question:{news_learning.normalized(quiz["question"])}' for quiz in quizzes)
            seen.update(item['source'] for item in news.get('issues', []))
            seen.update(f"event:{item['eventId']}" for item in news.get('issues', [])
                        if 'eventId' in item)
            if after is None and report_day < day:
                # Existing reports have no news cutoff. Use their last scheduled slot.
                through = news.get('window', {}).get('through')
                after = (datetime.fromisoformat(through) if through
                         else datetime.combine(report_day, LAST_SLOT, KST))
        if after is None:
            after = datetime.combine(day - timedelta(days=1), LAST_SLOT, KST)
        window = {'after': after.isoformat(), 'through': cutoff.isoformat()}
        document = make_doc(day, news_learning_mode=news_learning_mode)
        validate(dict(document, section02={**pending, 'window': window}))
        pending['window'] = window
        command = [sys.executable, str(root / 'scripts/section02_news.py'),
                   window['after'], window['through'], *sorted(seen)]
        if news_learning_mode:
            command.append('--news-learning')
        result = subprocess.run(command,
                                timeout=13, capture_output=True, check=True)
        news = json.loads(result.stdout)
        validate(dict(document, section02=news))
        if news.get('window') != window or any(item['source'] in seen for item in news['issues']):
            raise ValueError('Official news does not match the publication window or history')
        return news
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError) as error:
        pending["outcomes"] = {"collector": "timeout" if isinstance(error, subprocess.TimeoutExpired) else "error"}
        print(f"::warning::Official news unavailable for {day}; continuing daily study")
        return pending


def supplement_news(root, day, cutoff, now, news, *, news_learning_mode=False):
    current = dated_study(root, day)
    previous = (current or {}).get("section02", {})
    window = previous.get("window", {})
    if news_learning_mode:
        if current is None or not current.get("firstPublishedAt"):
            return False
        if any(not item.get("learning") for item in previous.get("issues", [])):
            print(f"News {day}: prior stories need reviewed lessons before this edition can be updated")
            return False
        if not window:
            initial = min(cutoff, datetime.fromisoformat(current["firstPublishedAt"]))
            window = {"through": initial.isoformat()}
            previous = {"issues": [], "outcomes": {}}
    if ("outcomes" not in previous or not window or len(previous["issues"]) >= 2
            or cutoff < datetime.fromisoformat(window["through"])):
        return False
    received = news(root, day, cutoff)
    existing = previous["issues"]
    topics = {item["topic"] for item in existing}
    urls = {item["source"] for item in existing}
    events = {item["eventId"] for item in existing if "eventId" in item}
    additions = [item for item in received["issues"]
                 if (news_learning_mode or item["topic"] not in topics) and item["source"] not in urls
                 and item.get("eventId") not in events][:2 - len(existing)]
    if not additions:
        print(f"Official news {day}: {received.get('outcomes', {})}; added=0")
        return False
    merged = dict(received, issues=existing + additions,
                  concept=previous.get("concept") or received["concept"],
                  firstCutoff=previous.get("firstCutoff", window["through"]),
                  addedAt=now.isoformat())
    build(root, day, write_dashboard=False, news_revision=merged, news_learning_mode=news_learning_mode)
    return True


def revise_dated_study(root, session_day, region, result, recorded_at=None):
    """Append changed closes or a review notice, preserving all previous editions."""
    current = dated_study(root, session_day)
    if current is None:
        return False
    target = session_day.isoformat()
    affected = {
        state["id"]: state for state in result["marketStatus"]
        if state["region"] == region and state.get("expectedAsOf") == target
        and (state["status"] in DISPLAY_STATES
             or state["status"] in {"disagreement", "invalid"})
    }
    candidates = {
        row["id"]: row for row in result["indices"]
        if row["region"] == region and row["asOf"] == target and row["id"] in affected
        and affected[row["id"]]["status"] in DISPLAY_STATES
    }
    merged = {row["id"]: row for row in current.get("indices", [])}
    status_by_id = {state["id"]: state for state in current.get("marketStatus", [])}
    meaningful = ("asOf", "previousAsOf", "close", "changePct", "closeAt",
                  "source", "verificationSource", "verified", "verificationStatus")
    changed = False
    for key, state in affected.items():
        before, after = merged.get(key, {}), candidates.get(key)
        if before.get("verified") is True and before["asOf"] == target and (
            after is None or after.get("verified") is not True
        ):
            continue
        prior_status = status_by_id.get(key, {})
        if state["status"] in {"disagreement", "invalid"}:
            if before.get("verificationStatus") == "pending" and before["asOf"] == target:
                del merged[key]
            elif prior_status.get("status") == state["status"] and prior_status.get("expectedAsOf") == target:
                continue
        elif after is None or all(before.get(field) == after.get(field) for field in meaningful):
            continue
        else:
            merged[key] = after
        status_by_id[key] = state
        changed = True
    if not changed:
        return False

    order = list(INSTRUMENTS)
    rows = sorted(merged.values(), key=lambda row: order.index(row["id"]))
    states = sorted(status_by_id.values(), key=lambda state: order.index(state["id"]))
    market = {"indices": rows, "marketStatus": states}
    if current.get("firstPublishedAt"):
        market["closeSupplementedAt"] = (recorded_at or datetime.now(timezone.utc)).isoformat()
    late_first_close = (
        region == "kr" and recorded_at is not None
        and recorded_at > datetime.combine(session_day, time(19), KST)
        and any(row["region"] == "kr" and row["asOf"] == target for row in rows)
        and not had_dated_korean_close(root, session_day)
    )
    build(root, session_day, market=market, write_dashboard=False)
    if late_first_close:
        print(f"::warning::{session_day}: late domestic close manuscript; 19:00 KST target missed")
    return True


def preserve_source_disagreements(result, previous, verified):
    """A transient source failure cannot republish an already disputed quote."""
    reviews = {
        (state["id"], state.get("expectedAsOf")): state
        for state in previous if state["status"] == "disagreement"
    }
    for index, state in enumerate(result["marketStatus"]):
        key = state["id"]
        review = reviews.get((key, state.get("expectedAsOf")))
        if review is None or state["status"] in ("verified", "disagreement"):
            continue
        result["marketStatus"][index] = review
        result["indices"] = [row for row in result["indices"] if row["id"] != key]
        if key in verified:
            result["indices"].append(verified[key])


def retry_dated_us_study(root, day, config, current, collect):
    """Retry one older unfinished report per slot, separately from the dashboard."""
    latest = {state.get("expectedAsOf") for state in current["marketStatus"]}
    for days_ago in range(REVISION_WINDOW, 0, -1):
        session = day - timedelta(days=days_ago)
        target = session.isoformat()
        if target in latest:
            continue
        study = dated_study(root, session)
        if study is None:
            continue
        unfinished = {
            state["id"] for state in study.get("marketStatus", [])
            if state["region"] == "us" and state.get("expectedAsOf") == target
            and state["status"] in ("single_source", "disagreement", "missing", "provider_error", "invalid", "verification_unavailable")
        }
        if not unfinished:
            continue
        scoped = {**config, "providers": {
            name: {**policy, "instruments": [key for key in policy.get("instruments", []) if key in unfinished]}
            for name, policy in config["providers"].items()
        }}
        # The existing calendar still selects and validates both sessions.
        cutoff = datetime.combine(session, time(23, 59), timezone.utc)
        result = collect(scoped, "us", existing=study.get("indices", []), now=cutoff)
        preserve_source_disagreements(result, study.get("marketStatus", []), {})
        return int(revise_dated_study(root, session, "us", result))
    return 0



def record_first_manuscript(day, now):
    if now > datetime.combine(day, time(19), KST):
        print(f"::warning::Publication {day}: late first manuscript; 19:00 KST target missed")


def recover_missing_kr_study(root, now, config, collect, snapshot, news=None, skip_day=None,
                             news_learning_mode=False):
    """Recover one missing or unfinished Korean report in the morning slot."""
    local_now = now.astimezone(ZoneInfo("Asia/Seoul"))
    for days_ago in range(1, 8):
        session = local_now.date() - timedelta(days=days_ago)
        if session == skip_day:
            continue
        current = dated_study(root, session)
        if current and {row["id"] for row in current.get("indices", [])
                        if row["region"] == "kr" and row["asOf"] == session.isoformat()
                        and row.get("verified") is True} == {"kospi", "kosdaq"}:
            continue
        study_time = datetime.combine(session, time(18, 0), ZoneInfo("Asia/Seoul"))
        try:
            completed, _, _ = session_close("XKRX", study_time, config["calendarReviewedThrough"])
        except (KeyError, ValueError):
            continue
        if completed != session:
            continue  # Weekends and Korean exchange holidays have no study.
        return recover_kr_day(root, session, study_time, now, config, collect, snapshot, news,
                              news_learning_mode)
    return None


def recover_kr_day(root, session, study_time, now, config, collect, snapshot, news, news_learning_mode,
                   *, allow_pending=False):
    current = dated_study(root, session)
    result = collect(config, "kr", existing=current.get("indices", []) if current else (),
                     now=study_time)
    if current:
        preserve_source_disagreements(result, current.get("marketStatus", []), {})
        return session if revise_dated_study(root, session, "kr", result, now) else None
    korean = [row for row in result["indices"] if row["region"] == "kr"
              and row["asOf"] == session.isoformat()]
    us_rows = [row for row in snapshot.get("indices", []) if row["region"] == "us"]
    us_states = [state for state in snapshot.get("marketStatus", []) if state["region"] == "us"]
    historical = study_snapshot(
        {"indices": us_rows + korean, "marketStatus": us_states + result["marketStatus"]},
        config, study_time)
    # Newer U.S. data is excluded by the historical date filter.
    if not any(row["region"] == "kr" for row in historical["indices"]):
        print(f"::warning::{session}: {RAY_CLOSE_REQUEST}")
        if not allow_pending:
            return None
    historical["firstPublishedAt"] = now.isoformat()
    build(root, session, market=historical, write_dashboard=False,
          section02=news(root, session, datetime.combine(session, LAST_SLOT, KST)) if news else None,
          news_learning_mode=news_learning_mode)
    record_first_manuscript(session, now)
    print(f"Recovered missing Korean study for {session}")
    return session


def complete_kr_study(doc, day):
    return {row["id"] for row in (doc or {}).get("indices", [])
            if row["region"] == "kr" and row["asOf"] == day.isoformat()
            and row.get("verified") is True} == {"kospi", "kosdaq"}


def update_recovered_kr_dashboard(path, snapshot, study, day, now):
    """Apply the dated recovery to each eligible Korean dashboard row."""
    if not study:
        return
    target = day.isoformat()
    rows = {row["id"]: row for row in snapshot.get("indices", [])}
    states = {state["id"]: state for state in snapshot.get("marketStatus", [])}
    recovered = {row["id"]: row for row in study.get("indices", [])
                 if row["region"] == "kr" and row["asOf"] == target}
    for state in study.get("marketStatus", []):
        if state["region"] != "kr" or state.get("expectedAsOf") != target:
            continue
        key = state["id"]
        current = rows.get(key)
        current_date = (current or {}).get("asOf", "")
        current_state = states.get(key, {})
        if current_date > target:
            continue
        candidate = recovered.get(key)
        newer_state = (current_state.get("expectedAsOf") or "") > target
        if current_date == target and current.get("verified") is True:
            if state["status"] != "verified":
                continue
        if candidate and state["status"] in DISPLAY_STATES:
            if (not newer_state and current_state.get("expectedAsOf") == target
                    and current_state.get("status") == "disagreement" and state["status"] != "verified"):
                continue
            rows[key] = candidate
        elif state["status"] in {"disagreement", "invalid"} and not newer_state:
            if current_date == target and current.get("verificationStatus") == "pending":
                del rows[key]
        else:
            continue
        if not newer_state:
            states[key] = state

    updated = dict(snapshot, indices=[rows[key] for key in INSTRUMENTS if key in rows],
                   marketStatus=[states[key] for key in INSTRUMENTS if key in states])
    if updated == snapshot:
        return
    if any(row["region"] == "kr" and row["asOf"] == target for row in rows.values()):
        updated["reportDate"] = max(snapshot.get("reportDate", ""), target)
    updated["checkedAt"] = now.isoformat()
    document = make_doc(day)
    document.update(indices=updated["indices"] + updated.get("lastVerifiedUs", []),
                    distribution=updated.get("distribution", []))
    validate(document)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n")
    print(f"Publication {day}: dashboard reconciled with recovered Korean closes")


def kr_close_ready_wait(root, now):
    today = now.astimezone(KST).date()
    config = json.loads((root / "config/market-sources.json").read_text())
    completed, _, close = session_close("XKRX", now + CLOSE_READY_GRACE, config["calendarReviewedThrough"])
    remaining = (close + CLOSE_READY_GRACE - now).total_seconds()
    return remaining if completed == today and close <= now and 0 < remaining <= 180 else 0


def select_kr_day(root, now, *, recover=False, explicit=None, missing_only=False):
    """Choose one completed session for this invocation, without assuming its cron date."""
    today = now.astimezone(KST).date()
    config = json.loads((root / "config/market-sources.json").read_text())
    if explicit and (explicit > today or recover and explicit == today):
        raise ValueError(f"Korean session outside this run's role: {explicit}")
    if missing_only:
        # Detect the market close without the existing 30-minute quote readiness buffer.
        closed_today = session_close("XKRX", now + CLOSE_READY_GRACE,
                                     config["calendarReviewedThrough"])[0] == today
        if closed_today:
            return None
    days = [explicit or today] if explicit or not recover else [
        today - timedelta(days=offset) for offset in range(1, REVISION_WINDOW + 1)
    ]
    latest = None
    for day in days:
        as_of = min(now, datetime.combine(day, time.max, KST))
        completed, _, _ = session_close("XKRX", as_of, config["calendarReviewedThrough"])
        if completed != day:
            continue
        study = dated_study(root, day) if recover and not explicit else None
        if missing_only and study is not None:
            continue
        if not recover or explicit or missing_only or not complete_kr_study(study, day):
            return day
        latest = latest or day
    if explicit:
        raise ValueError(f"Korean session not completed: {explicit}")
    return latest


def refresh(root, region, now=None, collect=collect_region, recover=False, news=None, news_slot=LAST_SLOT,
            news_learning_mode=False, report_date=None):
    now = now or datetime.now(timezone.utc)
    local_now = now.astimezone(ZoneInfo("Asia/Seoul"))
    day = local_now.date()
    path = root / "data/public-market.json"
    snapshot = json.loads(path.read_text()) if path.is_file() else {}
    config = json.loads((root / "config/market-sources.json").read_text())
    existing = snapshot.get("indices", [])
    collection_time = now
    if region == "kr" and report_date is not None:
        if report_date > day or recover and report_date == day:
            raise ValueError(f"Korean report date outside this run's role: {report_date}")
        collection_time = min(now, datetime.combine(report_date, time.max, KST))
        if session_close("XKRX", collection_time, config["calendarReviewedThrough"])[0] != report_date:
            raise ValueError(f"Korean session not completed: {report_date}")
        current = dated_study(root, report_date)
        if complete_kr_study(current, report_date):
            update_recovered_kr_dashboard(path, snapshot, current, report_date, now)
            print(f"Publication {report_date}: both Korean closes already verified")
            return report_date
        if recover or report_date < day:
            recovered = recover_kr_day(root, report_date, collection_time, now, config, collect,
                                       snapshot, news, news_learning_mode, allow_pending=True)
            update_recovered_kr_dashboard(path, snapshot, dated_study(root, report_date), report_date, now)
            return recovered or (report_date if current else None)
        # Reuse the dated edition's verified rows when the dashboard has moved on.
        prior_rows = (current or {}).get("indices", [])
        existing = [row for row in existing if row["id"] not in {item["id"] for item in prior_rows}] + prior_rows
    verified_us = {row["id"]: row for row in snapshot.get("lastVerifiedUs", []) + existing
                   if row["region"] == "us" and row.get("verified") is True}
    if region == "us":
        result = collect(config, region, existing=[*verified_us.values(), *existing], now=now)
        preserve_source_disagreements(result, snapshot.get("marketStatus", []), verified_us)
    else:
        result = collect(config, region, existing=existing, now=collection_time)
        previous = snapshot.get("marketStatus", [])
        # The dashboard can advance to a newer session before an older study is recovered.
        for target in {state.get("expectedAsOf") for state in result["marketStatus"]} - {None}:
            current = dated_study(root, date.fromisoformat(target))
            if current:
                previous = previous + current.get("marketStatus", [])
        preserve_source_disagreements(result, previous, {})
    updated = dict(snapshot)
    for field in ("indices", "marketStatus"):
        untouched = [row for row in snapshot.get(field, []) if row["region"] != region]
        order = list(INSTRUMENTS)
        updated[field] = sorted(untouched + result[field], key=lambda row: order.index(row["id"]))
    if region == "us":
        fallback = [verified_us[row["id"]] for row in updated["indices"]
                    if row.get("verificationStatus") == "pending" and row["id"] in verified_us]
        if fallback:
            updated["lastVerifiedUs"] = fallback
        else:
            updated.pop("lastVerifiedUs", None)

    updated.setdefault("distribution", [])
    # Validate public observations, including retained fallbacks, before writing.
    doc = make_doc(day)
    doc.update(indices=updated["indices"] + updated.get("lastVerifiedUs", []),
               distribution=updated["distribution"])
    validate(doc)

    # The Korean evening slots are scheduled on the same UTC date as their
    # Korean session. A delayed run can cross Korean midnight before UTC
    # midnight. The exchange calendar still has to verify that exact session.
    study_time = collection_time
    if report_date is not None:
        day = report_date
    elif region == "kr" and now.astimezone(timezone.utc).date() < day:
        day = now.astimezone(timezone.utc).date()
        study_time = datetime.combine(day, time.max, local_now.tzinfo)
    if region == "kr" and recover:
        # The extra morning check targets the most recent completed session.
        targets = {state.get("expectedAsOf") for state in result["marketStatus"]
                   if state["region"] == "kr" and state.get("expectedAsOf")}
        if len(targets) == 1:
            day = date.fromisoformat(targets.pop())
            study_time = datetime.combine(day, time(18, 0), ZoneInfo("Asia/Seoul"))
    report = root / "reports/daily" / f"{day}.html"
    built = False
    completed_session = False
    if region == "kr":
        try:
            completed, _, _ = session_close("XKRX", study_time, config["calendarReviewedThrough"])
            completed_session = completed == day
        except (KeyError, ValueError):
            print(f"::warning::Publication date unavailable for {day}; study not created")
    if region == "kr" and completed_session and not report.is_file():
        market = study_snapshot(updated, config, study_time)
        market["firstPublishedAt"] = now.isoformat()
        news_cutoff = min(local_now, datetime.combine(day, LAST_SLOT if recover else news_slot, KST))
        build(root, day, market=market, write_dashboard=False,
              section02=news(root, day, news_cutoff) if news else None,
              news_learning_mode=news_learning_mode)
        updated["reportDate"] = max(day.isoformat(), snapshot.get("reportDate", ""))
        record_first_manuscript(day, now)
        built = True

    revisions = 0
    current_revised = False
    if region == "kr" and not built:
        current_revised = revise_dated_study(root, day, region, result, now)
        if news and completed_session and not recover:
            cutoff = min(local_now, datetime.combine(day, news_slot, KST))
            added = supplement_news(root, day, cutoff, now, news)
            current_revised = current_revised or added
        revisions += int(current_revised)
    if region == "us":
        # U.S. trading date is one day earlier in KST, or older after holidays.
        sessions = {date.fromisoformat(state["expectedAsOf"]) for state in result["marketStatus"]
                    if state["status"] in DISPLAY_STATES | {"disagreement", "invalid"} and state.get("expectedAsOf")}
        for session_day in sorted(sessions):
            if 0 <= (day - session_day).days <= REVISION_WINDOW:
                revisions += int(revise_dated_study(root, session_day, region, result))
        revisions += retry_dated_us_study(root, day, config, result, collect)

    if region == "kr" and recover:
        repaired = recover_missing_kr_study(root, now, config, collect, updated, news, skip_day=day,
                                          news_learning_mode=news_learning_mode)
        if repaired is not None:
            revisions += 1
            updated["reportDate"] = max(updated.get("reportDate", ""), repaired.isoformat())

    # build() regenerates a dated archive alias; the dashboard remains the
    # independent latest-by-region snapshot, never the dated study's snapshot.
    if built or revisions or updated != snapshot and (report_date is None or current_revised):
        updated["checkedAt"] = result["checkedAt"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n")
    report_day = None
    if region == "kr" and completed_session and (built or report.is_file()):
        current = dated_study(root, day)
        archive = json.loads((root / "reports/index.json").read_text())
        entry = next((entry for entry in archive if entry["date"] == day.isoformat()), None)
        revision = current.get("revision", 0) if current else 0
        stem = day.isoformat() + (f"-r{revision:03d}" if revision else "")
        if (current is None or entry is None or entry["url"] != f"daily/{stem}.html"
                or not (root / "reports" / entry["url"]).is_file()):
            raise RuntimeError(f"Publication incomplete for {day}; manuscript, HTML or archive missing")
        status = "created" if built else "revised" if current_revised else "already_published"
        domestic = [row for row in current.get("indices", [])
                    if row["region"] == "kr" and row["asOf"] == day.isoformat()]
        ready = {row["id"] for row in domestic if row.get("verified") is True} == {"kospi", "kosdaq"}
        if not domestic:
            print(f"::warning::{day}: {RAY_CLOSE_REQUEST}")
            if (local_now >= datetime.combine(day, time(19), KST)
                    and not had_dated_korean_close(root, day)):
                print(f"::warning::{day}: 19:00 KST domestic close publication target missed")
        close_status = "verified" if ready else "pending" if domestic else "unavailable"
        print(f"Publication {day}: {status}; Korean closes: {close_status}")
        report_day = day
    print(f"Refreshed public {region.upper()} market status; study created: {built}; revisions: {revisions}")
    return report_day


def refresh_dated_news(root, day, now=None, *, news_learning_mode=False, automatic=False):
    """Append news to a published edition without collecting market data."""
    now = now or datetime.now(timezone.utc)
    cutoff = datetime.combine(day, LAST_SLOT, KST)
    if cutoff > now and automatic:
        print(f"News {day}: scheduled update is outside the completed review window")
        return
    if cutoff > now:
        raise ValueError(f"News window for {day} has not closed")
    current = dated_study(root, day)
    if automatic and (current or {}).get("learningMode") != "news":
        print(f"News {day}: automatic update waits for a news-led first edition")
        return
    if current is None:
        raise ValueError(f"Publish the daily study for {day} before adding a news revision")

    def collect_news(root, day, cutoff):
        return prepare_section02(root, day, cutoff, news_learning_mode=news_learning_mode)
    if not supplement_news(root, day, cutoff, now, collect_news, news_learning_mode=news_learning_mode):
        print(f"No new eligible news for {day}; existing editions retained")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--region", choices=("kr", "us"))
    mode.add_argument("--news-date", type=date.fromisoformat)
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--report-date", type=date.fromisoformat)
    parser.add_argument("--auto-news", action="store_true")
    args = parser.parse_args()
    if args.news_date is not None:
        refresh_dated_news(ROOT, args.news_date, news_learning_mode=True, automatic=args.auto_news)
    else:
        report_day = refresh(ROOT, args.region, recover=args.recover, news_learning_mode=args.region == 'kr',
                             report_date=args.report_date)
        if report_day is not None:
            print(f"MARKET_DAILY_REPORT_DATE={report_day.isoformat()}")
