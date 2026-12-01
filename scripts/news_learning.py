"""Validate and select news-linked lessons and multiple-choice quizzes."""
import re


def text_fields(item, fields):
    return isinstance(item, dict) and all(isinstance(item.get(key), str) and item[key].strip()
                                          for key in fields)


def normalized(text):
    return re.sub(r"[^\w]+", "", text.casefold())


def valid(bundle):
    if not isinstance(bundle, dict):
        return False
    lessons, quizzes = bundle.get("lessons"), bundle.get("quizzes")
    if not isinstance(lessons, list) or len(lessons) != 2 or not isinstance(quizzes, list) or not 1 <= len(quizzes) <= 2:
        return False
    if not all(text_fields(item, ("term", "meaning", "connection", "example")) for item in lessons):
        return False
    terms = {normalized(item["term"]) for item in lessons}
    if len(terms) != 2 or "" in terms:
        return False
    questions = set()
    quiz_terms = set()
    for quiz in quizzes:
        if not text_fields(quiz, ("term", "question", "explanation")):
            return False
        term, question = normalized(quiz["term"]), normalized(quiz["question"])
        options, answer = quiz.get("options"), quiz.get("answer")
        if (term not in terms or term in quiz_terms or not question or question in questions
                or not isinstance(options, list) or not 2 <= len(options) <= 4
                or not all(isinstance(option, str) and option.strip() for option in options)
                or len({normalized(option) for option in options}) != len(options)
                or type(answer) is not int or not 0 <= answer < len(options)):
            return False
        questions.add(question)
        quiz_terms.add(term)
    return True


def select(issues):
    """Prefer one lesson per story; use the other lesson when a single story is selected."""
    bundles = [item["learning"] for item in issues if valid(item.get("learning"))]
    lessons, quizzes, terms, questions = [], [], set(), set()
    options = [bundle["lessons"] for bundle in bundles]
    if len(bundles) == 2:
        options = [sorted(bundle["lessons"], key=lambda lesson: not any(
            normalized(quiz["term"]) == normalized(lesson["term"]) for quiz in bundle["quizzes"]))
            for bundle in bundles]
    for position in range(2):
        for bundle, choices in zip(bundles, options):
            lesson = choices[position]
            term = normalized(lesson["term"])
            if term in terms:
                continue
            terms.add(term)
            lessons.append(lesson)
            for quiz in bundle["quizzes"]:
                question = normalized(quiz["question"])
                if normalized(quiz["term"]) == term and question not in questions:
                    quizzes.append(quiz)
                    questions.add(question)
            if len(lessons) == 2:
                return lessons, quizzes
    return lessons, quizzes


# Each explanation is anchored to a type of actual, validated release.
OFFICIAL_FOLLOW_UP = {
    "policy": ("금리 전달 경로", "정책금리 변화가 금융기관의 자금 비용과 고객 대출금리로 전달되는 과정입니다.",
               "이번 목표금리 발표를 대출금리나 채권 수익률의 움직임과 비교할 수 있어요.",
               "기준금리가 바뀌어도 고정금리 계약은 약정 기간 동안 기존 조건이 이어질 수 있어요.",
               "정책금리가 바뀌면 모든 가계 대출금리가 바로 같은 폭으로 바뀔까요?",
               ["모두 같은 날 같은 폭으로 바뀐다", "대출 계약과 금융기관에 따라 전달 속도가 다를 수 있다"], 1,
               "고정·변동금리 여부와 금리 재산정 주기에 따라 전달 속도가 달라요."),
    "prices": ("전월비와 전년 동월비", "전월비는 한 달 전과, 전년 동월비는 일 년 전 같은 달과 비교한 변화입니다.",
               "이번 물가 발표의 계절조정 전월비를 읽을 때 전년 동월비와 기준을 구분해요.",
               "지난달보다 물가가 소폭 올라도 작년 같은 달보다 크게 높을 수 있어요.",
               "지난달보다 물가가 소폭 오른 사실은 무엇을 알려 줄까요?",
               ["지난달과 비교한 변화", "작년 같은 달과 비교한 변화"], 0,
               "전월비와 전년 동월비는 비교하는 기간이 달라요."),
    "jobs": ("경제활동참가율", "일할 수 있는 인구 중 취업자와 적극적으로 일자리를 찾는 사람의 비중입니다.",
             "이번 실업률 발표를 참가율과 함께 읽으면 구직 참여가 달라졌는지 살펴볼 수 있어요.",
             "구직을 쉬는 사람이 늘면 고용이 늘지 않아도 실업률이 낮아질 수 있어요.",
             "구직을 쉬는 사람이 늘 때 실업률과 함께 무엇을 보면 좋을까요?",
             ["경제활동참가율", "기업의 배당률"], 0,
             "경제활동참가율은 취업하거나 구직 중인 사람의 비중을 알려 줘요."),
}


def official_bundle(topic, term, meaning, connection, fact, published):
    other, definition, link, example, question, options, answer, explanation = OFFICIAL_FOLLOW_UP[topic]
    contextual_question = f"{published:%m월 %d일} 발표 사례를 읽어 보세요. {fact} {question}"
    return {"lessons": [
        {"term": term, "meaning": meaning, "connection": connection, "example": fact},
        {"term": other, "meaning": definition, "connection": link, "example": example},
    ], "quizzes": [{"term": other, "question": contextual_question, "options": options,
                    "answer": answer, "explanation": explanation}]}
