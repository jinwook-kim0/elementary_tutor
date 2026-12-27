import json
import os
import selectors
import subprocess
import threading
import time


class CatalogUnavailable(RuntimeError):
    pass


class CodexModelUnavailable(RuntimeError):
    pass


MODEL_KEYS = {'math': 'codex', 'reading': 'reading_codex', 'korean': 'korean_codex'}


def load_student_profile(data, student):
    path = (data / 'students' / student if student else data) / 'profile.json'
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def model_settings(profile, subject):
    env_prefix = {'reading': 'READING_CODEX_', 'korean': 'KOREAN_CODEX_'}.get(subject)
    defaults = {'model': os.environ.get('TUTOR_CODEX_MODEL') or 'gpt-6.2-sol',
                'effort': os.environ.get('TUTOR_CODEX_EFFORT') or 'medium'}
    if env_prefix:
        defaults['model'] = os.environ.get(env_prefix + 'MODEL') or defaults['model']
        defaults['effort'] = os.environ.get(env_prefix + 'EFFORT') or defaults['effort']
    return {**defaults, **profile.get(MODEL_KEYS[subject], {})}


def unavailable_model_error(message):
    message = message.lower()
    return 'model_not_found' in message or ('model' in message and any(
        phrase in message for phrase in ('model is not supported', 'model is not available',
                                          'does not exist or you do not have access',
                                          'not supported when using codex')
    ))


def model_unavailable(model):
    return CodexModelUnavailable(f'{model} 모델을 쓸 수 없어요. 해당 과목 학습 기록의 모델 설정에서 다른 모델을 선택한 뒤 다시 시도해 주세요.')


EFFORTS = {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'}
_CACHE_SECONDS = 120
_lock = threading.Lock()
_cache = None


def _fetch(cwd):
    with subprocess.Popen(
        ['codex', 'app-server', '--listen', 'stdio://'],
        cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as proc, selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        deadline = time.monotonic() + 7
        buffer = b''

        def send(message):
            proc.stdin.write(json.dumps(message).encode() + b'\n')
            proc.stdin.flush()

        def response(request_id):
            nonlocal buffer
            while time.monotonic() < deadline:
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    message = json.loads(line)
                    if message.get('id') == request_id:
                        if 'error' in message:
                            raise CatalogUnavailable('Codex가 모델 목록을 반환하지 않았어요.')
                        return message['result']
                if not selector.select(max(0, deadline - time.monotonic())):
                    break
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                buffer += chunk
            raise CatalogUnavailable('Codex 모델 목록 응답이 늦어지고 있어요.')

        try:
            send({'id': 1, 'method': 'initialize',
                  'params': {'clientInfo': {'name': 'elementary_tutor', 'version': '1.0'}}})
            response(1)
            send({'method': 'initialized'})
            models = []
            cursor = None
            for request_id in range(2, 12):
                params = {'limit': 100, 'includeHidden': False}
                if cursor:
                    params['cursor'] = cursor
                send({'id': request_id, 'method': 'model/list', 'params': params})
                page = response(request_id)
                for item in page['data']:
                    # This choice must work for both photographed worksheets and text chat.
                    if 'image' not in item.get('inputModalities', []):
                        continue
                    efforts = [entry['reasoningEffort'] for entry in item['supportedReasoningEfforts']
                               if entry['reasoningEffort'] in EFFORTS]
                    if efforts:
                        models.append({'model': item['model'], 'label': item['displayName'],
                                       'efforts': efforts, 'default_effort': item['defaultReasoningEffort']})
                cursor = page.get('nextCursor')
                if not cursor:
                    return models
            raise CatalogUnavailable('Codex 모델 목록이 너무 길어요.')
        finally:
            if proc.poll() is None:
                proc.kill()


def models_for(cwd, refresh=False):
    global _cache
    with _lock:
        if not refresh and _cache and time.monotonic() - _cache[0] < _CACHE_SECONDS:
            return _cache[1]
        try:
            models = _fetch(cwd)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CatalogUnavailable('Codex 모델 목록을 확인하지 못했어요.') from exc
        _cache = time.monotonic(), models
        return models
