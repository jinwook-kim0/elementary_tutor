"""Issue reading worksheets using the student's persistent reading session."""

import argparse
import html
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4
from urllib.parse import quote

from tutor_codex import invoke_codex, reading_model_settings, session_lock
from reading_rubric import RUBRIC, audit_worksheet, validate_rubric, verify_objective_answers
from reading_sources import DB, KST, SOURCES
from student_instructions import initialize_student, load_instructions
from student_profile import (DIFFICULTIES, SPANS, request_path, current_grade, edit_profile,
                             ensure_profile, load_student_profile, school_year)
from worksheet_qr import TUTOR_BASE_URL, WORKSHEET_BOTTOM_MARGIN, draw_worksheet_qr

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / '.deps'))
STUDENT_ID = r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}'
SHEET_ID = r'[0-9a-f]{10}'
SOURCE_NAMES = {source.key: source.name for source in SOURCES}
SUMMARY_PROMPT = '이 글의 가장 중요한 내용을 1~2문장으로 써 봐.'
SUMMARY_PASS_SCORE = 90


def object_schema(fields):
    return {'type': 'object', 'properties': fields, 'required': list(fields),
            'additionalProperties': False}


STRING = {'type': 'string'}
INTEGER = {'type': 'integer'}
QUESTION = object_schema({
    'prompt': STRING, 'choices': {'type': 'array', 'items': STRING},
    'correct_choice': STRING, 'evidence_paragraph': INTEGER, 'evidence_quote': STRING,
    'explanation': STRING,
})
SCHEMA = object_schema({'worksheet': {'anyOf': [
    object_schema({
        'source': STRING, 'article_id': STRING, 'title': STRING,
        'first': INTEGER, 'last': INTEGER, 'selection_reason': STRING,
        'questions': {'type': 'array', 'items': QUESTION},
        'summary_rubric': RUBRIC,
    }),
    {'type': 'null'},
]}})


def connect(db, *, readonly=False):
    location = db.resolve().as_uri() + '?mode=ro' if readonly else db
    connection = sqlite3.connect(location, uri=readonly, timeout=30)
    connection.row_factory = sqlite3.Row
    return connection


def reading_directory(db, student):
    if not re.fullmatch(STUDENT_ID, student):
        raise ValueError('학생 이름이 올바르지 않습니다.')
    return db.parent / 'students' / student / '독해'


def connect_records(db, student, *, create=False):
    path = reading_directory(db, student) / 'records.sqlite3'
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.is_file():
        empty = connect(':memory:')
        initialize(empty)
        return empty
    return connect(path)


def reading_record_students(db):
    for path in sorted((db.parent / 'students').glob('*/독해/records.sqlite3')):
        student = path.parent.parent.name
        if path.is_file() and re.fullmatch(STUDENT_ID, student):
            yield student


WORKSHEET_COLUMNS = """(
    id TEXT PRIMARY KEY, student TEXT NOT NULL, study_date TEXT NOT NULL,
    source TEXT NOT NULL, article_id TEXT NOT NULL, worksheet_json TEXT NOT NULL,
    feedback_json TEXT, UNIQUE (student, source, article_id)
)"""


