"""One editable profile per student. Subject names are also directory names."""

import fcntl
import json
import re
import sqlite3
import unicodedata
from contextlib import closing, contextmanager
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote
from zoneinfo import ZoneInfo

KST = ZoneInfo('Asia/Seoul')
LEGACY_SUBJECTS = {'math': '수학', 'korean': '국어', 'reading': '독해'}
DEFAULT_SUBJECTS = ('수학', '독해', '국어')
SUBJECT_PATTERN = r'[가-힣]{1,20}'
SPANS = {'one': (1,), 'two': (2,), 'three-four': (3, 4), 'whole': ()}
DIFFICULTIES = ('easy', 'medium', 'hard')


def request_path(path):
    return unicodedata.normalize('NFC', unquote(path))


def printed_path(path):
    """Recognize previously printed identifiers only while scanning uploaded images."""
    path = request_path(path)
    legacy = re.fullmatch(r'/([A-Za-z0-9][A-Za-z0-9_-]{0,47})_reading(/.*)?', path)
    if legacy:
        return f'/{legacy[1]}/독해{legacy[2] or ""}'
    parts = path.split('/')
    if len(parts) >= 3:
        parts[2] = LEGACY_SUBJECTS.get(parts[2], parts[2])
    return '/'.join(parts)


def school_year(day):
    return day.year - (day.month < 3)


def current_grade(profile, day):
    grade = profile.get('grade')
    if grade is not None:
        return grade + school_year(day) - profile.get('school_year', school_year(day))


def current_age(profile, day):
    if profile.get('birth_date'):
        birth = date.fromisoformat(profile['birth_date'])
        return day.year - birth.year - ((day.month, day.day) < (birth.month, birth.day))


def student_home(data, student):
    if student is None:
        return data
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}', student):
        raise ValueError('학생 이름이 올바르지 않습니다.')
    return data / 'students' / student


def load_student_profile(data, student):
    try:
        return json.loads((student_home(data, student) / 'profile.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}


def atomic_write(path, text):
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(text)
            stream.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def write_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + '\n')


@contextmanager
def edit_profile(data, student):
    home = student_home(data, student)
    home.mkdir(parents=True, exist_ok=True)
    with (home / 'profile.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        profile = load_student_profile(data, student)
        before = json.dumps(profile)
        yield profile
        if before != json.dumps(profile):
            write_json(home / 'profile.json', profile)


def new_subject(subject):
    if not re.fullmatch(SUBJECT_PATTERN, subject):
        raise ValueError('과목명은 한글 1~20자로 입력해 주세요.')
    if subject == '독해':
        return dict(type='reading', span='two', difficulty='medium', auto_adjust=True)
    return {'type': 'workbook'}


def ensure_profile(data, student):
    profile = load_student_profile(data, student)
    if 'subjects' in profile:
        return profile
    with edit_profile(data, student) as profile:
        if 'subjects' in profile:
            return profile
        profile.setdefault('display_name', student or '학생')
        profile.setdefault('notify', False)
        subjects = {name: new_subject(name) for name in DEFAULT_SUBJECTS}
        for key, name in (('korean_codex', '국어'), ('reading_codex', '독해')):
            if key in profile:
                subjects[name]['codex'] = profile.pop(key)
        db = student_home(data, student) / '독해/records.sqlite3'
        if db.is_file():
            with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
                row = conn.execute('SELECT grade, school_year, span, difficulty FROM reading_profiles WHERE student=?',
                                   (student,)).fetchone()
            if row:
                profile.setdefault('grade', row[0])
                profile.setdefault('school_year', row[1])
                subjects['독해'].update(span=row[2], difficulty=row[3])
        if 'grade' in profile:
            profile.setdefault('school_year', school_year(datetime.now(KST)))
        profile['subjects'] = subjects
    return profile


def subjects_for(data, student):
    return load_student_profile(data, student).get('subjects', dict.fromkeys(DEFAULT_SUBJECTS))


def reading_settings(profile):
    reading = profile['subjects']['독해']
    return {key: reading[key] for key in ('span', 'difficulty', 'auto_adjust')}


def update_settings(profile, fields):
    if not isinstance(fields, dict):
        raise ValueError('설정을 확인해 주세요.')
    if set(fields) == {'span', 'difficulty', 'auto_adjust'}:
        if (fields['span'] not in SPANS or fields['difficulty'] not in DIFFICULTIES
                or type(fields['auto_adjust']) is not bool):
            raise ValueError('독해 설정을 확인해 주세요.')
        profile['subjects']['독해'].update(fields)
    elif set(fields) in ({'display_name', 'grade', 'notify'}, {'display_name', 'grade', 'notify', 'birth_date'}):
        name = fields['display_name']
        grade = fields['grade']
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 40
                or type(fields['notify']) is not bool
                or (grade is not None and (type(grade) is not int or not 1 <= grade <= 12))):
            raise ValueError('이름과 학년을 확인해 주세요.')
        today = datetime.now(KST).date()
        if 'birth_date' in fields:
            birth = fields['birth_date']
            if birth == '':
                profile.pop('birth_date', None)
            else:
                try:
                    if not date(1900, 1, 1) <= date.fromisoformat(birth) <= today:
                        raise ValueError()
                except (TypeError, ValueError):
                    raise ValueError('생년월일을 확인해 주세요.') from None
                profile['birth_date'] = birth
        profile.update(display_name=name.strip(), notify=fields['notify'])
        if grade is not None:
            profile.update(grade=grade, school_year=school_year(today))
        else:
            profile.pop('grade', None)
            profile.pop('school_year', None)
    else:
        raise ValueError('설정 항목을 확인해 주세요.')


def record_adjustment(profile, previous, reason):
    subject = profile['subjects']['독해']
    subject.setdefault('adjustments', []).append({
        'date': datetime.now(KST).isoformat(timespec='seconds'),
        'previous': previous, 'current': reading_settings(profile), 'reason': reason,
    })
