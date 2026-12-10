#!/usr/bin/env python3
"""Build four-section, public-safe study notes without reading private data.
Existing dated HTML and manuscripts are preserved. No market data is scraped.
"""
import argparse
import copy
import re
import html
import json
import math
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from . import news_learning, reviewed_news
    from .section02_news import KST, LAST_SLOT, LESSONS as NEWS_LESSONS, SOURCES, in_window, original_url, release_date_matches
except ImportError:
    import news_learning
    import reviewed_news
    from section02_news import KST, LAST_SLOT, LESSONS as NEWS_LESSONS, SOURCES, in_window, original_url, release_date_matches

ROOT = Path(__file__).resolve().parents[1]
TITLES = ['오늘의 시장 한눈에 보기', '오늘의 주요 이슈와 시장 흐름', '오늘의 경제 공부', '오늘의 복습 퀴즈']
SOURCE = 'https://www.investor.gov/introduction-investing'
USAGE_NOTICE = '본 자료는 개인 학습 및 경제·금융시장 이해를 목적으로 작성되었습니다. 상업적 이용을 엄격히 금지하며, 투자 권유 또는 투자 판단을 위한 자료로 제공되지 않습니다.'
# Original short explanations; numeric examples are explicitly hypothetical.
LESSONS = [
    {'term': '복리', 'explanation': '복리는 원금에서 생긴 이자가 다음 이자를 계산하는 바탕에 함께 들어가는 방식입니다.',
     'example': '예금을 고를 때는 이율뿐 아니라 이자를 언제 지급하고 다시 계산하는지도 살펴보세요. 실제 수익은 세금과 조건에 따라 달라집니다.',
     'question': '복리를 설명한 문장은 무엇일까요?', 'options': ['원금과 쌓인 이자를 함께 기준으로 이자를 계산한다', '이자를 항상 원금에서만 계산한다', '어떤 상품이든 원금이 보장된다'], 'answer': 0, 'why': '복리는 이전에 쌓인 이자도 다음 이자 계산에 포함하는 방식입니다.'},
    {'term': '분산', 'explanation': '여러 대상에 나누면 한 대상의 변화에만 결과가 좌우되는 정도를 줄일 수 있습니다. 손실 가능성이 없어지는 것은 아닙니다.',
     'example': '이름이 다른 펀드라도 담고 있는 기업이 비슷할 수 있습니다. 이름보다 구성 내용을 살펴보면 분산의 의미가 더 잘 보입니다.',
     'question': '분산에 대한 설명 중 알맞은 것은?', 'options': ['손실을 완전히 없앤다', '특정 대상에 대한 집중을 줄인다', '상품 이름만 다르면 충분하다'], 'answer': 1, 'why': '분산은 집중을 줄이는 방법이며 손실을 없애는 보장은 아닙니다.'},
    {'term': '지수', 'explanation': '시장 지수는 정해진 여러 자산의 움직임을 하나의 수치로 요약합니다. 지수의 움직임과 모든 개별 종목의 움직임이 같지는 않습니다.',
     'example': '학급 평균이 올라가도 모든 학생의 점수가 오른 것은 아닙니다. 시장 전체의 요약과 개별 기업의 상황도 나누어 읽어보세요.',
     'question': '지수가 올랐다는 사실만으로 알 수 없는 것은?', 'options': ['지수의 방향', '지수가 시장을 요약한다는 점', '모든 구성 종목이 올랐는지 여부'], 'answer': 2, 'why': '전체를 요약한 지수와 구성 종목 각각의 움직임은 다를 수 있습니다.'},
    {'term': '저축과 투자', 'explanation': '저축은 돈을 모아 두는 활동이고, 투자는 자산의 가치 변화나 이자·배당 등의 성과를 기대하며 자산을 보유하는 활동입니다. 투자에는 손실 위험이 있습니다.',
     'example': '곧 쓸 생활비와 오랫동안 쓰지 않을 돈은 사용 시점이 다릅니다. 금융 뉴스를 읽을 때도 자금의 목적과 기간을 함께 생각해 보세요.',
     'question': '투자에 대한 설명으로 알맞은 것은?', 'options': ['성과를 기대하지만 손실 위험도 있다', '모든 투자의 이익은 확정되어 있다', '투자는 언제나 저축과 같은 보장을 받는다'], 'answer': 0, 'why': '투자는 성과를 기대하는 활동이지만 결과를 보장하지는 않습니다.'},
]

def esc(value):
    return html.escape(str(value), quote=True)

def https(value):
    return isinstance(value, str) and value.startswith('https://') and len(value) > 8

