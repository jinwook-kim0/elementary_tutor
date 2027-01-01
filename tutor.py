import argparse
import cgi
import hashlib
import html
import json
import math
import queue
import re
import subprocess
import sys
import tempfile
import threading
import unicodedata
import uuid
from contextlib import closing
from dataclasses import dataclass
from difflib import SequenceMatcher
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from zoneinfo import ZoneInfo

import discussion as chats
import grading_notifications as notifications
from model_catalog import (CatalogUnavailable, CodexModelUnavailable, load_student_profile,
                           model_settings, model_unavailable, models_for, unavailable_model_error)
from photo_uploads import PHOTO_PREPARATION_ERROR, has_staged_photo, queue_upload, save_photo, stage_photo
import learning_progress
import reading_discussion
import reading_daily
from tutor_codex import invoke_codex, session_lock
import reading_submission
from reading_tutor import (connect_records as connect_reading, get_reading_page,
                           initialize as initialize_reading, reading_record_students)
from student_profile import (SUBJECT_PATTERN, current_grade, edit_profile, ensure_profile, new_subject,
                             printed_path, reading_settings, record_adjustment, request_path, student_home,
                             subjects_for, update_settings)
import student_instructions as instruction_store
from worksheet_qr import (TUTOR_BASE_URL, WORKSHEET_BOTTOM_MARGIN, WORKSHEET_TOP_MARGIN, agreed_rotation,
                          draw_worksheet_qr, read_qr_codes)

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / '.deps'))
DATA = ROOT / 'data'
STATIC = ROOT / 'static'
SCHEMA = ROOT / 'result-schema.json'
PRINT_CONFIG = ROOT / 'printer.json'
TZ = ZoneInfo('Asia/Seoul')
MAX_PHOTOS = 50
MAX_UPLOAD = 256 * 1024 * 1024
PHOTOS_PER_BATCH = 8
JOB_ID = re.compile(r'\d{4}-\d{2}-\d{2}/[a-f0-9]{12}')
STUDENT_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}')
RESERVED_NAMES = {'api', 'pdf', 'photo', 'thumb', 'result'}
STUDENT_PATH = re.compile(rf'/(?:result/)?({STUDENT_ID.pattern})(?:/|$)')
LANDING_PATH = re.compile(rf'(/result)?/({STUDENT_ID.pattern})(?:/({SUBJECT_PATTERN}))?')
REGISTER_PATH = re.compile(rf'/({STUDENT_ID.pattern})/register')
RETIRED_PATH = re.compile(r'^/(?:result/)?[^/]+(?:_(?:reading|math|korean)|/(?:reading|math|korean))(?:/|$)')
INSTRUCTIONS_PATH = re.compile(rf'/result/({STUDENT_ID.pattern})(?:/({SUBJECT_PATTERN}))?/api/instructions(?:/([a-z_]+\.md))?')
PROFILE_PATH = re.compile(rf'/result/({STUDENT_ID.pattern})(?:/(독해))?/api/profile')
COMMON_MODEL_PATH = re.compile(rf'/result/({STUDENT_ID.pattern})/api/model-settings')
LOCK = threading.RLock()
JOBS = queue.Queue()
IN_FLIGHT = set()
PRINT_JOBS = queue.Queue()


@dataclass(frozen=True)
class SubjectStudent:
    name: str
    subject: str


def student_name(student):
    return student.name if isinstance(student, SubjectStudent) else student


def student_subject(student):
    return student.subject if isinstance(student, SubjectStudent) else '수학'


def student_for_subject(name, subject):
    if not re.fullmatch(SUBJECT_PATTERN, subject) or subject not in subjects_for(DATA, name):
        raise ValueError('등록되지 않은 과목입니다.')
    return name if subject == '수학' else SubjectStudent(name, subject)


def practice_url(student, job_id):
    name = student_name(student) or 'tflight'
    return f'{TUTOR_BASE_URL}/{name}/{quote(student_subject(student))}#job/{job_id}'


def recognize_practice(files, student, selected_parent):
    matches = set()
    rotations = []
    for file in files:
        angles = []
        for text, rotation in read_qr_codes(file):
            try:
                link = urlsplit(text)
            except ValueError:
                continue
            route = re.fullmatch(rf'/({STUDENT_ID.pattern})/({SUBJECT_PATTERN})/?', printed_path(link.path))
            if not route or not link.fragment.startswith('job/'):
                continue
            job_id = link.fragment.removeprefix('job/')
            if not JOB_ID.fullmatch(job_id):
                continue
            if route[1] != (student_name(student) or 'tflight') or route[2] != student_subject(student):
                raise ValueError('다른 학생이나 과목의 복습지가 보여요. 해당 학습에서 올려 주세요.')
            matches.add(job_id)
            angles.append(rotation)
        rotations.append(agreed_rotation(angles))
    if len(matches) > 1 or (matches and selected_parent and selected_parent not in matches):
        raise ValueError('서로 다른 복습지가 보여요. 같은 복습지 사진만 올려 주세요.')
    return next(iter(matches), selected_parent), rotations


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, value):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def student_root(student=None):
    name = student_name(student)
    if name is None:
        return DATA
    if not STUDENT_ID.fullmatch(name) or name in RESERVED_NAMES:
        raise ValueError('학습 이름은 영문, 숫자, - 또는 _로 입력해 주세요.')
    subject = student_subject(student)
    if not re.fullmatch(SUBJECT_PATTERN, subject):
        raise ValueError('과목 이름을 확인해 주세요.')
    return DATA / 'students' / name / subject


def students():
    return [None] + [path.name for path in sorted((DATA / 'students').glob('*')) if path.is_dir() and STUDENT_ID.fullmatch(path.name) and path.name not in RESERVED_NAMES]


def workbook_students():
    names = students()
    return names + [student_for_subject(name, subject) for name in names if name
                    for subject in subjects_for(DATA, name) if subject not in ('수학', '독해')]


def job_path(job_id, student=None):
    if not JOB_ID.fullmatch(job_id):
        raise ValueError('잘못된 학습 번호입니다.')
    path = student_root(student) / job_id
    if not (path / 'job.json').is_file():
        raise ValueError('학습 기록을 찾을 수 없습니다.')
    return path


def jobs(student=None):
    return sorted((read_json(path) for path in student_root(student).glob('*/*/job.json')), key=lambda job: job['created'], reverse=True)


def student_profile(student):
    return load_student_profile(DATA, student_name(student))


def display_name(student):
    return student_profile(student).get('display_name') or student_name(student) or '학생'


def codex_settings(student):
    return model_settings(student_profile(student), student_subject(student))


def workbook_instructions(student, task):
    name = student_name(student)
    grade = current_grade(ensure_profile(DATA, name), datetime.now(TZ))
    return instruction_store.load_instructions(DATA, name, student_subject(student), task, grade=grade)


def learning_records(student):
    records = []
    for job in jobs(student):
        record = {key: job[key] for key in ('id', 'created', 'parent', 'status')}
        if job['status'] == 'done':
            result = read_json(job_path(job['id'], student) / 'result.json')
            counts = {status: 0 for status in ('correct', 'incorrect', 'blank', 'unattempted', 'unreadable', 'already_graded')}
            for question in result['questions']:
                counts[question['status']] += 1
            record.update(title=result['title'], summary=result['summary'], counts=counts)
        records.append(record)
    return records


def create_job(files, parent, student=None, last_question='', upload_id='', *,
               prepare_orientation=False, qr_rotations=None):
    if upload_id:
        if not re.fullmatch(r'[A-Za-z0-9-]{1,80}', upload_id):
            raise ValueError('잘못된 업로드 번호입니다.')
        existing = next((job for job in jobs(student) if job.get('upload_id') == upload_id), None)
        if existing:
            return existing
    if not 1 <= len(files) <= MAX_PHOTOS:
        raise ValueError(f'사진을 1~{MAX_PHOTOS}장 선택해 주세요.')
    if parent:
        previous = job_path(parent, student)
        if read_json(previous / 'job.json')['parent'] or not (previous / 'result.json').exists():
            raise ValueError('복습 학습은 한 번만 할 수 있습니다.')
        if not read_json(previous / 'result.json')['practice']:
            raise ValueError('출제된 복습 문제가 없습니다.')
        if any(job['parent'] == parent for job in jobs(student)):
            raise ValueError('이미 복습 사진을 제출했습니다.')
    instruction_store.initialize_student(DATA, student_name(student))
    now = datetime.now(TZ)
    job_id = f'{now:%Y-%m-%d}/{uuid.uuid4().hex[:12]}'
    path = student_root(student) / job_id
    path.mkdir(parents=True)
    photos = []
    store_photo = stage_photo if prepare_orientation else save_photo
    try:
        for index, file in enumerate(files, 1):
            name = f'photo-{index:02}.jpg'
            store_photo(file, path / name, qr_rotation=qr_rotations[index - 1] if qr_rotations is not None else None)
            photos.append(name)
    except Exception:
        import shutil
        shutil.rmtree(path)
        raise ValueError('사진을 읽을 수 없습니다. JPEG, PNG 또는 HEIC 사진으로 다시 올려 주세요.')
    job = {'id': job_id, 'created': now.isoformat(), 'parent': parent, 'photos': photos,
           'status': 'preparing' if prepare_orientation else 'pending',
           'last_question': last_question[:100].strip(), 'upload_id': upload_id}
    write_json(path / 'job.json', job)
    return job


