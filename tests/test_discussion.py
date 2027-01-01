"""Exercise the shared conversation flow without calling Codex or touching students' files."""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import discussion
import reading_discussion as reading
import reading_tutor
from student_instructions import initialize_student


class DiscussionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)
        self.db = self.data / 'reading.sqlite3'
        self.home = initialize_student(self.data, 'kid')
        self.invoke = self.enter_patch('discussion.invoke_codex')
        self.enter_patch('reading_discussion.queue', side_effect=reading.reply_to_question)
        self.enter_patch('reading_discussion.learning_progress.enqueue')
        self.sheet = 'a123456789'
        worksheet = {
            'title': '바람', 'paragraphs': ['바람이 불어 깃발이 흔들렸다.'],
            'questions': [{'prompt': prompt, 'choices': ['깃발', '나무']}
                          for prompt in ('무엇이 흔들렸나요?', '두 번째 문제')],
        }
        feedback = {
            'objective': [dict(selected=2, correct=False, answer=1, explanation='해설') for _ in range(2)],
            'first_summary': '바람에 깃발이 흔들렸다.', 'summary_feedback': '힌트', 'initial_score': 85,
        }
        with closing(reading_tutor.connect_records(self.db, 'kid', create=True)) as conn, conn:
            reading_tutor.initialize(conn)
            conn.execute("INSERT INTO reading_worksheets VALUES (?, 'kid', '2026-01-01', 'test', '1', ?, ?)",
                         (self.sheet, json.dumps(worksheet), json.dumps(feedback)))

    def enter_patch(self, name, **kwargs):
        mock = patch(name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def feedback(self):
        with closing(reading_tutor.connect_records(self.db, 'kid')) as conn:
            return json.loads(reading_tutor.latest_worksheet(conn, 'kid', self.sheet)['feedback_json'])

    def ask(self, scope, key='1'):
        suffix = 'overall' if scope == 'overall' else f'{self.sheet}/{scope}'
        reading.ask(self.db, 'kid', suffix, {'id': key * 32, 'text': '왜 그런가요?'})
        last = reading.load_turns(self.db, 'kid', suffix)[-1]
        self.assertEqual(last['status'], 'done')
        return last

    def test_question_schema_and_session_are_shared_across_subjects(self):
        self.invoke.return_value = json.dumps(dict(reply='설명', accept=False, reason='', evidence='',
                                                   language_note=None))
        for subject in ('수학', '국어', '독해'):
            turns = []
            discussion.prepare_turn(turns, '0', {'id': 'a' * 32, 'text': '문제 질문'})
            discussion.answer(self.data, 'kid', subject, '0', turns, {'문항': {}})
            prompt, session, schema = self.invoke.call_args.args
            self.assertIs(schema, discussion.QUESTION_SCHEMA)
            self.assertEqual(session, self.home / subject / 'codex-session.txt')
            self.assertIn((self.home / subject / 'discussion.md').read_text().strip(), prompt)
            self.assertEqual(turns[0]['reply'], '설명')

    def test_objective_correction_is_scoped_and_requires_evidence(self):
        reply = dict(reply='설명', accept=True, reason='이유', evidence='바람이 불어', language_note='왜')
        self.invoke.return_value = json.dumps(reply)
        first = self.ask('0')
        self.assertEqual(first['correction']['target'], 'objective_1')
        self.assertEqual(first['language_note'], '왜')
        prompt = self.invoke.call_args.args[0]
        self.assertIn('무엇이 흔들렸나요?', prompt)
        self.assertNotIn('두 번째 문제', prompt)
        self.assertEqual(first, self.ask('0'))
        self.invoke.assert_called_once()
        self.invoke.return_value = json.dumps(dict(reply, evidence='지문 밖의 근거'))
        second = self.ask('1', '2')
        self.assertEqual(second['reply'], discussion.UNCONFIRMED)
        self.assertNotIn('correction', second)
        self.assertEqual([q['correct'] for q in self.feedback()['objective']], [True, False])
        self.assertEqual(self.feedback()['initial_score'], 85)

    def test_parent_scopes_and_summary(self):
        before = self.feedback()
        self.invoke.return_value = '보호자 답변'
        for scope in ('session', 'overall'):
            turn = self.ask(scope)
            self.assertEqual(turn['speaker'], 'parent')
            self.assertIsNone(self.invoke.call_args.args[2])
            self.assertEqual(self.feedback(), before)
        decision = dict(target='summary', reason='핵심을 담았어요.', evidence='깃발이 흔들렸다', score=95)
        self.invoke.return_value = json.dumps(dict(reply='좋아요', language_note=None, correction=decision))
        self.assertEqual(self.ask('summary', '2')['correction']['target'], 'summary')
        self.assertEqual(self.feedback()['initial_score'], 95)
        self.assertEqual(self.feedback()['objective'], before['objective'])
        self.assertNotIn('보호자 답변', self.invoke.call_args.args[0])

    def test_legacy_conversation_migrates_once(self):
        with closing(reading_tutor.connect_records(self.db, 'kid')) as conn:
            conn.execute('ALTER TABLE reading_discussions DROP COLUMN scope')
            conn.execute("""INSERT INTO reading_discussions(student,sheet_id,id,text,status,reply)
                            VALUES ('kid',?,'old','질문','done','답변')""", (self.sheet,))
            reading_tutor.initialize(conn)
            reading_tutor.initialize(conn)
            self.assertEqual([t['reply'] for t in reading.turns(conn, 'kid', self.sheet, 'summary')], ['답변'])
            self.assertFalse(reading.turns(conn, 'kid', self.sheet, '0'))

    def test_pending_and_retry(self):
        payload = {'text': '첫 질문', 'id': 'a' * 32}
        turns = []
        first = discussion.prepare_turn(turns, 'session', payload)
        self.assertIsNone(discussion.prepare_turn(turns, 'session', payload))
        with self.assertRaises(discussion.PendingQuestion):
            discussion.prepare_turn(turns, 'session', dict(payload, id='b' * 32))
        first.update(status='error', error='연결 실패')
        retried = discussion.prepare_turn(turns, 'session', dict(payload, retry=True, text='수정'))
        self.assertEqual(retried['text'], '첫 질문')
        self.assertEqual(retried['status'], 'pending')
        self.assertNotIn('error', retried)
        self.assertEqual(len(turns), 1)