def approved(item, audience='public'):
    if audience == 'private':
        access = item.get('publication', {})
        return (
            (item.get('verified') is True
             or (item.get('validated') is True and item.get('verificationStatus') == 'pending'))
            and access.get('status') == 'private_only'
            and https(access.get('evidence')) and https(item.get('source'))
        )
    return (item.get('verified') is True and https(item.get('source'))
            and item.get('publication', {}).get('status') != 'private_only')

def pending_public_close(item):
    """Accept completed observations from the designated sources before comparison."""
    instruments = {
        'kospi': ('KOSPI', 'KS11', 'kr', 'Asia/Seoul'),
        'kosdaq': ('KOSDAQ', 'KQ11', 'kr', 'Asia/Seoul'),
        'sp500': ('S&P 500', 'GSPC', 'us', 'America/New_York'),
        'nasdaq': ('NASDAQ', 'IXIC', 'us', 'America/New_York'),
    }
    instrument = instruments.get(item.get('id'))
    if (not instrument or item.get('name') != instrument[0] or item.get('region') != instrument[2]
            or item.get('verified') is not False or item.get('validated') is not True
            or item.get('verificationStatus') != 'pending'
            or item.get('publication', {}).get('status') == 'private_only'
            or any(item.get(key) for key in ('verificationSource', 'verificationSourceName', 'verifiedAt'))):
        return False
    yahoo = f'https://finance.yahoo.com/quote/%5E{instrument[1]}/history/'
    naver = f'https://finance.naver.com/sise/sise_index_day.naver?code={instrument[0]}'
    if item.get('source') != yahoo and not (
        instrument[2] == 'kr' and item.get('source') == naver and item.get('sourceName') == '네이버 금융'
    ):
        return False
    try:
        close = datetime.fromisoformat(item['closeAt'].replace('Z', '+00:00'))
        collected = datetime.fromisoformat(item['collectedAt'].replace('Z', '+00:00'))
        return (close.tzinfo is not None and collected.tzinfo is not None and collected >= close
                and close.astimezone(ZoneInfo(instrument[3])).date().isoformat() == item['asOf']
                and date.fromisoformat(item['previousAsOf']) < date.fromisoformat(item['asOf']))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False