def queue_workbook_upload(student, job_id):
    path = job_path(job_id, student)
    job = read_json(path / 'job.json')

    def finished(error):
        with LOCK:
            current = read_json(path / 'job.json')
            if current['status'] != 'preparing':
                return
            if error:
                current.update(status='error', error=PHOTO_PREPARATION_ERROR)
            else:
                current['status'] = 'pending'
            write_json(path / 'job.json', current)
            if not error:
                enqueue(student, job_id)

    queue_upload([path / name for name in job['photos']], finished)


def validate_result(result):
    if not isinstance(result, dict):
        raise ValueError('채점 결과는 JSON 객체여야 합니다.')
    # Older results predate source numbers and structured weakness records.
    for question in result.get('questions', []):
        for field in ('page', 'printed_question', 'problem_id'):
            question.setdefault(field, '')
    for item in result.get('practice', []):
        item.setdefault('source_numbers', [q['number'] for q in result.get('questions', []) if q['topic'] == item['topic'] and q['status'] in ('incorrect', 'blank')])
    for index, weakness in enumerate(result.get('weaknesses', [])):
        if isinstance(weakness, str):
            result['weaknesses'][index] = {'description': weakness, 'source_numbers': [q['number'] for q in result.get('questions', []) if q['status'] in ('incorrect', 'blank')]}
    def validate(value, schema):
        kind = schema['type']
        if kind == 'object':
            if isinstance(value, dict) and 'diagram' in schema['properties']:
                value.setdefault('diagram', [])
            if not isinstance(value, dict) or set(value) != set(schema['required']):
                raise ValueError('결과 JSON의 필드가 일치하지 않습니다.')
            for key, child in schema['properties'].items():
                validate(value[key], child)
        elif kind == 'array':
            if not isinstance(value, list):
                raise ValueError('결과 JSON 배열이 올바르지 않습니다.')
            for item in value:
                validate(item, schema['items'])
        elif kind == 'string':
            if not isinstance(value, str) or ('enum' in schema and value not in schema['enum']):
                raise ValueError('결과 JSON 문자열이 올바르지 않습니다.')
        elif kind == 'number':
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError('그림 좌표가 올바르지 않습니다.')
        elif kind == 'boolean':
            if type(value) is not bool:
                raise ValueError('그림 점선 속성이 올바르지 않습니다.')
    validate(result, read_json(SCHEMA))
    for item in result['questions'] + result['practice']:
        for shape in item['diagram']:
            kind = shape['kind']
            points = shape['points']
            if kind in ('line', 'circle', 'text'):
                valid = len(points) == {'line': 4, 'circle': 3, 'text': 2}[kind]
            else:
                valid = len(points) >= (6 if kind == 'polygon' else 4) and len(points) % 2 == 0
            if not valid or any(abs(coordinate) > 2000 for coordinate in points):
                raise ValueError('그림 좌표가 올바르지 않습니다.')
            for color in (shape['stroke'], shape['fill']):
                if not re.fullmatch(r'none|#[0-9a-fA-F]{6}', color):
                    raise ValueError('그림 색상이 올바르지 않습니다.')


def apply_time_limit(result, last_question=''):
    questions = result['questions']
    def number_key(number):
        return re.sub(r'\s+', '', number).removesuffix('번')
    if last_question:
        matches = [i for i, question in enumerate(questions) if number_key(question['number']) == number_key(last_question)]
        if not matches:
            matches = [i for i, question in enumerate(questions) if printed_number(question) == normalized_problem(last_question.removesuffix('번'))]
        if len(matches) == 1:
            for question in questions[matches[0] + 1:]:
                if question['status'] != 'already_graded':
                    question['status'] = 'unattempted'
    # A contiguous run of unfinished answers at the end is a time limit,
    # even if the model initially classified them as blank.
    for question in reversed(questions):
        if question['status'] == 'already_graded':
            continue
        if question['status'] not in ('blank', 'unattempted'):
            break
        question['status'] = 'unattempted'
    for question in questions:
        if question['status'] == 'unattempted':
            question.update(student_answer='', correct_answer='', explanation=[], diagram=[])


def normalized_problem(text):
    text = unicodedata.normalize('NFKC', text).casefold()
    text = re.sub(r'(\d+)\s*(?:과|와|\s+)\s*(\d+)\s*/\s*(\d+)', r'\1+\2/\3', text)
    return re.sub(r'\s+|[。?!]|(?<!\d)\.|\.(?!\d)', '', text.replace('*', '×'))


def page_key(page):
    return re.sub(r'[^\d]', '', page) if re.fullmatch(r'\s*(?:p\.?\s*)?\d+\s*(?:쪽|페이지)?\s*', page, re.I) else normalized_problem(page)


def printed_number(question):
    number = re.sub(r'\s*\(묶음 \d+(?:-\d+)?\)$', '', question['number'])
    page = page_key(question.get('page', ''))
    if page:
        number = re.sub(rf'^(?:p\.?\s*)?{re.escape(page)}\s*(?:쪽\s*|페이지\s*|[:/·]\s*)', '', number, flags=re.I)
    return normalized_problem(number.removesuffix('번'))


def problem_id(question):
    printed = normalized_problem(question.get('printed_question', ''))
    if not printed:
        return ''
    key = '\x1f'.join((page_key(question.get('page', '')), printed_number(question), printed))
    return hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]


def workbook_history(student, exclude_job=None):
    history = {}
    for job in jobs(student):
        if job['id'] == exclude_job or job['parent'] or job['status'] != 'done':
            continue
        result = read_json(job_path(job['id'], student) / 'result.json')
        for question in result['questions']:
            identity = question.get('problem_id') or problem_id(question)
            if not identity or question['status'] == 'already_graded':
                continue
            previous = history.get(identity)
            if previous is None or (previous['status'] not in ('correct', 'incorrect') and question['status'] in ('correct', 'incorrect')):
                history[identity] = {**question, 'problem_id': identity}
    return history


def same_printed_problem(current, previous):
    left, right = (page_key(q.get('page', '')) for q in (current, previous))
    if left and right and left != right:
        return False
    if printed_number(current) != printed_number(previous):
        return False
    a, b = (normalized_problem(q.get('printed_question', '')) for q in (current, previous))
    if not a or not b:
        return False
    if a == b:
        return True
    # Match minor transcription differences only with the same visible page,
    # problem number and numerical data, and an explicit history match.
    quantities = re.findall(r'\d+(?:[./]\d+)?', a)
    return bool(left and right and quantities and quantities == re.findall(r'\d+(?:[./]\d+)?', b) and SequenceMatcher(None, a, b).ratio() >= 0.76)


def deduplicate_workbook(result, history):
    for question in result['questions']:
        identity = problem_id(question)
        candidate = history.get(identity)
        referenced = history.get(question.get('problem_id'))
        if candidate is None and referenced and same_printed_problem(question, referenced):
            candidate = referenced
        if candidate is None and question.get('printed_question'):
            matches = [known for known in history.values() if same_printed_problem(question, known) and normalized_problem(question['printed_question']) == normalized_problem(known['printed_question'])]
            if len(matches) == 1:
                candidate = matches[0]
        if candidate:
            identity = candidate['problem_id']
        question['problem_id'] = identity
        if candidate and candidate['status'] in ('correct', 'incorrect'):
            question.update(status='already_graded', student_answer='', correct_answer='', explanation=[], diagram=[])
        elif question['status'] == 'already_graded':
            # Unverified history matches must not silently discard a new answer.
            question.update(status='unreadable', correct_answer='', explanation=['이전 기록과 같은 문제인지 확인이 필요해요.'], diagram=[])
        if identity and question['status'] in ('correct', 'incorrect'):
            history[identity] = question.copy()


def filter_learning_result(result):
    questions = result['questions']
    eligible = {q['number'] for q in questions if q['status'] in ('incorrect', 'blank')}
    result['practice'] = [p for p in result['practice'] if p['source_numbers'] and set(p['source_numbers']) <= eligible]
    result['weaknesses'] = [w for w in result['weaknesses'] if w['source_numbers'] and set(w['source_numbers']) <= eligible]
    duplicate = sum(q['status'] == 'already_graded' for q in questions)
    if duplicate or any(q['status'] == 'unattempted' for q in questions):
        correct = sum(q['status'] == 'correct' for q in questions)
        checked = sum(q['status'] in ('correct', 'incorrect') for q in questions)
        skipped = f' 지난번에 채점한 {duplicate}개는 제외했어요.' if duplicate else ''
        result['summary'] = f'오늘 새로 확인한 답은 {checked}개, 정답은 {correct}개예요.{skipped} 정해진 시간만큼 열심히 공부했어요!'


def merge_batches(results):
    counts = {}
    for result in results:
        for question in result['questions']:
            counts[question['number']] = counts.get(question['number'], 0) + 1
    titles = list(dict.fromkeys(result['title'] for result in results))
    combined = {'title': titles[0] if len(titles) == 1 else f'{titles[0]} 외', 'summary': '', 'questions': [], 'practice': [], 'weaknesses': []}
    used = set()
    for batch_number, result in enumerate(results, 1):
        labels = {}
        for question_index, question in enumerate(result['questions'], 1):
            original = question['number']
            label = original
            if counts[original] > 1:
                page = page_key(question['page'])
                if page and not re.match(rf'^(?:p\.?\s*)?{re.escape(page)}\s*(?:쪽|페이지|[:/·])', label, re.I):
                    label = f'{page}쪽 {label}'
                if not page:
                    label = f'{label} (묶음 {batch_number}-{question_index})'
            if label in used:
                label = f'{label} (묶음 {batch_number}-{question_index})'
            labels.setdefault(original, []).append(label)
            used.add(label)
            combined['questions'].append({**question, 'number': label})
        for key in ('practice', 'weaknesses'):
            for item in result[key]:
                sources = [label for number in item['source_numbers'] for label in labels.get(number, [])]
                combined[key].append({**item, 'source_numbers': list(dict.fromkeys(sources))})
    combined['summary'] = f'{len(combined["questions"])}문항을 확인했어요. 오늘도 수고했어요!'
    return combined


