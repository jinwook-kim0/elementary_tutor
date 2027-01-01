"""Move legacy math and reading records into each student's subject folders."""

import argparse
import fcntl
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from student_profile import LEGACY_SUBJECTS, ensure_profile
from reading_tutor import DB, STUDENT_ID, connect, initialize, reading_directory


READING_TABLES = (
    'reading_profiles', 'reading_worksheets', 'reading_submissions', 'reading_discussions',
    'reading_notifications', 'daily_reading_prints', 'reading_prints', 'reading_issue_requests',
)


def first_level_moves(db, legacy_reading):
    data = db.parent
    moves = []
    for home in sorted((data / 'students').glob('*')):
        if not home.is_dir() or not re.fullmatch(STUDENT_ID, home.name):
            continue
        for item in sorted(home.iterdir()):
            math_record = (item.is_dir() and re.fullmatch(r'\d{4}-\d{2}-\d{2}', item.name)
                           or item.is_file() and (item.name == 'codex-session.txt'
                                                  or item.name.startswith('discussion-')
                                                  or item.name == 'discussion.log'))
            if math_record:
                moves.append((item, home / '수학' / item.name))
    for home in sorted(legacy_reading.glob('*')):
        if not home.is_dir():
            continue
        destination = reading_directory(db, home.name)
        for item in sorted(home.iterdir()):
            moves.append((item, destination / item.name))
    return moves


def migrated_photos(data, legacy, student, row):
    prefix = PurePosixPath(legacy.name, student, 'photos', row['sheet_id'])
    target = PurePosixPath('students', student, '독해', 'photos', row['sheet_id'])
    photos = []
    for name in json.loads(row['photos_json']):
        path = PurePosixPath(name)
        if '..' in path.parts:
            raise ValueError(f'Invalid reading photo path: {path}')
        relative = path.relative_to(prefix)
        new = target / relative
        if row['status'] == 'done' and not ((data / path).is_file() or (data / new).is_file()):
            raise FileNotFoundError(data / path)
        photos.append(new.as_posix())
    return json.dumps(photos, ensure_ascii=False)


def read_legacy_records(source, data, legacy):
    definitions = {
        row['name']: row['sql'] for row in source.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")
        if row['name'] in READING_TABLES
    }
    by_student = defaultdict(lambda: defaultdict(list))
    for table in READING_TABLES:
        if table not in definitions:
            continue
        query = f'SELECT * FROM {table} ORDER BY rowid'
        if table == 'reading_prints':
            query = ('SELECT p.*, w.student FROM reading_prints p '
                     'LEFT JOIN reading_worksheets w ON w.id=p.sheet_id ORDER BY p.rowid')
        for raw in source.execute(query):
            row = dict(raw)
            student = row.pop('student') if table == 'reading_prints' else row['student']
            if not student or not re.fullmatch(STUDENT_ID, student):
                raise ValueError(f'Could not identify the student for a {table} record')
            if table == 'reading_submissions':
                row['photos_json'] = migrated_photos(data, legacy, student, row)
            by_student[student][table].append(row)
    return definitions, by_student


def prepare_database(path, tables, definitions):
    with closing(connect(path)) as destination:
        initialize(destination)
        with destination:
            for table, records in tables.items():
                exists = destination.execute(
                    'SELECT 1 FROM sqlite_master WHERE type=? AND name=?', ('table', table),
                ).fetchone()
                if not exists:
                    destination.execute(definitions[table])
                columns = list(records[0])
                placeholders = ','.join('?' for _ in columns)
                destination.executemany(
                    f'INSERT INTO {table} ({",".join(columns)}) VALUES ({placeholders})',
                    (tuple(row[column] for column in columns) for row in records),
                )
                if destination.execute(f'SELECT count(*) FROM {table}').fetchone()[0] != len(records):
                    raise RuntimeError(f'Record count does not match for {table}')
        if destination.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise RuntimeError(f'Invalid migrated database: {path}')
    path.chmod(0o600)


