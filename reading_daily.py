"""Accept the Home Assistant trigger for the daily reading worksheet."""

from contextlib import closing
from datetime import datetime
import hmac
import json
import logging
from threading import Lock, Thread
from zoneinfo import ZoneInfo

from reading_tutor import connect_records, initialize, issue, reading_directory


KST = ZoneInfo('Asia/Seoul')
LOCK = Lock()


def request_print(db, token_path, supplied_token, base_url, print_pdf):
    try:
        expected = token_path.read_bytes().strip()
    except FileNotFoundError:
        return {'error': '자동 인쇄가 설정되어 있지 않아요.'}, 404
    if not expected or not hmac.compare_digest(expected, supplied_token.encode('utf-8')):
        return {'error': '인증이 필요해요.'}, 403
    try:
        student = db.with_name('reading-print-student').read_text(encoding='utf-8').strip()
        profile = reading_directory(db, student).parent / 'profile.json'
    except (OSError, ValueError):
        return {'error': '자동 인쇄할 학생 아이디를 설정해 주세요.'}, 503
    if not profile.is_file():
        return {'error': '자동 인쇄할 학생이 등록되어 있지 않아요.'}, 503
    today = datetime.now(KST).date()
    if today.weekday() >= 5:
        return {'status': 'weekend'}, 200
    if not LOCK.acquire(blocking=False):
        return {'status': 'working'}, 202
    try:
        Thread(target=print_today, args=(db, student, today, base_url, print_pdf), daemon=True).start()
    except RuntimeError:
        LOCK.release()
        raise
    return {'status': 'queued'}, 202


def print_today(db, student, today, base_url, print_pdf):
    try:
        with closing(connect_records(db, student, create=True)) as connection:
            initialize(connection)
            connection.execute('''CREATE TABLE IF NOT EXISTS daily_reading_prints (
                student TEXT NOT NULL, study_date TEXT NOT NULL, state_json TEXT NOT NULL,
                PRIMARY KEY (student, study_date))''')
            key = (student, today.isoformat())
            existing = connection.execute('SELECT state_json FROM daily_reading_prints WHERE student=? AND study_date=?', key).fetchone()
            if existing and json.loads(existing['state_json'])['status'] in ('submitting', 'submitted', 'unknown'):
                return
            path = issue(connection, db, student, today, base_url)
            # If CUPS accepts the job and the process exits before its reply, avoid a duplicate copy.
            with connection:
                connection.execute('INSERT OR REPLACE INTO daily_reading_prints VALUES (?, ?, ?)',
                                   (*key, json.dumps({'status': 'submitting', 'sheet_id': path.stem})))
            state = print_pdf(path, f'Reading {student} {today}', grayscale=True)
            state['sheet_id'] = path.stem
            with connection:
                connection.execute('UPDATE daily_reading_prints SET state_json=? WHERE student=? AND study_date=?',
                                   (json.dumps(state), *key))
            print(f'Daily reading {today}: {state["status"]}', flush=True)
    except Exception:
        logging.exception('Daily reading print failed for %s', today)
    finally:
        LOCK.release()
