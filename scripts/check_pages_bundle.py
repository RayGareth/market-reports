"""Identify the static bundle and verify its actual public copies."""
import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError

if __package__:
    from .build_public_reports import approved, pending_public_close
    from .check_publication import KST, download_site, publication_state
else:
    from build_public_reports import approved, pending_public_close
    from check_publication import KST, download_site, publication_state

BUNDLE_PATHS = ("index.html", "assets", "reports", "data/public-market.json")
MANIFEST = "market-publication.json"


def bundle_id(root):
    tree = subprocess.check_output(
        ["git", "-C", str(root), "ls-tree", "-r", "HEAD", "--", *BUNDLE_PATHS]
    )
    return hashlib.sha256(tree).hexdigest()


def observe_bundle(root, expected_id, fetch=download_site):
    watched = ("reports/index.json", "reports/latest.html", "data/public-market.json")
    try:
        manifest = json.loads(fetch(MANIFEST))
        if not isinstance(manifest, dict):
            return "unknown"
        if manifest.get("bundle") != expected_id:
            return "stale"
        if any(fetch(path) != (root / path).read_text() for path in watched):
            return "stale"
        return "current"
    except HTTPError as error:
        return "stale" if error.code == 404 else "unknown"
    except (OSError, ValueError):
        return "unknown"


def observe_report_details(root, day):
    entries = json.loads((root / "reports/index.json").read_text())
    entry = next((row for row in entries if row["date"] == day), None)
    if not entry:
        return ""
    doc_path = root / "content/daily" / (Path(entry["url"]).stem + ".json")
    doc = json.loads(doc_path.read_text())
    domestic = [row for row in doc.get("indices", [])
                if row.get("region") == "kr" and row.get("asOf") == day
                and (approved(row) or pending_public_close(row))]
    verified = sum(row.get("verified") is True for row in domestic)
    return (f" edition={entry['url']} domestic={len(domestic)} verified={verified}"
            f" news={len(doc.get('section02', {}).get('issues', []))}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", type=Path)
    parser.add_argument("--report-date")
    parser.add_argument("--observe", action="store_true")
    args = parser.parse_args()
    root = Path.cwd()
    identifier = bundle_id(root)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    state = observe_bundle(root, identifier)
    if state == "current" and args.report_date:
        dated = publication_state(root, args.report_date)
        if dated in {"stale", "unknown"}:
            state = dated
    print(f"Pages comparison: commit={commit} bundle={identifier} state={state}", flush=True, file=sys.stderr)
    if args.prepare:
        (args.prepare / MANIFEST).write_text(json.dumps({"commit": commit, "bundle": identifier}) + "\n")
    if args.observe:
        observed = datetime.now(KST).isoformat()
        details = observe_report_details(root, args.report_date) if state == "current" and args.report_date else ""
        print(f"Pages observation: observed_at={observed} report_date={args.report_date or 'none'} "
              f"state={state}{details}")
    else:
        print(state)


if __name__ == "__main__":
    main()
