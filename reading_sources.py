"""Collect reading articles into a local SQLite catalog."""

import argparse
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


DB = Path(__file__).resolve().parent / 'data' / 'reading.sqlite3'
KST = ZoneInfo('Asia/Seoul')
RSS_BODY = '{http://purl.org/rss/1.0/modules/content/}encoded'


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    site: str
    feed: str


SOURCES = (
    Source('donga', '어린이동아', 'https://kids.donga.com',
           'https://cdn.kids.donga.com/rss/gns_allArticle.xml'),
    Source('tokipul', '토끼풀신문', 'https://www.tokipul.net',
           'https://cdn.tokipul.net/rss/gn_rss_allArticle.xml'),
)


@dataclass(frozen=True)
class Article:
    article_id: str
    title: str
    published_at: str | None
    section: str
    paragraphs: list[str]


class NewsHTML(HTMLParser):
    """Read links or prose inside the publisher's article/list container."""

    IGNORED = {'figure', 'figcaption', 'script', 'style', 'noscript', 'iframe'}
    BLOCKS = {'p', 'div', 'h2', 'h3', 'blockquote', 'li', 'hr'}

    def __init__(self, container=None):
        super().__init__()
        self.container = container
        self.root = None
        self.depth = 0
        self.ignored = []
        self.primary_image = False
        self.has_media = False
        self.gallery = False
        self.links = []
        self.meta = {}
        self.paragraphs = []
        self.parts = []

    def flush(self):
        paragraph = re.sub(r'\s+', ' ', ''.join(self.parts)).strip()
        if paragraph:
            self.paragraphs.append(paragraph)
        self.parts.clear()

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == 'meta' and attrs.get('property'):
            self.meta[attrs['property']] = attrs.get('content') or ''
        if tag == 'article' and 'gallery-article' in attrs.get('class', '').split():
            self.gallery = True
        if attrs.get('id') == self.container and self.container:
            self.root = tag
            self.depth = 1
            return
        if self.container and not self.depth:
            return
        if tag == self.root:
            self.depth += 1
        # Both feeds put an optional caption in a bare div after the lead image.
        lead_caption = self.primary_image and tag == 'div' and not attrs
        self.primary_image = tag == 'img' and 'type:primaryImage' in attrs.get('class', '').split()
        if tag in {'img', 'figure', 'iframe', 'video'}:
            self.has_media = True
        if tag in self.IGNORED or lead_caption or (self.ignored and tag == self.ignored[-1]):
            if not self.ignored:
                self.flush()
            self.ignored.append(tag)
        if self.ignored:
            return
        if tag == 'a' and attrs.get('href'):
            self.links.append(attrs['href'])
        if tag in self.BLOCKS:
            self.flush()
        if tag == 'br':
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
        elif tag in self.BLOCKS or tag == self.root:
            self.flush()
        if tag == self.root and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if not self.ignored and (self.container is None or self.depth):
            self.parts.append(data)

    def close(self):
        super().close()
        self.flush()


def fetch(url, headers=None):
    request = Request(url, headers={'User-Agent': 'ElementaryTutorReading/1.0', **(headers or {})})
    with urlopen(request, timeout=15) as response:
        return response.read()


def article_id(source, url):
    link = urlsplit(urljoin(source.site, url))
    if link.hostname != urlsplit(source.site).hostname or link.path != '/news/articleView.html':
        return None
    value = parse_qs(link.query).get('idxno', [''])[0]
    return value if re.fullmatch(r'[0-9]+', value) else None


def article_url(source, identifier):
    return f'{source.site}/news/articleView.html?idxno={identifier}'


def rss_items(source):
    root = ET.fromstring(fetch(source.feed))
    items = {}
    for item in root.findall('./channel/item'):
        identifier = article_id(source, item.findtext('link', ''))
        if identifier:
            items[identifier] = item
    if not items:
        raise ValueError('RSS에서 기사 링크를 찾지 못했습니다.')
    return items


