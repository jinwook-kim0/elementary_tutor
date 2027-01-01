"""Shared student question and parent consultation flow for all subjects."""

import json
import re
from datetime import datetime

from answer_review import evidence_in_text
from model_catalog import model_settings
from student_feedback import LANGUAGE_NOTE_SCHEMA, checked_language_note
from student_instructions import load_instructions
from student_profile import KST, atomic_write, current_grade, ensure_profile, student_home
from tutor_codex import invoke_codex


QUESTION_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': ['reply', 'accept', 'reason', 'evidence', 'language_note'],
    'properties': {'reply': {'type': 'string'}, 'accept': {'type': 'boolean'},
                   'reason': {'type': 'string'}, 'evidence': {'type': 'string'},
                   'language_note': LANGUAGE_NOTE_SCHEMA},
}
PARENT_SCOPES = {'overall': '전체 학습', 'session': '이번 학습'}
UNCONFIRMED = '기존 답을 정답으로 바꿀 근거를 확인하지 못했어요. 문제에서 근거가 되는 부분을 다시 짚어 주세요.'


class PendingQuestion(ValueError):
    pass


def speaker(scope):
    return 'parent' if scope in PARENT_SCOPES else 'student'


def prepare_turn(turns, scope, payload):
    """Return a new or retryable turn. A duplicate submission reuses the saved response."""
    if not isinstance(payload, dict):
        raise ValueError('질문을 다시 보내 주세요.')
    text, turn_id = payload.get('text'), payload.get('id')
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 1000:
        raise ValueError('질문은 1~1000자로 입력해 주세요.')
    if not isinstance(turn_id, str) or not re.fullmatch(r'[a-f0-9]{32}', turn_id):
        raise ValueError('질문을 다시 보내 주세요.')
    last = turns[-1] if turns else None
    previous = next((turn for turn in turns if turn['id'] == turn_id), None)
    if previous:
        if previous is not last or previous['status'] != 'error' or payload.get('retry') is not True:
            return None
        previous['status'] = 'pending'
        previous.pop('error', None)
        return previous
    if last and last['status'] in ('pending', 'working'):
        raise PendingQuestion('이전 질문에 답하는 중이에요.')
    turn = {'id': turn_id, 'text': text.strip(), 'status': 'pending', 'speaker': speaker(scope)}
    turns.append(turn)
    return turn


def answer(data, student, subject, scope, turns, evidence, *, summary_schema=None, cache=None):
    turn = turns[-1]
    parent = scope in PARENT_SCOPES
    if parent:
        task, label, schema = 'parent', PARENT_SCOPES[scope], None
    elif scope == 'summary':
        task, label, schema = 'summary_discussion', '요약', summary_schema
    else:
        task, label, schema = 'discussion', '문항', QUESTION_SCHEMA
    history = [{'speaker': t.get('speaker', speaker(scope)), 'question': t['text'], 'reply': t['reply']}
               for t in turns[:-1] if t['status'] == 'done'][-8:]
    profile = ensure_profile(data, student)
    rules = load_instructions(data, student, subject, task, grade=current_grade(profile, datetime.now(KST)))
    prompt = rules + '\n\n' + json.dumps({
        **evidence, '과목': subject, '대화 범위': label, '이 대화의 이전 질문과 답변': history,
        '발화자': speaker(scope), '새 질문': turn['text'],
    }, ensure_ascii=False)
    if cache and cache.exists():
        raw = cache.read_text(encoding='utf-8')
    else:
        directory = student_home(data, student) / subject if student else data
        session = directory / 'codex-session.txt'
        raw = invoke_codex(prompt, session, schema, settings=model_settings(profile, subject),
                           timeout=120 if parent else 300,
                           log_path=cache.with_name('discussion.log') if parent and cache else None,
                           ignore_user_config=parent and subject != '독해')
        if cache:
            atomic_write(cache, raw)
    decision = {'reply': raw} if parent else json.loads(raw)
    reply = decision['reply'].strip()
    if not reply:
        raise ValueError('답변이 비어 있어요.')
    turn.update(status='done', reply=reply)
    turn.pop('error', None)
    if not parent:
        if note := checked_language_note(turn['text'], decision.get('language_note')):
            turn['language_note'] = note
    return decision


def verified_evidence(decision, sources):
    reason, quote = decision['reason'].strip(), decision['evidence'].strip()
    return bool(reason and any(evidence_in_text(quote, source) for source in sources))