def validate(doc, audience='public'):
    if audience not in ('public', 'private') or (doc.get('previewAudience') == 'private' and audience != 'private'):
        raise ValueError('Private preview cannot enter the public builder')
    day = date.fromisoformat(doc['date'])
    if doc.get('schemaVersion') != 4 or doc.get('publication') != 'original_study':
        raise ValueError('Only reviewed four-section original study notes are supported')
    if 'historicalCloseSupplement' in doc:
        supplement = doc['historicalCloseSupplement']
        recorded = datetime.fromisoformat(supplement['recordedAt'])
        if (recorded.tzinfo is None or recorded.astimezone(ZoneInfo('Asia/Seoul')).date().isoformat() <= doc['date']
                or not supplement['indices'] or not set(supplement['indices']) <= {'kospi', 'kosdaq', 'sp500', 'nasdaq'}):
            raise ValueError('Invalid historical close supplement')
    if doc.get('firstPublishedAt'):
        first = datetime.fromisoformat(doc['firstPublishedAt'])
        if first.tzinfo is None or first.astimezone(KST).date() < day:
            raise ValueError('Invalid first publication time')
        if doc.get('closeSupplementedAt'):
            supplemented = datetime.fromisoformat(doc['closeSupplementedAt'])
            if supplemented.tzinfo is None or supplemented < first:
                raise ValueError('Invalid close supplement time')
    if doc.get('learningMode') == 'news':
        if 'lesson' in doc:
            raise ValueError('News-led editions use only the selected news lessons')
    else:
        lesson = doc['lesson']
        if not lesson.get('term') or not lesson.get('explanation') or not https(lesson.get('source')):
            raise ValueError('Lesson text and source required')
        if not 0 <= lesson['answer'] < len(lesson['options']):
            raise ValueError('Invalid quiz answer')
    for item in doc.get('indices', []):
        if not approved(item, audience) and not (audience == 'public' and pending_public_close(item)):
            raise ValueError('Unverified or unattributed market row: refusing to render')
        date.fromisoformat(item['asOf'])
        if item.get('verificationSource') and not https(item['verificationSource']):
            raise ValueError('Invalid verification source')
        if item.get('previousAsOf') and date.fromisoformat(item['previousAsOf']) >= date.fromisoformat(item['asOf']):
            raise ValueError('Invalid previous session')
        if item.get('region') not in ('kr', 'us') or not item.get('name'):
            raise ValueError('Index region and name required')
        if not all(isinstance(item.get(k), (float, int)) and not isinstance(item[k], bool) and math.isfinite(item[k]) for k in ('close', 'changePct')) or item['close'] <= 0:
            raise ValueError('Invalid closing figures')
    for item in doc.get('distribution', []):
        if not approved(item):
            raise ValueError('Unverified or unattributed distribution')
        date.fromisoformat(item['asOf'])
        if item.get('name') not in ('KOSPI', 'KOSDAQ'):
            raise ValueError('Invalid distribution market')
        if not all(type(item.get(k)) is int and item[k] >= 0 for k in ('up', 'down', 'flat')):
            raise ValueError('Invalid distribution counts')
    for item in doc.get('issues', []):
        if not approved(item) or not item.get('fact'):
            raise ValueError('News needs verified facts and source')
    if 'section02' in doc:
        news = doc['section02']
        issues = news['issues']
        if 'window' in news:
            after = datetime.fromisoformat(news['window']['after'])
            cutoff = datetime.fromisoformat(news['window']['through'])
            if (after.tzinfo is None or cutoff.tzinfo is None
                    or after.astimezone(KST).date() >= day
                    or cutoff.astimezone(KST).date() != day
                    or cutoff > datetime.combine(day, LAST_SLOT, KST)):
                raise ValueError('Invalid official news window')
            if 'addedAt' in news:
                added = datetime.fromisoformat(news['addedAt'])
                initial = datetime.fromisoformat(news['firstCutoff'])
                if (not doc.get('revision') or not doc.get('firstPublishedAt')
                        or initial.tzinfo is None or added.tzinfo is None
                        or not after < initial <= min(first, cutoff) or added < max(first, cutoff)):
                    raise ValueError('Invalid official news revision time')
            elif doc.get('firstPublishedAt') and cutoff > first:
                raise ValueError('News cutoff exceeds first publication')
        if news['status'] == 'pending' and issues == [] and 'concept' not in news:
            return
        if (news['status'] != 'ready' or 'window' not in news or not 1 <= len(issues) <= 2
                or doc.get('learningMode') != 'news' and len({item['topic'] for item in issues}) != len(issues)
                or len({item['source'] for item in issues}) != len(issues)
                or len({item['eventId'] for item in issues if 'eventId' in item})
                != sum('eventId' in item for item in issues)):
            raise ValueError('Invalid official news selection')
        for item in issues:
            published = datetime.fromisoformat(item['publishedAt'])
            topic, url = item['topic'], item['source']
            if 'eventId' in item:
                if not in_window(published, after, cutoff) or not reviewed_news.editorial_article(item):
                    raise ValueError('Article needs dated and attributed facts')
                continue
            if (not in_window(published, after, cutoff)
                    or not approved(item) or topic not in SOURCES
                    or original_url(topic, url) != url or item['sourceName'] != SOURCES[topic][1]
                    or not release_date_matches(topic, url, published)
                    or not all(isinstance(item.get(key), str) and item[key].strip()
                               for key in ('title', 'sourceName', 'fact', 'interpretation', 'study'))):
                raise ValueError('Official news needs dated and attributed facts')
        if doc.get('learningMode') == 'news':
            lessons, quizzes = news_learning.select(issues)
            if len(lessons) != 2 or not 1 <= len(quizzes) <= 2 or any(
                    not news_learning.valid(item.get('learning')) for item in issues):
                raise ValueError('News-led editions require two lessons and one or two linked questions')
        if not all(isinstance(news['concept'].get(key), str) and news['concept'][key].strip()
                   for key in ('term', 'meaning', 'connection', 'application')):
            raise ValueError('Official news needs a related economic concept')

def make_doc(day, backfill=False, *, news_learning_mode=False):
    doc = {'schemaVersion': 4, 'date': day.isoformat(), 'publication': 'original_study',
           'edition': 'archive-study' if backfill else 'daily-study',
           'indices': [], 'distribution': [], 'issues': []}
    if news_learning_mode:
        use_news_learning(doc)
        return doc
    lesson = dict(LESSONS[(day - date(2026, 10, 12)).days % len(LESSONS)])
    lesson['source'] = SOURCE
    return dict(doc, headline=day.isoformat() + ' · ' + lesson['term'] + ' 함께 읽기',
                summary='시장 자료는 확인된 항목만, 경제 공부는 한 가지씩.', lesson=lesson)

def market_close_label(value):
    """Market close timestamp displayed in Korean local time."""
    if not value:
        return ''
    try:
        instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (ValueError, TypeError, AttributeError):
        return ''
    if instant.tzinfo is None:
        return ''
    return instant.astimezone(ZoneInfo('Asia/Seoul')).strftime('%m.%d %H:%M KST')