def listed_ids(source, archive=False):
    page = NewsHTML('section-list')
    url = f'{source.site}/news/articleList.html?view_type=sm'
    html = fetch(url).decode('utf-8-sig')
    page.feed(html)
    page.close()
    ids = dict.fromkeys(article_id(source, link) for link in page.links)
    ids.pop(None, None)
    if not ids:
        raise ValueError('최신 목록에서 기사 링크를 찾지 못했습니다.')
    if archive:
        ids.update(tokipul_archive_ids(source, url, html, ids))
    return ids


def tokipul_archive_ids(source, list_url, html, first_page):
    # Match the parameters of Tokipul's public “더보기” control.
    paging = dict(re.findall(r"""params\['(\w+)'\]\s*=\s*"([0-9]+)";""", html))
    if not {'total', 'list_per_page', 'page_per_page'} <= paging.keys():
        raise ValueError('전체 목록의 페이지 정보를 찾지 못했습니다.')
    total = int(paging['total'])
    size = int(paging['list_per_page'])
    if size < 1:
        raise ValueError('전체 목록의 페이지 크기가 잘못되었습니다.')
    filters = (
        'sc_section_code sc_sub_section_code sc_serial_code sc_area sc_level sc_article_type '
        'sc_view_level sc_sdate sc_edate sc_serial_number sc_word sc_word2 sc_andor sc_order_by '
        'view_type sc_multi_code sc_is_image sc_is_movie sc_user_name box_idxno'
    )
    params = dict.fromkeys(filters.split(), '')
    params.update({key: paging[key] for key in ('total', 'list_per_page', 'page_per_page')})
    headers = {'X-Requested-With': 'XMLHttpRequest', 'Referer': list_url,
               'Accept': 'application/json, text/javascript, */*; q=0.01'}
    ids = dict(first_page)
    for page_number in range(2, (total + size - 1) // size + 1):
        params['page'] = page_number
        url = f'{source.site}/news/ajaxArticlePaging.php?{urlencode(params)}'
        response = json.loads(fetch(url, headers))
        if response.get('result') != 'success' or not isinstance(response.get('data'), list):
            raise ValueError(f'전체 목록 {page_number}페이지를 읽지 못했습니다.')
        for row in response['data']:
            identifier = str(row.get('idxno', ''))
            if re.fullmatch(r'[0-9]+', identifier):
                ids[identifier] = None
        time.sleep(0.2)
    if len(ids) != total:
        raise ValueError(f'전체 목록 {total}건 중 고유 기사 {len(ids)}건을 찾았습니다.')
    print(f'{source.name}: 전체 목록 {total}건 확인', flush=True)
    return ids


def rss_article(identifier, item):
    page = NewsHTML()
    page.feed(item.findtext(RSS_BODY) or '')
    page.close()
    date = item.findtext('pubDate')
    published_at = parsedate_to_datetime(date).astimezone(KST).isoformat() if date else None
    return Article(identifier, (item.findtext('title') or '').strip(), published_at,
                   item.findtext('category', ''), page.paragraphs)


def page_article(source, identifier):
    page = NewsHTML('article-view-content-div')
    page.feed(fetch(article_url(source, identifier)).decode('utf-8-sig'))
    page.close()
    title = page.meta.get('og:title', '').removesuffix(f' - {source.name}').strip()
    article = Article(identifier, title, page.meta.get('article:published_time') or None,
                      page.meta.get('article:section', ''), page.paragraphs)
    return article, page.has_media or page.gallery


def markdown_path(db, source, identifier):
    return Path(f'{db.stem}-articles') / source / f'{identifier}.md'


def write_markdown(path, paragraphs):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                     prefix=f'.{path.name}.', delete=False) as temp:
        temporary = Path(temp.name)
        try:
            temp.write('\n\n'.join(paragraphs) + '\n')
            temp.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def create_schema(connection, db):
    with connection:
        connection.execute('BEGIN IMMEDIATE')
        connection.execute("""
            CREATE TABLE IF NOT EXISTS articles (
                source TEXT NOT NULL,
                article_id TEXT NOT NULL,
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                published_at TEXT,
                section TEXT NOT NULL,
                markdown_path TEXT NOT NULL,
                collected_at TEXT NOT NULL,
                classification_json TEXT,
                PRIMARY KEY (source, article_id)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS media_only_articles (
                source TEXT NOT NULL,
                article_id TEXT NOT NULL,
                PRIMARY KEY (source, article_id)
            )
        """)
        columns = {column[1] for column in connection.execute('PRAGMA table_info(articles)')}
        if 'paragraphs_json' in columns:
            connection.execute("ALTER TABLE articles ADD COLUMN markdown_path TEXT NOT NULL DEFAULT ''")
            for source, identifier, paragraphs in connection.execute(
                'SELECT source, article_id, paragraphs_json FROM articles'
            ):
                relative = markdown_path(db, source, identifier)
                write_markdown(db.parent / relative, json.loads(paragraphs))
                connection.execute(
                    'UPDATE articles SET markdown_path = ? WHERE source = ? AND article_id = ?',
                    (relative.as_posix(), source, identifier)
                )
            connection.execute('ALTER TABLE articles DROP COLUMN paragraphs_json')


