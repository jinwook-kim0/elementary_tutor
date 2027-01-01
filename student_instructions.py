"""Student and subject Markdown, read afresh when building a tutor prompt."""

import hashlib
import re
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock

from student_profile import (DEFAULT_SUBJECTS, KST, SUBJECT_PATTERN, current_age, ensure_profile,
                             student_home, subjects_for)


ROOT = Path(__file__).resolve().parent
DEFAULT_DIR = ROOT / 'instruction_defaults'
PROTOCOL_DIR = ROOT / 'instruction_protocol'
MAX_MARKDOWN_BYTES = 48 * 1024
EDIT_LOCK = RLock()
COMMON = {'instructions.md': '학생 공통 지도 원칙', 'discussion.md': '대화와 표현 지도'}
SUBJECT_FILES = {
    'instructions.md': '과목 지도 원칙',
    'grading.md': '사진 채점과 해설',
    'generation.md': '복습 문제 출제',
    'discussion.md': '학습 대화',
    'review.md': '채점 이의 검토',
    'progress.md': '학습 경향과 다음 지도 방향',
}
READING_FILES = {
    **SUBJECT_FILES,
    'generation.md': '학습지 출제',
    'summary.md': '수정 요약 평가',
    'rubric.md': '요약 기준과 첨삭',
    'verification.md': '출제 검증',
}
SECTIONS = {
    'rubric.md': ('기준 구성', '점수와 첨삭'),
    'verification.md': ('객관식 독립 검토', '학습지 검토'),
}

# Only include rules that apply to the current response schema.
COMMON_TASKS = {
    'discussion': ('discussion.md', 'review.md'),
    'progress': (),
    'parent': ('discussion.md',),
}
WORKBOOK_TASKS = {
    **COMMON_TASKS,
    'workbook': ('grading.md', 'generation.md'),
    'practice': ('grading.md',),
    'repair': ('generation.md',),
}
READING_TASKS = {
    **COMMON_TASKS,
    'generation': ('generation.md', 'rubric.md#기준 구성'),
    'grading': ('grading.md', 'rubric.md#점수와 첨삭'),
    'summary': ('summary.md', 'rubric.md'),
    'summary_discussion': ('discussion.md', 'review.md', 'rubric.md#점수와 첨삭'),
    'make_rubric': ('rubric.md#기준 구성',),
    'objective': ('verification.md#객관식 독립 검토',),
    'audit': ('verification.md#학습지 검토', 'rubric.md#기준 구성'),
}


class InstructionConflict(Exception):
    pass


def documents(subject):
    if subject is None:
        return COMMON
    if not re.fullmatch(SUBJECT_PATTERN, subject):
        raise ValueError('등록되지 않은 과목입니다.')
    return READING_FILES if subject == '독해' else SUBJECT_FILES


def initialize_student(data, student):
    home = student_home(data, student)
    profile = ensure_profile(data, student)
    for subject in (None, *profile['subjects']):
        initialize_documents(home, subject)
    return home


def initialize_documents(home, subject):
    files = documents(subject)
    directory = home / (subject or '')
    directory.mkdir(parents=True, exist_ok=True)
    template = subject if subject in DEFAULT_SUBJECTS else 'workbook'
    for name in files:
        path = directory / name
        if path.is_file():
            continue
        if name == 'progress.md':
            markdown = ''
        else:
            default = DEFAULT_DIR / (template if subject else '') / name
            markdown = default.read_text(encoding='utf-8').replace('{subject}', subject or '')
        _write(path, markdown, seed=True)


def _write(path, markdown, *, seed=False):
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(markdown)
            stream.close()
            if seed:
                try:
                    path.hardlink_to(temp)
                except FileExistsError:
                    pass
            else:
                temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _document_path(data, student, subject, name):
    if name not in documents(subject) or (subject and subject not in subjects_for(data, student)):
        raise ValueError('수정할 수 있는 지침 파일을 선택해 주세요.')
    return initialize_student(data, student) / (subject or '') / name