class MissingPractice(ValueError):
    def __init__(self, questions):
        super().__init__('복습 문제가 누락됐어요.')
        self.questions = questions


def one_practice_per_mistake(result, *, required=True):
    by_source = {}
    for item in result['practice']:
        if len(item['source_numbers']) == 1:
            by_source.setdefault(item['source_numbers'][0], item)
    mistakes = [q for q in result['questions'] if q['status'] in ('incorrect', 'blank')]
    missing = [q for q in mistakes if q['number'] not in by_source]
    if missing and required:
        raise MissingPractice(missing)
    return [by_source[q['number']] for q in mistakes if q['number'] in by_source]


def corrected_source_numbers(result):
    return {question['number'] for question in result['questions'] if question.get('correction')}


def eligible_practice_numbers(result):
    corrected = corrected_source_numbers(result)
    return [index for index, item in enumerate(result['practice'], 1)
            if not corrected.intersection(item['source_numbers'])]


def outstanding_practice(student, before):
    outstanding = {}
    history = {job['id']: job for job in jobs(student) if job['status'] == 'done'}
    events = []
    for review in reversed(list(history.values())):
        if not review['parent'] or review['created'] >= before:
            continue
        parent = history.get(review['parent'])
        if parent is None:
            continue
        published = read_json(job_path(parent['id'], student) / 'result.json')
        original = published['practice']
        eligible = set(eligible_practice_numbers(published))
        carry = parent.get('practice_carryover', {})
        result = read_json(job_path(review['id'], student) / 'result.json')
        for question in result['questions']:
            number = printed_number(question)
            if not re.fullmatch(r'[0-9]+', number) or not 1 <= int(number) <= len(original):
                continue
            index = int(number)
            origin = carry.get(str(index), f'{parent["id"]}:{index}')
            if index not in eligible:
                continue
            correction = question.get('correction')
            status = 'incorrect' if correction else question['status']
            events.append((review['created'], origin, status, original[index - 1]))
            if correction:
                events.append((correction['created'], origin, 'correct', original[index - 1]))
    for _, origin, status, item in sorted(events, key=lambda event: event[0]):
        if status == 'correct':
            outstanding.pop(origin, None)
        elif status == 'incorrect':
            outstanding[origin] = {**item, 'source_numbers': []}
    for origin in list(outstanding):
        job_id, _, number = origin.rpartition(':')
        if job_id in history:
            published = read_json(job_path(job_id, student) / 'result.json')
            if int(number) not in eligible_practice_numbers(published):
                outstanding.pop(origin)
    return outstanding


FRACTION = re.compile(r'(?<![\d/])(?:(\d+)(?:\s*(?:과|와)\s*|\s+))?(\d+)/(\d+)(?![\d/])')
FONT_PATH = '/usr/share/fonts/truetype/nanum/NanumGothic.ttf'


def pdf_math(text, directory):
    from PIL import Image, ImageDraw, ImageFont
    from xml.sax.saxutils import escape
    text_font = ImageFont.truetype(FONT_PATH, 48)
    output = []
    previous = 0
    for match in FRACTION.finditer(text):
        output.append(escape(text[previous:match.start()]).replace('\n', '<br/>'))
        whole, numerator, denominator = match.groups()
        fraction_width = max(text_font.getlength(numerator), text_font.getlength(denominator)) + 16
        whole_width = text_font.getlength(whole) + 8 if whole else 0
        width, height = math.ceil(whole_width + fraction_width), 112
        image = Image.new('RGBA', (width, height), (255, 255, 255, 0))
        draw = ImageDraw.Draw(image)
        center = whole_width + fraction_width / 2
        draw.text((center, 27), numerator, font=text_font, fill='black', anchor='mm')
        draw.line((whole_width + 3, 56, width - 3, 56), fill='black', width=4)
        draw.text((center, 85), denominator, font=text_font, fill='black', anchor='mm')
        if whole:
            draw.text((0, 56), whole, font=text_font, fill='black', anchor='lm')
        path = directory / f'fraction-{uuid.uuid4().hex}.png'
        image.save(path)
        output.append(f'<img src="{path}" width="{width / 4:.2f}" height="28" valign="middle"/>')
        previous = match.end()
    output.append(escape(text[previous:]).replace('\n', '<br/>'))
    return ''.join(output)


def pdf_diagram(elements):
    from reportlab.lib.colors import HexColor
    from reportlab.graphics.shapes import Drawing, Line, PolyLine, Polygon, Circle, String
    drawing = Drawing(300, 180)
    drawing.scale(0.75, 0.75)
    for element in elements:
        kind = element['kind']
        points = element['points']
        stroke = None if element['stroke'] == 'none' else HexColor(element['stroke'])
        fill = None if element['fill'] == 'none' else HexColor(element['fill'])
        if kind == 'text':
            shape = String(points[0], 240 - points[1], element['label'], fontName='Nanum', fontSize=16, textAnchor='middle', fillColor=stroke)
        else:
            if kind == 'circle':
                shape = Circle(points[0], 240 - points[1], points[2], fillColor=fill)
            else:
                points = [coordinate if i % 2 == 0 else 240 - coordinate for i, coordinate in enumerate(points)]
                if kind == 'line':
                    shape = Line(*points)
                elif kind == 'polygon':
                    shape = Polygon(points, fillColor=fill)
                else:
                    shape = PolyLine(points)
            shape.strokeColor = stroke
            shape.strokeWidth = 2
            if element['dashed']:
                shape.strokeDashArray = [6, 5]
        drawing.add(shape)
    return drawing


def make_pdf(path, result, *, upload_url, subject='수학', numbers=None):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, KeepTogether
    pdfmetrics.registerFont(TTFont('Nanum', FONT_PATH))
    style = ParagraphStyle('question', fontName='Nanum', fontSize=13, leading=22, autoLeading='max', alignment=TA_LEFT, splitLongWords=True)
    title = ParagraphStyle('title', parent=style, fontSize=23, leading=30)
    small = ParagraphStyle('small', parent=style, fontSize=10, textColor=colors.HexColor('#646464'))
    heading = f'오늘의 {subject} 복습'
    if numbers is not None:
        heading += ' (갱신)'
    story = [Paragraph('이름 ____________________  날짜 ____________________', small), Spacer(1, 25)]

    def footer(canvas, doc):
        canvas.setFont(title.fontName, title.fontSize)
        canvas.drawString(48, A4[1] - 53, heading)
        draw_worksheet_qr(canvas, upload_url, '복습 사진 올리기', 'Nanum')
        canvas.setFont('Nanum', 9)
        canvas.drawCentredString(A4[0] / 2, 25, str(doc.page))

    with tempfile.TemporaryDirectory() as directory:
        for number in numbers if numbers is not None else range(1, len(result['practice']) + 1):
            item = result['practice'][number - 1]
            question = html.escape(item['question']).replace('\n', '<br/>') if subject != '수학' else pdf_math(item['question'], Path(directory))
            contents = [Paragraph(f'{number}. {question}', style)]
            if item.get('diagram'):
                contents.append(pdf_diagram(item['diagram']))
            contents.extend([Spacer(1, 60), Paragraph('답: ___________________________', small), Spacer(1, 20)])
            story.append(KeepTogether(contents))
        SimpleDocTemplate(str(path), pagesize=A4, leftMargin=48, rightMargin=48,
                          topMargin=WORKSHEET_TOP_MARGIN, bottomMargin=WORKSHEET_BOTTOM_MARGIN).build(
                              story, onFirstPage=footer, onLaterPages=footer)


def update_daily(day):
    lines = [f'# {day.name} 학습 기록', '']
    records = sorted(day.glob('*/job.json'), key=lambda path: read_json(path)['created'])
    for record in records:
        path = record.parent
        if not (path / 'result.json').exists():
            continue
        job = read_json(record)
        result = read_json(path / 'result.json')
        correct = sum(q['status'] == 'correct' for q in result['questions'])
        readable = sum(q['status'] in ('correct', 'incorrect') for q in result['questions'])
        blanks = sum(q['status'] == 'blank' for q in result['questions'])
        unattempted = sum(q['status'] == 'unattempted' for q in result['questions'])
        duplicate = sum(q['status'] == 'already_graded' for q in result['questions'])
        unreadable = sum(q['status'] == 'unreadable' for q in result['questions'])
        lines.extend([f"## {'복습' if job['parent'] else '문제집'} · {result['title']}", '', f'- 정답 {correct}/{readable} (미응답 {blanks}, 시간 내 미풀이 {unattempted}, 이전 채점 {duplicate}, 판독 불가 {unreadable})', f'- {result["summary"]}', ''])
        for question in result['questions']:
            if question['status'] not in ('correct', 'unattempted', 'already_graded'):
                lines.extend([f"- {question['number']}번 · {question['topic']} · {question['status']}", f"  - 학생 답: {question['student_answer']} / 정답: {question['correct_answer']}"])
                lines.extend(f'  - {step}' for step in question['explanation'])
        if result['weaknesses']:
            lines.extend(['', '다음 학습에서 확인할 개념', *[f'- {item if isinstance(item, str) else item["description"]}' for item in result['weaknesses']]])
        lines.append('')
    temp = day / 'daily.md.tmp'
    temp.write_text('\n'.join(lines), encoding='utf-8')
    temp.replace(day / 'daily.md')


