"""Keep explanations and feedback approachable for the student reading them."""

STUDENT_FEEDBACK_TONE = (
    '학생이 직접 읽는 해설, 피드백, 힌트와 대화는 알려 준 학년의 아이에게 말하듯 자연스러운 해요체로 쓰세요. '
    '한 문장에 한 가지를 담고, 교사용 평가 용어나 딱딱한 보고서 표현은 아이가 쓰는 말로 풀어 주세요. '
    '학생을 제3자로 부르거나 어린아이 취급하지 말고, 답에서 확인한 점을 짧게 짚어 주세요. '
    '고쳐 쓸 부분이 있으면 어디를 다시 보고 무엇을 찾아보면 좋을지 한 가지씩 말해 주세요. '
    '실제로 맞힌 부분만 인정하고 판정 기준은 유지하세요. 내부 기록과 교사용 관찰에는 이 말투를 요구하지 않습니다.\n'
)

STUDENT_DISCUSSION_TONE = (
    '학생의 이번 발화에 상대를 향한 욕설, 모욕, 비하, 무례한 호칭이 있으면 그 표현을 짧게 짚고 '
    '같은 뜻을 전할 수 있는 존중하는 표현을 하나 제안하세요. 학생을 꾸짖거나 인격을 평가하지 마세요. '
    '반말, 오타, 느낌표, 답답한 마음, 정당한 반박 자체는 지적하지 마세요. '
    '말투에 대해 한 문장이면 충분합니다. 이어서 학습 질문에 답하세요. '
    '말투와 답안의 정오 판정은 별개입니다. language_note에는 실제로 짚은 표현을 이번 발화에서 그대로 '
    '짧게 옮기고, 짚을 표현이 없으면 null을 반환하세요.\n'
)

LANGUAGE_NOTE_SCHEMA = {'type': ['string', 'null']}


def checked_language_note(text, quote):
    if isinstance(quote, str) and 1 <= len(quote.strip()) <= 100 and quote.strip() in text:
        return quote.strip()
    return None
