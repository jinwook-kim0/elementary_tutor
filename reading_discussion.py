"""Store discussions for reading worksheets and adapt their evidence to the shared tutor."""

import json
import re
import sys
import threading
from contextlib import closing
from datetime import datetime

import discussion as chats
import learning_progress
from model_catalog import CodexModelUnavailable
from reading_tutor import (DB, KST, SHEET_ID, STRING, SUMMARY_PASS_SCORE, connect_records,
                           initialize, latest_worksheet, object_schema, objective_question, reading_directory,
                           reading_record_students)
from student_feedback import LANGUAGE_NOTE_SCHEMA
from tutor_codex import session_lock

SUMMARY_SCHEMA = object_schema({'reply': STRING, 'language_note': LANGUAGE_NOTE_SCHEMA, 'correction': object_schema({
    'target': {'type': 'string', 'enum': ['none', 'summary']},
    'reason': STRING, 'evidence': STRING, 'score': {'type': ['integer', 'null']},
})})


def discussion_key(suffix):
    if suffix == 'overall':
        return 'overall', 'overall'
    sheet_id, _, scope = suffix.partition('/')
    if not re.fullmatch(SHEET_ID, sheet_id) or scope not in ('', 'summary', 'session', '0', '1'):
        raise ValueError('질문할 문항을 확인해 주세요.')
    return sheet_id, scope or 'summary'


def require_result(connection, student, sheet_id):
    sheet = latest_worksheet(connection, student, sheet_id)
    if not sheet or not sheet['feedback_json']:
        raise ValueError('독해 피드백이 준비된 학습지를 선택해 주세요.')
    return sheet


def turns(connection, student, sheet_id, scope):
    corrections = {}
    if scope != 'overall':
        sheet = require_result(connection, student, sheet_id)
        feedback = json.loads(sheet['feedback_json'])
        corrections = {item['turn_id']: item for item in feedback.get('corrections', [])}
    rows = connection.execute("""
        SELECT id, text, status, reply, error, language_note FROM reading_discussions
        WHERE student=? AND sheet_id=? AND scope=? ORDER BY seq
    """, (student, sheet_id, scope))
    return [{**dict(row), 'speaker': chats.speaker(scope),
             **({'correction': {'target': corrections[row['id']]['target']}} if row['id'] in corrections else {})}
            for row in rows]


def load_turns(db, student, suffix):
    with closing(connect_records(db, student)) as connection:
        return turns(connection, student, *discussion_key(suffix))


def queue(db, student, sheet_id, turn_id):
    threading.Thread(target=reply_to_question, args=(db, student, sheet_id, turn_id), daemon=True).start()


def resume_discussions(db=DB):
    for student in reading_record_students(db):
        with closing(connect_records(db, student)) as connection, connection:
            connection.execute("UPDATE reading_discussions SET status='pending' WHERE status='working'")
            pending = connection.execute(
                "SELECT student, sheet_id, id FROM reading_discussions WHERE status='pending' ORDER BY seq"
            ).fetchall()
        for row in pending:
            queue(db, row['student'], row['sheet_id'], row['id'])


def ask(db, student, suffix, payload):
    sheet_id, scope = discussion_key(suffix)
    with closing(connect_records(db, student, create=scope == 'overall')) as connection, connection:
        if scope == 'overall':
            initialize(connection)
        connection.execute('BEGIN IMMEDIATE')
        conversation = turns(connection, student, sheet_id, scope)
        turn = chats.prepare_turn(conversation, scope, payload)
        if turn is None:
            return conversation
        existing = connection.execute(
            'SELECT scope FROM reading_discussions WHERE student=? AND sheet_id=? AND id=?',
            (student, sheet_id, turn['id']),
        ).fetchone()
        if existing:
            if existing['scope'] != scope:
                raise ValueError('다른 대화의 질문 번호입니다.')
            connection.execute("""
                UPDATE reading_discussions SET status='pending', error=NULL
                WHERE student=? AND sheet_id=? AND id=?
            """, (student, sheet_id, turn['id']))
        else:
            connection.execute("""
                INSERT INTO reading_discussions (student, sheet_id, scope, id, text, status)
                VALUES (?, ?, ?, ?, ?, 'pending')
            """, (student, sheet_id, scope, turn['id'], turn['text']))
    queue(db, student, sheet_id, turn['id'])
    return conversation


