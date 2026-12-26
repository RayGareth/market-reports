#!/usr/bin/env python3
"""Publish from fresh, disposable git worktrees; never rebase generated files."""
import json
import os
import re
import subprocess
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from time import sleep

OUTPUTS = ['content/daily', 'reports/daily', 'reports/index.json', 'reports/latest.html', 'data/public-market.json']

def git(repo, *args, check=True):
    result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
    if check and result.returncode:
        raise RuntimeError('Git publication operation failed; no remote overwrite attempted')
    return result

def publish(repo, attempts=3, before_push=None, build_args=(), region=None, recover=False, news_date=None,
            auto_news=False, managed_kr=False, report_date=None, recover_before_close=False,
            recover_then_today=False, conditional_mode=None, reviewed_rows=()):
    repo = Path(repo).resolve()
    target = None
    delayed_recovery = False
    target_recovery = recover
    morning_fallback = False
    attempt = 0
    if managed_kr:
        if __package__:
            from .refresh_public_market import kr_close_ready_wait, select_kr_day
            from .check_publication import publication_state
        else:
            from refresh_public_market import kr_close_ready_wait, select_kr_day
            from check_publication import publication_state
    while attempt < attempts:
        git(repo, 'fetch', 'origin', 'main')
        head = git(repo, 'rev-parse', 'FETCH_HEAD').stdout.strip()
        with tempfile.TemporaryDirectory(prefix='market-public-') as tmp:
            work = Path(tmp) / 'checkout'
            git(repo, 'worktree', 'add', '--detach', str(work), head)
            try:
                if managed_kr:
                    if target is None:
                        now = datetime.now(timezone.utc)
                        if recover_before_close:
                            delay = kr_close_ready_wait(work, now)
                            if delay:
                                print(f"Publication: waiting {delay:.1f}s for Korean close readiness")
                                sleep(delay)
                                now = datetime.now(timezone.utc)
                        target = select_kr_day(work, now, recover=target_recovery, explicit=report_date)
                        if target is None and recover_before_close:
                            target = select_kr_day(work, now, recover=True, missing_only=True)
                            delayed_recovery = target is not None
                            if delayed_recovery:
                                write_run_outputs("", region, False, changed=False, delayed_recovery=True)
                        if target is None and recover_then_today:
                            target = select_kr_day(work, now)
                            target_recovery = False
                            morning_fallback = True
                    if target is None:
                        print("Publication: no completed session for this run's role")
                        return head
                    state = publication_state(work, target.isoformat())
                    print(f"Publication {target}: pages={state}; mode={'recover' if target_recovery or delayed_recovery else 'daily'}")
                    if conditional_mode and (state in {'current', 'unknown'}
                                             or conditional_mode == 'pages' and state == 'no_manuscript'):
                        return head
                    if morning_fallback and state == 'current':
                        return head
                    if state in {'stale', 'unknown'}:
                        # The shared Pages job rechecks the latest main snapshot under its lock.
                        write_run_outputs(f'MARKET_DAILY_REPORT_DATE={target}', region, False,
                                          changed=False, pages_only=True)
                        return head
                if news_date is not None:
                    if auto_news and reviewed_rows:
                        # Worktree-local selection input only; OUTPUTS never includes config.
                        config = work / 'config/reviewed-economic-news.json'
                        existing = json.loads(config.read_text()) if config.exists() else []
                        config.write_text(json.dumps([*existing, *reviewed_rows], ensure_ascii=False),
                                          encoding='utf-8')
                    command = ['scripts/refresh_public_market.py', '--news-date', news_date.isoformat()]
                    if auto_news:
                        command.append('--auto-news')
                elif region:
                    command = ['scripts/refresh_public_market.py', '--region', region]
                    if target_recovery and region == 'kr':
                        command.append('--recover')
                    if target is not None:
                        command.extend(('--report-date', target.isoformat()))
                else:
                    command = ['scripts/build_public_reports.py', *build_args]
                result = subprocess.run([os.environ.get('PYTHON', 'python3'), *command],
                                        cwd=work, capture_output=True, text=True)
                if result.stdout:
                    print(result.stdout, end='')
                if result.returncode:
                    raise RuntimeError('Public report validation/build failed; no publication')
                # U.S. refreshes may also create a dated revision and archive link.
                outputs = [path for path in OUTPUTS if (work / path).exists()]
                if outputs:
                    git(work, 'add', '--', *outputs)
                if git(work, 'diff', '--cached', '--quiet', check=False).returncode == 0:
                    if recover_then_today and target_recovery and state == 'current':
                        today = select_kr_day(work, datetime.now(timezone.utc))
                        if today is not None and publication_state(work, today.isoformat()) == 'no_manuscript':
                            print(f"Publication {today}: opening today's slot after prior recovery made no changes")
                            target = today
                            target_recovery = False
                            morning_fallback = True
                            continue
                    write_run_outputs(result.stdout, region, auto_news, changed=False)
                    return head
                message = 'Revise public study news' if news_date else (
                    'Refresh public U.S. closes' if region == 'us' else 'Publish public daily study'
                )
                git(work, 'commit', '-m', message)
                if before_push:
                    before_push(attempt)
                # Fast-forward only. On a race, discard this worktree and rebuild on current main.
                if git(work, 'push', 'origin', 'HEAD:refs/heads/main', check=False).returncode == 0:
                    write_run_outputs(result.stdout, region, auto_news, changed=True)
                    return git(work, 'rev-parse', 'HEAD').stdout.strip()
                attempt += 1
            finally:
                git(repo, 'worktree', 'remove', '--force', str(work), check=False)
    raise RuntimeError('Publication could not fast-forward; existing remote reports are preserved')