def publish(job_id, result, student=None, auto_print=True):
    path = job_path(job_id, student)
    subject = student_subject(student)
    with LOCK:
        validate_result(result)
        job = read_json(path / 'job.json')
        if not job['parent']:
            deduplicate_workbook(result, workbook_history(student, exclude_job=job_id))
        apply_time_limit(result, job.get('last_question', ''))
        filter_learning_result(result)
        if job['parent'] and result['practice']:
            raise ValueError('복습 결과에는 추가 문제를 출제할 수 없습니다.')
        if not job['parent'] and job['status'] != 'done':
            carry = outstanding_practice(student, job['created'])
            result['practice'] = list(carry.values()) + one_practice_per_mistake(result, required=subject == '수학')
            job['practice_carryover'] = {str(index): origin for index, origin in enumerate(carry, 1)}
        elif job.get('practice_carryover'):
            result['practice'] = read_json(path / 'result.json')['practice']
        if result['practice']:
            temporary_pdf = path / 'practice.tmp.pdf'
            make_pdf(temporary_pdf, result, upload_url=practice_url(student, job_id), subject=subject)
            temporary_pdf.replace(path / 'practice.pdf')
        else:
            (path / 'practice.pdf').unlink(missing_ok=True)
        write_json(path / 'result.json', result)
        write_json(path / 'mistakes.json', mistake_log(job, result))
        update_daily(path.parent)
        if job['status'] != 'done' and notifications.origin_for(DATA, student_name(student)):
            job['notification'] = {'status': 'pending', 'attempts': 0}
        job['status'] = 'done'
        job.pop('error', None)
        if auto_print and result['practice'] and 'print' not in job and PRINT_CONFIG.exists():
            job['print'] = {'status': 'pending'}
        write_json(path / 'job.json', job)
        if job.get('print', {}).get('status') == 'pending':
            PRINT_JOBS.put((student, job_id))
        if job.get('notification', {}).get('status') == 'pending':
            notifications.enqueue(send_notification, student, job_id)


def grade_workbook(path, photos, prompt, session_file, output, *, settings):
    text = invoke_codex(prompt, session_file, SCHEMA, [path / photo for photo in photos],
                        settings=settings, timeout=None, log_path=path / 'codex.log', ignore_user_config=True)
    result = json.loads(text)
    validate_result(result)
    write_json(output, result)
    return result


def publish_codex_result(job_id, student, output, session_file, settings):
    try:
        publish(job_id, read_json(output), student)
    except MissingPractice as missing:
        context = [{key: q[key] for key in ('number', 'topic', 'printed_question', 'correct_answer', 'explanation')} for q in missing.questions]
        prompt = workbook_instructions(student, 'repair') + '\n\n' + json.dumps(context, ensure_ascii=False)
        repair = grade_workbook(output.parent, [], prompt, session_file, output.parent / 'codex-practice-repair.json', settings=settings)
        result = read_json(output)
        result['practice'].extend(repair['practice'])
        publish(job_id, result, student)


def run_codex(job_id, student=None):
    root = student_root(student)
    path = job_path(job_id, student)
    job = read_json(path / 'job.json')
    output = path / 'codex-result.json'
    session_file = root / 'codex-session.txt'
    settings = codex_settings(student)
    if output.exists():
        try:
            saved_result = read_json(output)
            validate_result(saved_result)
        except (ValueError, OSError):
            pass
        else:
            publish_codex_result(job_id, student, output, session_file, settings)
            return
    job['status'] = 'working'
    write_json(path / 'job.json', job)
    instructions = workbook_instructions(student, 'practice' if job['parent'] else 'workbook')
    task = {'학습 종류': '복습지' if job['parent'] else '문제집'}
    if job['parent']:
        original = read_json(job_path(job['parent'], student) / 'result.json')
        task['원래 복습 문제와 답'] = original['practice']
    else:
        history = [{key: q[key] for key in ('problem_id', 'page', 'number', 'printed_question', 'status')} for q in list(workbook_history(student, exclude_job=job_id).values())[:160]]
        task['최근 문제집 문항 식별 기록'] = history
    daily = '\n\n'.join(p.read_text(encoding='utf-8') for p in sorted(root.glob('*/daily.md'))[-7:])
    photos = job['photos']
    if len(photos) <= PHOTOS_PER_BATCH:
        if job.get('last_question'):
            task['보호자가 알려 준 마지막 풀이 문제 번호'] = job['last_question']
        prompt = f'{instructions}\n\n최근 일일 기록:\n{daily}\n\n오늘 요청:\n' + json.dumps(task, ensure_ascii=False)
        result = grade_workbook(path, photos, prompt, session_file, output, settings=settings)
    else:
        batches = [photos[i:i + PHOTOS_PER_BATCH] for i in range(0, len(photos), PHOTOS_PER_BATCH)]
        results = []
        for index, batch in enumerate(batches, 1):
            part = path / f'codex-part-{index:02}.json'
            try:
                partial = read_json(part)
                validate_result(partial)
            except (OSError, ValueError):
                batch_task = {**task, '전체 사진 수': len(photos), '현재 묶음': index, '전체 묶음 수': len(batches)}
                prompt = f'{instructions}\n\n최근 일일 기록:\n{daily}\n\n오늘 요청:\n' + json.dumps(batch_task, ensure_ascii=False)
                partial = grade_workbook(path, batch, prompt, session_file, part, settings=settings)
            results.append(partial)
            job['progress'] = {'completed': min(index * PHOTOS_PER_BATCH, len(photos)), 'total': len(photos)}
            write_json(path / 'job.json', job)
        result = merge_batches(results)
        write_json(output, result)
    publish_codex_result(job_id, student, output, session_file, settings)


def mistake_log(job, result):
    topics = {}
    mistakes = []
    for question in result['questions']:
        status = question['status']
        if status not in ('correct', 'incorrect', 'blank'):
            continue
        topic = question['topic'] or '단원 미분류'
        counts = topics.setdefault(topic, {'correct': 0, 'incorrect': 0, 'blank': 0})
        counts[status] += 1
        if status != 'correct':
            mistakes.append({**{key: question.get(key, '') for key in
                               ('number', 'page', 'topic', 'status', 'printed_question', 'student_answer', 'correct_answer')},
                             'evidence': ' '.join(question['explanation'])[:320]})
    return {'id': job['id'], 'date': job['created'][:10], 'kind': '복습' if job['parent'] else '문제집',
            'parent': job['parent'], 'title': result['title'], 'topics': topics, 'mistakes': mistakes}


def load_mistake_log(student, job):
    path = job_path(job['id'], student)
    stored = path / 'mistakes.json'
    if stored.exists():
        return read_json(stored)
    return mistake_log(job, read_json(path / 'result.json'))


def parent_discussion_context(student, job_id):
    history = [job for job in jobs(student) if job['status'] == 'done' and (job_id is None or job['id'] == job_id)]
    totals = {}
    recent = []
    for job in history:
        log = load_mistake_log(student, job)
        for topic, counts in log['topics'].items():
            group = totals.setdefault(topic, {key: 0 for key in counts})
            for status, count in counts.items():
                group[status] += count
        if len(recent) < 12:
            recent.append({**log, 'mistakes': log['mistakes'][:6 if job_id is None else 60],
                           'mistake_count': len(log['mistakes'])})
    ranked = sorted(totals, key=lambda name: -totals[name]['incorrect'])
    return {'completed_count': len(history), 'topic_count': len(totals),
            'topics': {name: totals[name] for name in ranked[:60]}, 'records': recent}


def discussion_path(student, suffix):
    if suffix == 'overall':
        if not student or not student_root(student).is_dir():
            raise ValueError('학습 기록을 찾을 수 없어요.')
        return None, student_root(student) / 'discussion-overall.json', None
    job_id, _, index = suffix.rpartition('/')
    path = job_path(job_id, student)
    if read_json(path / 'job.json')['status'] != 'done':
        raise ValueError('채점이 끝난 학습을 선택해 주세요.')
    if index == 'session':
        return job_id, path / 'discussion-session.json', None
    if not re.fullmatch(r'0|[1-9][0-9]{0,4}', index):
        raise ValueError('문항을 선택해 주세요.')
    questions = read_json(path / 'result.json')['questions']
    if int(index) >= len(questions) or questions[int(index)]['status'] in ('already_graded', 'unattempted'):
        raise ValueError('이 문항은 질문할 수 없어요.')
    return job_id, path / f'discussion-{index}.json', questions[int(index)]


def discussion_turns(path):
    return read_json(path) if path.exists() else []


def discussion_details(path):
    indices = []
    language_notes = []
    for file in path.glob('discussion-*.json'):
        index = file.stem.removeprefix('discussion-')
        if not re.fullmatch(r'0|[1-9][0-9]{0,4}', index):
            continue
        turns = discussion_turns(file)
        if any(turn.get('text') or turn.get('reply') for turn in turns):
            indices.append(int(index))
        language_notes.extend({'index': int(index), 'quote': turn['language_note']}
                              for turn in turns if turn.get('language_note'))
    return sorted(indices), sorted(language_notes, key=lambda note: note['index'])


