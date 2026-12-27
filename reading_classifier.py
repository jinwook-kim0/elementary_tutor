"""Classify collected articles using a dedicated, persistent Codex session."""

import argparse
import fcntl
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from reading_codex import invoke_codex
from reading_sources import DB, SOURCES, collect, create_schema


ROOT = Path(__file__).resolve().parent
INSTRUCTIONS = ROOT / 'reading_classification.md'
DIFFICULTIES = ('easy', 'medium', 'hard')
FIELDS = {
    'source': {'type': 'string'},
    'article_id': {'type': 'string'},
    'usable': {'type': 'boolean'},
    'difficulty': {'enum': [*DIFFICULTIES, None]},
    'reason': {'type': 'string'},
}
SCHEMA = {
    'type': 'object', 'required': ['articles'], 'additionalProperties': False,
    'properties': {'articles': {'type': 'array', 'items': {
        'type': 'object', 'properties': FIELDS, 'required': list(FIELDS),
        'additionalProperties': False,
    }}},
}
BATCH_SIZE = 4


def select_articles(connection, requested, limit):
    columns = 'source, article_id, title, section, url, markdown_path'
    if not requested:
        return connection.execute(
            f'SELECT {columns} FROM articles WHERE classification_json IS NULL '
            'ORDER BY published_at DESC, source, article_id LIMIT ?', (limit,)
        ).fetchall()

    rows = []
    for value in dict.fromkeys(requested):
        source, _, identifier = value.partition('/')
        row = connection.execute(
            f'SELECT {columns} FROM articles WHERE source = ? AND article_id = ?', (source, identifier)
        ).fetchone()
        if row is None:
            raise ValueError(f'기사를 찾지 못했습니다. {value}')
        rows.append(row)
    return rows


def parse_results(raw, expected):
    rows = json.loads(raw)['articles']
    results = {}
    for row in rows:
        key = (row['source'], row['article_id'])
        if key not in expected or key in results:
            raise ValueError('Codex가 요청하지 않은 기사 또는 중복 결과를 반환했습니다.')
        if (type(row['usable']) is not bool or row['difficulty'] not in (*DIFFICULTIES, None)
                or row['usable'] and row['difficulty'] is None
                or not isinstance(row['reason'], str) or not row['reason'].strip()):
            raise ValueError('Codex의 분류 결과에 필수 정보가 없습니다.')
        results[key] = {field: row[field] for field in ('usable', 'difficulty', 'reason')}
    if results.keys() != expected:
        raise ValueError('Codex 분류 결과에서 일부 기사가 빠졌습니다.')
    return results


def classify(connection, db, rows, batch_size=BATCH_SIZE):
    session_path = db.with_name(f'{db.stem}-classification-session.txt')
    for offset in range(0, len(rows), batch_size):
        batch = rows[offset:offset + batch_size]
        articles = [{**dict(row), 'body': (db.parent / row['markdown_path']).read_text(encoding='utf-8')}
                    for row in batch]
        for article in articles:
            del article['markdown_path']
        prompt = (
            INSTRUCTIONS.read_text(encoding='utf-8')
            + '\n\n위 지침을 현재 배치에 적용하세요. 이전 대화의 기사와 결과는 반환하지 마세요. '
              '도구를 사용하지 말고 아래 JSON 기사 데이터만 분류하세요.\n\n'
            + json.dumps(articles, ensure_ascii=False)
        )
        expected = {(row['source'], row['article_id']) for row in batch}
        results = parse_results(invoke_codex(prompt, session_path, SCHEMA), expected)
        with connection:
            for (source, identifier), result in results.items():
                connection.execute(
                    'UPDATE articles SET classification_json = ? WHERE source = ? AND article_id = ?',
                    (json.dumps(result, ensure_ascii=False), source, identifier)
                )
        for row in batch:
            source, identifier = row['source'], row['article_id']
            result = results[source, identifier]
            decision = result['difficulty'] if result['usable'] else '제외'
            print(f'{source}/{identifier} · {decision} · {row["title"]} · {result["reason"]}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DB)
    parser.add_argument('--limit', type=int, default=24, help='한 번에 처리할 미분류 기사 수')
    parser.add_argument('--batch-size', type=int, default=BATCH_SIZE, help='한 Codex 호출에 넣을 기사 수')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--collect', action='store_true', help='새 기사를 수집한 뒤 미분류 기사를 처리합니다.')
    mode.add_argument('--article', action='append', metavar='SOURCE/ID',
                      help='지정 기사만 분류하거나 재분류합니다. 여러 번 지정할 수 있습니다.')
    args = parser.parse_args()
    if args.limit < 1 or args.batch_size < 1:
        parser.error('--limit와 --batch-size는 1 이상이어야 합니다.')
    db = args.db.resolve()
    db.parent.mkdir(parents=True, exist_ok=True)
    try:
        with db.with_name(f'{db.stem}-classification.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with closing(sqlite3.connect(db, timeout=30)) as connection:
                connection.row_factory = sqlite3.Row
                create_schema(connection, db)
                failures = [collect(connection, db, source) for source in SOURCES] if args.collect else []
                rows = select_articles(connection, args.article, args.limit)
                classify(connection, db, rows, batch_size=args.batch_size)
                pending = connection.execute(
                    'SELECT COUNT(*) FROM articles WHERE classification_json IS NULL'
                ).fetchone()[0]
                print(f'이번 분류 {len(rows)}건 · 분류 대기 {pending}건')
                return int(any(failures))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
