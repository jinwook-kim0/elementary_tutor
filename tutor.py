import argparse
import cgi
import hashlib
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
from difflib import SequenceMatcher
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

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
LOCK = threading.RLock()
JOBS = queue.Queue()
IN_FLIGHT = set()
PRINT_JOBS = queue.Queue()


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, value):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def student_root(student=None):
    if student is None:
        return DATA
    if not STUDENT_ID.fullmatch(student) or student in RESERVED_NAMES:
        raise ValueError('학습 이름은 영문, 숫자, - 또는 _로 입력해 주세요.')
    return DATA / 'students' / student


def students():
    return [None] + [path.name for path in sorted((DATA / 'students').glob('*')) if path.is_dir() and STUDENT_ID.fullmatch(path.name) and path.name not in RESERVED_NAMES]


def job_path(job_id, student=None):
    if not JOB_ID.fullmatch(job_id):
        raise ValueError('잘못된 학습 번호입니다.')
    path = student_root(student) / job_id
    if not (path / 'job.json').is_file():
        raise ValueError('학습 기록을 찾을 수 없습니다.')
    return path


def jobs(student=None):
    return sorted((read_json(path) for path in student_root(student).glob('*/*/job.json')), key=lambda job: job['created'], reverse=True)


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


def save_photo(file, path):
    from PIL import Image, ImageOps
    with Image.open(file) as image:
        image = ImageOps.exif_transpose(image).convert('RGB')
        image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
        image.save(path, 'JPEG', quality=86, optimize=True)
        image.thumbnail((320, 320), Image.Resampling.LANCZOS)
        image.save(path.with_name(f'thumb-{path.name}'), 'JPEG', quality=80)


def create_job(files, parent, student=None, last_question='', upload_id=''):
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
    now = datetime.now(TZ)
    job_id = f'{now:%Y-%m-%d}/{uuid.uuid4().hex[:12]}'
    path = student_root(student) / job_id
    path.mkdir(parents=True)
    photos = []
    try:
        for index, file in enumerate(files, 1):
            name = f'photo-{index:02}.jpg'
            save_photo(file, path / name)
            photos.append(name)
    except Exception:
        import shutil
        shutil.rmtree(path)
        raise ValueError('사진을 읽을 수 없습니다. JPEG 또는 PNG 사진으로 다시 올려 주세요.')
    job = {'id': job_id, 'created': now.isoformat(), 'parent': parent, 'photos': photos, 'status': 'pending', 'last_question': last_question[:100].strip(), 'upload_id': upload_id}
    write_json(path / 'job.json', job)
    return job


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


def combine_practice_topics(items):
    grouped = {}
    for item in items:
        group = grouped.setdefault(normalized_problem(item['topic']), [])
        if len(group) < 2 and all(normalized_problem(previous['question']) != normalized_problem(item['question']) for previous in group):
            group.append(item)
    return [item for group in grouped.values() for item in group]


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


def make_pdf(path, result):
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
    story = [Paragraph('오늘의 복습 문제', title), Spacer(1, 12), Paragraph('이름 ____________________  날짜 ____________________', small), Spacer(1, 25)]
    def footer(canvas, doc):
        canvas.setFont('Nanum', 9)
        canvas.drawCentredString(A4[0] / 2, 25, str(doc.page))
    with tempfile.TemporaryDirectory() as directory:
        for number, item in enumerate(result['practice'], 1):
            question = pdf_math(item['question'], Path(directory))
            contents = [Paragraph(f'{number}. {question}', style)]
            if item.get('diagram'):
                contents.append(pdf_diagram(item['diagram']))
            contents.extend([Spacer(1, 60), Paragraph('답: ___________________________', small), Spacer(1, 20)])
            story.append(KeepTogether(contents))
        SimpleDocTemplate(str(path), pagesize=A4, leftMargin=48, rightMargin=48, topMargin=45, bottomMargin=45).build(story, onFirstPage=footer, onLaterPages=footer)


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
    with LOCK:
        validate_result(result)
        job = read_json(path / 'job.json')
        if not job['parent']:
            deduplicate_workbook(result, workbook_history(student, exclude_job=job_id))
        apply_time_limit(result, job.get('last_question', ''))
        filter_learning_result(result)
        if len(job['photos']) > PHOTOS_PER_BATCH:
            result['practice'] = combine_practice_topics(result['practice'])
        if job['parent'] and result['practice']:
            raise ValueError('복습 결과에는 추가 문제를 출제할 수 없습니다.')
        if result['practice']:
            temporary_pdf = path / 'practice.tmp.pdf'
            make_pdf(temporary_pdf, result)
            temporary_pdf.replace(path / 'practice.pdf')
        else:
            (path / 'practice.pdf').unlink(missing_ok=True)
        write_json(path / 'result.json', result)
        update_daily(path.parent)
        job['status'] = 'done'
        job.pop('error', None)
        if auto_print and result['practice'] and 'print' not in job and PRINT_CONFIG.exists():
            job['print'] = {'status': 'pending'}
        write_json(path / 'job.json', job)
        if job.get('print', {}).get('status') == 'pending':
            PRINT_JOBS.put((student, job_id))