def generate(doc, audience='public'):
    validate(doc, audience)
    day = doc['date']
    overview = ''
    if doc.get('firstPublishedAt'):
        first = datetime.fromisoformat(doc['firstPublishedAt']).astimezone(KST)
        overview += f'<p class="report-status">최초 발행 {first:%Y-%m-%d %H:%M} KST</p>'
    if doc.get('firstPublishedAt') and not any(
        row['region'] == 'kr' and row['asOf'] == day for row in doc.get('indices', [])
    ):
        overview += '<p class="report-status">학습판 먼저 공개 · 국내 종가 확인 대기</p>'
    if doc.get('closeSupplementedAt'):
        recorded = datetime.fromisoformat(doc['closeSupplementedAt']).astimezone(KST)
        overview += f'<p class="report-status">종가 사후 보완 {recorded:%Y-%m-%d %H:%M} KST · 최초 발행본을 보존합니다.</p>'
    if supplement := doc.get('historicalCloseSupplement'):
        recorded = datetime.fromisoformat(supplement['recordedAt']).astimezone(ZoneInfo('Asia/Seoul'))
        names = {'kospi': 'KOSPI', 'kosdaq': 'KOSDAQ', 'sp500': 'S&P 500', 'nasdaq': 'NASDAQ'}
        affected = ', '.join(names[key] for key in supplement['indices'])
        overview += '<p class="report-status">' + esc(
            f'{recorded:%Y-%m-%d} KST 종가 사후 보완 · {affected}. 최초 발행 이후 확인한 자료입니다. '
            '미국 종가의 기준일은 미국 동부시간(ET) 거래일입니다.'
        ) + '</p>'
    for region, label in [('kr', '국내'), ('us', '미국')]:
        rows = [x for x in doc.get('indices', []) if x['region'] == region]
        overview += '<h3>' + label + ' 주요 지수</h3>'
        if rows:
            overview += '<div class="market-table-wrap"><table class="market-close-table"><thead><tr><th>시장</th><th>확정 종가</th><th>등락률</th><th>기준일</th></tr></thead><tbody>'
            for row in rows:
                change = row['changePct']
                direction = 'market-up' if change > 0 else 'market-down' if change < 0 else 'market-flat'
                sign = '+' if change > 0 else '−' if change < 0 else ''
                change_label = sign + format(abs(change), '.2f') + '%'
                overview += '<tr><th>' + esc(row['name']) + '</th><td>' + format(row['close'], ',.2f') + '</td><td class="' + direction + '">' + esc(change_label) + '</td><td><a href="' + esc(row['source']) + '" target="_blank" rel="noopener noreferrer">' + esc(row['asOf']) + '</a></td></tr>'
            overview += '</tbody></table></div>'

        else:
            overview += '<p class="report-status">확정 종가·등락률: 공개 가능한 검증 자료가 아직 연결되지 않았습니다.</p>'
    pending = [row['name'] for row in doc.get('indices', []) if not row.get('verified')]
    if pending:
        label = '교차 검증 전' if audience == 'public' else '단일 출처 검증 · 교차 검증 대기'
        overview += '<p class="market-validation-summary">' + esc(' · '.join(pending)) + ' · ' + label + '</p>'
    for state in doc.get('marketStatus', []):
        if audience == 'public' and state['status'] in {'disagreement', 'invalid'}:
            overview += '<p class="market-validation-summary">' + esc(state['name']) + ' · ' + esc(state.get('expectedAsOf', '')) + ' · 재검토 중</p>'
    if doc.get('indices'):
        overview += '<details class="market-source-notes"><summary>출처·검증 정보</summary>'
        notices = set()
        for row in doc['indices']:
            verification = '교차 검증 완료' if row.get('verified') is True else (
                '교차 검증 전' if audience == 'public' else '단일 출처 · 비교 대기'
            )
            overview += '<div class="market-source-row"><b>' + esc(row['name']) + '</b><span>' + verification
            if row.get('previousAsOf'):
                overview += ' · ' + esc(row['previousAsOf']) + ' 종가 대비'
            overview += '</span>'
            close_label = market_close_label(row.get('closeAt'))
            if close_label:
                overview += '<span>마감 ' + esc(close_label) + '</span>'
            collected_label = market_close_label(row.get('collectedAt'))
            if collected_label:
                overview += '<span>수집 ' + esc(collected_label) + '</span>'
            if row.get('verified') is True and row.get('verifiedAt'):
                verified_label = market_close_label(row['verifiedAt'])
                if verified_label:
                    overview += '<span>검증 완료 ' + esc(verified_label) + '</span>'
            overview += '<a href="' + esc(row['source']) + '" target="_blank" rel="noopener noreferrer">' + esc(row.get('sourceName', '원문')) + ' ↗</a>'
            if row.get('verificationSource') and row.get('verified') is True:
                overview += '<a href="' + esc(row['verificationSource']) + '" target="_blank" rel="noopener noreferrer">' + esc(row.get('verificationSourceName', '비교 출처')) + ' ↗</a>'
            overview += '</div>'
            for key in ('copyrightNotice', 'verificationCopyrightNotice'):
                if row.get(key):
                    notices.add(row[key])
        for notice in sorted(notices):
            overview += '<p class="market-source-copyright">' + esc(notice) + '</p>'
        overview += '</details>'
    for item in doc.get('distribution', []):
        overview += '<p>' + esc(item['name']) + ' · ' + esc(item['asOf']) + ' | 상승 ' + str(item['up']) + ' · 하락 ' + str(item['down']) + ' · 보합 ' + str(item['flat']) + '종목 · <a href="' + esc(item['source']) + '">출처</a></p>'
    if not doc.get('distribution'):
        overview += '<p class="report-status">코스피·코스닥 종목 분포: 공개 가능한 검증 자료가 있을 때 표시합니다.</p>'
    for state in doc.get('marketStatus', []):
        if state['status'] != 'verified' and not (state['status'] == 'single_source' and any(x['id'] == state['id'] for x in doc.get('indices', []))):
            overview += '<p class="report-status">' + esc(state['name']) + ' · ' + esc(state.get('expectedAsOf', '')) + ' · ' + esc(('확인 대기 · ' if state['status'] in {'missing', 'provider_error', 'verification_unavailable', 'invalid'} else '') + state['message']) + '</p>'
    issues = ''
    for item in doc.get('issues', []):
        issues += '<div class="reading-item"><b class="fact-label">확인된 사실</b><p>' + esc(item['fact']) + '</p>'
        if item.get('interpretation'):
            issues += '<b class="fact-label">해석 · 작성자의 관점</b><p>' + esc(item['interpretation']) + '</p>'
        issues += '<a href="' + esc(item['source']) + '" target="_blank" rel="noopener noreferrer">원문 출처 읽기 ↗</a></div>'
    if not issues:
        issues = '<p>이 날짜의 주요 뉴스와 시장 반응은 아직 확인된 자료가 등록되지 않았습니다.</p><p>뉴스를 읽을 때는 발표된 사실과 그 영향에 대한 해석을 나누어 기록해 보세요. 이 학습판에서는 당일 시장의 움직임이나 원인을 추정하지 않습니다.</p>'
    news = doc.get('section02')
    if doc.get('learningMode') == 'news':
        study, quiz = render_news_learning(news)
        issues = render_official_news(news, show_concept=False) if news else (
            '<p class="report-status">확인 대기 · 원문과 사실을 확인한 경제 뉴스를 준비하고 있어요.</p>')
    else:
        if news:
            issues = render_official_news(news)
        lesson = doc['lesson']
        study = '<div class="reading-item reading-featured"><h3>' + esc(lesson['term']) + '</h3><p>' + esc(lesson['explanation']) + '</p><p>' + esc(lesson['example']) + '</p><a href="' + esc(lesson['source']) + '" target="_blank" rel="noopener noreferrer">개념 참고 자료 · Investor.gov ↗</a></div>'
        controls = ''.join('<label class="quiz-option"><input type="radio" name="answer" value="%d" required><span>%s</span></label>' % (i, esc(opt)) for i, opt in enumerate(lesson['options']))
        quiz = '<div class="quiz"><form id="market-quiz" class="market-quiz" data-answer="%d"><fieldset><legend>%s</legend>%s</fieldset><div class="quiz-controls"><button class="button" type="submit">정답 확인</button><button class="button-ghost" type="reset">다시 풀기</button></div><div id="quiz-feedback" class="quiz-feedback" role="status" aria-live="polite" data-explanation="%s" hidden></div></form></div>' % (lesson['answer'], esc(lesson['question']), controls, esc(lesson['why']))
        questions = {
            "policy": ("정책 결정을 비교할 때 무엇을 살펴볼까요?", "이전 회의와 이번 회의의 목표금리 범위를 비교합니다."),
            "prices": ("물가의 전월비와 전년동월비를 읽을 때 먼저 확인할 점은?", "비교 기간과 계절조정 여부를 확인합니다."),
            "jobs": ("실업률을 계산할 때 분모에 포함되는 사람은?", "취업자와 실업자를 합한 경제활동인구입니다."),
        }
        questions.update(reviewed_news.QUESTIONS)
        linked_issues = news['issues'] if news and 'outcomes' in news else []
        for item in linked_issues:
            topic = item['topic']
            term, meaning, connection, _, _ = (NEWS_LESSONS | reviewed_news.LESSONS)[topic]
            connection = reviewed_news.learning_connection(item, connection)
            question, answer = questions[topic]
            if topic == 'production_capacity' and item.get('eventId') == reviewed_news.SHAHEEN_EVENT:
                question = '샤힌 프로젝트 준공만으로 설비가 최대 생산량을 기록했다고 볼 수 있을까요?'
            study += (f'<div class="reading-item"><h3>{esc(term)}</h3><p>{esc(meaning)}</p>'
                      f'<p>발표 사례 · {esc(item["fact"])}</p><p>{esc(connection)}</p>'
                      f'<a href="{esc(item["source"])}">{esc(item["sourceName"])} 원문 ↗</a></div>')
            quiz += (f'<div class="reading-item"><h3>{esc(question)}</h3><details>'
                     f'<summary>정답과 해설 보기</summary><p>{esc(answer)} {esc(connection)}</p></details></div>')
    sections = ''.join('<section><div class="eyebrow">SECTION %02d</div><h2>%s</h2>%s</section>' % (i + 1, TITLES[i], body) for i, body in enumerate([overview, issues, study, quiz]))
    note = '공개 학습판 · 확인되지 않은 시세를 포함하지 않습니다. 실시간 시세가 아닙니다.'
    if doc.get('edition') == 'archive-study':
        note = '이 날짜의 경제 공부를 위해 새로 작성한 공개 학습판입니다. 과거 시황을 재구성한 자료가 아니며, 기존 상세 원본은 별도로 보존됩니다.'
    if doc.get('revision'):
        note += ' 수정판 ' + str(doc['revision']) + ' · 최초 발행본과 이전 수정판은 보존합니다.'
    return insert_usage_notice('''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#f7f5ef"><title>%s | Market Daily</title><link rel="stylesheet" href="../../assets/style.css"></head><body><header class="site-header"><div class="container nav"><a class="brand" href="../../"><span class="brand-mark">◈</span>MARKET DAILY</a><nav class="navlinks" aria-label="메인 탐색"><a href="../../">대시보드</a><a href="../">리포트 아카이브</a></nav></div></header><main class="container"><section class="hero report-article"><div class="eyebrow">DAILY STUDY / %s</div><h1>%s</h1><p class="lead">%s</p><div class="notice">%s</div></section><article class="report-article">%s<p><a class="button" href="../">← 아카이브로 돌아가기</a></p></article></main><footer><div class="container footer-inner"><div>MARKET DAILY · RAY'S MARKET NOTE</div><div>개인 경제 공부와 시장 기록</div></div></footer><script src="../../assets/quiz.js" defer></script><script src="../../assets/section-market.js" defer></script></body></html>''' % (esc(day), esc(day), esc(doc['headline']), esc(doc['summary']), esc(note), sections))