def apply_workbook_correction(student, job_id, index, turn_id, decision):
    with LOCK:
        path = job_path(job_id, student)
        result = read_json(path / 'result.json')
        question = result['questions'][int(index)]
        correction = question.get('correction')
        if not correction:
            reason, quote = decision['reason'].strip(), decision['evidence'].strip()
            if (decision['accept'] is not True or question['status'] != 'incorrect'
                    or not question['student_answer'].strip()
                    or not chats.verified_evidence(decision, [question.get('printed_question', '')])):
                return None
            correction = {'turn_id': turn_id, 'created': datetime.now(TZ).isoformat(),
                          'previous_status': question['status'], 'previous_explanation': question['explanation'],
                          'previous_answer': question['correct_answer'],
                          'reason': reason, 'evidence': quote}
            question.update(status='correct', correct_answer=question['student_answer'],
                            explanation=[reason], correction=correction)
            eligible = {q['number'] for q in result['questions'] if q['status'] in ('incorrect', 'blank')}
            weaknesses = []
            for item in result['weaknesses']:
                if isinstance(item, str):
                    weaknesses.append(item)
                else:
                    sources = [number for number in item['source_numbers'] if number in eligible]
                    if sources:
                        weaknesses.append({**item, 'source_numbers': sources})
            result['weaknesses'] = weaknesses
            correct = sum(q['status'] == 'correct' for q in result['questions'])
            attempted = sum(q['status'] in ('correct', 'incorrect') for q in result['questions'])
            result['summary'] = f'대화에서 답을 다시 확인했어요. 현재 정답은 {attempted}문항 중 {correct}개예요.'
            write_json(path / 'result.json', result)
        if correction['turn_id'] != turn_id:
            return None
        write_json(path / 'mistakes.json', mistake_log(read_json(path / 'job.json'), result))
        update_daily(path.parent)
        return correction


def run_discussion(student, job_id, index):
    _, path, question = discussion_path(student, 'overall' if job_id is None else f'{job_id}/{index}')
    with LOCK:
        turns = discussion_turns(path)
        turn = turns[-1]
        if turn['status'] not in ('pending', 'working'):
            return
        turn['status'] = 'working'
        write_json(path, turns)
    fields = ['number', 'page', 'printed_question', 'topic', 'student_answer', 'correct_answer',
              'explanation', 'diagram', 'status', 'correction']
    try:
        if question is None:
            evidence = {'학습 기록': parent_discussion_context(student, job_id)}
        else:
            evidence = {'문항': {key: question.get(key) for key in fields}}
        cache = path.with_suffix('.review.json' if question else '.reply')
        decision = chats.answer(DATA, student_name(student), student_subject(student), index,
                                turns, evidence, cache=cache)
        if question:
            correction = apply_workbook_correction(student, job_id, index, turn['id'], decision)
            if correction:
                turn['correction'] = correction
            elif decision['accept'] and question['status'] == 'incorrect':
                turn['reply'] = chats.UNCONFIRMED
    except Exception as exc:
        print(f'Discussion {job_id}/{index}: {exc}', file=sys.stderr, flush=True)
        turn['status'] = 'error'
        turn.pop('reply', None)
        if isinstance(exc, CodexModelUnavailable):
            turn['error'] = str(exc)
    with LOCK:
        write_json(path, turns)


def enqueue(student, job_id, discussion=None):
    with LOCK:
        key = (student, job_id, discussion)
        if discussion is not None:
            JOBS.put(key)
            return
        if key not in IN_FLIGHT:
            IN_FLIGHT.add(key)
            JOBS.put(key)


def worker():
    while True:
        student, job_id, discussion = JOBS.get()
        error = None
        try:
            with session_lock(student_root(student)):
                if discussion is None:
                    run_codex(job_id, student)
                else:
                    run_discussion(student, job_id, discussion)
            learning_progress.enqueue(reading_submission.DB, student_name(student), student_subject(student))
        except Exception as exc:
            error = exc
            print(f'{job_id}: {exc}', file=sys.stderr, flush=True)
        finally:
            with LOCK:
                IN_FLIGHT.discard((student, job_id, discussion))
                if error is not None and discussion is None:
                    path = job_path(job_id, student)
                    job = read_json(path / 'job.json')
                    message = str(error) if isinstance(error, CodexModelUnavailable) else '채점 중 문제가 발생했어요. 아래 버튼으로 다시 시도할 수 있어요.'
                    job.update(status='error', error=message)
                    write_json(path / 'job.json', job)
            JOBS.task_done()


def submit_pdf_to_printer(path, title, *, grayscale=False):
    try:
        destination = read_json(PRINT_CONFIG)['destination']
        command = ['lp', '-d', destination, '-n', '1', '-o', 'media=A4', '-o', 'sides=one-sided', '-t', title]
        if grayscale:
            command.extend(['-o', 'ColorModel=Gray'])
        result = subprocess.run([*command, str(path)], capture_output=True, text=True, timeout=30, check=True)
        request = re.search(r'\b[\w.-]+-\d+\b', result.stdout)
        return {'status': 'submitted', 'request_id': request.group(0) if request else '', 'printer': destination}
    except subprocess.TimeoutExpired:
        return {'status': 'unknown', 'error': '출력 요청의 응답을 받지 못했어요. 프린터를 확인해 주세요.'}
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        print(f'Printer request failed for {title}: {exc}', file=sys.stderr, flush=True)
        return {'status': 'failed', 'error': '프린터에 연결하지 못했어요. 확인 후 다시 시도해 주세요.'}


def practice_refresh_info(result, job):
    numbers = eligible_practice_numbers(result)
    if job.get('print', {}).get('status') != 'submitted' or len(numbers) == len(result['practice']):
        return None
    revision = job.get('practice_revision', {})
    state = revision.get('print', {})
    sources = {number for index, item in enumerate(result['practice'], 1) if index not in numbers
               for number in item['source_numbers']} & corrected_source_numbers(result)
    return {'remaining': len(numbers), 'sources': sorted(sources), 'has_pdf': bool(revision),
            'print': state, 'can_print': bool(numbers) and state.get('status') not in ('pending', 'submitting')
            and (numbers != revision.get('numbers') or state.get('status') != 'submitted')}


def queue_practice_refresh(student, job_id):
    path = job_path(job_id, student)
    with LOCK:
        job = read_json(path / 'job.json')
        if job['status'] != 'done' or not PRINT_CONFIG.exists():
            raise ValueError('복습 문제지를 출력할 수 없어요.')
        result = read_json(path / 'result.json')
        info = practice_refresh_info(result, job)
        if not info or not info['remaining']:
            raise ValueError('갱신해서 인쇄할 복습 문제가 없어요.')
        if not info['can_print']:
            return
        numbers = eligible_practice_numbers(result)
        temporary = path / 'practice-revised.tmp.pdf'
        make_pdf(temporary, result, upload_url=practice_url(student, job_id),
                 subject=student_subject(student), numbers=numbers)
        temporary.replace(path / 'practice-revised.pdf')
        job['practice_revision'] = {'numbers': numbers, 'print': {'status': 'pending'}}
        write_json(path / 'job.json', job)
        PRINT_JOBS.put((student, job_id, True))


def print_practice(student, job_id, revised=False):
    path = job_path(job_id, student)
    with LOCK:
        job = read_json(path / 'job.json')
        entry = job.get('practice_revision', {}) if revised else job
        if entry.get('print', {}).get('status') != 'pending':
            return
        entry['print'] = {'status': 'submitting'}
        write_json(path / 'job.json', job)
    title = f'{student_subject(student).title()} practice {student_name(student) or "tflight"} {job_id.replace("/", "-")}'
    state = submit_pdf_to_printer(path / ('practice-revised.pdf' if revised else 'practice.pdf'),
                                  title + (' revised' if revised else ''))
    with LOCK:
        job = read_json(path / 'job.json')
        entry = job['practice_revision'] if revised else job
        entry['print'] = state
        write_json(path / 'job.json', job)


def print_worker():
    while True:
        student, job_id, *revision = PRINT_JOBS.get()
        try:
            print_practice(student, job_id, *revision)
        except Exception as exc:
            print(f'Print worker error for {job_id}: {exc}', file=sys.stderr, flush=True)
        finally:
            PRINT_JOBS.task_done()


def notification_payload(student, job, result, origin):
    statuses = [question['status'] for question in result['questions']]
    correct = statuses.count('correct')
    total = correct + statuses.count('incorrect')
    comment = notifications.short_comment(result['summary'])
    subject = student_subject(student)
    name = student_name(student)
    label = f'{subject} ' if subject != '수학' else ''
    identifier = f'{name}/{subject}' if subject != '수학' else name
    return {'id': f'{identifier}/{job["id"]}', 'title': f'{display_name(student)} · {label}{"복습" if job["parent"] else "문제집"} 채점 완료',
            'correct': correct, 'total': total, 'comment': comment,
            'url': f'{origin}/result/{name}/{quote(subject)}#job/{job["id"]}'}


