"""Review completed work in groups of five within each student's subject session."""

import hashlib
import json
import logging
import queue
import threading
from contextlib import closing
from datetime import datetime

from model_catalog import model_settings
from tutor_codex import invoke_codex, session_lock
from reading_tutor import SUMMARY_PASS_SCORE, connect_records, object_schema
from student_instructions import EDIT_LOCK, load_instructions
from student_profile import (DIFFICULTIES, KST, SPANS, atomic_write, current_grade, edit_profile,
                             ensure_profile, reading_settings, record_adjustment, student_home, write_json)

BATCH = 5
JOBS = queue.Queue()
SCHEMA = object_schema({
    'progress': {'type': 'string'},
    'reason': {'type': 'string'},
    'adjustment': {'type': 'string', 'enum': ['keep', 'span_up', 'span_down', 'difficulty_up', 'difficulty_down']},
})


def reading_records(db, student):
    with closing(connect_records(db, student)) as conn:
        rows = conn.execute("""
            SELECT w.id, w.study_date, w.worksheet_json, w.feedback_json
            FROM reading_worksheets w JOIN reading_submissions s ON w.id=s.sheet_id AND w.student=s.student
            WHERE w.student=? AND s.status='done' AND w.feedback_json IS NOT NULL
            ORDER BY w.study_date, w.rowid
        """, (student,))
        for row in rows:
            feedback = json.loads(row['feedback_json'])
            initial = feedback.get('initial_score') or 0
            final = feedback.get('summary_score') or 0
            if not (initial >= SUMMARY_PASS_SCORE or feedback.get('copied_summary') or
                    (feedback.get('final_feedback_status') == 'done' and final >= SUMMARY_PASS_SCORE)):
                continue
            sheet = json.loads(row['worksheet_json'])
            yield {'id': row['id'], 'date': row['study_date'], 'title': sheet['title'],
                   'profile': sheet.get('profile'), 'objective': [q['correct'] for q in feedback['objective']],
                   **{key: feedback.get(key) for key in ('first_summary', 'initial_score', 'final_summary',
                                                        'summary_score', 'observation', 'final_observation')},
                   'copied': bool(feedback.get('copied_summary'))}


def workbook_records(directory):
    for path in sorted(directory.glob('*/*/job.json')):
        job = json.loads(path.read_text())
        if job['status'] != 'done':
            continue
        result = json.loads(path.with_name('result.json').read_text())
        questions = [q for q in result['questions'] if q['status'] in ('correct', 'incorrect', 'blank')]
        if not questions:
            continue
        yield {'id': job['id'], 'date': job['created'], 'title': result['title'],
               'practice': bool(job['parent']), 'summary': result['summary'],
               'correct': sum(q['status'] == 'correct' for q in questions), 'total': len(questions),
               'topics': sorted({q['topic'] for q in questions}),
               'mistakes': [{key: str(q.get(key, ''))[:180] for key in
                             ('number', 'topic', 'status', 'printed_question', 'student_answer', 'correct_answer')}
                            for q in questions if q['status'] != 'correct'][:10]}


def apply_adjustment(profile, review):
    before = review['settings']
    choice = review['adjustment']
    if not before or choice == 'keep' or not before['auto_adjust'] or reading_settings(profile) != before:
        return
    field, direction = choice.split('_')
    levels = list(SPANS) if field == 'span' else DIFFICULTIES
    index = levels.index(before[field]) + (1 if direction == 'up' else -1)
    if 0 <= index < len(levels):
        profile['subjects']['독해'][field] = levels[index]
        record_adjustment(profile, before, review['reason'])


def commit_review(data, student, directory, review, history):
    # Replay a saved decision after interruption without stepping the level twice.
    progress = directory / 'progress.md'
    with EDIT_LOCK, edit_profile(data, student) as profile:
        current = progress.read_text()
        if hashlib.sha256(current.encode()).hexdigest() == review['revision']:
            atomic_write(progress, review['progress'])
        if directory.name == '독해':
            apply_adjustment(profile, review)
    history.append(review)
    write_json(directory / 'progress-history.json', history)


def review_subject(db, student, subject):
    data = db.parent
    directory = student_home(data, student) / subject
    history_path = directory / 'progress-history.json'
    pending = directory / '.progress-pending.json'
    with session_lock(directory):
        history = json.loads(history_path.read_text()) if history_path.exists() else []
        seen = {key for item in history for key in item['ids']}
        if pending.exists():
            review = json.loads(pending.read_text())
            if not seen.issuperset(review['ids']):
                commit_review(data, student, directory, review, history)
                seen.update(review['ids'])
            pending.unlink()
        records = reading_records(db, student) if subject == '독해' else workbook_records(directory)
        remaining = sorted((record for record in records if record['id'] not in seen), key=lambda r: r['date'])
        if len(remaining) < BATCH:
            return
        batch = remaining[:BATCH]
        profile = ensure_profile(data, student)
        settings = reading_settings(profile) if subject == '독해' else None
        revision = hashlib.sha256((directory / 'progress.md').read_bytes()).hexdigest()
        prompt = load_instructions(data, student, subject, 'progress', grade=current_grade(profile, datetime.now(KST)))
        prompt += '\n\n' + json.dumps({'subject': subject, 'settings': settings, 'records': batch}, ensure_ascii=False)
        result = json.loads(invoke_codex(prompt, directory / 'codex-session.txt', SCHEMA,
                                         settings=model_settings(profile, subject)))
        if (result['adjustment'] not in SCHEMA['properties']['adjustment']['enum']
                or not result['reason'].strip() or not 0 < len(result['progress'].strip()) <= 3000):
            raise ValueError('학습 경향 분석 결과가 올바르지 않습니다.')
        review = {**result, 'ids': [record['id'] for record in batch], 'revision': revision,
                  'date': datetime.now(KST).isoformat(timespec='seconds'), 'settings': settings}
        write_json(pending, review)
        commit_review(data, student, directory, review, history)
        pending.unlink()
        if len(remaining) >= 2 * BATCH:
            enqueue(db, student, subject)


def enqueue(db, student, subject='독해'):
    if student:
        JOBS.put((db, student, subject, 0))


def worker():
    while True:
        db, student, subject, retries = JOBS.get()
        try:
            review_subject(db, student, subject)
        except Exception:
            logging.exception('학습 경향 갱신 실패 %s/%s', student, subject)
            if retries < 2:
                timer = threading.Timer(60 * (retries + 1), JOBS.put, args=((db, student, subject, retries + 1),))
                timer.daemon = True
                timer.start()
        finally:
            JOBS.task_done()