def summary_context(worksheet, feedback):
    def edit_context(text, edits):
        return [{'original': text[edit['start']:edit['end']], 'replacement': edit['replacement']}
                for edit in edits]

    fields = ('text', 'comment', 'keywords', 'add_keywords', 'remove_keywords', 'last_note')
    attempts = [
        {**{key: attempt[key] for key in fields if key in attempt},
         'shown_edits': edit_context(attempt['text'], attempt.get('edits', []))}
        for attempt in feedback.get('summary_attempts', ())
    ]
    return {
        'first_summary': feedback.get('first_summary'), 'first_hint': feedback.get('summary_feedback'),
        'attempts': attempts,
        'first_edits': edit_context(feedback.get('first_summary') or '', feedback.get('initial_edits', [])),
        'summary_passed': (feedback.get('summary_score', feedback.get('initial_score')) or 0) >= SUMMARY_PASS_SCORE,
        'summary_rubric': worksheet.get('summary_rubric') or worksheet.get('summary_points'),
        'examples': feedback.get('final_examples'), 'copied_summary': feedback.get('copied_summary'),
    }


def evidence_for(connection, student, sheet_id, scope):
    if scope == 'overall':
        rows = connection.execute("""
            SELECT study_date, worksheet_json, feedback_json FROM reading_worksheets
            WHERE student=? AND feedback_json IS NOT NULL ORDER BY study_date DESC, rowid DESC LIMIT 12
        """, (student,))
        records = []
        for row in rows:
            worksheet = json.loads(row['worksheet_json'])
            feedback = json.loads(row['feedback_json'])
            records.append({'date': row['study_date'], 'title': worksheet['title'], 'profile': worksheet.get('profile'),
                            'objective': feedback['objective'], **{key: feedback.get(key) for key in
                             ('first_summary', 'initial_score', 'final_summary', 'summary_score', 'observation',
                              'final_observation', 'copied_summary')}})
        totals = connection.execute("""
            SELECT count(*) AS graded, sum(json_extract(feedback_json,'$.objective[0].correct')
                + json_extract(feedback_json,'$.objective[1].correct')) AS correct,
                sum(json_extract(feedback_json,'$.initial_score') >= ?) AS first_pass,
                sum(json_extract(feedback_json,'$.copied_summary') IS NOT NULL) AS copied
            FROM reading_worksheets WHERE student=? AND feedback_json IS NOT NULL
        """, (SUMMARY_PASS_SCORE, student)).fetchone()
        return {'전체 독해 집계': dict(totals), '최근 독해 학습 기록': records}, None
    sheet = require_result(connection, student, sheet_id)
    worksheet = json.loads(sheet['worksheet_json'])
    feedback = json.loads(sheet['feedback_json'])
    context = {'profile': worksheet.get('profile'), '지문': worksheet['paragraphs']}
    if scope == 'session':
        context.update(questions=worksheet['questions'], feedback=feedback)
    elif scope == 'summary':
        context.update(summary_context(worksheet, feedback))
    else:
        context['문항'] = objective_question(worksheet, feedback, int(scope))
    return context, sheet