def migrate_locked(db):
    data = db.parent
    legacy = data / f'{db.stem}-students'
    moves = first_level_moves(db, legacy)
    snapshot = None
    definitions, students = {}, {}
    completed = []
    with TemporaryDirectory(prefix='.student-record-migration-', dir=data) as scratch:
        scratch = Path(scratch)
        if db.is_file():
            with closing(connect(db, readonly=True)) as source:
                definitions, students = read_legacy_records(source, data, legacy)
        if not moves and not definitions:
            return None
        for student, records in students.items():
            target = reading_directory(db, student) / 'records.sqlite3'
            proposed = scratch / f'{student}.sqlite3'
            prepare_database(proposed, records, definitions)
            if target.is_file():
                with closing(connect(target, readonly=True)) as existing, closing(connect(proposed, readonly=True)) as copy:
                    if list(existing.iterdump()) == list(copy.iterdump()):
                        continue
                raise FileExistsError(f'Reading database already contains records: {target}')
            moves.append((proposed, target))
        for _, target in moves:
            if target.exists():
                raise FileExistsError(target)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        backup = data / 'student-layout-backups' / stamp
        backup.mkdir(parents=True)
        if definitions:
            snapshot = backup / db.name
            with closing(connect(db, readonly=True)) as source, closing(connect(snapshot)) as copy:
                source.backup(copy)
            snapshot.chmod(0o600)
        manifest = {
            'reading_source_backup': str(snapshot.relative_to(data)) if snapshot else None,
            'reading_counts': {student: {table: len(rows) for table, rows in tables.items()}
                               for student, tables in students.items()},
            'moves': [{'old': old.relative_to(data).as_posix(), 'new': target.relative_to(data).as_posix()}
                      for old, target in moves if not old.is_relative_to(scratch)],
        }
        (backup / 'migration.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
        try:
            for source, target in moves:
                target.parent.mkdir(parents=True, exist_ok=True)
                source.rename(target)
                completed.append((source, target))
            if definitions:
                with closing(connect(db)) as source, source:
                    source.execute('BEGIN IMMEDIATE')
                    current, current_rows = read_legacy_records(source, data, legacy)
                    if current != definitions or current_rows != students:
                        raise RuntimeError('Legacy reading records changed while the migration was running')
                    for table in reversed(READING_TABLES):
                        if table in definitions:
                            source.execute(f'DROP TABLE {table}')
        except Exception:
            for source, target in reversed(completed):
                target.rename(source)
            raise
    for home in legacy.glob('*'):
        if home.is_dir() and not any(home.iterdir()):
            home.rmdir()
    if legacy.is_dir() and not any(legacy.iterdir()):
        legacy.rmdir()
    return backup



def migrate_subject_names(data):
    """Rename whole subject folders, then repair stored photo references on every retry."""
    homes = [p for p in (data / 'students').glob('*') if p.is_dir() and re.fullmatch(STUDENT_ID, p.name)]
    moves = [(home / old, home / new) for home in homes
             for old, new in LEGACY_SUBJECTS.items() if (home / old).is_dir()]
    for source, target in moves:
        if target.exists():
            raise FileExistsError(f'Both subject paths exist: {source} and {target}')
    if moves:
        backup = data / 'student-layout-backups' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        backup.mkdir(parents=True)
        for home in homes:
            if (home / 'profile.json').is_file():
                (backup / f'{home.name}.json').write_bytes((home / 'profile.json').read_bytes())
            db = home / 'reading/records.sqlite3'
            if db.is_file():
                with closing(connect(db, readonly=True)) as src, closing(connect(backup / f'{home.name}.sqlite3')) as dst:
                    src.backup(dst)
                (backup / f'{home.name}.sqlite3').chmod(0o600)
        paths = {str(old.relative_to(data)): str(new.relative_to(data)) for old, new in moves}
        (backup / 'subjects.json').write_text(json.dumps(paths, ensure_ascii=False, indent=2))
        for source, target in moves:
            source.rename(target)
    for home in homes:
        db = home / '독해/records.sqlite3'
        if db.is_file():
            with closing(connect(db)) as conn, conn:
                for row in conn.execute('SELECT sheet_id, photos_json FROM reading_submissions WHERE student=?',
                                        (home.name,)).fetchall():
                    old = f'students/{home.name}/reading/'
                    photos = json.loads(row['photos_json'])
                    updated = [p.replace(old, f'students/{home.name}/독해/', 1) if p.startswith(old) else p for p in photos]
                    if updated != photos:
                        conn.execute('UPDATE reading_submissions SET photos_json=? WHERE sheet_id=?',
                                     (json.dumps(updated, ensure_ascii=False), row['sheet_id']))
        ensure_profile(data, home.name)
    return backup if moves else None


def migrate_student_records(db=DB):
    db.parent.mkdir(parents=True, exist_ok=True)
    with (db.parent / '.student-layout.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        legacy_backup = migrate_locked(db)
        return migrate_subject_names(db.parent) or legacy_backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DB)
    args = parser.parse_args()
    backup = migrate_student_records(args.db.resolve())
    print(f'Migrated student records. Backup and manifest: {backup}' if backup else 'Student records are already organized.')


if __name__ == '__main__':
    main()
