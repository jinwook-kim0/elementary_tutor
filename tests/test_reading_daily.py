"""Check the local daily-print target without grading or printing."""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import reading_daily


class DailyPrintTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)
        self.token = self.data / 'reading-print-token'
        self.token.write_text('test-token')
        self.target = self.data / 'reading-print-student'
        self.printer = Mock(return_value={'status': 'submitted'})
        for student in ('first', 'second'):
            profile = self.data / 'students' / student / 'profile.json'
            profile.parent.mkdir(parents=True)
            profile.write_text('{}')

    def request(self, token='test-token'):
        return reading_daily.request_print(
            self.data / 'reading.sqlite3', self.token, token, 'http://localhost', self.printer
        )

    def test_missing_invalid_or_unknown_target_never_creates_a_student(self):
        self.assertEqual(self.request('invalid')[1], 403)
        self.assertEqual(self.request()[1], 503)
        for value in ('', '../first', 'unknown'):
            self.target.write_text(value)
            self.assertEqual(self.request()[1], 503)
        self.assertFalse((self.data / 'students' / 'unknown').exists())
        self.printer.assert_not_called()

    def test_target_is_read_on_each_request_and_deduplicated_per_student(self):
        def run_now(*, target, args, daemon):
            return Mock(start=lambda: target(*args))

        with patch.object(reading_daily, 'datetime') as clock, \
             patch.object(reading_daily, 'Thread', run_now), \
             patch.object(reading_daily, 'issue', return_value=self.data / 'test.pdf') as issue:
            clock.now.return_value = datetime(2026, 12, 28, 9, tzinfo=reading_daily.KST)
            for student in ('first', 'first', 'second'):
                self.target.write_text(student + '\n')
                self.assertEqual(self.request()[1], 202)
            self.assertEqual([call.args[2] for call in issue.call_args_list], ['first', 'second'])
            self.assertEqual(self.printer.call_count, 2)
