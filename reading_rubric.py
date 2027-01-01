"""Ground a worksheet's summary rubric in its assigned paragraphs."""

import json
import tempfile
from pathlib import Path

from tutor_codex import invoke_codex
from student_instructions import load_instructions

ENTRY = {
    'type': 'object', 'additionalProperties': False, 'required': ['text', 'evidence'],
    'properties': {'text': {'type': 'string'}, 'evidence': {'type': 'string'}},
}
RUBRIC = {
    'type': 'object', 'additionalProperties': False,
    'required': ['core', 'accepted_approaches', 'optional_details'],
    'properties': {key: {'type': 'array', 'items': ENTRY}
                   for key in ('core', 'accepted_approaches', 'optional_details')},
}
AUDIT = {
    'type': 'object', 'additionalProperties': False, 'required': ['valid', 'reason'],
    'properties': {'valid': {'type': 'boolean'}, 'reason': {'type': 'string'}},
}
OBJECTIVE_AUDIT = {
    'type': 'object', 'additionalProperties': False, 'required': ['answers'],
    'properties': {'answers': {'type': 'array', 'items': {'type': ['integer', 'null']}}},
}


def validate_rubric(rubric, paragraphs):
    if not 1 <= len(rubric['core']) <= 2 or not 1 <= len(rubric['accepted_approaches']) <= 3:
        raise ValueError('필수 핵심 또는 인정할 요약 방향이 올바르지 않습니다.')
    for field in RUBRIC['required']:
        for entry in rubric[field]:
            if not entry['text'].strip() or not entry['evidence'].strip() or not any(
                entry['evidence'].strip() in paragraph for paragraph in paragraphs
            ):
                raise ValueError('요약 기준의 근거를 배정된 지문에서 찾지 못했습니다.')
    return rubric


def make_rubric(worksheet, session, *, data_dir, student):
    data = {key: worksheet[key] for key in ('title', 'paragraphs', 'questions')}
    prompt = (load_instructions(data_dir, student, '독해', 'make_rubric')
              + '\n\n' + json.dumps(data, ensure_ascii=False))
    rubric = json.loads(invoke_codex(prompt, session, RUBRIC))
    return validate_rubric(rubric, worksheet['paragraphs'])


def verify_objective_answers(worksheet, *, data_dir, student, settings=None):
    questions = worksheet['questions']
    data = {'paragraphs': worksheet['paragraphs'], 'questions': [
        {'prompt': question['prompt'],
         'choices': {str(number): choice for number, choice in enumerate(question['choices'], 1)}}
        for question in questions
    ]}
    prompt = (load_instructions(data_dir, student, '독해', 'objective')
              + '\n\n' + json.dumps(data, ensure_ascii=False))
    with tempfile.TemporaryDirectory(prefix='reading-objective-audit-') as directory:
        result = json.loads(invoke_codex(prompt, Path(directory) / 'audit-session.txt',
                                         OBJECTIVE_AUDIT, settings=settings))
    answers = result['answers']
    if (any(type(answer) is not int for answer in answers)
            or answers != [question['answer'] for question in questions]):
        raise ValueError('독립 검토에서 객관식 정답이 출제 결과와 일치하지 않습니다.')


def audit_worksheet(worksheet, session, *, data_dir, student, settings=None):
    data = {key: worksheet[key] for key in ('paragraphs', 'questions', 'summary_rubric')}
    prompt = (load_instructions(data_dir, student, '독해', 'audit')
              + '\n\n' + json.dumps(data, ensure_ascii=False))
    result = json.loads(invoke_codex(prompt, session, AUDIT, settings=settings))
    if result['valid'] is not True:
        raise ValueError(result['reason'] or '학습지의 문제와 요약 기준이 일치하지 않습니다.')