def initialize(connection):
    connection.executescript(f"""
        CREATE TABLE IF NOT EXISTS reading_profiles (
            student TEXT PRIMARY KEY,
            grade INTEGER NOT NULL,
            school_year INTEGER NOT NULL,
            span TEXT NOT NULL,
            difficulty TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS reading_worksheets {WORKSHEET_COLUMNS};
        CREATE TABLE IF NOT EXISTS reading_submissions (
            sheet_id TEXT PRIMARY KEY,
            student TEXT NOT NULL,
            status TEXT NOT NULL,
            photos_json TEXT NOT NULL,
            error TEXT
        );
        CREATE TABLE IF NOT EXISTS reading_notifications (
            sheet_id TEXT PRIMARY KEY,
            student TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS reading_discussions (
            seq INTEGER PRIMARY KEY,
            student TEXT NOT NULL,
            sheet_id TEXT NOT NULL,
            id TEXT NOT NULL,
            text TEXT NOT NULL,
            status TEXT NOT NULL,
            reply TEXT,
            error TEXT,
            language_note TEXT,
            scope TEXT NOT NULL DEFAULT 'summary',
            UNIQUE (student, sheet_id, id)
        );
    """)
    with connection:
        connection.execute('BEGIN IMMEDIATE')
        columns = {row[1] for row in connection.execute('PRAGMA table_info(reading_discussions)')}
        if 'scope' not in columns:
            connection.execute("ALTER TABLE reading_discussions ADD COLUMN scope TEXT NOT NULL DEFAULT 'summary'")
        if 'language_note' not in columns:
            connection.execute('ALTER TABLE reading_discussions ADD COLUMN language_note TEXT')
        ddl, = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name='reading_worksheets'"
        ).fetchone()
        if 'UNIQUE (student, study_date)' in ddl:
            connection.execute(f'CREATE TABLE reading_worksheets_new {WORKSHEET_COLUMNS}')
            connection.execute('INSERT INTO reading_worksheets_new SELECT * FROM reading_worksheets ORDER BY rowid')
            connection.execute('DROP TABLE reading_worksheets')
            connection.execute('ALTER TABLE reading_worksheets_new RENAME TO reading_worksheets')


def read_profile(db, student, study_date):
    profile = ensure_profile(db.parent, student)
    reading = profile['subjects']['독해']
    grade = current_grade(profile, study_date)
    if grade is None:
        raise ValueError('종합 기록에서 학년을 설정해 주세요.')
    return {'student': student, 'grade': profile['grade'], 'school_year': profile['school_year'],
            'current_grade': grade, 'span': reading['span'], 'difficulty': reading['difficulty']}


def objective_question(worksheet, feedback, index):
    question = worksheet['questions'][index]
    result = feedback['objective'][index]
    choices = question['choices']
    selected = result['selected']
    status = 'correct' if result['correct'] else 'incorrect'
    if selected is None:
        status = 'unreadable'
    return {
        'number': str(index + 1), 'topic': '객관식', 'status': status,
        'printed_question': question['prompt'], 'choices': choices,
        'student_answer': f'{selected}번' if selected else '',
        'correct_answer': f'{result["answer"]}번',
        'explanation': [result['explanation']] if result.get('explanation') else [],
        'correction': bool(result.get('correction')),
    }


def latest_worksheet(connection, student, sheet_id=None):
    if sheet_id:
        return connection.execute(
            'SELECT * FROM reading_worksheets WHERE student = ? AND id = ?', (student, sheet_id)
        ).fetchone()
    return connection.execute(
        'SELECT * FROM reading_worksheets WHERE student = ? ORDER BY study_date DESC, rowid DESC LIMIT 1',
        (student,)
    ).fetchone()


def recent_history(connection, student, study_date):
    rows = connection.execute("""
        SELECT study_date, worksheet_json, feedback_json
        FROM reading_worksheets WHERE student = ? AND study_date <= ?
        ORDER BY study_date DESC, rowid DESC LIMIT 8
    """, (student, study_date.isoformat()))
    history = []
    for row in rows:
        sheet = json.loads(row['worksheet_json'])
        history.append({
            'date': row['study_date'], 'title': sheet['title'], 'range': [sheet['first'], sheet['last']],
            'questions': [question['prompt'] for question in sheet['questions']],
            'feedback': json.loads(row['feedback_json']) if row['feedback_json'] else None,
        })
    return history


def candidate_articles(connection, db, student, profile):
    used = {tuple(row) for row in connection.execute(
        'SELECT source, article_id FROM reading_worksheets WHERE student=?', (student,)
    )}
    with closing(connect(db, readonly=True)) as corpus:
        rows = corpus.execute("""
            SELECT source, article_id, title, url, markdown_path
            FROM articles
            WHERE json_extract(classification_json, '$.usable') = 1
              AND json_extract(classification_json, '$.difficulty') = ?
            ORDER BY published_at DESC, source, article_id
        """, (profile['difficulty'],)).fetchall()
    minimum = min(SPANS[profile['span']], default=1)
    for row in rows:
        if (row['source'], row['article_id']) in used:
            continue
        paragraphs = [part.strip() for part in (db.parent / row['markdown_path']).read_text(
            encoding='utf-8').split('\n\n') if part.strip()]
        if len(paragraphs) >= minimum:
            yield {'source': row['source'], 'article_id': row['article_id'], 'title': row['title'],
                   'url': row['url'], 'paragraphs': paragraphs}