def _sections(name, markdown):
    # Preserve the shared introduction and any subheadings inside each section.
    headings = SECTIONS[name]
    pattern = r'^## (' + '|'.join(map(re.escape, headings)) + r')[ \t]*$'
    intro, *parts = re.split(pattern, markdown, flags=re.MULTILINE)
    if sorted(parts[::2]) != sorted(headings) or not all(body.strip() for body in parts[1::2]):
        raise ValueError('각 항목의 제목과 내용을 유지해 주세요. ' + ', '.join('## ' + h for h in headings))
    return {title: f'{intro}## {title}{body}' for title, body in zip(parts[::2], parts[1::2])}


def load_instructions(data, student, subject, task, *, grade=None):
    if not re.fullmatch(SUBJECT_PATTERN, subject):
        raise ValueError('등록되지 않은 과목입니다.')
    tasks = READING_TASKS if subject == '독해' else WORKBOOK_TASKS
    files = tasks[task]
    profile = ensure_profile(data, student)
    if subject not in profile['subjects']:
        raise ValueError('등록되지 않은 과목입니다.')
    home = initialize_student(data, student)
    parts = [(home / 'instructions.md').read_text(encoding='utf-8')]
    if grade is not None:
        parts.append(f'현재 학년은 {grade}학년입니다.')
    age = current_age(profile, datetime.now(KST).date())
    if age is not None:
        parts.append(f'학생은 만 {age}세입니다. 연령에 맞는 어휘로 설명하세요.')
    if task in ('discussion', 'summary_discussion'):
        parts.append((home / 'discussion.md').read_text(encoding='utf-8'))
    directory = home / subject
    for spec in ('instructions.md', *files):
        name, _, section = spec.partition('#')
        markdown = (directory / name).read_text(encoding='utf-8')
        parts.append(_sections(name, markdown)[section] if section else markdown)

    if task not in ('audit', 'objective', 'make_rubric'):
        progress = (directory / 'progress.md').read_text(encoding='utf-8').strip()
        if progress:
            parts.append('이전 학습 관찰입니다. 현재 답은 독립적으로 판정하세요.\n' + progress)
    protocol = []
    if task in ('workbook', 'practice', 'repair'):
        protocol.extend(('workbook_grading', 'math_output' if subject == '수학' else 'korean_output'))
        if task == 'repair':
            protocol.append('workbook_repair')
    elif task in ('discussion', 'summary_discussion'):
        protocol.extend(('student_discussion', 'reading_review' if task == 'summary_discussion' else 'question_review'))
    elif task == 'parent':
        protocol.append('parent_discussion')
    elif task == 'progress':
        protocol.append('progress')
    elif task == 'make_rubric':
        protocol.append('reading_make_rubric')
    for name in protocol:
        parts.append((PROTOCOL_DIR / f'{name}.md').read_text(encoding='utf-8'))
    return '\n\n'.join(part.strip() for part in parts)


def list_instructions(data, student, subject):
    files = documents(subject)
    if subject and subject not in subjects_for(data, student):
        raise ValueError('등록되지 않은 과목입니다.')
    initialize_student(data, student)
    area = subject or '전 과목 공통'
    return [{'name': name, 'area': area, 'label': label} for name, label in files.items()]


def _document(markdown):
    return {'markdown': markdown, 'revision': hashlib.sha256(markdown.encode('utf-8')).hexdigest()}


def read_document(data, student, subject, name):
    path = _document_path(data, student, subject, name)
    return _document(path.read_text(encoding='utf-8'))


def save_document(data, student, subject, name, markdown, revision):
    if (not isinstance(markdown, str) or not markdown.strip()
            or len(markdown.encode('utf-8')) > MAX_MARKDOWN_BYTES or '\0' in markdown):
        raise ValueError('빈 지침이나 48KB를 넘는 지침은 저장할 수 없습니다.')
    path = _document_path(data, student, subject, name)
    with EDIT_LOCK:
        current = _document(path.read_text(encoding='utf-8'))
        if current['revision'] != revision:
            raise InstructionConflict('다른 곳에서 이 지침이 바뀌었어요. 현재 편집 내용을 복사해 둔 뒤 새로고침해 주세요.')
        markdown = markdown.replace('\r\n', '\n').replace('\r', '\n')
        if name in SECTIONS:
            _sections(name, markdown)
        _write(path, markdown)
    return _document(markdown)
