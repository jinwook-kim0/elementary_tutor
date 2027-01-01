"""Run a structured reading task in a persistent Codex session."""

import json
import subprocess
import tempfile
from pathlib import Path
from uuid import UUID

from model_catalog import load_student_profile, model_settings, model_unavailable, unavailable_model_error


ROOT = Path(__file__).resolve().parent


def reading_model_settings(db, student):
    return model_settings(load_student_profile(db.parent, student), 'reading')


def invoke_codex(prompt, session_path, schema, photos=(), *, settings=None, timeout=300):
    settings = settings or model_settings({}, 'reading')
    previous_session = str(UUID(session_path.read_text().strip())) if session_path.exists() else None
    with tempfile.TemporaryDirectory(prefix='reading-codex-') as directory:
        schema_path = Path(directory) / 'schema.json'
        output_path = Path(directory) / 'result.json'
        schema_path.write_text(json.dumps(schema), encoding='utf-8')
        command = ['codex', 'exec']
        if previous_session:
            command += ['resume', previous_session]
        else:
            command += ['--sandbox', 'read-only']
        command += [
            '--model', settings['model'], '--effort', settings['effort'],
            '--web-search', 'disabled',
            '--disable', 'shell_tool', '--disable', 'unified_exec',
            '--disable', 'multi_agent', '--disable', 'multi_agent_v2',
            '--json', '--output-schema', str(schema_path), '-o', str(output_path),
        ]
        for photo in photos:
            command += ['--image', str(photo)]
        command.append('-')
        completed = subprocess.run(command, input=prompt, capture_output=True, text=True,
                                   encoding='utf-8', cwd=ROOT, timeout=timeout)
        thread = None
        error = ''
        for line in completed.stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get('type') == 'thread.started' and event.get('thread_id'):
                thread = str(UUID(event['thread_id']))
            if event.get('type') in ('error', 'turn.failed'):
                error = event.get('message') or (event.get('error') or {}).get('message') or error
        if previous_session and thread and thread != previous_session:
            raise RuntimeError('Codex가 지정된 읽기 세션을 이어 열지 못했습니다.')
        if thread and not previous_session:
            temporary = session_path.with_suffix('.tmp')
            temporary.write_text(thread + '\n', encoding='utf-8')
            temporary.replace(session_path)
        if completed.returncode or not output_path.exists() or not thread:
            detail = error or completed.stderr.strip()
            if unavailable_model_error(detail):
                raise model_unavailable(settings['model'])
            raise RuntimeError(f'Codex 읽기 작업 실행 실패. {detail[-800:]}')
        return output_path.read_text(encoding='utf-8')