def validate_worksheet(sheet, candidates, span):
    article = next((item for item in candidates if (item['source'], item['article_id'])
                    == (sheet['source'], sheet['article_id'])), None)
    if article is None:
        raise ValueError('후보에 없는 기사가 선택됐습니다.')
    first, last = sheet['first'], sheet['last']
    paragraphs = article['paragraphs']
    if not 1 <= first <= last <= len(paragraphs):
        raise ValueError('선택한 문단 번호가 원문 범위를 벗어났습니다.')
    if span == 'whole':
        if (first, last) != (1, len(paragraphs)):
            raise ValueError('글 전체가 선택되지 않았습니다.')
    elif last - first + 1 not in SPANS[span]:
        raise ValueError('선택한 문단 수가 읽기 단계와 다릅니다.')
    if len(sheet['questions']) != 2:
        raise ValueError('문항 수가 맞지 않습니다.')
    if not all(value.strip() for value in [sheet['title'], sheet['selection_reason']]):
        raise ValueError('학습지 제목 또는 요약 기준이 비어 있습니다.')
    if sheet['questions'][0]['prompt'].strip() == sheet['questions'][1]['prompt'].strip():
        raise ValueError('객관식 두 문항이 중복됐습니다.')
    questions = []
    for question in sheet['questions']:
        choices = [choice.strip() for choice in question['choices']]
        correct_choice = question['correct_choice'].strip()
        evidence = question['evidence_paragraph']
        quote = question['evidence_quote'].strip()
        if (len(choices) != 4 or len(set(choices)) != 4 or not all(choices)
                or correct_choice not in choices
                or not all(question[field].strip() for field in ('prompt', 'explanation'))
                or not first <= evidence <= last or not quote
                or quote not in paragraphs[evidence - 1]):
            raise ValueError('객관식 보기, 정답 또는 원문 근거가 올바르지 않습니다.')
        question = {key: value for key, value in question.items() if key != 'correct_choice'}
        questions.append({**question, 'choices': choices, 'answer': choices.index(correct_choice) + 1})
    selected = paragraphs[first - 1:last]
    validate_rubric(sheet['summary_rubric'], selected)
    return {**sheet, 'article_title': article['title'], 'url': article['url'],
            'paragraphs': selected, 'questions': questions}


def generate_worksheet(connection, db, student, study_date, session_path):
    profile = read_profile(db, student, study_date)
    settings = reading_model_settings(db, student)
    candidates = candidate_articles(connection, db, student, profile)
    history = recent_history(connection, student, study_date)
    instructions = load_instructions(db.parent, student, '독해', 'generation')
    last_issue = '현재 읽기 설정에 맞는 기사 후보가 없습니다.'
    for _ in range(3):
        batch = [article for article in (next(candidates, None) for _ in range(3)) if article]
        if not batch:
            break
        prompt = instructions + '\n\n' + json.dumps(
            {'student_profile': profile, 'recent_reading_history': history,
             'candidates': batch, 'numbering': 'paragraphs의 첫 항목이 1번 문단입니다.'},
            ensure_ascii=False,
        )
        result = json.loads(invoke_codex(prompt, session_path, SCHEMA, settings=settings))['worksheet']
        if result is not None:
            try:
                worksheet = validate_worksheet(result, batch, profile['span'])
                verify_objective_answers(worksheet, data_dir=db.parent, student=student, settings=settings)
                audit_worksheet(worksheet, session_path, data_dir=db.parent, student=student, settings=settings)
                return {
                    **worksheet,
                    'profile': {key: profile[key] for key in ('current_grade', 'span', 'difficulty')},
                }
            except ValueError as error:
                last_issue = str(error)
    raise ValueError(last_issue)