def send_notification(student, job_id):
    path = job_path(job_id, student)
    with LOCK:
        job = read_json(path / 'job.json')
        state = job.get('notification', {})
        origin = notifications.origin_for(DATA, student_name(student))
        if state.get('status') != 'pending' or not origin:
            return
        payload = notification_payload(student, job, read_json(path / 'result.json'), origin)
    status = notifications.send(DATA, student_name(student), payload, state['attempts'])
    with LOCK:
        job = read_json(path / 'job.json')
        job['notification'] = {'status': status, 'attempts': state['attempts'] + 1}
        write_json(path / 'job.json', job)
    if status == 'pending':
        notifications.enqueue(send_notification, student, job_id, delay=30)


def landing_page(title, content, home, legacy_math=''):
    page = (STATIC / 'index.html').read_text(encoding='utf-8')
    attributes = '<body data-landing>'
    if legacy_math:
        attributes = f'<body data-landing data-legacy-math="{legacy_math}">'
    page = (page.replace('오늘의 수학', html.escape(title))
            .replace('<body>', attributes)
            .replace('href="#home"', f'href="{home}"'))
    return re.sub(r'<main id="app".*?</main>',
                  lambda _: f'<main id="app">{content}</main>',
                  page, count=1, flags=re.DOTALL).encode()


def unregistered_student(path):
    match = STUDENT_PATH.match(path)
    if not match or match[1] in RESERVED_NAMES:
        return None
    if not (student_home(DATA, match[1]) / 'profile.json').is_file():
        return match[1]


def registration_page(student):
    content = (f'<section class="hero"><h1>새 학생을 추가할까요?</h1>'
               f'<p>학습 주소 <strong>/{student}</strong></p></section>'
               '<section class="card instruction-editor registration" data-register-student></section>')
    return landing_page('학생 등록', content, '/')


def student_landing(student, parent=False):
    instruction_store.initialize_student(DATA, student)
    name = html.escape(display_name(student))
    root = f'{"/result" if parent else ""}/{student}'
    title = '종합 학습 기록' if parent else '과목 선택'
    cards, recent = [], []
    for subject in subjects_for(DATA, student):
        reading = subject == '독해'
        description = '학습지 읽기와 요약' if reading else '문제집 사진 채점과 복습'
        if parent and reading:
            with closing(connect_reading(reading_submission.DB, student)) as connection:
                records = connection.execute("""
                    SELECT w.id, w.study_date, json_extract(w.worksheet_json, '$.title') AS title
                    FROM reading_worksheets w JOIN reading_submissions s ON s.sheet_id=w.id
                    WHERE w.student=? ORDER BY w.study_date DESC, w.rowid DESC
                """, (student,)).fetchall()
            description = f'답안 제출 {len(records)}회'
            recent.extend((item['study_date'], subject, item['title'], f'{root}/독해/worksheet/{item["id"]}')
                          for item in records[:8])
        elif parent:
            records = jobs(student_for_subject(student, subject))
            description = f'채점 완료 {sum(job["status"] == "done" for job in records)}회'
            recent.extend((job['created'], subject, '복습 문제' if job['parent'] else '문제집 채점',
                           f'{root}/{subject}#job/{job["id"]}') for job in records[:8])
        cards.append(f'<a class="card record-card" href="{root}/{subject}"><div class="record-heading">'
                     f'<div><h2>{subject}</h2><p class="muted">{description}</p></div>'
                     '<span class="record-arrow" aria-hidden="true">→</span></div></a>')
    content = f'<section class="hero"><h1>{title}</h1><p>{name}</p></section>' + ''.join(cards)
    if parent:
        content += ('<div data-profile-settings></div><div data-model-settings></div>'
                    '<div data-student-instructions></div>')
        if recent:
            items = ''.join(
                f'<a class="history" href="{html.escape(url, quote=True)}"><div><strong>{html.escape(label)}</strong>'
                f'<span class="muted">{day[:10]} · {subject}</span></div><span class="record-arrow">→</span></a>'
                for day, subject, label, url in sorted(recent, key=lambda item: item[0], reverse=True)[:8]
            )
            content += '<div class="section-heading"><h2>최근 학습</h2></div><section class="card">' + items + '</section>'
    return landing_page(title, content, root, legacy_math=f'{root}/수학')


