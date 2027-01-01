"""Run a tutor task with a persistent Codex session and an optional output schema."""

import fcntl
import json
import subprocess
import tempfile
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path
from uuid import UUID

from model_catalog import load_student_profile, model_settings, model_unavailable, unavailable_model_error
from student_profile import atomic_write

ROOT = Path(__file__).resolve().parent


@contextmanager
def session_lock(directory):
    with (directory / 'session.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def reading_model_settings(db, student):
    return model_settings(load_student_profile(db.parent, student), '독해')


def invoke_codex(prompt, session_path, schema, photos=(), *, settings=None, timeout=300,
                 log_path=None, ignore_user_config=False):
    settings = settings or model_settings({}, '독해')
    previous = str(UUID(session_path.read_text().strip())) if session_path.exists() else None
    with tempfile.TemporaryDirectory(prefix='tutor-codex-') as directory:
        output_path = Path(directory) / 'result'
        command = ['codex', 'exec']
        command += ['resume', previous] if previous else ['--sandbox', 'read-only']
        command += [
            '--model', settings['model'], '--effort', settings['effort'],
            '--disable', 'shell_tool', '--disable', 'unified_exec',
            '--disable', 'multi_agent', '--disable', 'multi_agent_v2',
            '--json', '-o', str(output_path),
        ]
        if ignore_user_config:
            command += ['--ignore-user-config', '-c', 'web_search="disabled"']
        else:
            command += ['--web-search', 'disabled']
        if schema is not None:
            if isinstance(schema, Path):
                schema_path = schema
            else:
                schema_path = Path(directory) / 'schema.json'
                schema_path.write_text(json.dumps(schema), encoding='utf-8')
            command += ['--output-schema', str(schema_path)]
        for photo in photos:
            command += ['--image', str(photo)]
        command.append('-')
        log = log_path.open('a', encoding='utf-8', buffering=1) if log_path else nullcontext()
        with log as stream, tempfile.TemporaryFile(mode='w+', encoding='utf-8') as errors:
            proc = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=stream or errors, encoding='utf-8')
            timer = threading.Timer(timeout, proc.kill) if timeout else None
            if timer:
                timer.start()
            thread, error = None, ''
            try:
                with proc.stdin:
                    proc.stdin.write(prompt)
                for line in proc.stdout:
                    if stream:
                        stream.write(line)
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get('type') == 'thread.started' and event.get('thread_id'):
                        thread = str(UUID(event['thread_id']))
                        if previous and thread != previous:
                            raise RuntimeError('지정된 Codex 세션을 이어 열지 못했습니다.')
                        if not previous:
                            atomic_write(session_path, thread + '\n')
                    if event.get('type') in ('error', 'turn.failed'):
                        error = event.get('message') or (event.get('error') or {}).get('message') or error
                if proc.wait() or not output_path.exists() or not thread:
                    errors.seek(0)
                    detail = error or errors.read().strip()
                    if unavailable_model_error(detail):
                        raise model_unavailable(settings['model'])
                    raise RuntimeError(f'Codex 실행 실패. {detail[-800:]}')
            finally:
                if timer:
                    timer.cancel()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
        return output_path.read_text(encoding='utf-8')