def render_news_learning(news):
    if not news or news['status'] != 'ready':
        return ('<p class="report-status">확인 대기 · 검토한 뉴스와 함께 경제 개념을 공개해요.</p>',
                '<p class="report-status">확인 대기 · 경제 공부가 공개되면 복습 문제를 함께 볼 수 있어요.</p>')
    lessons, quizzes = news_learning.select(news['issues'])
    study = ''.join(f'<div class="reading-item"><h3>{esc(lesson["term"])}</h3>'
                    f'<p>{esc(lesson["meaning"])}</p><b class="fact-label">뉴스와 연결해 보기</b>'
                    f'<p>{esc(lesson["connection"])}</p><b class="fact-label">간단한 사례</b>'
                    f'<p>{esc(lesson["example"])}</p></div>' for lesson in lessons)
    cards = []
    for quiz in quizzes:
        options = ''.join(
            f'<label class="quiz-option"><input type="radio" name="answer" value="{i}" required>'
            f'<span>{esc(option)}</span></label>'
            for i, option in enumerate(quiz['options'])
        )
        cards.append(
            f'<div class="reading-item"><form class="market-quiz" data-interactive-quiz '
            f'data-answer="{quiz["answer"]}"><fieldset><legend>{esc(quiz["question"])}</legend>{options}</fieldset>'
            '<div class="quiz-controls"><button class="button" type="submit" disabled>정답 및 해설 확인</button>'
            '<button class="button-ghost" type="reset">다시 풀기</button></div>'
            f'<div class="quiz-feedback" role="status" aria-live="polite" '
            f'data-explanation="{esc(quiz["explanation"])}" hidden></div></form>'
            '<noscript><details><summary>정답과 해설 보기</summary>'
            f'<p>정답 · {esc(quiz["options"][quiz["answer"]])}</p>'
            f'<p>{esc(quiz["explanation"])}</p></details></noscript></div>'
        )
    return study, ''.join(cards)