class Handler(BaseHTTPRequestHandler):
    def route(self):
        path = request_path(urlsplit(self.path).path)
        parts = path.lstrip('/').split('/', 1)
        if parts[0] in ('api', 'pdf', 'photo', 'thumb'):
            return 'tflight', path
        if not parts[0] or parts[0] in ('app.js', 'style.css', 'favicon.ico'):
            return None, path
        student = parts[0]
        student_root(student)
        tail = parts[1] if len(parts) > 1 else ''
        course, _, rest = tail.partition('/')
        if re.fullmatch(SUBJECT_PATTERN, course):
            # Keep the former worksheet-wide discussion URL working for open tabs.
            if course == '독해' and rest.startswith('discussion/'):
                rest = 'api/' + rest
            return student_for_subject(student, course), '/' + rest
        return student, '/' + tail

    def respond(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def json(self, value, status=200):
        self.respond(json.dumps(value, ensure_ascii=False).encode(), 'application/json; charset=utf-8', status)

    def redirect(self, location):
        self.send_response(302)
        self.send_header('Location', quote(location, safe='/?#=&%+'))
        self.send_header('Content-Length', '0')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()

    def do_GET(self):
        try:
            path = request_path(urlsplit(self.path).path).rstrip('/')
            if not path:
                return self.redirect('/tflight')
            if RETIRED_PATH.match(path):
                return self.json({'error': '페이지를 찾을 수 없습니다.'}, 404)
            landing = LANDING_PATH.fullmatch(path)
            if student := unregistered_student(path):
                if landing:
                    return self.respond(registration_page(student), 'text/html; charset=utf-8')
                return self.json({'error': '먼저 학생을 등록해 주세요.'}, 404)
            if profile := PROFILE_PATH.fullmatch(path):
                return self.profile_settings(*profile.groups())
            if common := COMMON_MODEL_PATH.fullmatch(path):
                return self.get_model_settings(common[1], None)
            if instructions := INSTRUCTIONS_PATH.fullmatch(path):
                return self.get_instructions(*instructions.groups())
            reading = get_reading_page(path)
            if reading is not None:
                return self.respond(*reading)
            if path == '/result':
                return self.redirect('/result/tflight')
            if landing:
                parent, name, subject = landing.groups()
                student_root(name)
                if subject is None:
                    return self.respond(student_landing(name, bool(parent)), 'text/html; charset=utf-8')
                if subject not in subjects_for(DATA, name):
                    if parent:
                        return self.json({'error': '등록되지 않은 과목입니다.'}, 404)
                    content = (f'<section class="card"><h1>{subject} 과목을 추가할까요?</h1>'
                               f'<p>{html.escape(display_name(name))}의 문제집 사진을 채점하고 복습 문제를 만들어요.</p>'
                               f'<form method="post" action="/{name}/{subject}/create">'
                               '<button class="primary" type="submit">과목 만들기</button></form>'
                               f'<a class="secondary" href="/{name}">과목 선택으로 돌아가기</a></section>')
                    return self.respond(landing_page('과목 추가', content, f'/{name}'), 'text/html; charset=utf-8')
                instruction_store.initialize_student(DATA, name)
                page = (STATIC / 'index.html').read_text(encoding='utf-8')
                page = page.replace('오늘의 수학', f'오늘의 {subject}')
                return self.respond(page.encode(), 'text/html; charset=utf-8')
            if path.startswith('/result/'):
                return self.json({'error': '학습 기록을 찾을 수 없습니다.'}, 404)
            student, url = self.route()
            if url == '/app.js':
                return self.respond((STATIC / 'app.js').read_bytes(), 'text/javascript; charset=utf-8')
            if url == '/style.css':
                return self.respond((STATIC / 'style.css').read_bytes(), 'text/css; charset=utf-8')
            if url == '/api/model-settings' and student:
                return self.get_model_settings(student_name(student), student_subject(student))
            if url.startswith('/api/discussion/'):
                suffix = url.removeprefix('/api/discussion/')
                if student_subject(student) == '독해':
                    turns = reading_discussion.load_turns(reading_submission.DB, student_name(student), suffix)
                else:
                    _, path, _ = discussion_path(student, suffix)
                    turns = discussion_turns(path)
                return self.json({'turns': turns})
            if student_subject(student) == '독해':
                return self.json({'error': '페이지를 찾을 수 없습니다.'}, 404)
            if url == '/api/jobs':
                return self.json({'jobs': jobs(student), 'mode': self.server.mode, 'student': student_name(student)})
            if url == '/api/records':
                return self.json({'records': learning_records(student), 'student': student_name(student), 'display_name': display_name(student)})
            if url.startswith('/api/upload-status/'):
                upload_id = url.removeprefix('/api/upload-status/')
                job = next((job for job in jobs(student) if job.get('upload_id') == upload_id), None)
                return self.json({'job': job})
            if url.startswith('/api/job/'):
                path = job_path(url.removeprefix('/api/job/'), student)
                job = read_json(path / 'job.json')
                job['display_name'] = display_name(student)
                if job['status'] in ('preparing', 'error'):
                    job['photos_ready'] = job['status'] != 'preparing' and not has_staged_photo(
                        path / name for name in job['photos'])
                if job['status'] == 'done':
                    job['result'] = read_json(path / 'result.json')
                    job['practice_refresh'] = practice_refresh_info(job['result'], job)
                    job['discussion_indices'], job['language_notes'] = discussion_details(path)
                    for item in job['result']['practice']:
                        item.pop('answer', None)
                job['review'] = next((item['id'] for item in jobs(student) if item['parent'] == job['id']), None)
                return self.json(job)
            if url.startswith('/pdf/'):
                path = job_path(url.removeprefix('/pdf/'), student)
                if not read_json(path / 'result.json')['practice']:
                    raise ValueError('복습 문제가 없습니다.')
                return self.respond((path / 'practice.pdf').read_bytes(), 'application/pdf')
            if url.startswith('/pdf-revised/'):
                path = job_path(url.removeprefix('/pdf-revised/'), student)
                return self.respond((path / 'practice-revised.pdf').read_bytes(), 'application/pdf')
            if url.startswith(('/photo/', '/thumb/')):
                thumbnail = url.startswith('/thumb/')
                job_id, name = url.split('/', 2)[2].rsplit('/', 1)
                path = job_path(job_id, student)
                if name not in read_json(path / 'job.json')['photos']:
                    raise ValueError('사진을 찾을 수 없습니다.')
                if thumbnail and (path / f'thumb-{name}').is_file():
                    name = f'thumb-{name}'
                return self.respond((path / name).read_bytes(), 'image/jpeg')
            self.json({'error': '페이지를 찾을 수 없습니다.'}, 404)
        except (ValueError, FileNotFoundError):
            self.json({'error': '학습 기록을 찾을 수 없습니다.'}, 404)

    def do_POST(self):
        try:
            path = request_path(urlsplit(self.path).path)
            if RETIRED_PATH.match(path) and not path.startswith('/internal/'):
                return self.json({'error': '페이지를 찾을 수 없습니다.'}, 404)
            if registration := REGISTER_PATH.fullmatch(path):
                return self.register_student(registration[1])
            if path != '/internal/reading/daily-print' and unregistered_student(path):
                return self.json({'error': '먼저 학생을 등록해 주세요.'}, 404)
            if create := re.fullmatch(rf'/({STUDENT_ID.pattern})/({SUBJECT_PATTERN})/create', path):
                student, subject = create.groups()
                home = student_root(student).parent
                ensure_profile(DATA, student)
                with edit_profile(DATA, student) as profile:
                    if subject not in profile['subjects']:
                        instruction_store.initialize_documents(home, subject)
                        profile['subjects'][subject] = new_subject(subject)
                return self.redirect(f'/{student}/{subject}')
            if profile := PROFILE_PATH.fullmatch(path):
                return self.profile_settings(*profile.groups(), save=True)
            if common := COMMON_MODEL_PATH.fullmatch(path):
                return self.post_model_settings(common[1], None)
            if (instructions := INSTRUCTIONS_PATH.fullmatch(path)) and instructions[3]:
                return self.post_instructions(*instructions.groups())
            if path == '/internal/reading/daily-print':
                return self.json(*reading_daily.request_print(
                    reading_submission.DB, DATA / 'reading-print-token',
                    self.headers.get('X-Reading-Print-Token', ''),
                    TUTOR_BASE_URL, submit_pdf_to_printer,
                ))
            reading_upload = reading_submission.HOME_UPLOAD.fullmatch(path)
            if reading_upload:
                return self.post_reading(reading_upload[1], 'upload', None)
            reading = reading_submission.POST_PATH.fullmatch(path)
            if reading:
                return self.post_reading(*reading.groups())
            student, url = self.route()
            if url == '/api/model-settings' and student:
                return self.post_model_settings(student_name(student), student_subject(student))
            if url.startswith('/api/discussion/'):
                return self.post_discussion(student, url.removeprefix('/api/discussion/'))
            if student_subject(student) == '독해':
                return self.json({'error': '페이지를 찾을 수 없습니다.'}, 404)
            if url.startswith('/api/refresh-practice/'):
                queue_practice_refresh(student, url.removeprefix('/api/refresh-practice/'))
                return self.json({'status': 'queued'}, 202)
            if url.startswith('/api/print/'):
                job_id = url.removeprefix('/api/print/')
                path = job_path(job_id, student)
                with LOCK:
                    job = read_json(path / 'job.json')
                    if not PRINT_CONFIG.exists() or job['status'] != 'done' or not (path / 'practice.pdf').exists():
                        return self.json({'error': '출력 가능한 복습 문제지가 없습니다.'}, 400)
                    if job.get('print', {}).get('status') not in ('pending', 'submitting', 'submitted'):
                        job['print'] = {'status': 'pending'}
                        write_json(path / 'job.json', job)
                        PRINT_JOBS.put((student, job_id))
                return self.json(job)
            if url.startswith('/api/retry/'):
                if self.server.mode != 'codex':
                    return self.json({'error': '수동 채점 모드입니다.'}, 400)
                job_id = url.removeprefix('/api/retry/')
                path = job_path(job_id, student)
                with LOCK:
                    job = read_json(path / 'job.json')
                    if job['status'] == 'error':
                        preparing = has_staged_photo(path / name for name in job['photos'])
                        job['status'] = 'preparing' if preparing else 'pending'
                        job.pop('error', None)
                        write_json(path / 'job.json', job)
                        if preparing:
                            queue_workbook_upload(student, job_id)
                        else:
                            enqueue(student, job_id)
                return self.json(job)
            if url != '/api/upload':
                return self.json({'error': '잘못된 요청입니다.'}, 404)
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_UPLOAD:
                raise ValueError('사진 용량이 너무 큽니다. 다시 선택해 주세요.')
            form = cgi.FieldStorage(fp=self.rfile, headers=self.headers, environ={'REQUEST_METHOD': 'POST', 'CONTENT_TYPE': self.headers.get('Content-Type', ''), 'CONTENT_LENGTH': str(length)})
            fields = form['photos'] if 'photos' in form else []
            if not isinstance(fields, list):
                fields = [fields]
            files = [field.file for field in fields if field.filename]
            if not 1 <= len(files) <= MAX_PHOTOS:
                raise ValueError(f'사진을 1~{MAX_PHOTOS}장 선택해 주세요.')
            parent, rotations = recognize_practice(files, student, form.getfirst('parent', ''))
            with LOCK:
                job = create_job(files, parent,
                                 student, form.getfirst('last_question', ''), form.getfirst('upload_id', ''),
                                 prepare_orientation=self.server.mode == 'codex', qr_rotations=rotations)
                if self.server.mode == 'codex':
                    if job['status'] == 'preparing':
                        queue_workbook_upload(student, job['id'])
                    elif job['status'] in ('pending', 'working'):
                        enqueue(student, job['id'])
            self.json(job, 201)
        except chats.PendingQuestion as exc:
            self.json({'error': str(exc)}, 409)
        except (ValueError, TypeError) as exc:
            self.json({'error': str(exc)}, 400)
        except Exception as exc:
            print(exc, file=sys.stderr, flush=True)
            self.json({'error': '사진 저장에 실패했습니다.'}, 500)

    def post_reading(self, student, action, sheet_id):
        length = int(self.headers.get('Content-Length', '0'))
        content_type = self.headers.get_content_type()
        if action in ('final', 'copy'):
            if content_type != 'application/x-www-form-urlencoded' or not 0 < length <= 16000:
                raise ValueError('작성한 문장을 다시 보내 주세요.')
            fields = parse_qs(self.rfile.read(length).decode('utf-8'))
            if action == 'final':
                attempt = fields.get('attempt', ['1'])[0]
                if attempt not in ('1', '2'):
                    raise ValueError('요약 회차를 확인해 주세요.')
                reading_submission.save_final_summary(
                    reading_submission.DB, student, sheet_id, fields.get('summary', [''])[0], int(attempt)
                )
            else:
                reading_submission.save_copy(reading_submission.DB, student, sheet_id,
                                             fields.get('example', [''])[0], fields.get('copy', [''])[0])
        else:
            if content_type != 'multipart/form-data' or not 0 < length <= 40 * 1024 * 1024:
                raise ValueError('학습지 사진의 합계가 40MB 이하인지 확인해 주세요.')
            form = cgi.FieldStorage(fp=self.rfile, headers=self.headers,
                                    environ={'REQUEST_METHOD': 'POST', 'CONTENT_LENGTH': str(length)})
            fields = form['photos'] if 'photos' in form else []
            if not isinstance(fields, list):
                fields = [fields]
            sheet_id = reading_submission.submit_photos(
                reading_submission.DB, student, sheet_id, [field.file for field in fields if field.filename]
            )
        fragment = '#reading-passage' if action in ('final', 'copy') else ''
        return self.redirect(f'/{student}/독해/worksheet/{sheet_id}{fragment}')

    def get_instructions(self, student, subject, filename):
        student_root(student)
        if filename:
            return self.json(instruction_store.read_document(DATA, student, subject, filename))
        return self.json({'documents': instruction_store.list_instructions(DATA, student, subject)})

    def post_instructions(self, student, subject, filename):
        student_root(student)
        length = int(self.headers.get('Content-Length', '0'))
        if self.headers.get_content_type() != 'application/json' or not 0 < length <= 6 * instruction_store.MAX_MARKDOWN_BYTES + 1024:
            raise ValueError('Markdown 지침을 다시 보내 주세요.')
        payload = json.loads(self.rfile.read(length))
        if not isinstance(payload, dict) or set(payload) != {'markdown', 'revision'}:
            raise ValueError('Markdown 지침을 다시 보내 주세요.')
        try:
            return self.json(instruction_store.save_document(
                DATA, student, subject, filename, payload['markdown'], payload['revision'],
            ))
        except instruction_store.InstructionConflict as exc:
            return self.json({'error': str(exc)}, 409)

    def register_student(self, student):
        destination = student_root(student).parent
        length = int(self.headers.get('Content-Length', '0'))
        if self.headers.get_content_type() != 'application/json' or not 0 < length <= 4096:
            raise ValueError('학생 정보를 다시 입력해 주세요.')
        fields = json.loads(self.rfile.read(length))
        if not isinstance(fields, dict) or fields.get('grade') is None:
            raise ValueError('현재 학년을 선택해 주세요.')
        profile = {}
        update_settings(profile, fields)
        # Publish the complete profile and its instructions together.
        with tempfile.TemporaryDirectory(dir=DATA, prefix='.registration-') as staging:
            staged_data = Path(staging)
            with edit_profile(staged_data, student) as initial:
                initial.update(profile)
            home = instruction_store.initialize_student(staged_data, student)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with LOCK:
                if destination.exists():
                    return self.json({'error': '이미 등록된 주소예요. 새로고침해 주세요.'}, 409)
                home.rename(destination)
        self.json({'student': student, 'subjects': list(subjects_for(DATA, student))}, 201)

    def profile_settings(self, student, subject, save=False):
        student_root(student)
        profile = ensure_profile(DATA, student)

        def fields(profile):
            if subject:
                return reading_settings(profile)
            return {'display_name': profile['display_name'], 'birth_date': profile.get('birth_date', ''),
                    'grade': current_grade(profile, datetime.now(TZ)),
                    'notify': profile['notify']}

        if save:
            length = int(self.headers.get('Content-Length', '0'))
            if self.headers.get_content_type() != 'application/json' or not 0 < length <= 4096:
                raise ValueError('설정을 다시 보내 주세요.')
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict) or not isinstance(payload.get('settings'), dict):
                raise ValueError('설정을 다시 보내 주세요.')
            with edit_profile(DATA, student) as profile:
                previous = fields(profile)
                if payload.get('previous') != previous:
                    return self.json({'error': '설정이 변경됐어요. 새로고침 후 확인해 주세요.'}, 409)
                if set(payload['settings']) != set(previous):
                    raise ValueError('설정 항목을 확인해 주세요.')
                update_settings(profile, payload['settings'])
                if subject and fields(profile) != previous:
                    record_adjustment(profile, previous, '보호자 직접 설정')
        result = {'settings': fields(profile)}
        if subject:
            result['history'] = profile['subjects'][subject].get('adjustments', [])[-10:]
        return self.json(result)

    def get_model_settings(self, student, subject):
        student_root(student)
        refresh = parse_qs(urlsplit(self.path).query).get('refresh') == ['1']
        try:
            models = models_for(ROOT, refresh=refresh)
        except CatalogUnavailable:
            models = None
        profile = ensure_profile(DATA, student)
        inherited = bool(subject and 'codex' not in profile['subjects'][subject])
        return self.json({'selected': model_settings(profile, subject), 'models': models, 'inherited': inherited})

    def post_model_settings(self, student, subject):
        student_root(student)
        length = int(self.headers.get('Content-Length', '0'))
        if self.headers.get_content_type() != 'application/json' or not 0 < length <= 1024:
            raise ValueError('모델 설정을 다시 보내 주세요.')
        selection = json.loads(self.rfile.read(length))
        ensure_profile(DATA, student)
        if subject and selection == {'inherit': True}:
            with edit_profile(DATA, student) as profile:
                profile['subjects'][subject].pop('codex', None)
            return self.json({'selected': model_settings(profile, subject), 'inherited': True})
        if not isinstance(selection, dict) or set(selection) != {'model', 'effort'}:
            raise ValueError('모델과 추론 수준을 선택해 주세요.')
        try:
            selected = next((item for item in models_for(ROOT) if item['model'] == selection['model']), None)
        except CatalogUnavailable as exc:
            return self.json({'error': str(exc)}, 503)
        if selected is None or selection['effort'] not in selected['efforts']:
            raise ValueError('현재 목록에서 지원하는 모델과 추론 수준을 선택해 주세요.')
        with edit_profile(DATA, student) as profile:
            target = profile if subject is None else profile['subjects'][subject]
            target['codex'] = selection
        return self.json({'selected': selection})

    def post_discussion(self, student, suffix):
        if self.server.mode != 'codex':
            return self.json({'error': '자동 채점 모드에서 질문할 수 있어요.'}, 400)
        length = int(self.headers.get('Content-Length', '0'))
        if self.headers.get_content_type() != 'application/json' or not 0 < length <= 10000:
            return self.json({'error': '질문을 다시 보내 주세요.'}, 400)
        data = json.loads(self.rfile.read(length))
        if student_subject(student) == '독해':
            turns = reading_discussion.ask(reading_submission.DB, student_name(student), suffix, data)
            return self.json({'turns': turns}, 202)
        job_id, path, _ = discussion_path(student, suffix)
        scope = suffix.rsplit('/', 1)[-1]
        with LOCK:
            turns = discussion_turns(path)
            if chats.prepare_turn(turns, scope, data) is None:
                return self.json({'turns': turns})
            path.with_suffix('.reply').unlink(missing_ok=True)
            path.with_suffix('.review.json').unlink(missing_ok=True)
            write_json(path, turns)
            enqueue(student, job_id, scope)
        return self.json({'turns': turns}, 202)