def apply_correction(worksheet, feedback, decision, turn_id):
    target = decision['target']
    if target == 'none':
        return False
    reason, quote = decision['reason'].strip(), decision['evidence'].strip()
    if not chats.verified_evidence(decision, worksheet['paragraphs']):
        return False
    record = {'turn_id': turn_id, 'target': target, 'reason': reason, 'evidence': quote,
              'created': datetime.now(KST).isoformat()}
    if target in ('objective_1', 'objective_2'):
        item = feedback['objective'][int(target[-1]) - 1]
        if item['correct'] or item['selected'] is None:
            return False
        record['previous'] = {key: item[key] for key in ('correct', 'answer', 'explanation')}
        item.update(correct=True, answer=item['selected'], explanation=reason, correction=record)
    elif target == 'summary':
        score = decision['score']
        if (type(score) is not int or not SUMMARY_PASS_SCORE <= score <= 100
                or feedback.get('copied_summary')):
            return False
        if feedback.get('final_summary'):
            attempts = feedback.get('summary_attempts') or []
            if feedback.get('final_feedback_status') != 'done' or not attempts:
                return False
            attempt = attempts[-1]
            old_score = attempt.get('score')
            if old_score is None or old_score >= SUMMARY_PASS_SCORE:
                return False
            record['previous'] = dict(attempt)
            record['attempt'] = len(attempts)
            attempt.update(score=score, comment=reason, edits=[], add_keywords=[], remove_keywords=[], keywords=[])
            feedback.update(summary_score=score, final_feedback=reason, final_examples=[])
        else:
            old_score = feedback.get('initial_score')
            if not feedback.get('first_summary') or old_score is None or old_score >= SUMMARY_PASS_SCORE:
                return False
            record['previous'] = {'score': old_score, 'comment': feedback['summary_feedback']}
            record['attempt'] = 0
            feedback.update(initial_score=score, summary_feedback=reason)
    else:
        return False
    feedback.setdefault('corrections', []).append(record)
    return True


def save_correction(connection, student, sheet, scope, turn, decision):
    if scope == 'summary':
        correction = decision['correction']
        if correction['target'] != 'summary':
            return
    elif decision.get('accept') is True and scope in ('0', '1'):
        correction = {**decision, 'target': f'objective_{int(scope) + 1}'}
    else:
        return
    current = require_result(connection, student, sheet['id'])
    feedback = json.loads(current['feedback_json'])
    worksheet = json.loads(sheet['worksheet_json'])
    # A typed revision may have arrived while Codex was answering.
    if scope == 'summary' and current['feedback_json'] != sheet['feedback_json']:
        turn['reply'] = '새로 제출한 요약이 있어요. 최신 피드백을 확인해 주세요.'
    elif apply_correction(worksheet, feedback, correction, turn['id']):
        connection.execute('UPDATE reading_worksheets SET feedback_json=? WHERE student=? AND id=?',
                           (json.dumps(feedback, ensure_ascii=False), student, sheet['id']))
    else:
        turn['reply'] = chats.UNCONFIRMED


def reply_to_question(db, student, sheet_id, turn_id):
    key = (student, sheet_id, turn_id)
    try:
        directory = reading_directory(db, student)
        with session_lock(directory), closing(connect_records(db, student)) as connection:
            with connection:
                claim = connection.execute("""
                    UPDATE reading_discussions SET status='working'
                    WHERE student=? AND sheet_id=? AND id=? AND status='pending'
                """, key)
            if not claim.rowcount:
                return
            scope, = connection.execute(
                'SELECT scope FROM reading_discussions WHERE student=? AND sheet_id=? AND id=?', key
            ).fetchone()
            conversation = turns(connection, student, sheet_id, scope)
            turn = conversation[-1]
            if turn['id'] != turn_id:
                raise ValueError('처리할 질문이 달라졌어요.')
            context, sheet = evidence_for(connection, student, sheet_id, scope)
            decision = chats.answer(db.parent, student, '독해', scope, conversation, context,
                                    summary_schema=SUMMARY_SCHEMA)
            with connection:
                connection.execute('BEGIN IMMEDIATE')
                if scope not in chats.PARENT_SCOPES:
                    save_correction(connection, student, sheet, scope, turn, decision)
                connection.execute("""
                    UPDATE reading_discussions SET status='done', reply=?, language_note=?
                    WHERE student=? AND sheet_id=? AND id=?
                """, (turn['reply'], turn.get('language_note'), *key))
        learning_progress.enqueue(db, student)
    except Exception as error:
        print(f'Reading discussion {sheet_id}: {error}', file=sys.stderr, flush=True)
        message = str(error) if isinstance(error, CodexModelUnavailable) else '답변을 받지 못했어요. 다시 요청해 주세요.'
        with closing(connect_records(db, student)) as connection, connection:
            connection.execute("""
                UPDATE reading_discussions SET status='error', error=?
                WHERE student=? AND sheet_id=? AND id=? AND status='working'
            """, (message, *key))