def collect(connection, db, source, archive=False):
    failed = False
    discoveries = []
    for label, discover in (('RSS', rss_items),
                            ('전체 목록' if archive else '최신 목록',
                             lambda current: listed_ids(current, archive=archive))):
        try:
            found = discover(source)
        except (OSError, ValueError, ET.ParseError) as error:
            print(f'{source.name} {label}: {error}', file=sys.stderr)
            failed = True
            found = {}
        discoveries.append(found)

    items, listed = discoveries
    known = {row[0] for row in connection.execute(
        'SELECT article_id FROM articles WHERE source = ? UNION '
        'SELECT article_id FROM media_only_articles WHERE source = ?', (source.key, source.key)
    )}
    added = 0
    skipped = 0
    media_only = 0
    for identifier in dict.fromkeys([*items, *listed]):
        if identifier in known:
            skipped += 1
            continue
        try:
            article = rss_article(identifier, items[identifier]) if identifier in items else None
            if article is None or not article.title or not article.paragraphs:
                if archive:
                    time.sleep(0.2)
                article, has_media = page_article(source, identifier)
                if article.title and not article.paragraphs and has_media:
                    with connection:
                        connection.execute(
                            'INSERT OR IGNORE INTO media_only_articles VALUES (?, ?)',
                            (source.key, identifier)
                        )
                    media_only += 1
                    continue
            if not article.title or not article.paragraphs:
                raise ValueError('기사 제목 또는 본문을 찾지 못했습니다.')
        except (OSError, ValueError) as error:
            print(f'{article_url(source, identifier)}: {error}', file=sys.stderr)
            failed = True
            continue
        relative = markdown_path(db, source.key, article.article_id)
        with connection:
            saved = connection.execute("""
                INSERT INTO articles (source, article_id, url, title, published_at,
                                      section, markdown_path, collected_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (source, article_id) DO NOTHING
            """, (source.key, article.article_id, article_url(source, identifier),
                  article.title, article.published_at, article.section,
                  relative.as_posix(), datetime.now(KST).isoformat()))
            if saved.rowcount:
                write_markdown(db.parent / relative, article.paragraphs)
        added += saved.rowcount
    print(f'{source.name}: 신규 {added}건, 기존 {skipped}건, 이미지·영상만 있는 새 글 {media_only}건')
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DB)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--tokipul-archive', action='store_true',
                      help='토끼풀신문의 전체 기사 목록을 수집합니다.')
    mode.add_argument('--migrate-only', action='store_true',
                      help='수집하지 않고 DB에 저장된 본문을 Markdown으로 옮깁니다.')
    args = parser.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(args.db, timeout=30)) as connection:
        create_schema(connection, args.db)
        if args.migrate_only:
            return 0
        if args.tokipul_archive:
            return int(collect(connection, args.db, SOURCES[1], archive=True))
        failures = [collect(connection, args.db, source) for source in SOURCES]
    return int(any(failures))


if __name__ == '__main__':
    raise SystemExit(main())