def invoke_codex(path, photos, prompt, session_file, output):
    command = ['codex', 'exec']
    if session_file.exists():
        command += ['resume', session_file.read_text().strip()]
    else:
        command += ['--sandbox', 'read-only']
    output.unlink(missing_ok=True)
    command += ['--json', '--output-schema', str(SCHEMA), '-o', str(output)]
    for photo in photos:
        command += ['--image', str(path / photo)]
    command.append('-')
    with (path / 'codex.log').open('a', encoding='utf-8', buffering=1) as log:
        proc = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True)
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
            for line in proc.stdout:
                log.write(line)
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get('type') == 'thread.started' and event.get('thread_id'):
                    temporary = session_file.with_suffix('.tmp')
                    temporary.write_text(event['thread_id'], encoding='utf-8')
                    temporary.replace(session_file)
            if proc.wait() != 0:
                raise RuntimeError('Codex 실행 오류')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    result = read_json(output)
    validate_result(result)
    return result


def run_codex(job_id, student=None):
    root = student_root(student)
    path = job_path(job_id, student)
    job = read_json(path / 'job.json')
    output = path / 'codex-result.json'
    if output.exists():
        try:
            saved_result = read_json(output)
            validate_result(saved_result)
        except (ValueError, OSError):
            pass
        else:
            publish(job_id, saved_result, student)
            return
    job['status'] = 'working'
    write_json(path / 'job.json', job)
    instructions = (ROOT / 'instructions.md').read_text(encoding='utf-8')
    task = '문제집 사진을 채점하고 오답 유형별 복습 문제를 생성하세요.'
    if job['parent']:
        original = read_json(job_path(job['parent'], student) / 'result.json')
        task = '복습 사진을 채점하고 오늘 학습을 마무리하세요. 원래 복습 문제와 답: ' + json.dumps(original['practice'], ensure_ascii=False)
    else:
        history = [{key: q[key] for key in ('problem_id', 'page', 'number', 'printed_question', 'status')} for q in list(workbook_history(student, exclude_job=job_id).values())[:160]]
        task += '\n최근 문제집 문항 식별 기록(같은 인쇄 문제인지 확인): ' + json.dumps(history, ensure_ascii=False)
    daily = '\n\n'.join(p.read_text(encoding='utf-8') for p in sorted(root.glob('*/daily.md'))[-7:])
    session_file = root / 'codex-session.txt'
    photos = job['photos']
    if len(photos) <= PHOTOS_PER_BATCH:
        if job.get('last_question'):
            task += f'\n보호자가 알려 준 마지막 풀이 문제 번호: {job["last_question"]}. 그 뒤는 모두 unattempted로 기록하세요.'
        prompt = f'{instructions}\n\n최근 일일 기록:\n{daily}\n\n오늘 요청:\n{task}'
        result = invoke_codex(path, photos, prompt, session_file, output)
    else:
        batches = [photos[i:i + PHOTOS_PER_BATCH] for i in range(0, len(photos), PHOTOS_PER_BATCH)]
        results = []
        for index, batch in enumerate(batches, 1):
            part = path / f'codex-part-{index:02}.json'
            try:
                partial = read_json(part)
                validate_result(partial)
            except (OSError, ValueError):
                batch_task = f'전체 사진 {len(photos)}장 중 {index}/{len(batches)}번째 묶음입니다. 이번에 첨부된 사진만 순서대로 채점하세요. 다른 묶음의 문제는 결과에 포함하지 마세요. 여러 페이지의 번호가 겹치면 페이지를 포함해 고유하게 표시하세요. 같은 인쇄 문제 사진이 겹치면 한 번만 나열하세요. 전체 학습의 마지막 풀이 위치는 모든 묶음을 모은 후 판정하므로 이 묶음의 빈 답은 blank 상태로 기록하고 해설을 작성하세요. 서버가 전체 학습의 연속 미풀이를 제외합니다.'
                prompt = f'{instructions}\n\n최근 일일 기록:\n{daily}\n\n오늘 요청:\n{task}\n{batch_task}'
                partial = invoke_codex(path, batch, prompt, session_file, part)
            results.append(partial)
            job['progress'] = {'completed': min(index * PHOTOS_PER_BATCH, len(photos)), 'total': len(photos)}
            write_json(path / 'job.json', job)
        result = merge_batches(results)
        write_json(output, result)
    publish(job_id, result, student)


