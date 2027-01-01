"""Send grading results to the configured Home Assistant MQTT automation."""

import json
import queue
import subprocess
import sys
import threading
from urllib.parse import urlsplit

from model_catalog import load_student_profile


JOBS = queue.Queue()


def origin_for(data, student):
    if not student or not (data / 'mqtt-notify.conf').is_file():
        return None
    try:
        if not load_student_profile(data, student).get('notify'):
            return None
        origin = json.loads((data / 'mqtt-notify.json').read_text(encoding='utf-8'))['result_origin'].rstrip('/')
        parsed = urlsplit(origin)
        if parsed.scheme in ('http', 'https') and parsed.hostname and not (
            parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
        ):
            return origin
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        pass
    return None


def short_comment(text):
    comment = ' '.join(text.split())
    return comment[:100] + ('…' if len(comment) > 100 else '')


def send(data, student, payload, attempts):
    try:
        subprocess.run(
            ['mosquitto_pub', '-o', str(data / 'mqtt-notify.conf'), '-q', '1',
             '-t', f'elementary_tutor/{student}/graded', '-s'],
            input=json.dumps(payload, ensure_ascii=False), text=True, capture_output=True, check=True, timeout=12,
        )
        return 'sent'
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'MQTT notification for {payload["id"]}: {type(exc).__name__}', file=sys.stderr, flush=True)
        return 'pending' if attempts < 2 else 'error'


def enqueue(deliver, *args, delay=0):
    job = (deliver, args)
    if delay:
        retry = threading.Timer(delay, JOBS.put, args=(job,))
        retry.daemon = True
        retry.start()
    else:
        JOBS.put(job)


def worker():
    while True:
        deliver, args = JOBS.get()
        try:
            deliver(*args)
        except Exception as exc:
            print(f'Notification worker: {type(exc).__name__}', file=sys.stderr, flush=True)
        finally:
            JOBS.task_done()