def worksheet_pdf(worksheet, student, sheet_id, study_date, base_url=TUTOR_BASE_URL):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font_dir = Path('/usr/share/fonts/truetype/nanum')
    for name, file in (('ReadingGothic', 'NanumGothic.ttf'), ('ReadingBold', 'NanumGothicBold.ttf')):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(font_dir / file)))

    def style(name, size, leading, bold=False):
        return ParagraphStyle(name, fontName='ReadingBold' if bold else 'ReadingGothic',
                              fontSize=size, leading=leading, wordWrap='CJK',
                              spaceAfter=6, textColor=colors.HexColor('#172333'))

    output = io.BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, topMargin=100, bottomMargin=WORKSHEET_BOTTOM_MARGIN,
                            leftMargin=43, rightMargin=43, title=worksheet['title'])
    body, heading, question, note = (
        style('body', 10.7, 15), style('title', 21, 26, True),
        style('question', 10.7, 15, True), style('note', 8.5, 11),
    )
    title = Paragraph(html.escape(worksheet['title']), heading)
    title_x = 43
    _, title_height = title.wrap(doc.width - 104, A4[1])
    doc.topMargin = max(doc.topMargin, title_height + 49)
    story = []
    for number, paragraph in enumerate(worksheet['paragraphs'], worksheet['first']):
        story.append(Paragraph(f'{number}. {html.escape(paragraph)}', body))
    story.append(Spacer(1, 5))
    story.append(Paragraph(f'출처 · {SOURCE_NAMES[worksheet["source"]]} · 원문 {worksheet["first"]}~{worksheet["last"]}단락', note))
    story.append(Spacer(1, 9))
    for index, item in enumerate(worksheet['questions'], 1):
        heading_row = Table(
            [[Paragraph(f'{index}. {html.escape(item["prompt"])}', question), '']],
            colWidths=[doc.width - 46, 34], hAlign='LEFT',
        )
        heading_row.setStyle(TableStyle([
            ('BOX', (1, 0), (1, 0), 0.6, colors.HexColor('#a8b6bf')),
            ('LEFTPADDING', (0, 0), (0, 0), 0),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        entries = [heading_row, Spacer(1, 3)]
        entries.extend(Paragraph(f'{symbol} {html.escape(choice)}', body)
                       for symbol, choice in zip('①②③④', item['choices']))
        story.append(KeepTogether(entries + [Spacer(1, 6)]))
    story.append(KeepTogether([
        Paragraph('3. ' + SUMMARY_PROMPT, question),
        *[Paragraph('_______________________________________________________________', body) for _ in range(3)],
    ]))

    code = f"{(base_url or TUTOR_BASE_URL).rstrip('/')}/{student}/{quote('독해')}/worksheet/{sheet_id}"

    def frame(canvas, document):
        width, height = A4
        canvas.setStrokeColor(colors.HexColor('#a8b6bf'))
        canvas.line(43, height - doc.topMargin + 6, width - 43, height - doc.topMargin + 6)
        canvas.setFont('ReadingBold', 9)
        canvas.drawString(43, height - 28, f'독해 학습지  ·  {study_date}')
        title.drawOn(canvas, title_x, height - 37 - title_height)
        draw_worksheet_qr(canvas, code, sheet_id, 'ReadingGothic')
        canvas.setFont('ReadingGothic', 8)
        canvas.drawRightString(width - 43, 23, str(document.page))
        canvas.drawString(133, 23, SOURCE_NAMES[worksheet['source']])
        canvas.linkURL(worksheet['url'], (133, 20, 210, 33), relative=0, thickness=0)

    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return output.getvalue()


def pdf_path(db, student, sheet_id):
    return reading_directory(db, student) / f'{sheet_id}.pdf'


def issue(connection, db, student, study_date, base_url, force_new=False):
    initialize_student(db.parent, student)
    directory = pdf_path(db, student, '').parent
    directory.mkdir(parents=True, exist_ok=True)
    with session_lock(directory):
        existing = None if force_new else connection.execute(
            'SELECT * FROM reading_worksheets WHERE student = ? AND study_date = ? ORDER BY rowid DESC LIMIT 1',
            (student, study_date.isoformat()),
        ).fetchone()
        if existing:
            sheet_id, worksheet = existing['id'], json.loads(existing['worksheet_json'])
        else:
            session = directory / 'codex-session.txt'
            sheet_id = uuid4().hex[:10]
            worksheet = generate_worksheet(connection, db, student, study_date, session)
        path = pdf_path(db, student, sheet_id)
        if not path.exists():
            temporary = path.with_suffix('.tmp')
            try:
                temporary.write_bytes(worksheet_pdf(worksheet, student, sheet_id, study_date, base_url))
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        if not existing:
            with connection:
                connection.execute("""
                    INSERT INTO reading_worksheets
                        (id, student, study_date, source, article_id, worksheet_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (sheet_id, student, study_date.isoformat(), worksheet['source'],
                      worksheet['article_id'], json.dumps(worksheet, ensure_ascii=False)))
        return path


def reading_history_html(rows, root, pdf_ids):
    badges = {'preparing': ('사진 준비 중', 'neutral'), 'pending': ('채점 대기', 'neutral'), 'working': ('채점 중', 'neutral'),
              'error': ('채점 오류', 'warn'), 'issued': ('풀이 전', 'neutral')}
    items = []
    for sheet in rows:
        if sheet['status'] == 'done':
            final_status = sheet['final_feedback_status']
            if (sheet['initial_score'] or 0) >= SUMMARY_PASS_SCORE and not sheet['summary_attempt_count']:
                label, shade = '학습 완료', ''
            elif final_status in ('pending', 'working'):
                label, shade = '최종 피드백 중', 'neutral'
            elif final_status == 'error':
                label, shade = '피드백 오류', 'warn'
            elif final_status == 'done':
                if sheet['copied_summary'] or (sheet['summary_score'] or 0) >= SUMMARY_PASS_SCORE:
                    label, shade = '학습 완료', ''
                elif sheet['summary_attempt_count'] == 1:
                    label, shade = '2차 요약 쓰기', 'warn'
                elif sheet['example_count']:
                    label, shade = '따라 쓰기', 'warn'
                else:
                    label, shade = '학습 완료', ''
            else:
                label, shade = ('학습 완료', '') if sheet['final_summary'] else ('최종 요약 쓰기', 'warn')
        else:
            label, shade = badges.get(sheet['status'], badges['issued'])
        title = html.escape(sheet['title'])
        pdf = (f'<a class="reading-pdf-link" href="{root}/pdf/{sheet["id"]}" '
               f'aria-label="{title} 학습지 PDF" target="_blank" rel="noopener">PDF ↗</a>'
               if sheet['id'] in pdf_ids else '')
        items.append(
            f'<div class="reading-history-row"><a class="history" href="{root}/worksheet/{sheet["id"]}">'
            f'<div><strong>{title}</strong><span class="muted">{sheet["study_date"]}</span></div>'
            f'<span class="badge {shade}">{label}</span></a>{pdf}</div>'
        )
    entries = ''.join(items) or '<p class="muted empty">아직 학습 기록이 없어요.</p>'
    return '<div class="section-heading"><h2>학습 기록</h2></div><section class="card" id="history">' + entries + '</section>'


def submitted_photo_paths(db, student, submission):
    if not submission:
        return []
    directory = (pdf_path(db, student, submission['sheet_id']).parent / 'photos' / submission['sheet_id']).resolve()
    photos = []
    for name in json.loads(submission['photos_json']):
        path = (db.parent / name).resolve()
        photos.append(path if path.is_relative_to(directory) and path.is_file() else None)
    return photos


def submitted_photos_html(root, sheet_id, photos):
    links = [
        f'<a data-photo-index="{index - 1}" href="{root}/photo/{sheet_id}/{index}" target="_blank" rel="noopener">'
        f'<img loading="lazy" class="detail-photo" src="{root}/thumb/{sheet_id}/{index}" alt="학습 사진 {index}"></a>'
        for index, path in enumerate(photos, 1) if path is not None
    ]
    if not links:
        return ''
    return (f'<section class="card"><h3>올린 사진 {len(links)}장</h3>'
            f'<div class="photos-list">{"".join(links)}</div></section>')


def get_reading_page(path, db=DB):
    from reading_submission import get_submission, submission_html

    match = re.fullmatch(
        rf'(/result)?/({STUDENT_ID})/독해(?:/(worksheet|pdf|photo|thumb)/({SHEET_ID})(?:/([1-4]))?)?',
        request_path(path),
    )
    if not match:
        return None
    parent_prefix, student, action, sheet_id, photo_number = match.groups()
    if (action in ('photo', 'thumb')) != bool(photo_number):
        return b'', 'text/plain', 404
    parent = bool(parent_prefix)
    if not parent and not action:
        initialize_student(db.parent, student)
    history = []
    discussions = []
    with closing(connect_records(db, student)) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        sheet = latest_worksheet(connection, student, sheet_id) if 'reading_worksheets' in tables else None
        submission = get_submission(connection, student, sheet['id']) if sheet and 'reading_submissions' in tables else None
        if parent and action == 'worksheet' and sheet and 'reading_discussions' in tables:
            discussions = connection.execute("""
                SELECT scope, language_note FROM reading_discussions
                WHERE student=? AND sheet_id=? ORDER BY seq
            """, (student, sheet['id'])).fetchall()
        if not action and sheet:
            history = connection.execute("""
                SELECT w.id, w.study_date, json_extract(w.worksheet_json, '$.title') AS title,
                       json_extract(w.feedback_json, '$.final_summary') AS final_summary,
                       json_extract(w.feedback_json, '$.copied_summary') AS copied_summary,
                       json_extract(w.feedback_json, '$.summary_score') AS summary_score,
                       json_extract(w.feedback_json, '$.initial_score') AS initial_score,
                       json_array_length(w.feedback_json, '$.final_examples') AS example_count,
                       json_array_length(w.feedback_json, '$.summary_attempts') AS summary_attempt_count,
                       json_extract(w.feedback_json, '$.final_feedback_status') AS final_feedback_status, s.status
                FROM reading_worksheets w LEFT JOIN reading_submissions s ON s.sheet_id = w.id
                WHERE w.student = ? ORDER BY w.study_date DESC, w.rowid DESC
            """, (student,)).fetchall()
    if action in ('photo', 'thumb'):
        photos = submitted_photo_paths(db, student, submission)
        index = int(photo_number) - 1
        if index < len(photos) and (photo := photos[index]) is not None:
            if action == 'thumb':
                thumb = photo.with_name(f'thumb-{photo.name}')
                if thumb.is_file():
                    photo = thumb
            try:
                return photo.read_bytes(), 'image/jpeg', 200
            except FileNotFoundError:
                pass
        return b'', 'text/plain', 404
    if action == 'pdf':
        if sheet:
            try:
                return pdf_path(db, student, sheet_id).read_bytes(), 'application/pdf', 200
            except FileNotFoundError:
                pass
        return b'', 'text/plain', 404
    status = 404 if action and not sheet else 200
    root = f'{parent_prefix or ""}/{student}/독해'
    refresh = ''
    if sheet:
        identifier = sheet['id']
        title = html.escape(json.loads(sheet['worksheet_json'])['title'])
        record_url = f'{root}/worksheet/{identifier}'
    if action:
        back = '학습 기록' if parent else '학습 홈'
        pdf = (f'<a class="reading-pdf-link" href="{root}/pdf/{identifier}" target="_blank" '
               'rel="noopener">학습지 PDF 원본 ↗</a>'
               if sheet and pdf_path(db, student, identifier).is_file() else '')
        navigation = f'<div class="detail-nav"><a class="back" href="{root}">← {back}</a>{pdf}</div>'
        if sheet:
            main_content = navigation + f'<h1>{title}</h1>' + submission_html(
                student, sheet, submission, parent=parent, discussions=discussions)
            main_content += submitted_photos_html(root, identifier, submitted_photo_paths(db, student, submission))
            final_status = json.loads(sheet['feedback_json'] or '{}').get('final_feedback_status')
            if (submission and submission['status'] in ('preparing', 'pending', 'working')
                    or final_status in ('pending', 'working')):
                fragment = '#reading-passage' if not parent else ''
                refresh = f'<meta http-equiv="refresh" content="6;url={record_url}{fragment}">'
        else:
            main_content = navigation + '<section class="card empty"><p>학습지를 찾지 못했어요.</p></section>'
    else:
        pdf_ids = {row['id'] for row in history if pdf_path(db, student, row['id']).is_file()}
        records = reading_history_html(history, root, pdf_ids)
        if parent:
            main_content = (f'<a class="back" href="/result/{student}">← 종합 기록</a>'
                            '<section class="hero"><h1>독해 학습 기록</h1></section>'
                            '<div data-chat="overall"></div>'
                            '<div data-model-settings></div><div data-profile-settings></div><div data-student-instructions></div>' + records)
        else:
            today = datetime.now(KST).date().isoformat()
            if sheet and sheet['study_date'] == today:
                today_sheet = (f'<a class="secondary" href="{root}/pdf/{identifier}" '
                               'target="_blank" rel="noopener">오늘의 학습 ↗</a>')
            else:
                today_sheet = '<h2>오늘의 학습</h2><p class="muted">오늘 준비된 학습지가 없어요.</p>'
            actions = f'<section class="card">{today_sheet}</section>'
            hero = '<section class="hero"><h1>오늘도 한 걸음!</h1><p>푼 학습지 사진을 올려요.</p></section>'
            upload = f'<section class="card" id="upload-section" data-reading-upload="{root}/upload"></section>'
            main_content = f'<a class="back" href="/{student}">← 과목 선택</a>' + actions + hero + upload + records
    name = html.escape(load_student_profile(db.parent, student).get('display_name') or student)
    page = (ROOT / 'static' / 'index.html').read_text(encoding='utf-8')
    page = (page.replace('오늘의 수학', '오늘의 독해')
            .replace('<body>', f'<body data-reading data-learner="{name}">')
            .replace('href="#home"', f'href="{root}"')
            .replace('</head>', refresh + '</head>'))
    page = re.sub(r'<main id="app".*?</main>',
                  lambda _: f'<main id="app" aria-live="polite">{main_content}</main>',
                  page, count=1, flags=re.DOTALL)
    return page.encode(), 'text/html; charset=utf-8', status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DB)
    sub = parser.add_subparsers(dest='command', required=True)
    profile = sub.add_parser('profile')
    profile.add_argument('student')
    profile.add_argument('--grade', type=int, required=True, choices=range(1, 13))
    profile.add_argument('--school-year', type=int)
    profile.add_argument('--span', choices=SPANS, required=True)
    profile.add_argument('--difficulty', choices=DIFFICULTIES, required=True)
    generate = sub.add_parser('issue')
    generate.add_argument('student')
    generate.add_argument('--date', type=date.fromisoformat)
    generate.add_argument('--new', action='store_true', help='테스트용으로 같은 날 학습지를 한 장 더 발행합니다.')
    generate.add_argument('--base-url', default=os.environ.get('TUTOR_READING_BASE_URL', ''))
    args = parser.parse_args()
    if not re.fullmatch(STUDENT_ID, args.student):
        parser.error('학생 이름은 영문, 숫자, - 또는 _로 입력해 주세요.')
    today = datetime.now(KST).date()
    try:
        with closing(connect_records(args.db, args.student, create=True)) as connection:
            initialize(connection)
            if args.command == 'profile':
                initialize_student(args.db.parent, args.student)
                with edit_profile(args.db.parent, args.student) as profile:
                    profile.update(grade=args.grade, school_year=args.school_year or school_year(today))
                    profile['subjects']['독해'].update(span=args.span, difficulty=args.difficulty)
            else:
                print(issue(connection, args.db, args.student, args.date or today, args.base_url, force_new=args.new))
    except (OSError, sqlite3.Error, subprocess.SubprocessError, RuntimeError, ValueError, KeyError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