def enqueue(student, job_id):
    with LOCK:
        key = (student, job_id)
        if key not in IN_FLIGHT:
            IN_FLIGHT.add(key)
            JOBS.put(key)


def worker():
    while True:
        student, job_id = JOBS.get()
        error = None
        try:
            run_codex(job_id, student)
        except Exception as exc:
            error = exc
            print(f'{job_id}: {exc}', file=sys.stderr, flush=True)
        finally:
            with LOCK:
                IN_FLIGHT.discard((student, job_id))
                if error is not None:
                    path = job_path(job_id, student)
                    job = read_json(path / 'job.json')
                    job.update(status='error', error='채점 중 문제가 발생했어요. 아래 버튼으로 다시 시도할 수 있어요.')
                    write_json(path / 'job.json', job)
            JOBS.task_done()


def print_practice(student, job_id):
    path = job_path(job_id, student)
    with LOCK:
        job = read_json(path / 'job.json')
        if job.get('print', {}).get('status') != 'pending':
            return
        job['print'] = {'status': 'submitting'}
        write_json(path / 'job.json', job)
    try:
        destination = read_json(PRINT_CONFIG)['destination']
        title = f'Math practice {student or "tflight"} {job_id.replace("/", "-")}'
        result = subprocess.run(['lp', '-d', destination, '-n', '1', '-o', 'media=A4', '-o', 'sides=one-sided', '-t', title, str(path / 'practice.pdf')], capture_output=True, text=True, timeout=30, check=True)
        request = re.search(r'\b[\w.-]+-\d+\b', result.stdout)
        state = {'status': 'submitted', 'request_id': request.group(0) if request else '', 'printer': destination}
    except subprocess.TimeoutExpired:
        state = {'status': 'unknown', 'error': '출력 요청의 응답을 받지 못했어요. 프린터를 확인해 주세요.'}
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        print(f'Printer request failed for {job_id}: {exc}', file=sys.stderr, flush=True)
        state = {'status': 'failed', 'error': '프린터에 연결하지 못했어요. 확인 후 다시 시도해 주세요.'}
    with LOCK:
        job = read_json(path / 'job.json')
        job['print'] = state
        write_json(path / 'job.json', job)


def print_worker():
    while True:
        student, job_id = PRINT_JOBS.get()
        try:
            print_practice(student, job_id)
        except Exception as exc:
            print(f'Print worker error for {job_id}: {exc}', file=sys.stderr, flush=True)
        finally:
            PRINT_JOBS.task_done()


