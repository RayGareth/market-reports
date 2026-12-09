"""Render an editorial review summary from the existing RSS candidate artifact."""

import json
import os
import sys
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit

from section02_news import BOK_FEED, KST, reviewed_news

SOURCE_NAMES = {host: publisher for publisher, (host, _, _) in reviewed_news.EDITORIAL_FEEDS.items()}
SOURCE_NAMES[urlsplit(BOK_FEED).hostname] = "한국은행"
OUTCOMES = {"ok": "정상 수집", "no_candidate": "후보 없음", "timeout": "시간 초과", "error": "수집 실패"}


def kst_stamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None:
            return stamp.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    except (TypeError, ValueError):
        pass
    return "확인 불가"


def table_row(*values):
    return "<tr>" + "".join(f"<td>{value}</td>" for value in values) + "</tr>"


def article_link(row):
    url = row["source"]
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and SOURCE_NAMES.get(parts.netloc) == row["sourceName"]
                and not any(char.isspace() or ord(char) < 32 for char in url)):
            href = escape(quote(url, safe=":/?&=%+.#-_~"), quote=True)
            return f'<a href="{href}">원문</a>'
    except ValueError:
        pass
    return "링크 확인 필요"


def render_summary(path, outcome, started_at, run_url, artifact_id):
    print("## 경제 뉴스 검토 후보\n")
    print("**사실 확인 전 · 편집 검토용**\n")
    print(f"- 수집 시작: {kst_stamp(started_at)}")
    print("- 조회 대상: 수집 실행 시점 기준 최근 4일")
    print(f"- [Actions 실행 기록]({run_url})")
    if artifact_id.isascii() and artifact_id.isdecimal():
        print(f"- [후보 JSON 아티팩트]({run_url}/artifacts/{artifact_id})")
    else:
        print("- 후보 JSON 아티팩트: 업로드 결과 없음")

    try:
        if outcome != "success":
            raise ValueError("Collection step unsuccessful")
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data["reviewDrafts"] + data["bankOfKoreaReleases"]
        outcomes = data["outcomes"]
        if not isinstance(outcomes, dict) or not outcomes:
            raise ValueError("Feed outcomes unavailable")
    except (OSError, ValueError, TypeError, KeyError):
        print("\n**수집 실패 · 후보 결과를 확인할 수 없음**")
        return

    failed = sum(result not in {"ok", "no_candidate"} for result in outcomes.values())
    if failed == len(outcomes):
        status = "수집 실패"
    else:
        status = f"정상 수집 · 후보 {len(rows)}건" if rows else "후보 없음"
        if failed:
            status += f" · 일부 출처 수집 실패 ({failed}개 피드)"
    print(f"\n**{status}**\n")

    counts = Counter(row["sourceName"] for row in rows)
    print("<table><thead><tr><th>출처</th><th>보관 후보 수</th><th>피드별 결과</th></tr></thead><tbody>")
    for host, publisher in SOURCE_NAMES.items():
        feed_results = []
        for url, result in outcomes.items():
            parts = urlsplit(url)
            if parts.hostname == host:
                feed = parts.path.removeprefix("/rss/").strip("/") if url != BOK_FEED else "공식 RSS"
                feed_results.append(f"{escape(feed)} · {OUTCOMES.get(result, '확인 불가')}")
        print(table_row(publisher, counts[publisher], "<br>".join(feed_results) or "결과 없음"))
    print("</tbody></table>\n")

    if rows:
        print("<table><thead><tr><th>후보 제목</th><th>언론사·기관</th><th>기사 보도 시각</th><th>원문</th></tr></thead><tbody>")
        for row in rows:
            title = escape(" ".join(row["title"].split())[:300])
            print(table_row(title, escape(row["sourceName"]), kst_stamp(row["publishedAt"]), article_link(row)))
        print("</tbody></table>")


if __name__ == "__main__":
    run = f'{os.environ["GITHUB_SERVER_URL"]}/{os.environ["GITHUB_REPOSITORY"]}/actions/runs/{os.environ["GITHUB_RUN_ID"]}'
    render_summary(Path(sys.argv[1]), os.environ.get("CANDIDATES_OUTCOME"),
                   os.environ.get("CANDIDATES_STARTED_AT"), run,
                   os.environ.get("CANDIDATES_ARTIFACT_ID", ""))