def render_official_news(news, show_concept=True):
    if news['status'] == 'pending':
        outcomes = set(news.get('outcomes', {}).values())
        if outcomes & {'timeout', 'error'}:
            return '<p class="report-status">확인 대기 · 일부 뉴스 출처의 조회가 지연되거나 실패했습니다.</p>'
        if outcomes & {'source_unavailable', 'validation_failed'}:
            return '<p class="report-status">확인 대기 · 기사 원문 또는 사실 검증을 완료하지 못했습니다.</p>'
        if 'duplicate' in outcomes:
            return '<p class="report-status">확인 대기 · 이미 반영한 소식을 제외했습니다.</p>'
        if 'outside_window' in outcomes:
            return '<p class="report-status">확인 대기 · 확인 기간 밖의 보도를 제외했습니다.</p>'
        return '<p class="report-status">확인 대기 · 이번 리포트의 확인 기간에 검증된 뉴스가 없습니다.</p>'
    cards = []
    for item in news['issues']:
        published = datetime.fromisoformat(item['publishedAt']).astimezone(KST)
        fields = [('확인된 사실', 'fact'), ('시장과 연결해 보기', 'interpretation'),
                  ('전망', 'outlook'), ('공부 포인트', 'study')]
        details = ''.join('<b class="fact-label">' + label + '</b><p>' + esc(item[key]) + '</p>'
                          for label, key in fields if key in item)
        observed = ''
        if not show_concept:
            stage = {'intraday': '장중 관측', 'close': '확정 종가'}.get(item.get('marketStage'), '내용 기준 시각')
        else:
            stage = '내용 기준 시각'
        if 'observedAt' in item:
            at = datetime.fromisoformat(item['observedAt']).astimezone(KST)
            observed = f'<p>{stage} · {at:%Y-%m-%d %H:%M} KST</p>'
        reference = ''
        if not show_concept and (source := item.get('reference')):
            reference = f' · <a href="{esc(source["url"])}" target="_blank" rel="noopener noreferrer">{esc(source["name"])}</a>'
        cards.append(f'<div class="reading-item"><h3>{esc(item["title"])}</h3>'
                     f'<p>{published:%Y-%m-%d %H:%M} KST · {esc(item["sourceName"])}</p>{observed}{details}'
                     f'<a href="{esc(item["source"])}" target="_blank" rel="noopener noreferrer">원문 읽기 ↗</a>{reference}</div>')
    if not show_concept:
        return ''.join(cards)
    concept = news['concept']
    paragraphs = ''.join(f'<p>{esc(concept[key])}</p>' for key in ('meaning', 'connection', 'application'))
    cards.append(f'<div class="reading-item reading-featured"><h3>경제 개념 · {esc(concept["term"])}</h3>{paragraphs}</div>')
    return ''.join(cards)