class TutorHTTPServer(ThreadingHTTPServer):
    request_queue_size = 32


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    serve = sub.add_parser('serve')
    serve.add_argument('--host', default='0.0.0.0')
    serve.add_argument('--port', type=int, default=8765)
    serve.add_argument('--mode', choices=['manual', 'codex'], default='codex')
    listing = sub.add_parser('list')
    listing.add_argument('--student')
    pub = sub.add_parser('publish')
    pub.add_argument('job_id')
    pub.add_argument('result', type=Path)
    pub.add_argument('--student')
    args = parser.parse_args()
    DATA.mkdir(exist_ok=True)
    if args.command == 'list':
        print(json.dumps(jobs(args.student), ensure_ascii=False, indent=2))
    elif args.command == 'publish':
        publish(args.job_id, read_json(args.result), args.student)
        if read_json(job_path(args.job_id, args.student) / 'job.json').get('print', {}).get('status') == 'pending':
            print_practice(args.student, args.job_id)
        if args.student:
            send_notification(args.student, args.job_id)
    else:
        from migrate_student_records import migrate_student_records

        if backup := migrate_student_records(reading_submission.DB):
            print(f'Student records migrated. Backup: {backup}', flush=True)
        for name in reading_record_students(reading_submission.DB):
            with closing(connect_reading(reading_submission.DB, name)) as connection:
                initialize_reading(connection)
        server = TutorHTTPServer((args.host, args.port), Handler)
        server.mode = args.mode
        for student in students():
            if student:
                instruction_store.initialize_student(DATA, student)
        threading.Thread(target=print_worker, daemon=True).start()
        threading.Thread(target=notifications.worker, daemon=True).start()
        for student in workbook_students():
            for job in reversed(jobs(student)):
                print_status = job.get('print', {}).get('status')
                if job['status'] == 'done' and print_status == 'pending':
                    PRINT_JOBS.put((student, job['id']))
                elif print_status == 'submitting':
                    job['print'] = {'status': 'unknown', 'error': '서버 재시작 전 출력 요청을 확인할 수 없어요. 프린터를 확인해 주세요.'}
                    write_json(job_path(job['id'], student) / 'job.json', job)
                revision = job.get('practice_revision', {})
                revised_status = revision.get('print', {}).get('status')
                if job['status'] == 'done' and revised_status == 'pending':
                    PRINT_JOBS.put((student, job['id'], True))
                elif revised_status == 'submitting':
                    revision['print'] = {'status': 'unknown', 'error': '프린터에서 갱신 학습지가 나왔는지 확인해 주세요.'}
                    write_json(job_path(job['id'], student) / 'job.json', job)
                if job['status'] == 'done' and job.get('notification', {}).get('status') == 'pending':
                    notifications.enqueue(send_notification, student, job['id'])
        if args.mode == 'codex':
            threading.Thread(target=learning_progress.worker, daemon=True).start()
            for name in students():
                if name:
                    for subject in subjects_for(DATA, name):
                        learning_progress.enqueue(reading_submission.DB, name, subject)
            reading_submission.resume_submissions()
            reading_discussion.resume_discussions()
            threading.Thread(target=worker, daemon=True).start()
            for student in workbook_students():
                overall = discussion_turns(student_root(student) / 'discussion-overall.json')
                if overall and overall[-1]['status'] in ('pending', 'working'):
                    enqueue(student, None, 'overall')
                for job in reversed(jobs(student)):
                    if job['status'] == 'preparing':
                        queue_workbook_upload(student, job['id'])
                    elif job['status'] in ('pending', 'working'):
                        enqueue(student, job['id'])
                    elif job['status'] == 'done':
                        for path in job_path(job['id'], student).glob('discussion-*.json'):
                            scope = path.stem.removeprefix('discussion-')
                            if not re.fullmatch(r'session|0|[1-9][0-9]{0,4}', scope):
                                continue
                            turns = discussion_turns(path)
                            if turns and turns[-1]['status'] in ('pending', 'working'):
                                enqueue(student, job['id'], scope)
        print(f'Listening on http://{args.host}:{args.port} ({args.mode})', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