class Handler(BaseHTTPRequestHandler):
    def route(self):
        path = urlsplit(self.path).path
        parts = path.lstrip('/').split('/', 1)
        if parts[0] in ('api', 'pdf', 'photo', 'thumb'):
            return 'tflight', path
        if not parts[0] or parts[0] in ('app.js', 'style.css', 'favicon.ico'):
            return None, path
        student = parts[0]
        student_root(student)
        return student, '/' + parts[1] if len(parts) > 1 else '/'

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
        self.send_header('Location', location)
        self.send_header('Content-Length', '0')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()

    def do_GET(self):
        try:
            path = urlsplit(self.path).path.rstrip('/')
            if not path:
                return self.redirect('/tflight')
            if path == '/result':
                return self.redirect('/result/tflight')
            if path.startswith('/result/'):
                name = path.removeprefix('/result/')
                student_root(name)
                return self.respond((STATIC / 'index.html').read_bytes(), 'text/html; charset=utf-8')
            student, url = self.route()
            if url == '/':
                student_root(student).mkdir(parents=True, exist_ok=True)
                return self.respond((STATIC / 'index.html').read_bytes(), 'text/html; charset=utf-8')
            if url == '/app.js':
                return self.respond((STATIC / 'app.js').read_bytes(), 'text/javascript; charset=utf-8')
            if url == '/style.css':
                return self.respond((STATIC / 'style.css').read_bytes(), 'text/css; charset=utf-8')
            if url == '/api/jobs':
                return self.json({'jobs': jobs(student), 'mode': self.server.mode, 'student': student})
            if url == '/api/records':
                return self.json({'records': learning_records(student), 'student': student})
            if url.startswith('/api/upload-status/'):
                upload_id = url.removeprefix('/api/upload-status/')
                job = next((job for job in jobs(student) if job.get('upload_id') == upload_id), None)
                return self.json({'job': job})
            if url.startswith('/api/job/'):
                path = job_path(url.removeprefix('/api/job/'), student)
                job = read_json(path / 'job.json')
                if job['status'] == 'done':
                    job['result'] = read_json(path / 'result.json')
                    for item in job['result']['practice']:
                        item.pop('answer', None)
                job['review'] = next((item['id'] for item in jobs(student) if item['parent'] == job['id']), None)
                return self.json(job)
            if url.startswith('/pdf/'):
                path = job_path(url.removeprefix('/pdf/'), student)
                if not read_json(path / 'result.json')['practice']:
                    raise ValueError('복습 문제가 없습니다.')
                return self.respond((path / 'practice.pdf').read_bytes(), 'application/pdf')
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
            student, url = self.route()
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
                        job['status'] = 'pending'
                        job.pop('error', None)
                        write_json(path / 'job.json', job)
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
            with LOCK:
                job = create_job([field.file for field in fields if field.filename], form.getfirst('parent', ''), student, form.getfirst('last_question', ''), form.getfirst('upload_id', ''))
                if self.server.mode == 'codex' and job['status'] in ('pending', 'working'):
                    enqueue(student, job['id'])
            self.json(job, 201)
        except (ValueError, TypeError) as exc:
            self.json({'error': str(exc)}, 400)
        except Exception as exc:
            print(exc, file=sys.stderr, flush=True)
            self.json({'error': '사진 저장에 실패했습니다.'}, 500)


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
    else:
        server = TutorHTTPServer((args.host, args.port), Handler)
        server.mode = args.mode
        threading.Thread(target=print_worker, daemon=True).start()
        for student in students():
            for job in reversed(jobs(student)):
                print_status = job.get('print', {}).get('status')
                if job['status'] == 'done' and print_status == 'pending':
                    PRINT_JOBS.put((student, job['id']))
                elif print_status == 'submitting':
                    job['print'] = {'status': 'unknown', 'error': '서버 재시작 전 출력 요청을 확인할 수 없어요. 프린터를 확인해 주세요.'}
                    write_json(job_path(job['id'], student) / 'job.json', job)
        if args.mode == 'codex':
            threading.Thread(target=worker, daemon=True).start()
            for student in students():
                for job in reversed(jobs(student)):
                    if job['status'] in ('pending', 'working'):
                        enqueue(student, job['id'])
        print(f'Listening on http://{args.host}:{args.port} ({args.mode})', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