def insert_usage_notice(page):
    if 'id="usage-notice"' in page:
        return page
    notice = '<aside class="container usage-notice" id="usage-notice" aria-label="자료 이용 안내"><p>' + esc(USAGE_NOTICE) + '</p></aside>'
    return page.replace('<footer>', '<footer>' + notice, 1)

def use_news_learning(doc):
    doc.pop('lesson', None)
    doc['learningMode'] = 'news'
    doc['headline'] = doc['date'] + ' · 오늘의 시장과 경제 뉴스'
    doc['summary'] = '확정 종가와 실제 경제 뉴스를 읽고 관련 개념과 복습 문제를 공부해요.'


def build(root, day, backfill=False, market=None, *, write_dashboard=True, section02=None,
          news_revision=None, news_learning_mode=False):
    folder = root / 'content/daily'
    manuscript = folder / (day.isoformat() + '.json')
    original_target = root / 'reports/daily' / (day.isoformat() + '.html')
    doc = (json.loads(manuscript.read_text()) if manuscript.exists()
           else make_doc(day, backfill, news_learning_mode=news_learning_mode))
    if section02 is not None and not manuscript.exists() and not original_target.exists():
        doc['section02'] = section02
    validate(doc)
    if doc['date'] != day.isoformat():
        raise ValueError('Manuscript date mismatch')
    variants = sorted(folder.glob(day.isoformat() + '-r*.json')) if folder.exists() else []
    current = json.loads(variants[-1].read_text()) if variants else doc
    target_doc, destination = current, manuscript
    new_revision = False
    if market is not None:
        enriched = copy.deepcopy(current)
        enriched['indices'] = market['indices']
        enriched['marketStatus'] = market['marketStatus']
        if not original_target.exists() and not manuscript.exists() and market.get('firstPublishedAt'):
            enriched['firstPublishedAt'] = market['firstPublishedAt']
        if market.get('closeSupplementedAt'):
            enriched['closeSupplementedAt'] = market['closeSupplementedAt']
        if 'historicalCloseSupplement' in market:
            enriched['historicalCloseSupplement'] = market['historicalCloseSupplement']
        validate(enriched)
        if original_target.exists() or manuscript.exists():
            if any(current.get(k, []) != enriched.get(k, []) for k in ('indices', 'marketStatus')):
                enriched['revision'] = int(current.get('revision', 0)) + 1
                if enriched['revision'] > 999:
                    raise ValueError('Revision limit reached')
                destination = folder / (day.isoformat() + '-r%03d.json' % enriched['revision'])
                target_doc, new_revision = enriched, True
        else:
            target_doc = enriched
    if news_revision is not None:
        if market is not None or not manuscript.exists():
            raise ValueError('News revision requires a published manuscript')
        number = current.get('revision', 0) + 1
        if number > 999:
            raise ValueError('Revision limit reached')
        target_doc = dict(current, revision=number, section02=news_revision)
        if news_learning_mode:
            use_news_learning(target_doc)
        validate(target_doc)
        destination = folder / f'{day}-r{number:03d}.json'
        new_revision = True
    target = root / 'reports/daily' / (destination.stem + '.html')
    if variants and not new_revision:
        destination, target = variants[-1], root / 'reports/daily' / (variants[-1].stem + '.html')
    # Validate all existing manuscripts before changing output.
    for path in folder.glob('*.json') if folder.exists() else []:
        prior = json.loads(path.read_text())
        if prior.get('schemaVersion') == 4:
            validate(prior)
    for file in (manuscript, target):
        file.parent.mkdir(parents=True, exist_ok=True)
    if not manuscript.exists():
        manuscript.write_text(json.dumps(target_doc, ensure_ascii=False, indent=2) + '\n')
    if new_revision and not destination.exists():
        destination.write_text(json.dumps(target_doc, ensure_ascii=False, indent=2) + '\n')
    if not target.exists():
        target.write_text(generate(target_doc))
    for existing in (root / 'reports/daily').glob('*.html'):
        original = existing.read_text()
        updated = insert_usage_notice(original)
        if updated != original:
            existing.write_text(updated)
    old_index = root / 'reports/index.json'
    previous = json.loads(old_index.read_text()) if old_index.exists() else []
    by_date = {r['date']:r for r in previous if re.fullmatch(r'20\d{2}-\d{2}-\d{2}', r.get('date', '')) and re.fullmatch(r'daily/20\d{2}-\d{2}-\d{2}(?:-r\d{3})?\.html', r.get('url', '')) and (root / 'reports' / r['url']).is_file()}
    public_docs = []
    for path in folder.glob('*.json'):
        item = json.loads(path.read_text())
        if item.get('schemaVersion') != 4:
            continue
        if item['date'] != path.stem.split('-r')[0]:
            raise ValueError('Manuscript filename mismatch')
        if (root / 'reports/daily' / (path.stem + '.html')).exists():
            public_docs.append((item, path.stem))
    public_docs.sort(key=lambda x:(x[0]['date'],x[0].get('revision',0)))
    for item, stem in public_docs:
        by_date[item['date']] = {'date':item['date'],'title':item['headline'],'summary':item['summary'],'market':['kr','us'],'tags':['공개 학습판',(item.get('lesson') or (item.get('section02') or {}).get('concept') or {}).get('term', '경제 뉴스')],'status':'published','url':'daily/'+stem+'.html'}
    entries = sorted(by_date.values(), key=lambda r:r['date'], reverse=True)
    (root / 'reports/index.json').write_text(json.dumps(entries, ensure_ascii=False, indent=2) + '\n')
    if public_docs:
        latest_doc, latest_stem = public_docs[-1]
        latest_html = (root / 'reports/daily' / (latest_stem + '.html')).read_text()
        alias = latest_html.replace('href="../../', 'href="../').replace('src="../../', 'src="../')
        alias = alias.replace('href="../">리포트 아카이브', 'href="./">리포트 아카이브').replace('href="../">← 아카이브', 'href="./">← 아카이브')
        (root / 'reports/latest.html').write_text(alias)
        if not write_dashboard:
            return
        (root / 'data').mkdir(exist_ok=True)
        snapshot = {'reportDate':latest_doc['date'],'indices':latest_doc.get('indices',[]),'distribution':latest_doc.get('distribution',[]),'marketStatus':latest_doc.get('marketStatus',[])}
        if market is not None and day.isoformat() == latest_doc['date']:
            snapshot['checkedAt'] = market.get('checkedAt')
        (root / 'data/public-market.json').write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + '\n')

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--date', type=date.fromisoformat)
    parser.add_argument('--market', action='store_true', help='Collect cross-verified closing-price observations')
    args = parser.parse_args()
    day = args.date or datetime.now(ZoneInfo('Asia/Seoul')).date()
    if not args.date and day.weekday() >= 5:
        print('Weekend: no scheduled study note')
        return
    market = None
    if args.market:
        if day != datetime.now(ZoneInfo('Asia/Seoul')).date():
            raise ValueError('Live collection cannot backfill a different report date')
        try:
            from .market_close import collect_default
        except ImportError:
            from market_close import collect_default
        market = collect_default(ROOT)
    build(ROOT, day, market=market, news_learning_mode=True)
    print('Built public study note:', day)

if __name__ == '__main__':
    main()