def write_run_outputs(stdout, region, auto_news, *, changed, pages_only=False, delayed_recovery=False):
    outputs = []
    if delayed_recovery:
        outputs.append("delayed_recovery=true")
    if pages_only:
        outputs.append('pages_only=true')
    if auto_news:
        outputs.append(f'changed={str(changed).lower()}')
    if region == 'kr':
        match = re.search(r'^MARKET_DAILY_REPORT_DATE=(\d{4}-\d{2}-\d{2})$', stdout, re.MULTILINE)
        if match:
            outputs.append(f'report_date={match[1]}')
    if outputs and (output := os.environ.get('GITHUB_OUTPUT')):
        with Path(output).open('a', encoding='utf-8') as stream:
            stream.write('\n'.join(outputs) + '\n')


if __name__ == '__main__':
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('Run through the publication workflow; no local checkout is modified')
    import argparse
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--region', choices=('kr', 'us'))
    mode.add_argument('--news-date', type=date.fromisoformat)
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument('--recover', action='store_true')
    recovery.add_argument('--recover-then-today', action='store_true')
    recovery.add_argument('--recover-before-close', action='store_true')
    parser.add_argument('--report-date', type=date.fromisoformat)
    parser.add_argument('--auto-news', action='store_true')
    parser.add_argument('--conditional-mode', choices=('publish', 'pages'))
    args = parser.parse_args()
    if args.report_date and args.region != 'kr':
        parser.error('--report-date requires --region kr')
    if args.recover_before_close and (args.region != 'kr' or args.report_date):
        parser.error('--recover-before-close requires the regular Korean publication path')
    if args.recover_then_today and (args.region != 'kr' or args.report_date):
        parser.error('--recover-then-today requires the scheduled Korean recovery path')
    if args.conditional_mode and (args.region != 'kr' or args.report_date is None or args.recover
                                  or args.recover_before_close or args.recover_then_today):
        parser.error('--conditional-mode requires an explicit Korean report date and no recovery override')
    print('Published public revision:', publish(Path(__file__).resolve().parents[1],
                                               region=args.region, recover=args.recover or args.recover_then_today,
                                               news_date=args.news_date,
                                               auto_news=args.auto_news, managed_kr=args.region == 'kr',
                                               report_date=args.report_date,
                                               recover_before_close=args.recover_before_close,
                                               recover_then_today=args.recover_then_today,
                                               conditional_mode=args.conditional_mode))
